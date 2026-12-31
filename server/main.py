#!/usr/bin/env python3
"""Commonplace (reading) plugin HTTP server: phone/desktop web app, on-demand TTS with
sentence timings, book library & note sync, loopback `reading.library` v1 service,
and optional client integration with `remarkable.sync` v2."""
from __future__ import annotations

import email.parser
import email.policy
import hashlib
import json
import os
import re
import shutil
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import Config
from diag import PlaybackDiagLog
from remarkable_client import RemarkableClient
import store as store_mod
from store import LibraryStore, VALID_STATUSES
from text_utils import normalize_whitespace
from transcribe import transcribe_audio, transcribe_status
from tts import DECORATIVE, LookaheadScheduler, SpeechEngine, TTSError, validate_voice

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8", "no-store"),
    "/index.html": ("index.html", "text/html; charset=utf-8", "no-store"),
    "/style.css": ("style.css", "text/css; charset=utf-8", "no-cache"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8", "no-cache"),
    "/buffer.js": ("buffer.js", "text/javascript; charset=utf-8", "no-cache"),
    "/player.js": ("player.js", "text/javascript; charset=utf-8", "no-cache"),
    "/diag.js": ("diag.js", "text/javascript; charset=utf-8", "no-cache"),
    "/mark.js": ("mark.js", "text/javascript; charset=utf-8", "no-cache"),
    "/note_voice.js": ("note_voice.js", "text/javascript; charset=utf-8", "no-cache"),
    "/icon.svg": ("icon.svg", "image/svg+xml", "private, max-age=3600"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8", "no-cache"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8", "no-cache"),
}

_COVER_PALETTES = [
    ("#7E3F28", "#FBF4EC", "#D8A68C"),  # terracotta cloth
    ("#284B45", "#F0F7F4", "#9CC2B8"),  # pine cloth
    ("#4A3C35", "#F8F3ED", "#C9B7A9"),  # espresso linen
    ("#334459", "#F1F5FA", "#A7B9CE"),  # slate navy
    ("#5E4534", "#FAF4EE", "#CEB59F"),  # walnut buckram
    ("#6A383E", "#FBF2F3", "#D4A3A8"),  # oxblood cloth
    ("#3D5140", "#F2F7F2", "#A9C2AD"),  # moss linen
    ("#4D3F57", "#F6F2F9", "#BFB1CA"),  # plum cloth
]


def _wrap_svg_lines(text: str, max_chars: int, max_lines: int) -> list[str]:
    words = normalize_whitespace(text).split()
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if len(cand) <= max_chars or not cur:
            cur = cand
        else:
            lines.append(cur)
            if len(lines) >= max_lines:
                lines[-1] = lines[-1][: max(1, max_chars - 1)].rstrip() + "…"
                return lines
            cur = w
    if cur:
        if len(lines) >= max_lines:
            lines[-1] = lines[-1][: max(1, max_chars - 1)].rstrip() + "…"
        else:
            lines.append(cur)
    return lines


def _svg_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _monogram_cover_svg(title: str, author: str) -> bytes:
    """Render a refined typographic cloth-book cover SVG (never an empty box)."""
    idx = int(hashlib.sha256((title or "book").encode("utf-8")).hexdigest()[:4], 16) % len(_COVER_PALETTES)
    bg, fg, rule = _COVER_PALETTES[idx]
    t_lines = _wrap_svg_lines(title or "Untitled", 17, 4)
    a_lines = _wrap_svg_lines(author or "", 24, 2)
    font_size = 24 if len(t_lines) <= 2 else (21 if len(t_lines) == 3 else 18.5)
    line_h = font_size * 1.24
    start_y = 88 if len(t_lines) <= 2 else 74

    title_svg = "\n".join(
        f'  <text x="34" y="{start_y + i * line_h:.1f}" fill="{fg}" font-family="Georgia, \'Times New Roman\', serif" font-size="{font_size}" font-weight="500">{_svg_escape(ln)}</text>'
        for i, ln in enumerate(t_lines)
    )
    rule_y = start_y + len(t_lines) * line_h + 14
    author_svg = "\n".join(
        f'  <text x="34" y="{284 + i * 16}" fill="{fg}" fill-opacity="0.78" font-family="-apple-system, system-ui, sans-serif" font-size="12" letter-spacing="0.3">{_svg_escape(ln)}</text>'
        for i, ln in enumerate(a_lines)
    )
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 360" width="240" height="360">
  <rect width="240" height="360" fill="{bg}"/>
  <rect x="0" y="0" width="14" height="360" fill="rgba(0,0,0,0.18)"/>
  <rect x="14" y="0" width="1.5" height="360" fill="rgba(255,255,255,0.14)"/>
  <rect x="26" y="24" width="190" height="312" fill="none" stroke="{rule}" stroke-opacity="0.28" stroke-width="1"/>
{title_svg}
  <line x1="34" y1="{rule_y:.1f}" x2="72" y2="{rule_y:.1f}" stroke="{rule}" stroke-opacity="0.75" stroke-width="1.5"/>
{author_svg}
</svg>'''
    return svg.encode("utf-8")


def _parse_multipart(content_type: str, body: bytes) -> dict[str, dict[str, Any]]:
    """Parse multipart/form-data using Python's stdlib email BytesParser."""
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header + body)
    fields: dict[str, dict[str, Any]] = {}
    if not msg.is_multipart():
        return fields
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        fields[name] = {
            "filename": filename,
            "content_type": part.get_content_type(),
            "data": payload,
        }
    return fields


def create_app(
    config: Config | None = None,
    *,
    store: LibraryStore | None = None,
    speech: SpeechEngine | None = None,
    log_stdout: bool = False,
) -> tuple[ThreadingHTTPServer, dict[str, Any]]:
    cfg = config or Config()
    cfg.ensure_dirs()
    lib = store or LibraryStore(cfg)
    tts = speech or SpeechEngine(cfg)
    diag = PlaybackDiagLog(cfg.private_dir / "playback.log")
    lookahead = LookaheadScheduler(max_workers=3, diag=diag, log_stdout=log_stdout)

    stop_sweep = threading.Event()

    def _sweep_loop() -> None:
        tts.sweep()
        while not stop_sweep.wait(3600):
            try:
                tts.sweep()
            except Exception:
                pass

    sweep_thread = threading.Thread(target=_sweep_loop, daemon=True)
    sweep_thread.start()

    rm_client = RemarkableClient(lib)

    def _is_remarkable_available() -> bool:
        return rm_client.is_available()

    def _ocr_status() -> dict[str, Any]:
        found = bool(shutil.which(cfg.tesseract_bin) or (Path(cfg.tesseract_bin).is_file() and os.access(cfg.tesseract_bin, os.X_OK)))
        return {"available": found, "binary": cfg.tesseract_bin}

    def _ensure_figure_description(book_id: str, bmap: dict[str, Any], unit: dict[str, Any]) -> str | None:
        """A figure or table is said as a short description, like Read aloud
        says one: made once by Gemini Flash when it is first reached, kept in
        library.json, and the parser's own words when there is no key, the
        call fails, or a figure is only decoration."""
        if unit.get("kind") not in ("figure", "table") or not unit.get("para_ids"):
            return None
        pid = unit["para_ids"][0]
        paras = bmap.get("paragraphs") or []
        p_idx = next((i for i, p in enumerate(paras) if p["id"] == pid), None)
        if p_idx is None:
            return None
        para = paras[p_idx]
        key = store_mod.visual_key(para)
        visual = para.get("figure") or para.get("table")
        if not key or visual is None:
            return None
        if visual.get("description"):
            return unit["spoken_text"]
        rec = lib.get_book_record(book_id) or {}
        existing = (rec.get("figure_descriptions") or {}).get(key)
        if existing == DECORATIVE:
            return None
        if existing:
            return store_mod.described_speech(visual.get("caption") or "", existing)

        ctx_parts = []
        if p_idx > 0:
            ctx_parts.append(paras[p_idx - 1]["text"][:450])
        if p_idx + 1 < len(paras):
            ctx_parts.append(paras[p_idx + 1]["text"][:450])
        img_bytes = None
        if para.get("figure"):
            if not visual.get("image_path"):
                return None
            img_file = cfg.figures_dir / visual["image_path"]
            try:
                img_bytes = img_file.read_bytes()
            except OSError:
                return None
        desc = tts.describe_visual(
            kind="figure" if para.get("figure") else "table",
            caption=visual.get("caption") or "",
            context_text="\n".join(ctx_parts),
            image_bytes=img_bytes,
            raw_table=(visual.get("raw_text") or "") if para.get("table") is not None else "",
        )
        if not desc:
            return None
        lib.save_figure_description(book_id, key, desc)
        if desc == DECORATIVE:
            return None
        return store_mod.described_speech(visual.get("caption") or "", desc)

    def _synthesize_book_unit(
        bid: str,
        bmap: dict[str, Any],
        unit: dict[str, Any],
        voice: str,
        sent_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        smap = sent_by_id if sent_by_id is not None else {
            s["id"]: s for p in bmap["paragraphs"] for s in p["sentences"]
        }
        sents = [smap[sid] for sid in unit["sentence_ids"] if sid in smap]
        spoken_override = _ensure_figure_description(bid, bmap, unit)
        if spoken_override and len(sents) == 1:
            sents = [{**sents[0], "spoken_text": spoken_override}]
        return tts.synthesize_unit(
            book_id=bid,
            unit=unit,
            sentences=sents,
            voice=voice,
            spoken_override=spoken_override,
        )

    def _queue_lookahead(
        bid: str,
        bmap: dict[str, Any],
        start_unit_index: int,
        voice: str,
        *,
        ahead_s: float = 600.0,
    ) -> dict[str, Any]:
        if not tts.provider_status().get("available"):
            return {"queued": [], "already_cached": 0, "ahead_s": 0.0}
        sent_by_id = {s["id"]: s for p in bmap["paragraphs"] for s in p["sentences"]}
        vname = tts.sanitize_voice(voice)
        rec = lib.get_book_record(bid) or {}
        fig_descs = rec.get("figure_descriptions") or {}
        para_by_id = {p["id"]: p for p in bmap["paragraphs"]}

        def _is_cached(u: dict[str, Any]) -> bool:
            spoken = u.get("spoken_text") or ""
            if u.get("kind") == "figure" and u.get("para_ids"):
                para = para_by_id.get(u["para_ids"][0])
                fig = (para or {}).get("figure")
                if fig and fig.get("carries_argument") and not fig.get("description"):
                    existing = fig_descs.get(fig["id"])
                    if not existing:
                        return False
                    cap = fig.get("caption") or ""
                    spoken = re.sub(r"\.\s*\.", ".", f"Figure. {cap}. {existing}" if cap else f"Figure. {existing}")
            return tts.is_unit_cached(u["id"], spoken, vname)

        return lookahead.schedule(
            book_id=bid,
            start_unit_index=start_unit_index,
            voice=vname,
            units=bmap["units"],
            is_cached=_is_cached,
            synth_unit=lambda u: _synthesize_book_unit(bid, bmap, u, vname, sent_by_id=sent_by_id),
            ahead_s=ahead_s,
        )

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep journal logs concise and structured
            pass

        def end_headers(self) -> None:
            # Mirror `Connection: close` so reverse proxies behind plugin-gateway
            # (Caddy's net/http.Transport) never pool sockets that plugin-gateway
            # closes immediately after one request.
            if self.close_connection and not any(
                b.lower().startswith(b"connection:") for b in getattr(self, "_headers_buffer", ())
            ):
                self.send_header("Connection", "close")
            super().end_headers()

        def _send_bytes(
            self,
            status: int,
            data: bytes,
            content_type: str,
            *,
            cache: str = "no-store",
            extra_headers: dict[str, str] | None = None,
            head_only: bool = False,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if not head_only and data:
                self.wfile.write(data)

        def _send_json(self, status: int, obj: Any) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, raw, "application/json; charset=utf-8", cache="no-store")

        def _send_file_range(self, file_path: Path, size: int, mime: str, head_only: bool = False) -> None:
            rng = (self.headers.get("Range") or "").strip()
            start, end, status = 0, max(0, size - 1), 200
            extra = {"Accept-Ranges": "bytes"}
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng)
            if m and (m.group(1) or m.group(2)):
                if not m.group(1):
                    start = max(0, size - int(m.group(2)))
                else:
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(end, int(m.group(2)))
                if start > end or start >= size:
                    self._send_bytes(416, b"", mime, extra_headers={"Content-Range": f"bytes */{size}"}, head_only=head_only)
                    return
                status = 206
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"

            length = 0 if size == 0 else (end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(length))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if head_only or length == 0:
                return
            with open(file_path, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def _read_body(self, max_bytes: int = 2 * 1024 * 1024) -> bytes | None:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                return b""
            try:
                length = int(raw_len)
            except ValueError:
                return None
            if length < 0 or length > max_bytes:
                return None
            return self.rfile.read(length) if length > 0 else b""

        def _read_json(self, max_bytes: int = 1024 * 1024) -> dict[str, Any]:
            raw = self._read_body(max_bytes)
            if raw is None:
                raise ValueError("Request body is too large.")
            if not raw:
                return {}
            val = json.loads(raw.decode("utf-8"))
            if not isinstance(val, dict):
                raise ValueError("Expected a JSON object.")
            return val

        def _is_loopback_only(self) -> bool:
            return not self.headers.get("X-Forwarded-Prefix") and not self.headers.get("Origin")

        def do_HEAD(self) -> None:
            self._handle("HEAD")

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def do_PUT(self) -> None:
            self._handle("PUT")

        def do_PATCH(self) -> None:
            self._handle("PATCH")

        def do_DELETE(self) -> None:
            self._handle("DELETE")

        def _handle(self, method: str) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path or "/"
            query = parse_qs(parsed.query)
            q1 = lambda key, default="": (query.get(key) or [default])[0]

            try:
                if path == "/up" and method in ("GET", "HEAD"):
                    return self._send_json(200, {"ok": True})

                # Static app assets
                if path in STATIC_FILES and method in ("GET", "HEAD"):
                    fname, mime, cache = STATIC_FILES[path]
                    fpath = ASSETS / fname
                    if not fpath.is_file():
                        return self._send_json(404, {"error": f"Asset missing: {fname}"})
                    extra = {
                        "Content-Security-Policy": (
                            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                            "font-src 'self' data:; img-src 'self' data: blob:; media-src 'self' blob: data:; "
                            "connect-src 'self'; frame-ancestors 'self'; object-src 'none'"
                        )
                    }
                    if path == "/sw.js":
                        extra["Service-Worker-Allowed"] = cfg.base_path
                    return self._send_bytes(
                        200, fpath.read_bytes(), mime, cache=cache, extra_headers=extra, head_only=method == "HEAD"
                    )

                # Bundled self-hosted reading serif fonts
                m_font = re.fullmatch(r"/fonts/([A-Za-z0-9_.-]+\.(?:woff2|css))", path)
                if m_font and method in ("GET", "HEAD"):
                    fname = m_font.group(1)
                    fpath = (ASSETS / "fonts" / fname).resolve()
                    if not fpath.is_relative_to((ASSETS / "fonts").resolve()) or not fpath.is_file():
                        return self._send_json(404, {"error": f"Font missing: {fname}"})
                    mime = "font/woff2" if fname.endswith(".woff2") else "text/css; charset=utf-8"
                    cache = "private, max-age=86400" if fname.endswith(".woff2") else "no-cache"
                    return self._send_bytes(200, fpath.read_bytes(), mime, cache=cache, head_only=method == "HEAD")

                # Direct Android share_target fallback endpoint
                if path == "/share" and method == "POST":
                    return self._handle_upload(source="share", redirect_after=True)

                # -------- Plugin loopback service (`reading.library` v1) --------
                if path.startswith("/service/"):
                    if not self._is_loopback_only():
                        return self._send_json(403, {"error": "This service interface is loopback-only."})
                    return self._handle_service(method, path[len("/service"):], q1)

                # -------- Status & Sweep --------
                if path == "/api/status" and method == "GET":
                    rm_avail = _is_remarkable_available()
                    if rm_avail:
                        rm_client.maybe_schedule_pull()
                    st = tts.provider_status()
                    books = lib.list_books()
                    return self._send_json(200, {
                        "ok": True,
                        "speech": st,
                        "transcribe": transcribe_status(cfg),
                        "ocr": _ocr_status(),
                        "book_count": len(books),
                        "voice": lib.get_voice(),
                        "default_voice": cfg.default_voice,
                        "audio_ttl_hours": cfg.audio_ttl_hours,
                        "library_folder": lib.get_folder_info(),
                        "remarkable": lib.get_remarkable_status(),
                        "remarkable_available": rm_avail,
                    })

                # -------- Library Folder Setting & Vault Folder Picker --------
                if path == "/api/folder":
                    if method == "GET":
                        return self._send_json(200, {
                            "folder": lib.get_folder_info(),
                            "folders": lib.list_vault_folders(),
                        })
                    if method in ("PUT", "POST", "PATCH"):
                        body = self._read_json()
                        raw_folder = body.get("path")
                        create = bool(body.get("create", False))
                        try:
                            info = lib.set_books_folder(raw_folder, create=create)
                        except PermissionError as exc:
                            return self._send_json(409, {"error": str(exc)})
                        except FileNotFoundError as exc:
                            missing_rel = str(exc.args[0] if exc.args else raw_folder or "")
                            return self._send_json(400, {
                                "error": f"“{missing_rel}” doesn’t exist in your vault yet.",
                                "code": "folder_not_found",
                                "path": missing_rel,
                            })
                        books = lib.list_books()
                        return self._send_json(200, {
                            "ok": True,
                            "folder": info,
                            "books": books,
                            "total": len(books),
                            "speech": tts.provider_status(),
                            "remarkable": lib.get_remarkable_status(),
                            "remarkable_available": _is_remarkable_available(),
                        })

                # -------- Narration Voice Setting & Live Book Samples --------
                if path == "/api/voice":
                    if method == "GET":
                        st = tts.provider_status()
                        voices = tts.voice_catalog()
                        has_fallback = any(v["has_fallback_sample"] for v in voices)
                        book_q = q1("book_id") or None
                        unit_q = q1("unit_id") or None
                        if st["available"]:
                            passage = lib.pick_sample_passage(book_id=book_q, unit_id=unit_q)
                            preview_mode = "tts"
                        elif has_fallback:
                            passage = {
                                "book_id": None,
                                "book_title": None,
                                "book_author": None,
                                "unit_id": None,
                                "text": "Hello. This is how I sound reading aloud.",
                            }
                            preview_mode = "prerecorded"
                        else:
                            passage = {
                                "book_id": None,
                                "book_title": None,
                                "book_author": None,
                                "unit_id": None,
                                "text": None,
                            }
                            preview_mode = "none"
                        return self._send_json(200, {
                            "voice": lib.get_voice(),
                            "default_voice": cfg.default_voice,
                            "speech": st,
                            "voices": voices,
                            "sample_preview": {
                                **passage,
                                "mode": preview_mode,
                            },
                        })
                    if method in ("PUT", "POST", "PATCH"):
                        body = self._read_json()
                        saved = lib.set_voice(body.get("voice"))
                        return self._send_json(200, {
                            "ok": True,
                            "voice": saved,
                            "default_voice": cfg.default_voice,
                        })

                if path == "/api/voice/sample" and method == "POST":
                    body = self._read_json()
                    vname = validate_voice(body.get("voice"))
                    st = tts.provider_status()
                    if st["available"]:
                        passage = lib.pick_sample_passage(
                            book_id=body.get("book_id") or None,
                            unit_id=body.get("unit_id") or None,
                        )
                        meta = tts.synthesize_sample(
                            text=passage["text"],
                            voice=vname,
                            book_id=passage["book_id"],
                            unit_id=passage["unit_id"],
                        )
                        return self._send_json(200, {
                            **meta,
                            "book_title": passage["book_title"],
                            "book_author": passage["book_author"],
                        })
                    fb = tts.find_fallback_sample(vname)
                    if fb is not None:
                        return self._send_json(200, {
                            "kind": "voice_sample",
                            "source": "prerecorded",
                            "voice": vname,
                            "provider": "none",
                            "cached": True,
                            "book_id": None,
                            "book_title": None,
                            "book_author": None,
                            "unit_id": None,
                            "text": "Hello. This is how I sound reading your notes aloud.",
                            "audio_url": f"api/voice/fallback/{vname}.mp3",
                        })
                    raise TTSError("No voice API key is set. Add a Google (Gemini) or OpenAI API key in Settings › Connections › API keys.")

                m_fb_sample = re.fullmatch(r"/api/voice/fallback/([A-Za-z]+)\.mp3", path)
                if m_fb_sample and method in ("GET", "HEAD"):
                    fb = tts.find_fallback_sample(m_fb_sample.group(1))
                    if fb is None:
                        return self._send_json(404, {"error": "Fallback voice sample not found."})
                    return self._send_file_range(fb, fb.stat().st_size, "audio/mpeg", head_only=method == "HEAD")

                if path == "/api/sweep" and method == "POST":
                    body = self._read_json()
                    now_ts = body.get("now_ts")
                    res = tts.sweep(now_ts=float(now_ts) if now_ts is not None else None)
                    return self._send_json(200, {"ok": True, **res})

                if path == "/api/search" and method == "GET":
                    q = q1("q")
                    search_text = q1("text") in ("1", "true", "yes")
                    limit = max(1, min(100, int(q1("limit", "20") or "20")))
                    return self._send_json(200, lib.search_library_and_notes(q, search_text=search_text, limit=limit))

                if path == "/api/transcribe" and method == "POST":
                    return self._handle_transcribe()

                # -------- Playback diagnostic rolling log (no book text!) --------
                if path == "/api/diag":
                    if method == "GET":
                        limit = max(1, min(500, int(q1("limit", "100") or "100")))
                        return self._send_json(200, {
                            "ok": True,
                            "path": str(diag.path),
                            "events": diag.tail(limit),
                        })
                    if method == "POST":
                        raw = self._read_body(128 * 1024)
                        if raw is None:
                            return self._send_json(413, {"error": "Diagnostic payload too large."})
                        if not raw:
                            return self._send_json(200, {"ok": True, "recorded": 0})
                        try:
                            parsed_diag = json.loads(raw.decode("utf-8"))
                        except ValueError:
                            return self._send_json(400, {"error": "Invalid JSON."})
                        if isinstance(parsed_diag, dict) and isinstance(parsed_diag.get("events"), list):
                            items = parsed_diag["events"]
                        elif isinstance(parsed_diag, list):
                            items = parsed_diag
                        elif isinstance(parsed_diag, dict):
                            items = [parsed_diag]
                        else:
                            items = []
                        recorded = diag.record_many(items, src="client")
                        return self._send_json(200, {"ok": True, "recorded": recorded})

                # -------- Comfort-tone MP3 (in-stream MSE filler / keepalive) --------
                if path == "/api/audio/comfort.mp3" and method in ("GET", "HEAD"):
                    data = tts.comfort_mp3_bytes()
                    cpath = cfg.private_dir / "comfort-v1.mp3"
                    if cpath.is_file():
                        return self._send_file_range(cpath, cpath.stat().st_size, "audio/mpeg", head_only=method == "HEAD")
                    return self._send_bytes(
                        200,
                        data,
                        "audio/mpeg",
                        cache="private, max-age=86400",
                        extra_headers={"Accept-Ranges": "bytes"},
                        head_only=method == "HEAD",
                    )

                # -------- Audio file streaming (with HTTP Range + 48h last-played touch) --------
                m_audio = re.fullmatch(r"/api/audio/([0-9a-f]{32})\.mp3", path)
                if m_audio and method in ("GET", "HEAD"):
                    found = tts.audio_file_for(m_audio.group(1))
                    if not found:
                        return self._send_json(404, {"error": "Audio clip expired or not found."})
                    return self._send_file_range(found[0], found[1], "audio/mpeg", head_only=method == "HEAD")

                # -------- Handwritten ink images (served safely under Commonplace's CSP) --------
                if path.startswith("/api/ink/") and method in ("GET", "HEAD"):
                    raw_rel = unquote(path[len("/api/ink/"):]).replace("\\", "/").lstrip("/")
                    vault_res = cfg.vault_root.resolve()
                    target: Path | None = None
                    allowed_roots = [
                        (cfg.vault_root / "98_ATTACHMENTS" / "remarkable").resolve(),
                        (cfg.vault_root / "Attachments" / "remarkable").resolve(),
                    ]
                    if raw_rel in lib.known_ink_images():
                        cand = (cfg.vault_root / raw_rel).resolve()
                        if cand.is_relative_to(vault_res) and cand.is_file():
                            target = cand
                    if target is None:
                        cand = (cfg.vault_root / raw_rel).resolve()
                        if any(cand.is_relative_to(ar) for ar in allowed_roots) and cand.is_file():
                            target = cand
                    if target is None:
                        # Legacy short URL without prefix (`<book_id>/<file>.png`)
                        for ar in allowed_roots:
                            cand = (ar / raw_rel).resolve()
                            if cand.is_relative_to(ar) and cand.is_file():
                                target = cand
                                break
                    if target is None or target.suffix.lower() not in (".png", ".webp", ".jpg", ".jpeg"):
                        return self._send_json(404, {"error": "Ink image not found."})
                    mime = "image/png" if target.suffix.lower() == ".png" else ("image/webp" if target.suffix.lower() == ".webp" else "image/jpeg")
                    return self._send_bytes(200, target.read_bytes(), mime, cache="private, max-age=86400", head_only=method == "HEAD")

                # -------- Books Collection --------
                if path == "/api/books" and method == "GET":
                    rm_avail = _is_remarkable_available()
                    if rm_avail:
                        rm_client.maybe_schedule_pull()
                    status_filter = q1("status") or None
                    q = q1("q") or None
                    rescan = q1("rescan") in ("1", "true", "yes")
                    books = lib.list_books(status=status_filter, query=q, rescan=rescan)
                    return self._send_json(200, {
                        "books": books,
                        "total": len(books),
                        "speech": tts.provider_status(),
                        "library_folder": lib.get_folder_info(),
                        "remarkable": lib.get_remarkable_status(),
                        "remarkable_available": rm_avail,
                    })

                if path == "/api/books/upload" and method == "POST":
                    return self._handle_upload(source=q1("source") or "upload", redirect_after=False)

                if path == "/api/books/add-path" and method == "POST":
                    if not self._is_loopback_only():
                        return self._send_json(403, {"error": "Adding by filesystem path is loopback-only."})
                    body = self._read_json()
                    src_path = body.get("path")
                    if not isinstance(src_path, str) or not src_path.strip():
                        return self._send_json(400, {"error": "Missing 'path'."})
                    res = lib.add_book_from_path(src_path, source=body.get("source") or "agent")
                    return self._send_json(201, res)

                # -------- Single Book Routes --------
                m_cover = re.fullmatch(r"/api/books/([^/]+)/cover", path)
                if m_cover and method in ("GET", "HEAD"):
                    bid = unquote(m_cover.group(1))
                    info = lib.cover_info(bid)
                    if not info:
                        return self._send_json(404, {"error": "Book not found."})
                    cp = info["cover_path"]
                    if cp is not None and cp.is_file():
                        return self._send_bytes(
                            200, cp.read_bytes(), "image/webp", cache="private, max-age=86400", head_only=method == "HEAD"
                        )
                    svg = _monogram_cover_svg(info["clean_title"], info["display_author"])
                    return self._send_bytes(
                        200, svg, "image/svg+xml; charset=utf-8", cache="private, max-age=3600", head_only=method == "HEAD"
                    )

                m_fig = re.fullmatch(r"/api/books/([^/]+)/figures/([A-Za-z0-9_.-]+\.png)", path)
                if m_fig and method in ("GET", "HEAD"):
                    bid, fname = unquote(m_fig.group(1)), m_fig.group(2)
                    fpath = (cfg.figures_dir / bid / fname).resolve()
                    if not fpath.is_relative_to(cfg.figures_dir.resolve()) or not fpath.is_file():
                        return self._send_json(404, {"error": "Figure image not found."})
                    return self._send_bytes(
                        200, fpath.read_bytes(), "image/png", cache="private, max-age=86400", head_only=method == "HEAD"
                    )

                m_book = re.fullmatch(r"/api/books/([^/]+)", path)
                if m_book:
                    bid = lib.resolve_book_id(unquote(m_book.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    if method == "GET":
                        bmap = lib.get_book_map(bid)
                        rec = lib.get_book_record(bid) or {}
                        summary = lib.get_book_summary(bid)
                        return self._send_json(200, {
                            "book": summary,
                            "chapters": bmap["chapters"],
                            "start_chapter_index": bmap.get("start_chapter_index", 0),
                            "start_unit_index": bmap.get("start_unit_index", 0),
                            "start_source": bmap.get("start_source", "first_chapter"),
                            "unit_count": len(bmap["units"]),
                            "paragraph_count": len(bmap["paragraphs"]),
                            "total_words": bmap["total_words"],
                            "est_total_s": bmap["est_total_s"],
                            "ocr_pages": bmap.get("ocr_pages", []),
                            "stripped_headers": bmap.get("stripped_headers", []),
                            "marks": sorted(
                                rec.get("marks") or [],
                                key=lambda x: (int(x.get("para_index") or 0), int(x.get("sent_index") or 0)),
                            ),
                        })
                    if method == "PATCH":
                        body = self._read_json()
                        summary = lib.get_book_summary(bid)
                        if "status" in body:
                            next_st = str(body["status"])
                            summary = lib.set_status(bid, next_st)
                            # Only Finished moves an already-sent book to Loam/Finished;
                            # Want to read / Reading never change the tablet.
                            if next_st == "finished" and (summary.get("remarkable") or {}).get("on_remarkable"):
                                rm_client.move_finished_async(bid)
                        if "place" in body and isinstance(body["place"], dict):
                            summary = lib.update_place(
                                bid,
                                body["place"],
                                promote_reading=bool(body.get("promote_reading", False)),
                            )
                            if summary.get("status") == "reading" and (summary.get("remarkable") or {}).get("on_remarkable"):
                                rm_client.push_place_async(bid, summary.get("place"))
                        return self._send_json(200, {"book": summary})

                m_contents = re.fullmatch(r"/api/books/([^/]+)/contents", path)
                if m_contents and method == "GET":
                    bid = lib.resolve_book_id(unquote(m_contents.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    toc = lib.get_book_contents(bid)
                    summary = lib.get_book_summary(bid)
                    return self._send_json(200, {
                        "book_id": bid,
                        "book": summary,
                        "chapters": toc["chapters"],
                        "chapter_count": toc["chapter_count"],
                        "start_chapter_index": toc.get("start_chapter_index", 0),
                        "start_unit_index": toc.get("start_unit_index", 0),
                        "start_source": toc.get("start_source", "first_chapter"),
                        "unit_count": toc.get("unit_count", 0),
                        "paragraph_count": toc.get("paragraph_count", 0),
                        "total_words": toc.get("total_words", 0),
                        "est_total_s": toc.get("est_total_s", 0),
                    })

                m_rm_send = re.fullmatch(r"/api/books/([^/]+)/remarkable/send", path)
                if m_rm_send and method == "POST":
                    bid = lib.resolve_book_id(unquote(m_rm_send.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    body = self._read_json()
                    code, out = rm_client.start_send_book(
                        bid, wait=bool(body.get("wait", False)), device=str(body.get("device") or "") or None
                    )
                    if code >= 400:
                        return self._send_json(code, {"error": out.get("error") or "Couldn't send this book to reMarkable.", "kind": out.get("kind")})
                    return self._send_json(200, {
                        "ok": True,
                        "state": out.get("state") or ("synced" if body.get("wait") else "preparing"),
                        "book": lib.get_book_summary(bid),
                    })

                m_rm_remove = re.fullmatch(r"/api/books/([^/]+)/remarkable/remove", path)
                if m_rm_remove and method == "POST":
                    bid = lib.resolve_book_id(unquote(m_rm_remove.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    code, out = rm_client.remove_book(bid, device=str(self._read_json().get("device") or "") or None)
                    if code >= 400:
                        return self._send_json(code, {"error": out.get("error") or "Couldn't remove this book from reMarkable.", "kind": out.get("kind")})
                    return self._send_json(200, {
                        "ok": True,
                        "book": lib.get_book_summary(bid),
                    })

                if path == "/api/remarkable/sync" and method == "POST":
                    res = rm_client.pull_updates(force_full=True)
                    return self._send_json(200, {
                        **res,
                        "remarkable": lib.get_remarkable_status(),
                        "remarkable_available": _is_remarkable_available(),
                    })

                m_rm_seen = re.fullmatch(r"/api/books/([^/]+)/remarkable/seen", path)
                if m_rm_seen and method == "POST":
                    bid = lib.resolve_book_id(unquote(m_rm_seen.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    return self._send_json(200, {"book": lib.clear_remarkable_unread(bid)})

                m_rm_dismiss = re.fullmatch(r"/api/books/([^/]+)/remarkable/place/dismiss", path)
                if m_rm_dismiss and method == "POST":
                    bid = lib.resolve_book_id(unquote(m_rm_dismiss.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    body = self._read_json()
                    summary = lib.dismiss_remarkable_place(
                        bid,
                        page=body.get("page") if isinstance(body, dict) else None,
                        at=body.get("at") if isinstance(body, dict) else None,
                    )
                    return self._send_json(200, {"ok": True, "book": summary})

                m_ch = re.fullmatch(r"/api/books/([^/]+)/chapter/(\d+)", path)
                if m_ch and method == "GET":
                    bid = lib.resolve_book_id(unquote(m_ch.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    ch_idx = int(m_ch.group(2))
                    bmap = lib.get_book_map(bid)
                    if ch_idx < 0 or ch_idx >= len(bmap["chapters"]):
                        return self._send_json(404, {"error": f"Chapter {ch_idx} out of range."})
                    paras = [p for p in bmap["paragraphs"] if p["chapter_index"] == ch_idx]
                    units = [u for u in bmap["units"] if u["chapter_index"] == ch_idx]
                    rec = lib.get_book_record(bid) or {}
                    marks = [m for m in (rec.get("marks") or []) if int(m.get("chapter_index") or -1) == ch_idx]
                    return self._send_json(200, {
                        "chapter": bmap["chapters"][ch_idx],
                        "paragraphs": paras,
                        "units": units,
                        "marks": marks,
                    })

                m_units = re.fullmatch(r"/api/books/([^/]+)/units", path)
                if m_units and method == "GET":
                    bid = lib.resolve_book_id(unquote(m_units.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    bmap = lib.get_book_map(bid)
                    start = max(0, int(q1("from", "0") or "0"))
                    count = max(1, min(300, int(q1("count", "60") or "60")))
                    sent_by_id = {
                        s["id"]: s for p in bmap["paragraphs"] for s in p["sentences"]
                    }
                    para_by_id = {p["id"]: p for p in bmap["paragraphs"]}
                    sliced = []
                    for u in bmap["units"][start : start + count]:
                        sents = [sent_by_id[sid] for sid in u["sentence_ids"] if sid in sent_by_id]
                        paras = [
                            {
                                "id": pid,
                                "kind": para_by_id[pid]["kind"],
                                "text": para_by_id[pid]["text"],
                                "page": para_by_id[pid].get("page"),
                                **({"figure": para_by_id[pid]["figure"]} if "figure" in para_by_id[pid] else {}),
                            }
                            for pid in u["para_ids"]
                            if pid in para_by_id
                        ]
                        sliced.append({
                            **u,
                            "sentences": sents,
                            "paragraphs": paras,
                        })
                    return self._send_json(200, {
                        "book_id": bid,
                        "total_units": len(bmap["units"]),
                        "from": start,
                        "units": sliced,
                    })

                m_prefetch = re.fullmatch(r"/api/books/([^/]+)/prefetch", path)
                if m_prefetch and method == "POST":
                    bid = lib.resolve_book_id(unquote(m_prefetch.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    body = self._read_json()
                    bmap = lib.get_book_map(bid)
                    units_list = bmap["units"]
                    if not units_list:
                        return self._send_json(200, {"ok": True, "queued": [], "already_cached": 0, "ahead_s": 0.0})
                    start_idx = 0
                    if isinstance(body.get("unit_id"), str) and body["unit_id"]:
                        found_u = next((u for u in units_list if u["id"] == body["unit_id"]), None)
                        if found_u is not None:
                            start_idx = int(found_u["unit_index"])
                    elif body.get("from_unit_index") is not None:
                        start_idx = max(0, min(len(units_list) - 1, int(body["from_unit_index"])))
                    voice = body.get("voice") or lib.get_voice()
                    ahead_s = float(body.get("ahead_s") or 600.0)
                    res = _queue_lookahead(bid, bmap, start_idx, voice, ahead_s=ahead_s)
                    return self._send_json(200, {"ok": True, **res})

                m_unit_audio = re.fullmatch(r"/api/books/([^/]+)/units/([^/]+)/audio", path)
                if m_unit_audio and method == "POST":
                    bid = lib.resolve_book_id(unquote(m_unit_audio.group(1)))
                    uid = unquote(m_unit_audio.group(2))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    body = self._read_json()
                    bmap = lib.get_book_map(bid)
                    unit = next((u for u in bmap["units"] if u["id"] == uid), None)
                    if not unit:
                        return self._send_json(404, {"error": f"Unit {uid} not found."})
                    voice = body.get("voice") or lib.get_voice()
                    la_raw = body.get("lookahead")
                    la_enabled = bool(la_raw)
                    if la_enabled:
                        la_ahead_s = float(la_raw) if isinstance(la_raw, (int, float)) and not isinstance(la_raw, bool) else float(body.get("ahead_s") or 600.0)
                        _queue_lookahead(bid, bmap, int(unit["unit_index"]), voice, ahead_s=la_ahead_s)
                    t0 = time.monotonic()
                    meta = _synthesize_book_unit(bid, bmap, unit, voice)
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    diag.record({
                        "event": "server_audio_req",
                        "book_id": bid,
                        "unit_index": int(unit["unit_index"]),
                        "unit_id": uid,
                        "unit_kind": unit.get("kind"),
                        "chapter_index": unit.get("chapter_index"),
                        "cached": bool(meta.get("cached")),
                        "lookahead": la_enabled,
                        "elapsed_ms": elapsed_ms,
                    }, src="server")
                    return self._send_json(200, meta)

                m_read = re.fullmatch(r"/api/books/([^/]+)/read", path)
                if m_read and method == "GET":
                    bid = lib.resolve_book_id(unquote(m_read.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    bmap = lib.get_book_map(bid)
                    chapter_q = q1("chapter")
                    para_q = q1("para_id")
                    search_q = q1("query")
                    offset = max(0, int(q1("offset", "0") or "0"))
                    limit = max(1, min(100, int(q1("limit", "30") or "30")))

                    paras = bmap["paragraphs"]
                    if para_q:
                        idx = next((i for i, p in enumerate(paras) if p["id"] == para_q), None)
                        if idx is None:
                            return self._send_json(404, {"error": f"Paragraph {para_q} not found."})
                        lo = max(0, idx - 2)
                        hi = min(len(paras), idx + limit)
                        return self._send_json(200, {"book_id": bid, "paragraphs": paras[lo:hi], "total": len(paras)})
                    if search_q:
                        ql = search_q.lower()
                        hits = [p for p in paras if ql in p["text"].lower()]
                        return self._send_json(200, {"book_id": bid, "query": search_q, "matches": hits[offset : offset + limit], "total_matches": len(hits)})
                    if chapter_q:
                        if chapter_q.isdigit():
                            ci = int(chapter_q)
                            ch = next((c for c in bmap["chapters"] if c["index"] == ci), None)
                        else:
                            cl = chapter_q.lower()
                            ch = next((c for c in bmap["chapters"] if cl in c["title"].lower()), None)
                        if not ch:
                            return self._send_json(404, {"error": f"Chapter {chapter_q!r} not found."})
                        cparas = [p for p in paras if p["chapter_index"] == ch["index"]]
                        return self._send_json(200, {
                            "book_id": bid,
                            "chapter": ch,
                            "paragraphs": cparas[offset : offset + limit],
                            "total": len(cparas),
                            "next_offset": offset + limit if offset + limit < len(cparas) else None,
                        })
                    return self._send_json(200, {
                        "book_id": bid,
                        "chapters": bmap["chapters"],
                        "paragraphs": paras[offset : offset + limit],
                        "total": len(paras),
                        "next_offset": offset + limit if offset + limit < len(paras) else None,
                    })

                m_marks = re.fullmatch(r"/api/books/([^/]+)/marks", path)
                if m_marks:
                    bid = lib.resolve_book_id(unquote(m_marks.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    if method == "GET":
                        return self._send_json(200, lib.read_book_note(bid))
                    if method == "POST":
                        body = self._read_json()
                        res = lib.add_mark(
                            bid,
                            sent_id=body.get("sent_id"),
                            para_id=body.get("para_id"),
                            scope=int(body.get("scope") or 1),
                            kind=str(body.get("kind") or "mark"),
                            source=str(body.get("source") or "phone"),
                            color=str(body.get("color") or "rust"),
                            spoken_text=body.get("spoken_text"),
                            custom_text=body.get("text"),
                            page=body.get("page"),
                            ink_image=body.get("ink_image"),
                            needs_review=bool(body.get("needs_review")),
                            page_tags=body.get("page_tags"),
                            input_mode=body.get("input"),
                        )
                        return self._send_json(201, res)

                m_mark_one = re.fullmatch(r"/api/books/([^/]+)/marks/([^/]+)", path)
                if m_mark_one:
                    bid = lib.resolve_book_id(unquote(m_mark_one.group(1)))
                    mid = unquote(m_mark_one.group(2))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    if method == "PATCH":
                        body = self._read_json()
                        res = lib.update_mark(
                            bid,
                            mid,
                            scope=int(body["scope"]) if "scope" in body and body["scope"] is not None else None,
                            color=body.get("color"),
                            spoken_text=body.get("spoken_text"),
                            needs_review=body.get("needs_review") if "needs_review" in body else None,
                        )
                        return self._send_json(200, res)
                    if method == "DELETE":
                        return self._send_json(200, lib.delete_mark(bid, mid))

                m_spoken = re.fullmatch(r"/api/books/([^/]+)/spoken-note", path)
                if m_spoken and method == "POST":
                    bid = lib.resolve_book_id(unquote(m_spoken.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    body = self._read_json()
                    spoken_text = normalize_whitespace(str(body.get("spoken_text") or body.get("text") or ""))
                    if not spoken_text:
                        return self._send_json(400, {"error": "Note text is empty."})
                    res = lib.add_mark(
                        bid,
                        sent_id=body.get("sent_id"),
                        para_id=body.get("para_id"),
                        scope=1,
                        kind="spoken",
                        source=str(body.get("source") or "phone"),
                        color=str(body.get("color") or "rust"),
                        spoken_text=spoken_text,
                        input_mode=body.get("input") or "spoken",
                    )
                    return self._send_json(201, res)

                m_note = re.fullmatch(r"/api/books/([^/]+)/note", path)
                if m_note:
                    bid = lib.resolve_book_id(unquote(m_note.group(1)))
                    if not bid:
                        return self._send_json(404, {"error": "Book not found."})
                    if method == "GET":
                        return self._send_json(200, lib.read_book_note(bid))
                    if method == "POST":
                        body = self._read_json()
                        agent = self.headers.get("X-Loam-Agent") or body.get("by") or "agent"
                        if body.get("sent_id") or body.get("para_id"):
                            res = lib.add_mark(
                                bid,
                                sent_id=body.get("sent_id"),
                                para_id=body.get("para_id"),
                                scope=int(body.get("scope") or 1),
                                kind=str(body.get("kind") or "mark"),
                                source=str(body.get("source") or agent),
                                color=str(body.get("color") or "rust"),
                                spoken_text=body.get("note") or body.get("spoken_text"),
                                custom_text=body.get("quote"),
                            )
                            return self._send_json(201, res)
                        res = lib.add_general_note(
                            bid,
                            str(body.get("text") or body.get("note") or ""),
                            by=agent,
                            source=str(body.get("source") or agent),
                        )
                        return self._send_json(201, res)

                return self._send_json(404, {"error": f"Reading has no route {method} {path}."})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc.args[0] if exc.args else exc)})
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except TTSError as exc:
                no_key = "No voice API key" in str(exc)
                payload = {"error": str(exc), **({"code": "no_key"} if no_key else {})}
                self._send_json(503 if no_key else 502, payload)
            except Exception as exc:
                self._send_json(500, {"error": f"Reading server error: {exc}"})

        def _handle_service(self, method: str, rest: str, q1: Any) -> None:
            """Versioned loopback interface `reading.library` v1 for peer plugins."""
            if rest == "/events" and method == "POST":
                # Generic loopback webhook registered with peer services (e.g. remarkable.sync v2)
                self._read_json()
                rm_client.maybe_schedule_pull(force=False)
                return self._send_json(200, {"ok": True, "accepted": True})
            if rest == "/books" and method == "GET":
                return self._send_json(200, {
                    "version": 1,
                    "books": lib.list_books(status=q1("status") or None),
                    "library_folder": lib.get_folder_info(),
                })
            m_map = re.fullmatch(r"/books/([^/]+)/map", rest)
            if m_map and method == "GET":
                bid = lib.resolve_book_id(unquote(m_map.group(1)))
                if not bid:
                    return self._send_json(404, {"error": "Book not found."})
                return self._send_json(200, lib.get_book_map(bid))
            m_marks = re.fullmatch(r"/books/([^/]+)/marks", rest)
            if m_marks and method == "POST":
                bid = lib.resolve_book_id(unquote(m_marks.group(1)))
                if not bid:
                    return self._send_json(404, {"error": "Book not found."})
                body = self._read_json()
                res = lib.add_mark(
                    bid,
                    sent_id=body.get("sent_id"),
                    para_id=body.get("para_id"),
                    scope=int(body.get("scope") or 1),
                    kind=str(body.get("kind") or "mark"),
                    source=str(body.get("source") or "external"),
                    color=str(body.get("color") or "green"),
                    spoken_text=body.get("transcription") or body.get("spoken_text"),
                    custom_text=body.get("text"),
                    page=body.get("page"),
                    ink_image=body.get("ink_image"),
                    needs_review=bool(body.get("needs_review")),
                    page_tags=body.get("page_tags"),
                    external_id=body.get("external_id"),
                    highlight_color=body.get("highlight_color"),
                )
                return self._send_json(201, res)
            m_status = re.fullmatch(r"/books/([^/]+)/status", rest)
            if m_status and method == "PATCH":
                bid = lib.resolve_book_id(unquote(m_status.group(1)))
                if not bid:
                    return self._send_json(404, {"error": "Book not found."})
                body = self._read_json()
                return self._send_json(200, {"book": lib.set_status(bid, str(body.get("status") or ""))})
            return self._send_json(404, {"error": f"Unknown reading.library v1 route: {method} {rest}"})

        def _handle_upload(self, *, source: str, redirect_after: bool) -> None:
            ctype = self.headers.get("Content-Type") or ""
            raw = self._read_body(cfg.max_upload_bytes + 512 * 1024)
            if raw is None:
                return self._send_json(413, {"error": "Book file is too large."})
            filename = ""
            data = b""
            if ctype.lower().startswith("multipart/form-data"):
                fields = _parse_multipart(ctype, raw)
                part = fields.get("file") or fields.get("book") or next((v for v in fields.values() if v.get("filename")), None)
                if not part:
                    return self._send_json(400, {"error": "No book file was included in the upload."})
                filename = part.get("filename") or "book.epub"
                data = part["data"]
            else:
                filename = unquote(self.headers.get("X-Filename") or "book.epub")
                data = raw
            res = lib.add_book_bytes(filename, data, source=source)
            if redirect_after:
                bid = (res.get("book") or {}).get("id") or ""
                loc = f"{cfg.base_path}?added={bid}"
                self.send_response(303)
                self.send_header("Location", loc)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self._send_json(201, res)

        def _handle_transcribe(self) -> None:
            ctype = self.headers.get("Content-Type") or ""
            raw = self._read_body(13 * 1024 * 1024)
            if raw is None:
                return self._send_json(413, {"error": "Audio recording is too large."})
            audio_bytes = raw
            audio_mime = ctype
            terms: list[str] = []
            if ctype.lower().startswith("multipart/form-data"):
                fields = _parse_multipart(ctype, raw)
                apart = fields.get("audio")
                if not apart:
                    return self._send_json(400, {"error": "No audio part found."})
                audio_bytes = apart["data"]
                audio_mime = apart.get("content_type") or "audio/webm"
                if "terms" in fields:
                    try:
                        parsed = json.loads(fields["terms"]["data"].decode("utf-8"))
                        if isinstance(parsed, list):
                            terms = [str(x) for x in parsed]
                    except Exception:
                        pass
            out = transcribe_audio(cfg, audio_bytes, audio_mime, vocabulary=terms)
            return self._send_json(out["status"], out)

    srv = ThreadingHTTPServer(("127.0.0.1", cfg.port), Handler)
    srv.daemon_threads = True
    rm_client.set_callback_port(int(srv.server_address[1]))

    def _rm_sync_loop() -> None:
        # Initial best-effort consumer registration + pull if remarkable.sync v2 is enabled
        if not stop_sweep.wait(0.8):
            try:
                if rm_client.is_available():
                    rm_client.pull_updates(force_full=True)
            except Exception:
                pass
        while not stop_sweep.wait(45):
            try:
                if rm_client.is_available():
                    rm_client.pull_updates(force_full=False)
            except Exception:
                pass

    rm_sync_thread = threading.Thread(target=_rm_sync_loop, daemon=True)
    rm_sync_thread.start()

    return srv, {
        "config": cfg,
        "store": lib,
        "speech": tts,
        "diag": diag,
        "lookahead": lookahead,
        "stop_sweep": stop_sweep,
        "remarkable": rm_client,
    }


def main() -> int:
    srv, ctx = create_app(log_stdout=True)
    port = srv.server_address[1]
    print(json.dumps({"event": "listening", "port": port, "books": len(ctx["store"].list_books())}), flush=True)

    def _shutdown(_sig: int, _frame: Any) -> None:
        ctx["stop_sweep"].set()
        ctx["lookahead"].shutdown()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        srv.serve_forever()
    finally:
        ctx["stop_sweep"].set()
        ctx["lookahead"].shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
