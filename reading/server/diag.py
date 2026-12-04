"""Lightweight rolling JSONL diagnostic log for Commonplace playback & lookahead.

Strictly allow-lists metadata fields so no book text, sentences, titles, or
spoken notes can ever be written into the log.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_MAX_LINES = 500
_TRIM_SLACK = 100

ALLOWED_FIELDS = frozenset({
    "ts",
    "client_ts",
    "src",
    "event",
    "session_id",
    "book_id",
    "unit_index",
    "unit_id",
    "unit_kind",
    "chapter_index",
    "mode",
    "visibility",
    "online",
    "playing",
    "want_playing",
    "paused",
    "ended",
    "ready_state",
    "current_time",
    "buf_ahead_s",
    "buf_behind_s",
    "mse_ahead_s",
    "in_flight",
    "rate",
    "embedded",
    "cached",
    "lookahead",
    "elapsed_ms",
    "queued",
    "already_cached",
    "ahead_s",
    "wait_ms",
    "error_name",
    "error_msg",
    "ok",
    "detail",
})

_MAX_STR_LEN = 120


def _clean_scalar(key: str, val: Any) -> Any:
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if val != val or val in (float("inf"), float("-inf")):
            return None
        return round(val, 3)
    if isinstance(val, str):
        cleaned = " ".join(val.splitlines()).strip()
        if len(cleaned) > _MAX_STR_LEN:
            cleaned = cleaned[: _MAX_STR_LEN - 1] + "…"
        return cleaned
    if key == "queued" and isinstance(val, list):
        # Allow a compact list of unit indices for lookahead summary
        out = []
        for item in val[:30]:
            if isinstance(item, int):
                out.append(item)
        return out
    return None


def sanitize_event(raw: dict[str, Any], *, default_src: str = "client") -> dict[str, Any] | None:
    """Filter a raw event dict down to strictly allowed diagnostic fields."""
    if not isinstance(raw, dict):
        return None
    ev_name = raw.get("event")
    if not isinstance(ev_name, str) or not ev_name.strip():
        return None
    out: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "src": default_src,
    }
    for k, v in raw.items():
        if k not in ALLOWED_FIELDS:
            continue
        cleaned = _clean_scalar(k, v)
        if cleaned is not None:
            out[k] = cleaned
    if not out.get("event"):
        return None
    return out


class PlaybackDiagLog:
    """Thread-safe rolling JSONL log stored in private plugin state."""

    def __init__(self, path: Path, *, max_lines: int = DEFAULT_MAX_LINES) -> None:
        self.path = path
        self.max_lines = max(20, int(max_lines))
        self._lock = threading.Lock()
        self._line_count: int | None = None

    def _count_existing_locked(self) -> int:
        if self._line_count is not None:
            return self._line_count
        if not self.path.is_file():
            self._line_count = 0
            return 0
        try:
            with open(self.path, "rb") as fh:
                self._line_count = sum(1 for _ in fh)
        except OSError:
            self._line_count = 0
        return self._line_count

    def _trim_locked(self) -> None:
        if not self.path.is_file():
            self._line_count = 0
            return
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) <= self.max_lines:
                self._line_count = len(lines)
                return
            kept = lines[-self.max_lines :]
            tmp = self.path.with_name(f"{self.path.name}.tmp-{os.urandom(4).hex()}")
            tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
            self._line_count = len(kept)
        except OSError:
            pass

    def record(self, raw: dict[str, Any], *, src: str = "server") -> bool:
        return self.record_many([raw], src=src) > 0

    def record_many(self, items: list[dict[str, Any]], *, src: str = "client") -> int:
        cleaned = []
        for item in items[:50]:
            ev = sanitize_event(item, default_src=src)
            if ev is not None:
                cleaned.append(ev)
        if not cleaned:
            return 0
        payload = "".join(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n" for ev in cleaned)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                count = self._count_existing_locked()
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(payload)
                self._line_count = count + len(cleaned)
                if self._line_count > self.max_lines + _TRIM_SLACK:
                    self._trim_locked()
            except OSError:
                return 0
        return len(cleaned)

    def tail(self, limit: int = 100) -> list[dict[str, Any]]:
        n = max(1, min(self.max_lines, int(limit)))
        with self._lock:
            if not self.path.is_file():
                return []
            try:
                lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                return []
        out: list[dict[str, Any]] = []
        for ln in lines[-n:]:
            if not ln.strip():
                continue
            try:
                parsed = json.loads(ln)
                if isinstance(parsed, dict):
                    out.append(parsed)
            except ValueError:
                continue
        return out
