"""Library state, book map cache, marks/spoken-notes store, and Markdown book-note sync."""
from __future__ import annotations

from collections import OrderedDict
import datetime as dt
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from config import Config, DEFAULT_BOOKS_FOLDER, LEGACY_BOOKS_FOLDER, normalize_vault_folder
from epub_parser import PARSER_VERSION as EPUB_PARSER_VERSION, extract_epub_meta, parse_epub
from pdf_parser import PARSER_VERSION as PDF_PARSER_VERSION, extract_pdf_meta, parse_pdf
from text_utils import (
    clean_author_display,
    clean_title_and_subtitle,
    normalize_whitespace,
    safe_note_title,
    safe_upload_filename,
    stable_book_id,
)
from tts import VOICE_CANONICAL, validate_voice

_FALLBACK_SAMPLE_TEXT = (
    "The quiet road rose along the ridge above the harbor, where the wind carried "
    "the salt scent of low tide through the pines. Every chapter begins best at an "
    "unhurried pace."
)


def _trim_sample_sentences(sentences: list[str], max_chars: int = 240) -> str:
    """Keep 1–2 full opening sentences of a paragraph for crisp, fast-generating book samples."""
    parts: list[str] = []
    total = 0
    for s in sentences:
        s = normalize_whitespace(s)
        if not s:
            continue
        if not parts:
            parts.append(s)
            total = len(s)
            if total >= 110:
                break
            continue
        if total + 1 + len(s) <= max_chars:
            parts.append(s)
            total += 1 + len(s)
            if total >= 110:
                break
        else:
            break
    joined = " ".join(parts).strip()
    if len(joined) > 360:
        cut = joined[:360].rsplit(" ", 1)[0].rstrip(",;:")
        joined = cut + ("." if not cut.endswith((".", "!", "?")) else "")
    return joined

VALID_STATUSES = frozenset({"want_to_read", "reading", "finished"})
VALID_COLORS = frozenset({"rust", "yellow", "green", "blue", "pink"})
VALID_NOTE_INPUTS = frozenset({"spoken", "typed"})
STATUS_LABELS = {
    "want_to_read": "Want to read",
    "reading": "Reading",
    "finished": "Finished",
}

_USER_NOTES_MARKER = "<!-- reading:custom-notes -->"


DEVICE_ORDER = ("paper_pro", "move", "rm2")
REMARKABLE_LABELS = {
    "paper_pro": "reMarkable Paper Pro",
    "move": "reMarkable Move",
    "rm2": "reMarkable 2",
}
# What Commonplace keeps for each tablet's copy of a book
RM_COPY_KEYS = (
    "on_remarkable",
    "remarkable_doc_id",
    "removed_from_remarkable",
    "fallback_page",
    "tablet_page",
    "last_synced_at",
    "device_model",
    "state",
    "in_finished",
    "state_updated_at",
    "error",
    "error_stage",
    "error_detail",
    "annotations_revision",
)


def _device_rank(device: str) -> int:
    return DEVICE_ORDER.index(device) if device in DEVICE_ORDER else len(DEVICE_ORDER)


def _same_tablet_mark(
    mark: dict[str, Any], external_id: str, kind: str, sent_id: str | None, text: str, ink_image: str | None
) -> bool:
    """Is this mark, read from one copy of a book, one already kept from another copy?
    Ids look like `rm:<document>:<kind>:<page>[:<hash of what was drawn>]`."""
    a = str(mark.get("external_id") or "").split(":")
    b = external_id.split(":")
    if len(a) < 4 or len(b) < 4 or a[0] != "rm" or b[0] != "rm" or a[1] == b[1] or a[2] != b[2]:
        return False
    if mark.get("kind") != kind:
        return False
    if b[2] in ("hl", "ptag"):
        words = lambda t: re.findall(r"\w+", str(t or "").lower())
        return mark.get("sent_id") == sent_id and words(mark.get("text")) == words(text)
    if b[2] == "ink":
        return a[-1] == b[-1]
    drawn = lambda p: Path(str(p or "")).stem.rsplit("_", 1)[-1]
    return a[3] == b[3] or bool(ink_image and drawn(mark.get("ink_image")) == drawn(ink_image))


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_ts(val: Any) -> dt.datetime | None:
    raw = str(val or "").strip()
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def is_ts_strictly_newer(candidate: Any, baseline: Any) -> bool:
    """Return True iff ISO timestamp `candidate` is strictly newer than `baseline`."""
    cand_dt = _parse_iso_ts(candidate)
    base_dt = _parse_iso_ts(baseline)
    if cand_dt is not None and base_dt is not None:
        return cand_dt > base_dt
    cand_s = str(candidate or "").strip()
    base_s = str(baseline or "").strip()
    if not cand_s:
        return False
    if not base_s:
        return True
    return cand_s > base_s


def _format_local_tag_time(iso_str: str) -> str:
    """Format timestamp concisely like Mockup Screen 4 (`Sat · 8:14`)."""
    try:
        parsed = dt.datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        local = parsed.astimezone()
        day = local.strftime("%a")
        hour = local.strftime("%H:%M").lstrip("0") or "0:00"
        return f"{day} · {hour}"
    except Exception:
        return iso_str[:16]


def _short_display_title(full_title: str, taken: set[str]) -> str:
    """Use clean main title before ': ' when unique; otherwise full Android-safe title."""
    full_safe = safe_note_title(full_title)
    if ": " in full_title:
        head = safe_note_title(full_title.split(": ", 1)[0])
        if len(head) >= 4 and head.lower() not in taken:
            return head
    return full_safe


def _render_book_note(
    book: dict[str, Any],
    preserved_custom: str = "",
    *,
    note_dir: Path | None = None,
    vault_root: Path | None = None,
) -> str:
    """Render `<library folder>/<Title> — notes.md` in book order."""
    title = book.get("display_title") or book.get("title") or book["filename"]
    author = book.get("author") or ""
    status_label = STATUS_LABELS.get(book.get("status", "want_to_read"), "Want to read")
    place = book.get("place") or {}
    pct = int(round(float(place.get("progress_pct") or 0)))

    marks = list(book.get("marks") or [])
    marks.sort(key=lambda m: (
        int(m.get("para_index") or 0),
        int(m.get("sent_index") or 0),
        str(m.get("created_at") or ""),
    ))

    mark_count = sum(1 for m in marks if m.get("kind") != "spoken")
    spoken_count = sum(
        1 for m in marks
        if m.get("kind") == "spoken" or (m.get("kind") not in ("margin_note", "inserted_page") and bool((m.get("spoken_text") or "").strip()))
    )
    typed_count = sum(1 for m in marks if m.get("input") == "typed")
    rm_count = sum(1 for m in marks if m.get("source") == "remarkable")

    # Page numbers differ between tablets, so a mark says which one once there are two
    tablets = {str(m["device"]) for m in marks if m.get("source") == "remarkable" and m.get("device")}
    tablets |= {
        d for d, c in ((book.get("remarkable") or {}).get("copies") or {}).items() if c.get("remarkable_doc_id")
    }

    rm_meta = book.get("remarkable") or {}
    removed_from_rm = bool(rm_meta.get("removed_from_remarkable"))

    meta_parts = []
    if author:
        meta_parts.append(author)
    meta_parts.append(status_label)
    if pct > 0:
        meta_parts.append(f"{pct}%")
    meta_parts.append(f"{mark_count} {'mark' if mark_count == 1 else 'marks'}")
    if spoken_count:
        if typed_count:
            meta_parts.append(f"{spoken_count} {'note' if spoken_count == 1 else 'notes'}")
        else:
            meta_parts.append(f"{spoken_count} spoken")
    if rm_count:
        meta_parts.append(f"{rm_count} from reMarkable")
    if removed_from_rm:
        meta_parts.append("removed from reMarkable")

    lines: list[str] = [
        "---",
        'created_by: "[[Reading]]"',
        'last_modified_by: "[[Reading]]"',
        "---",
        "",
        f"# {title} — notes",
        "",
        f"*{' · '.join(meta_parts)}*",
        "",
    ]

    if removed_from_rm:
        lines.append("*Removed from reMarkable — kept in Loam.*")
        lines.append("")

    if not marks and not (book.get("general_notes") or []) and not removed_from_rm:
        lines.append("*No marks or notes yet.*")
        lines.append("")

    # Group marks by chapter in book order; pair spoken notes anchored to the same
    # sentence directly beneath a mark if one exists on that sentence.
    paired_spoken_ids: set[str] = set()
    spoken_by_sent: dict[str, list[dict[str, Any]]] = {}
    for m in marks:
        if m.get("kind") == "spoken":
            sid = m.get("sent_id") or ""
            if sid:
                spoken_by_sent.setdefault(sid, []).append(m)

    current_chapter: str | None = None
    for m in marks:
        if m["id"] in paired_spoken_ids:
            continue
        ch_title = normalize_whitespace(m.get("chapter_title") or "") or f"Section {int(m.get('chapter_index') or 0) + 1}"
        if ch_title != current_chapter:
            lines.append(f"## {ch_title}")
            lines.append("")
            current_chapter = ch_title

        source = m.get("source") or "phone"
        source_label = "reMarkable" if source == "remarkable" else source
        if source == "remarkable" and len(tablets) > 1 and m.get("device"):
            source_label = REMARKABLE_LABELS.get(str(m["device"]), source_label)
        color = m.get("color") or ("green" if source == "remarkable" else "rust")
        hl_color = (m.get("highlight_color") or "").strip()
        kind = m.get("kind") or "mark"
        when = _format_local_tag_time(m.get("created_at") or "")
        page = m.get("page")

        tag_bits = [source_label]
        if kind == "inserted_page" and page is not None:
            tag_bits.append(f"inserted page after p. {page}")
        elif page is not None:
            tag_bits.append(f"p. {page}")
        if hl_color:
            tag_bits.append(hl_color)
        elif color and color not in ("rust", "default"):
            tag_bits.append(color)
        if source == "remarkable" and m.get("ink_image"):
            tag_bits.append("transcribed" if m.get("spoken_text") else "handwritten")
        if m.get("needs_review"):
            tag_bits.append("needs review")
        if when:
            tag_bits.append(when)
        for pt in m.get("page_tags") or []:
            tag_bits.append(f"#{pt}")

        def _md_ink_target(ink_rel: str) -> str:
            rel = str(ink_rel or "").lstrip("/")
            if rel and not rel.startswith(("http://", "https://", "data:", "../", "./")) and "/" in rel:
                if note_dir is not None and vault_root is not None:
                    try:
                        target_abs = vault_root.resolve() / rel
                        base_abs = note_dir.resolve()
                        return Path(os.path.relpath(target_abs, base_abs)).as_posix()
                    except (OSError, ValueError):
                        pass
                if rel.startswith("98_ATTACHMENTS/"):
                    return "../../" + rel
            return rel

        if kind == "spoken":
            # Standalone note (spoken or typed, no separate highlight on this sentence)
            anchor_text = normalize_whitespace(m.get("text") or "")
            said = normalize_whitespace(m.get("spoken_text") or "")
            prefix = "✎" if m.get("input") == "typed" else "🎙"
            if anchor_text:
                lines.append(f"> {anchor_text}")
                lines.append("")
            if said:
                lines.append(f"{prefix} {said}")
                lines.append("")
            lines.append(f"*{' · '.join(tag_bits)}*")
            lines.append("")
        elif kind in ("margin_note", "inserted_page"):
            quote = normalize_whitespace(m.get("text") or "")
            if quote:
                lines.append(f"> {quote}")
                lines.append("")
            if m.get("ink_image"):
                alt = f"Inserted page after p. {page}" if kind == "inserted_page" and page is not None else "Handwritten margin note"
                lines.append(f"![{alt}]({_md_ink_target(m['ink_image'])})")
                lines.append("")
            if m.get("spoken_text"):
                lines.append(f"✎ {normalize_whitespace(m['spoken_text'])}")
                lines.append("")
            lines.append(f"*{' · '.join(tag_bits)}*")
            lines.append("")
        else:
            quote = normalize_whitespace(m.get("text") or "")
            if quote:
                lines.append(f"> {quote}")
                lines.append("")
            if m.get("spoken_text"):
                prefix = "✎" if (source == "remarkable" or m.get("input") == "typed") else "🎙"
                lines.append(f"{prefix} {normalize_whitespace(m['spoken_text'])}")
                lines.append("")
            # Attach any spoken or typed notes anchored to any sentence covered by this mark
            covered = set(m.get("sent_ids") or ([m.get("sent_id")] if m.get("sent_id") else []))
            attached_notes: list[dict[str, Any]] = []
            for sid in covered:
                for sp in spoken_by_sent.get(sid, []):
                    if sp["id"] not in paired_spoken_ids and sp["id"] != m["id"]:
                        paired_spoken_ids.add(sp["id"])
                        attached_notes.append(sp)
            for sp in attached_notes:
                said = normalize_whitespace(sp.get("spoken_text") or "")
                if said:
                    sp_prefix = "✎" if sp.get("input") == "typed" else "🎙"
                    lines.append(f"{sp_prefix} {said}")
                    lines.append("")
            if m.get("ink_image"):
                lines.append(f"![Handwritten margin note]({_md_ink_target(m['ink_image'])})")
                lines.append("")
            lines.append(f"*{' · '.join(tag_bits)}*")
            lines.append("")

        # Folded full paragraph so any mark can be widened later at home
        para_text = normalize_whitespace(m.get("paragraph_text") or "")
        if para_text:
            lines.append("<details><summary>Full paragraph</summary>")
            lines.append("")
            lines.append(para_text)
            lines.append("")
            lines.append("</details>")
            lines.append("")

        # Machine-readable anchor for Part 2 reMarkable sync & round-trip fidelity
        anchor_meta = {
            "id": m["id"],
            "kind": m.get("kind", "mark"),
            "para": m.get("para_id"),
            "sent": m.get("sent_id"),
            "scope": m.get("scope", 1),
            "source": source,
            "color": color,
            "at": m.get("created_at"),
        }
        if m.get("input") in VALID_NOTE_INPUTS:
            anchor_meta["input"] = m["input"]
        if page is not None:
            anchor_meta["page"] = page
        lines.append(f"<!-- reading:mark {json.dumps(anchor_meta, ensure_ascii=False)} -->")
        lines.append("")

    general_notes = book.get("general_notes") or []
    if general_notes:
        lines.append("## Notes")
        lines.append("")
        for gn in general_notes:
            by = gn.get("by") or gn.get("source") or "note"
            when = _format_local_tag_time(gn.get("created_at") or "")
            lines.append(f"- {normalize_whitespace(gn.get('text') or '')} *({by} · {when})*")
        lines.append("")

    if preserved_custom.strip():
        lines.append(_USER_NOTES_MARKER)
        lines.append(preserved_custom.strip())
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _extract_preserved_custom(note_path: Path) -> str:
    if not note_path.is_file():
        return ""
    try:
        raw = note_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    idx = raw.find(_USER_NOTES_MARKER)
    if idx < 0:
        return ""
    return raw[idx + len(_USER_NOTES_MARKER) :].strip()


class LibraryStore:
    """Thread-safe book library, paragraph map cache, marks/notes, and vault note sync."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.config.ensure_dirs()
        self._lock = threading.RLock()
        self._parse_locks: dict[str, threading.Lock] = {}
        self._cover_usable_cache: dict[str, tuple[int, bool]] = {}
        self._chapter_title_cache: dict[tuple[str, int, int], str] = {}
        self._map_cache: OrderedDict[tuple[str, int, int, int], dict[str, Any]] = OrderedDict()
        self._contents_cache: dict[tuple[str, int, int, int], dict[str, Any]] = {}
        self._data: dict[str, Any] = self._load_library()
        self._folder_rel: str = DEFAULT_BOOKS_FOLDER
        self._folder_source: str = "default"
        self._folder_configured: bool = False
        self._apply_books_folder_from_state()
        self.scan_library()
        if self.config.library_path.is_file():
            self.reconcile_remarkable_places()

    def _apply_books_folder_from_state(self) -> None:
        """Resolve active `books_dir` from env override, saved setting, legacy folder, or clean default.

        Never mutates `library.json` or creates directories on startup so existing installs keep
        their folder untouched and fresh vaults are not cluttered before the owner chooses a folder.
        """
        root_resolved = self.config.vault_root.resolve()
        if self.config.books_dir_from_env:
            self._folder_source = "env"
            self._folder_configured = True
            try:
                self._folder_rel = self.config.books_dir.resolve().relative_to(root_resolved).as_posix()
            except ValueError:
                self._folder_rel = str(self.config.books_dir)
            return

        saved = self._data.get("books_folder")
        if isinstance(saved, str) and saved.strip():
            try:
                norm, target = normalize_vault_folder(saved, self.config.vault_root)
                self.config.books_dir = target
                self._folder_rel = norm
                self._folder_source = "setting"
                self._folder_configured = True
                return
            except ValueError:
                pass

        legacy_dir = self.config.vault_root / LEGACY_BOOKS_FOLDER
        if legacy_dir.is_dir() or bool(self._data.get("books")):
            self.config.books_dir = legacy_dir
            self._folder_rel = LEGACY_BOOKS_FOLDER
            self._folder_source = "legacy"
            self._folder_configured = True
            return

        default_dir = self.config.vault_root / DEFAULT_BOOKS_FOLDER
        self.config.books_dir = default_dir
        self._folder_rel = DEFAULT_BOOKS_FOLDER
        self._folder_source = "default"
        self._folder_configured = default_dir.is_dir()

    def get_folder_info(self) -> dict[str, Any]:
        """Return metadata about the active reading library folder."""
        with self._lock:
            active_books = sum(1 for b in self._data["books"].values() if not b.get("missing"))
            exists = self.config.books_dir.is_dir()
            return {
                "path": self._folder_rel,
                "exists": exists,
                "configured": bool(self._folder_configured or exists),
                "from_env": bool(self.config.books_dir_from_env),
                "source": self._folder_source,
                "book_count": active_books,
            }

    def list_vault_folders(self, *, max_depth: int = 4, max_folders: int = 400) -> list[dict[str, Any]]:
        """List existing vault subfolders with direct EPUB/PDF counts for the folder picker."""
        root = self.config.vault_root
        if not root.is_dir():
            return []
        root_resolved = root.resolve()
        skip_top = {"15_CONVERSATIONS", "98_ATTACHMENTS", "99_SYSTEM", "Conversations", "Attachments", "System"}
        skip_any = {"node_modules", "__pycache__"}
        current_rel = self._folder_rel if not self.config.books_dir_from_env else ""
        current_top = current_rel.split("/", 1)[0] if current_rel else ""

        rows: dict[str, int] = {}

        def _count_books(folder: Path) -> tuple[int, list[Path]]:
            count = 0
            subdirs: list[Path] = []
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        name = entry.name
                        if name.startswith(".") or name in skip_any:
                            continue
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_file(follow_symlinks=False):
                                low = name.lower()
                                if low.endswith((".epub", ".pdf")):
                                    count += 1
                            elif entry.is_dir(follow_symlinks=False):
                                subdirs.append(Path(entry.path))
                        except OSError:
                            continue
            except OSError:
                return 0, []
            subdirs.sort(key=lambda p: p.name.lower())
            return count, subdirs

        def _walk(folder: Path, depth: int) -> None:
            if len(rows) >= max_folders or depth > max_depth:
                return
            _cnt, subdirs = _count_books(folder)
            for sub in subdirs:
                if len(rows) >= max_folders:
                    break
                try:
                    rel = sub.resolve().relative_to(root_resolved).as_posix()
                except (OSError, ValueError):
                    continue
                top = rel.split("/", 1)[0]
                if top in skip_top and top != current_top:
                    continue
                if rel.lower() == "99_system/loam" or rel.lower().startswith("99_system/loam/"):
                    continue
                sub_count, _ = _count_books(sub)
                rows[rel] = sub_count
                if depth < max_depth:
                    _walk(sub, depth + 1)

        _walk(root, 1)

        # Always include the currently active vault folder if it exists on disk.
        if current_rel and self.config.books_dir.is_dir() and current_rel not in rows:
            try:
                cur_res = self.config.books_dir.resolve()
                if cur_res.is_relative_to(root_resolved) and cur_res != root_resolved:
                    cur_count, _ = _count_books(self.config.books_dir)
                    rows[current_rel] = cur_count
            except (OSError, ValueError):
                pass

        items = [{"path": p, "book_count": c} for p, c in rows.items()]
        items.sort(key=lambda r: (
            0 if current_rel and r["path"] == current_rel else 1,
            0 if r["book_count"] > 0 else 1,
            -r["book_count"],
            r["path"].lower(),
        ))
        return items

    def set_books_folder(self, raw_path: str, *, create: bool = False) -> dict[str, Any]:
        """Switch the library folder inside the vault and rescan without moving, renaming, or deleting files."""
        if self.config.books_dir_from_env:
            raise PermissionError("The library folder is set by READING_BOOKS_DIR on this server.")
        norm, target = normalize_vault_folder(raw_path, self.config.vault_root)
        if target.exists() and not target.is_dir():
            raise ValueError("A file already exists at that path.")
        if not target.exists():
            if not create:
                raise FileNotFoundError(norm)
            target.mkdir(parents=True, exist_ok=True)

        with self._lock:
            changed_dir = norm != self._folder_rel
            self._data["books_folder"] = norm
            self._folder_rel = norm
            self._folder_source = "setting"
            self._folder_configured = True
            self.config.books_dir = target
            if changed_dir:
                self._cover_usable_cache.clear()
                self._chapter_title_cache.clear()
                self._map_cache.clear()
                self._contents_cache.clear()
            self._save_library()
        self.scan_library()
        return self.get_folder_info()

    def _is_cover_usable(self, book_id: str) -> bool:
        """Return True iff the extracted cover webp exists and is not a blank solid tile."""
        cp = self.cover_path(book_id)
        try:
            st = cp.stat()
        except OSError:
            return False
        if st.st_size < 100:
            return False
        cached = self._cover_usable_cache.get(book_id)
        if cached and cached[0] == st.st_mtime_ns:
            return cached[1]
        usable = True
        try:
            from PIL import Image

            with Image.open(cp) as img:
                rgb = img.convert("RGB")
                extrema = rgb.getextrema()
                span = max((hi - lo) for lo, hi in extrema)
                usable = span >= 12
        except Exception:
            usable = False
        self._cover_usable_cache[book_id] = (st.st_mtime_ns, usable)
        return usable

    def _lookup_cached_chapter_title(self, book_id: str, chapter_index: int) -> str:
        """Fast lookup of a chapter title from the cached TOC or book map without parsing."""
        tp = self.toc_path(book_id)
        src = tp if tp.is_file() else self.map_path(book_id)
        try:
            st = src.stat()
        except OSError:
            return ""
        key = (book_id, st.st_mtime_ns, chapter_index)
        if key in self._chapter_title_cache:
            return self._chapter_title_cache[key]
        title = ""
        try:
            doc = json.loads(src.read_text(encoding="utf-8"))
            for ch in doc.get("chapters") or []:
                if ch.get("index") == chapter_index:
                    title = str(ch.get("title") or "").strip()
                    break
        except (OSError, ValueError):
            title = ""
        self._chapter_title_cache[key] = title
        return title

    def _load_library(self) -> dict[str, Any]:
        if self.config.library_path.is_file():
            try:
                doc = json.loads(self.config.library_path.read_text(encoding="utf-8"))
                if isinstance(doc, dict) and isinstance(doc.get("books"), dict):
                    return doc
            except (OSError, ValueError):
                pass
        return {"version": 1, "books": {}}

    def _save_library(self) -> None:
        self.config.vault_data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.config.library_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.config.library_path)

    def _book_parse_lock(self, book_id: str) -> threading.Lock:
        with self._lock:
            lk = self._parse_locks.get(book_id)
            if lk is None:
                lk = threading.Lock()
                self._parse_locks[book_id] = lk
            return lk

    def cover_path(self, book_id: str) -> Path:
        return self.config.covers_dir / f"{book_id}.webp"

    def map_path(self, book_id: str) -> Path:
        return self.config.maps_dir / f"{book_id}.json"

    def toc_path(self, book_id: str) -> Path:
        return self.config.tocs_dir / f"{book_id}.json"

    def book_file_path(self, book: dict[str, Any]) -> Path:
        return self.config.books_dir / book["filename"]

    def book_vault_rel(self, book: dict[str, Any]) -> str:
        bp = self.book_file_path(book)
        try:
            return bp.resolve().relative_to(self.config.vault_root.resolve()).as_posix()
        except ValueError:
            return f"{self._folder_rel.rstrip('/')}/{bp.name}"

    def note_path_for(self, book: dict[str, Any]) -> Path:
        fname = book.get("note_filename")
        if not fname:
            taken = {
                (b.get("display_title") or "").lower()
                for bid, b in self._data["books"].items()
                if bid != book["id"] and not b.get("missing")
            }
            disp = _short_display_title(book.get("title") or book["filename"], taken)
            book["display_title"] = disp
            fname = f"{disp} — notes.md"
            book["note_filename"] = fname
        return self.config.books_dir / fname

    def note_vault_rel(self, book: dict[str, Any]) -> str:
        np = self.note_path_for(book)
        try:
            return np.resolve().relative_to(self.config.vault_root.resolve()).as_posix()
        except ValueError:
            return f"{self._folder_rel.rstrip('/')}/{np.name}"

    def scan_library(self) -> int:
        """Discover all EPUB and PDF files in the configured library folder without touching them."""
        if not self.config.books_dir.is_dir():
            return 0
        found_ids: set[str] = set()
        changed = False
        entries = sorted(
            (p for p in self.config.books_dir.iterdir() if p.is_file() and p.suffix.lower() in (".epub", ".pdf")),
            key=lambda p: p.name.lower(),
        )

        # Build set of short titles to avoid collisions
        with self._lock:
            books = self._data["books"]
            for path in entries:
                bid = stable_book_id(path.name)
                found_ids.add(bid)
                try:
                    st = path.stat()
                except OSError:
                    continue
                existing = books.get(bid)
                cover_dest = self.cover_path(bid)
                fmt = path.suffix.lower().lstrip(".")
                needs_pdf_backfill = (
                    existing is not None
                    and fmt == "pdf"
                    and int(existing.get("meta_version") or 0) < 2
                    and (not (existing.get("author") or "").strip() or (existing.get("title") or "") == (existing.get("title") or "").lower())
                )
                needs_meta = (
                    existing is None
                    or existing.get("file_size") != st.st_size
                    or existing.get("file_mtime_ns") != st.st_mtime_ns
                    or (existing.get("has_cover") and not cover_dest.is_file())
                    or needs_pdf_backfill
                )
                if needs_meta:
                    meta = (
                        extract_epub_meta(path, cover_dest=cover_dest)
                        if fmt == "epub"
                        else extract_pdf_meta(path, cover_dest=cover_dest)
                    )
                    if existing is None:
                        books[bid] = {
                            "id": bid,
                            "filename": path.name,
                            "format": fmt,
                            "title": meta["title"],
                            "author": meta["author"],
                            "language": meta.get("language", "en"),
                            "status": "want_to_read",
                            "source": "library",
                            "added_at": _utc_now(),
                            "file_size": st.st_size,
                            "file_mtime_ns": st.st_mtime_ns,
                            "has_cover": bool(meta["has_cover"]),
                            "meta_version": 2,
                            "missing": False,
                            "place": None,
                            "remarkable_place": None,
                            "marks": [],
                            "general_notes": [],
                            "figure_descriptions": {},
                        }
                    else:
                        existing["title"] = existing.get("custom_title") or meta["title"]
                        existing["author"] = existing.get("custom_author") or meta["author"]
                        existing["file_size"] = st.st_size
                        existing["file_mtime_ns"] = st.st_mtime_ns
                        existing["has_cover"] = bool(meta["has_cover"])
                        existing["meta_version"] = 2
                        existing["missing"] = False
                    changed = True
                elif existing.get("missing"):
                    existing["missing"] = False
                    changed = True

            for bid, b in books.items():
                if bid not in found_ids and not b.get("missing"):
                    b["missing"] = True
                    changed = True

            if changed:
                self._save_library()
            return len(found_ids)

    def _public_book_summary(self, book: dict[str, Any]) -> dict[str, Any]:
        marks = book.get("marks") or []
        mark_count = sum(1 for m in marks if m.get("kind") != "spoken")
        spoken_count = sum(
            1 for m in marks
            if m.get("kind") == "spoken" or (m.get("kind") not in ("margin_note", "inserted_page") and bool((m.get("spoken_text") or "").strip()))
        )
        typed_count = sum(1 for m in marks if m.get("input") == "typed")
        rm_count = sum(1 for m in marks if m.get("source") == "remarkable")
        note_exists = self.note_path_for(book).is_file()
        clean_title, subtitle = clean_title_and_subtitle(book["title"], book["filename"])
        display_author = clean_author_display(book.get("author") or "")
        has_cover = bool(book.get("has_cover") and self._is_cover_usable(book["id"]))
        place = book.get("place")
        if isinstance(place, dict):
            place = dict(place)
            if not place.get("chapter_title") and book.get("status") == "reading" and place.get("chapter_index") is not None:
                ch_t = self._lookup_cached_chapter_title(book["id"], int(place["chapter_index"]))
                if ch_t:
                    place["chapter_title"] = ch_t
        rm_copies = json.loads(json.dumps(self._rm_copies_unlocked(book)))
        rm_raw = dict(book.get("remarkable") or {})
        rm_raw["copies"] = rm_copies
        rm_raw["on_remarkable"] = bool(rm_raw.get("on_remarkable"))
        raw_state = rm_raw.get("state")
        if raw_state not in ("none", "preparing", "sending", "removing", "synced", "in_finished", "failed"):
            if rm_raw.get("on_remarkable"):
                rm_raw["state"] = "in_finished" if rm_raw.get("in_finished") else "synced"
            else:
                rm_raw["state"] = "none"
        elif raw_state == "synced" and rm_raw.get("in_finished"):
            rm_raw["state"] = "in_finished"
        return {
            "id": book["id"],
            "filename": book["filename"],
            "file_path": self.book_vault_rel(book),
            "format": book["format"],
            "title": book["title"],
            "display_title": book.get("display_title") or book["title"],
            "clean_title": clean_title,
            "subtitle": subtitle,
            "author": book.get("author") or "",
            "display_author": display_author,
            "status": book.get("status", "want_to_read"),
            "source": book.get("source", "library"),
            "added_at": book.get("added_at"),
            "has_cover": has_cover,
            "cover_url": f"api/books/{book['id']}/cover",
            "missing": bool(book.get("missing")),
            "chapter_count": book.get("chapter_count"),
            "est_total_s": book.get("est_total_s"),
            "place": place,
            "remarkable_place": book.get("remarkable_place"),
            "remarkable": rm_raw,
            "mark_count": mark_count,
            "spoken_count": spoken_count,
            "typed_count": typed_count,
            "remarkable_count": rm_count,
            "note_path": self.note_vault_rel(book),
            "note_exists": note_exists,
        }

    def cover_info(self, book_id: str) -> dict[str, Any] | None:
        """Fast lock-light cover lookup (avoids note stat overhead during parallel grid loads)."""
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                return None
            raw_title = book["title"]
            filename = book["filename"]
            raw_author = book.get("author") or ""
            flag = bool(book.get("has_cover"))
        clean_title, _sub = clean_title_and_subtitle(raw_title, filename)
        display_author = clean_author_display(raw_author)
        cp = self.cover_path(book_id)
        usable = flag and self._is_cover_usable(book_id)
        return {
            "cover_path": cp if usable else None,
            "clean_title": clean_title,
            "display_author": display_author,
        }

    def list_books(
        self,
        *,
        status: str | None = None,
        query: str | None = None,
        rescan: bool = False,
        include_missing: bool = False,
    ) -> list[dict[str, Any]]:
        if rescan:
            self.scan_library()
        q = (query or "").strip().lower()
        with self._lock:
            items = []
            for b in self._data["books"].values():
                if b.get("missing") and not include_missing:
                    continue
                if status and status != "all" and b.get("status") != status:
                    continue
                summary = self._public_book_summary(b)
                if q:
                    hay = (
                        f"{summary['title']} {summary['clean_title']} {summary['subtitle']} "
                        f"{summary['author']} {summary['display_author']} {summary['filename']}"
                    ).lower()
                    if q not in hay:
                        continue
                items.append(summary)
        # Sort: reading first (most recently played), then want_to_read (alpha), then finished
        order = {"reading": 0, "want_to_read": 1, "finished": 2}
        items.sort(key=lambda b: (
            order.get(b["status"], 9),
            "" if b["status"] != "reading" else ("0" if (b.get("place") or {}).get("updated_at") else "1"),
            (b.get("clean_title") or b["title"]).lower(),
        ))
        reading = [x for x in items if x["status"] == "reading"]
        others = [x for x in items if x["status"] != "reading"]
        reading.sort(
            key=lambda x: ((x.get("place") or {}).get("updated_at") or "", (x.get("clean_title") or x["title"]).lower()),
            reverse=True,
        )
        return reading + others

    def resolve_book_id(self, ref: str) -> str | None:
        """Resolve a book by exact ID, filename, or case-insensitive title substring."""
        needle = (ref or "").strip()
        if not needle:
            return None
        with self._lock:
            books = self._data["books"]
            if needle in books:
                return needle
            low = needle.lower()
            ordered = sorted(books.items(), key=lambda kv: 1 if kv[1].get("missing") else 0)
            for bid, b in ordered:
                if b["filename"].lower() == low or b["title"].lower() == low or (b.get("display_title") or "").lower() == low:
                    return bid
            active_matches = [
                bid for bid, b in ordered
                if not b.get("missing") and (low in b["title"].lower() or low in b["filename"].lower())
            ]
            if len(active_matches) == 1:
                return active_matches[0]
            matches = [
                bid for bid, b in ordered
                if low in b["title"].lower() or low in b["filename"].lower()
            ]
            if len(matches) == 1:
                return matches[0]
        return None

    def get_book_record(self, book_id: str) -> dict[str, Any] | None:
        with self._lock:
            b = self._data["books"].get(book_id)
            return json.loads(json.dumps(b)) if b else None

    def get_book_summary(self, book_id: str) -> dict[str, Any] | None:
        with self._lock:
            b = self._data["books"].get(book_id)
            return self._public_book_summary(b) if b else None

    def _extract_contents_payload(
        self,
        bmap: dict[str, Any],
        *,
        want_ver: int,
        file_size: int,
        file_mtime_ns: int,
    ) -> dict[str, Any]:
        chapters = list(bmap.get("chapters") or [])
        return {
            "parser_version": want_ver,
            "file_size": file_size,
            "file_mtime_ns": file_mtime_ns,
            "chapters": chapters,
            "chapter_count": len(chapters),
            "start_chapter_index": bmap.get("start_chapter_index", 0),
            "start_unit_index": bmap.get("start_unit_index", 0),
            "start_source": bmap.get("start_source", "first_chapter"),
            "unit_count": len(bmap.get("units") or []),
            "paragraph_count": len(bmap.get("paragraphs") or []),
            "total_words": bmap.get("total_words", 0),
            "est_total_s": bmap.get("est_total_s", 0),
        }

    def _persist_toc_cache(self, book_id: str, cache_key: tuple[str, int, int, int], payload: dict[str, Any]) -> None:
        tp = self.toc_path(book_id)
        try:
            tp.parent.mkdir(parents=True, exist_ok=True)
            tmp = tp.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, tp)
        except OSError:
            pass
        with self._lock:
            self._contents_cache[cache_key] = payload
            book = self._data["books"].get(book_id)
            if book is not None:
                ch_count = int(payload.get("chapter_count") or 0)
                est_s = payload.get("est_total_s")
                if book.get("chapter_count") != ch_count or book.get("est_total_s") != est_s:
                    book["chapter_count"] = ch_count
                    book["est_total_s"] = est_s
                    self._save_library()

    def get_book_contents(self, book_id: str) -> dict[str, Any]:
        """Return lightweight cached TOC/chapter summary for a book without re-reading large map JSON."""
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            path = self.book_file_path(book)
            fmt = book["format"]

        if not path.is_file():
            raise FileNotFoundError(f"Book file not found: {path.name}")
        st = path.stat()
        want_ver = EPUB_PARSER_VERSION if fmt == "epub" else PDF_PARSER_VERSION
        cache_key = (book_id, want_ver, st.st_size, st.st_mtime_ns)

        with self._lock:
            cached = self._contents_cache.get(cache_key)
            if cached is not None:
                out = dict(cached)
                out["book_id"] = book_id
                return out

        tp = self.toc_path(book_id)
        if tp.is_file():
            try:
                cand = json.loads(tp.read_text(encoding="utf-8"))
                if (
                    cand.get("parser_version") == want_ver
                    and cand.get("file_size") == st.st_size
                    and cand.get("file_mtime_ns") == st.st_mtime_ns
                    and isinstance(cand.get("chapters"), list)
                ):
                    with self._lock:
                        self._contents_cache[cache_key] = cand
                        b = self._data["books"].get(book_id)
                        if b is not None:
                            ch_count = int(cand.get("chapter_count") or len(cand["chapters"]))
                            est_s = cand.get("est_total_s")
                            if b.get("chapter_count") != ch_count or b.get("est_total_s") != est_s:
                                b["chapter_count"] = ch_count
                                b["est_total_s"] = est_s
                                self._save_library()
                    out = dict(cand)
                    out["book_id"] = book_id
                    return out
            except (OSError, ValueError):
                pass

        bmap = self.get_book_map(book_id)
        payload = self._extract_contents_payload(
            bmap, want_ver=want_ver, file_size=st.st_size, file_mtime_ns=st.st_mtime_ns
        )
        self._persist_toc_cache(book_id, cache_key, payload)
        out = dict(payload)
        out["book_id"] = book_id
        return out

    def get_book_map(self, book_id: str) -> dict[str, Any]:
        """Load or lazily parse & cache the full paragraph/sentence/unit map for a book."""
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            path = self.book_file_path(book)
            fmt = book["format"]
            fig_descs = dict(book.get("figure_descriptions") or {})

        if not path.is_file():
            raise FileNotFoundError(f"Book file not found: {path.name}")
        st = path.stat()
        want_ver = EPUB_PARSER_VERSION if fmt == "epub" else PDF_PARSER_VERSION
        cache_key = (book_id, want_ver, st.st_size, st.st_mtime_ns)
        mp = self.map_path(book_id)

        with self._lock:
            mem = self._map_cache.get(cache_key)
            if mem is not None:
                self._map_cache.move_to_end(cache_key)
                if fig_descs:
                    _apply_figure_descriptions(mem, fig_descs)
                return mem

        lk = self._book_parse_lock(book_id)
        with lk:
            with self._lock:
                mem = self._map_cache.get(cache_key)
                if mem is not None:
                    self._map_cache.move_to_end(cache_key)
                    if fig_descs:
                        _apply_figure_descriptions(mem, fig_descs)
                    return mem

            bmap: dict[str, Any] | None = None
            if mp.is_file():
                try:
                    cand = json.loads(mp.read_text(encoding="utf-8"))
                    if (
                        cand.get("parser_version") == want_ver
                        and cand.get("file_size") == st.st_size
                        and cand.get("file_mtime_ns") == st.st_mtime_ns
                    ):
                        bmap = cand
                except (OSError, ValueError):
                    bmap = None

            if bmap is None:
                if fmt == "epub":
                    bmap = parse_epub(
                        path, book_id,
                        cover_dest=self.cover_path(book_id),
                        figures_dir=self.config.figures_dir,
                    )
                else:
                    bmap = parse_pdf(
                        path, book_id,
                        cover_dest=self.cover_path(book_id),
                        figures_dir=self.config.figures_dir,
                        tesseract_bin=self.config.tesseract_bin,
                    )
                bmap["file_size"] = st.st_size
                bmap["file_mtime_ns"] = st.st_mtime_ns
                mp.parent.mkdir(parents=True, exist_ok=True)
                tmp = mp.with_suffix(".tmp")
                tmp.write_text(json.dumps(bmap, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, mp)

            # Ensure lightweight TOC cache is also populated whenever map is loaded/built
            if cache_key not in self._contents_cache or not self.toc_path(book_id).is_file():
                payload = self._extract_contents_payload(
                    bmap, want_ver=want_ver, file_size=st.st_size, file_mtime_ns=st.st_mtime_ns
                )
                self._persist_toc_cache(book_id, cache_key, payload)

            if fig_descs:
                _apply_figure_descriptions(bmap, fig_descs)

            with self._lock:
                self._map_cache[cache_key] = bmap
                self._map_cache.move_to_end(cache_key)
                while len(self._map_cache) > 2:
                    self._map_cache.popitem(last=False)

        return bmap

    def save_figure_description(self, book_id: str, figure_id: str, description: str) -> None:
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                return
            descs = book.setdefault("figure_descriptions", {})
            if descs.get(figure_id) != description:
                descs[figure_id] = description
                self._save_library()

    def set_status(self, book_id: str, status: str) -> dict[str, Any]:
        if status not in VALID_STATUSES:
            raise ValueError(f"Status must be one of {sorted(VALID_STATUSES)}")
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            book["status"] = status
            self._save_library()
            if self.note_path_for(book).is_file():
                self._write_note_unlocked(book)
            return self._public_book_summary(book)

    def update_place(self, book_id: str, place: dict[str, Any], *, promote_reading: bool = False) -> dict[str, Any]:
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            cur = dict(book.get("place") or {})
            for key in ("unit_index", "unit_id", "para_id", "sent_id", "chapter_index", "chapter_title", "offset_s", "progress_pct"):
                if key in place and place[key] is not None:
                    cur[key] = place[key]
            cur["updated_at"] = _utc_now()
            book["place"] = cur
            book["remarkable_place"] = None
            book.pop("remarkable_place_dismissed", None)
            if promote_reading and book.get("status") == "want_to_read":
                book["status"] = "reading"
            self._save_library()
            if self.note_path_for(book).is_file():
                self._write_note_unlocked(book)
            return self._public_book_summary(book)

    def _where_in_book(self, book_id: str, para_id: Any) -> dict[str, Any]:
        """Chapter and share of the book for a paragraph, measured as the app measures its own place."""
        try:
            bmap = self.get_book_map(book_id)
        except (KeyError, OSError, ValueError):
            return {}
        units = bmap.get("units") or []
        idx = next((i for i, u in enumerate(units) if para_id in (u.get("para_ids") or [])), None)
        if idx is None:
            return {}
        ch = units[idx].get("chapter_index")
        chapters = bmap.get("chapters") or []
        return {
            "chapter_index": ch,
            "chapter_title": str((chapters[ch] if isinstance(ch, int) and ch < len(chapters) else {}).get("title") or ""),
            "progress_pct": round(idx / max(1, len(units) - 1) * 100, 1),
        }

    def update_remarkable_place(
        self,
        book_id: str,
        rm_place: dict[str, Any] | None,
        *,
        clear_dismiss: bool = False,
    ) -> dict[str, Any]:
        """Hook for Part 2 reMarkable connector to report where the owner stopped on the device."""
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            if clear_dismiss:
                book.pop("remarkable_place_dismissed", None)
            if rm_place is None:
                book["remarkable_place"] = None
            else:
                book["remarkable_place"] = {
                    "page": rm_place.get("page"),
                    "para_id": rm_place.get("para_id"),
                    "first_line": normalize_whitespace(str(rm_place.get("first_line") or ""))[:200],
                    "at": rm_place.get("at") or _utc_now(),
                    "device": rm_place.get("device"),
                    **self._where_in_book(book_id, rm_place.get("para_id")),
                }
            self._save_library()
            return self._public_book_summary(book)

    def dismiss_remarkable_place(
        self,
        book_id: str,
        *,
        page: int | None = None,
        at: str | None = None,
    ) -> dict[str, Any]:
        """Clear the resume prompt and remember `(page, at)` so repeat polls will not resurface it."""
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            cur_rp = book.get("remarkable_place")
            d_page = cur_rp.get("page") if isinstance(cur_rp, dict) and cur_rp.get("page") is not None else page
            d_at = cur_rp.get("at") if isinstance(cur_rp, dict) and cur_rp.get("at") else at
            if d_page is not None:
                try:
                    d_page = int(d_page)
                except (TypeError, ValueError):
                    pass
                book["remarkable_place_dismissed"] = {
                    "page": d_page,
                    "at": str(d_at or ""),
                }
            book["remarkable_place"] = None
            self._save_library()
            return self._public_book_summary(book)

    def reconcile_remarkable_places(self) -> int:
        """Clear stale `remarkable_place` and off-device `tablet_page` across the library."""
        with self._lock:
            cleaned = 0
            for book in (self._data.get("books") or {}).values():
                if not isinstance(book, dict):
                    continue
                rm = book.get("remarkable")
                on_rm = bool(isinstance(rm, dict) and rm.get("on_remarkable"))
                rp = book.get("remarkable_place")
                book_dirty = False
                if isinstance(rp, dict):
                    local_place = book.get("place") if isinstance(book.get("place"), dict) else None
                    dismissed = book.get("remarkable_place_dismissed") if isinstance(book.get("remarkable_place_dismissed"), dict) else None
                    stale = False
                    if not on_rm:
                        stale = True
                    elif local_place is not None:
                        if local_place.get("para_id") and local_place.get("para_id") == rp.get("para_id"):
                            stale = True
                        elif local_place.get("updated_at") and not is_ts_strictly_newer(rp.get("at"), local_place.get("updated_at")):
                            stale = True
                    if not stale and dismissed is not None:
                        if dismissed.get("page") == rp.get("page") and str(dismissed.get("at") or "") == str(rp.get("at") or ""):
                            stale = True
                    if stale:
                        book["remarkable_place"] = None
                        book_dirty = True
                    elif "progress_pct" not in rp:
                        where = self._where_in_book(str(book.get("id") or ""), rp.get("para_id"))
                        rp.update(where or {"progress_pct": None})
                        book_dirty = bool(where)
                if not on_rm and isinstance(rm, dict) and rm.get("tablet_page") is not None:
                    rm["tablet_page"] = None
                    book_dirty = True
                for copy in (rm.get("copies") or {}).values() if isinstance(rm, dict) else ():
                    if not copy.get("on_remarkable") and copy.get("tablet_page") is not None:
                        copy["tablet_page"] = None
                        book_dirty = True
                if book_dirty:
                    cleaned += 1
            if cleaned:
                self._save_library()
            return cleaned

    # -------- One copy per tablet --------

    def default_remarkable_device(self) -> str:
        """The first of the owner's tablets, for a service or a record that names none."""
        with self._lock:
            st = self._data.get("remarkable_status") or {}
            devices = [d.get("id") for d in (st.get("devices") or []) if isinstance(d, dict) and d.get("id")]
            return str((devices[0] if devices else st.get("device_model")) or "paper_pro")

    def _rm_copies_unlocked(self, book: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """This book's copies by tablet. A record from before there was one per tablet becomes the first."""
        rm = book.get("remarkable")
        if not isinstance(rm, dict):
            return {}
        if isinstance(rm.get("copies"), dict):
            return rm["copies"]
        if not (rm.get("on_remarkable") or rm.get("remarkable_doc_id") or rm.get("removed_from_remarkable")
                or rm.get("state") not in (None, "none")):
            return {}
        device = str(rm.get("device_model") or self.default_remarkable_device())
        for m in book.get("marks") or []:
            if m.get("source") == "remarkable" and not m.get("device"):
                m["device"] = device
        if isinstance(book.get("remarkable_place"), dict):
            book["remarkable_place"].setdefault("device", device)
        rm["copies"] = {device: {k: rm[k] for k in RM_COPY_KEYS if k in rm}}
        return rm["copies"]

    def remarkable_copies(self, book_id: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            book = self._data["books"].get(book_id)
            return json.loads(json.dumps(self._rm_copies_unlocked(book))) if book else {}

    @staticmethod
    def _sum_up_copies(rm: dict[str, Any]) -> None:
        """The book-level fields speak for all copies: whichever needs a look first, else the one on a tablet."""
        copies = [c for _d, c in sorted(rm.get("copies", {}).items(), key=lambda kv: _device_rank(kv[0]))]
        on = [c for c in copies if c.get("on_remarkable")]
        lead = (
            next((c for c in copies if c.get("state") in ("preparing", "sending", "removing")), None)
            or next((c for c in copies if c.get("state") == "failed"), None)
            or next((c for c in on if not c.get("in_finished")), None)
            or (on[0] if on else (copies[0] if copies else {}))
        )
        for k in RM_COPY_KEYS:
            if k != "annotations_revision":
                rm[k] = lead.get(k)
        rm["on_remarkable"] = bool(on)
        rm["removed_from_remarkable"] = not on and any(c.get("removed_from_remarkable") for c in copies)
        rm["in_finished"] = bool(on) and all(c.get("in_finished") for c in on)
        rm["state"] = lead.get("state") or "none"
        rm["last_synced_at"] = max((str(c.get("last_synced_at") or "") for c in copies), default="") or None
        page_of = next((c for c in on if c.get("tablet_page") or c.get("fallback_page")), None)
        rm["tablet_page"] = page_of.get("tablet_page") if page_of else None
        rm["fallback_page"] = page_of.get("fallback_page") if page_of else None

    def drop_remarkable_copy(self, book_id: str, device: str) -> None:
        """Forget one tablet's copy after the owner took it off; its marks stay."""
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            self._rm_copies_unlocked(book).pop(device, None)
            if isinstance(book.get("remarkable"), dict) and "copies" in book["remarkable"]:
                self._sum_up_copies(book["remarkable"])
            self._save_library()

    def update_book_remarkable_meta(
        self, book_id: str, patch: dict[str, Any], *, device: str | None = None
    ) -> dict[str, Any]:
        """Store reMarkable sync state for one tablet's copy (`device`), or the book-level new count."""
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            prev_removed = bool((book.get("remarkable") or {}).get("removed_from_remarkable"))
            book.setdefault("remarkable", {})
            if not isinstance(book["remarkable"], dict):
                book["remarkable"] = {}
            copies = self._rm_copies_unlocked(book)
            cur = book["remarkable"]
            fields = {k: patch[k] for k in RM_COPY_KEYS if k in patch}
            if fields:
                dev = device or str(patch.get("device_model") or "") or self.default_remarkable_device()
                copy = copies.setdefault(dev, {})
                copy.update(fields)
                copy["device_model"] = dev
                if "state" not in patch:
                    # Keep derived state aligned when callers only patch on_remarkable/in_finished
                    if copy.get("on_remarkable"):
                        copy["state"] = "in_finished" if copy.get("in_finished") else "synced"
                    elif copy.get("state") in ("synced", "in_finished"):
                        copy["state"] = "none"
                cur["copies"] = copies
                self._sum_up_copies(cur)
            if "new_from_remarkable" in patch and patch["new_from_remarkable"] is not None:
                cur["new_from_remarkable"] = max(0, int(patch["new_from_remarkable"]))
            if "new_from_remarkable_delta" in patch and patch["new_from_remarkable_delta"]:
                cur["new_from_remarkable"] = max(0, int(cur.get("new_from_remarkable") or 0) + int(patch["new_from_remarkable_delta"]))
            self._save_library()
            now_removed = bool(cur.get("removed_from_remarkable"))
            if now_removed != prev_removed and (self.note_path_for(book).is_file() or now_removed):
                self._write_note_unlocked(book)
            return self._public_book_summary(book)

    def clear_remarkable_unread(self, book_id: str) -> dict[str, Any]:
        return self.update_book_remarkable_meta(book_id, {"new_from_remarkable": 0})

    def set_remarkable_status(self, status_dict: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = dict(self._data.get("remarkable_status") or {})
            for key in ("paired", "paused_since", "paused_reason", "paused_detail", "last_sync_at", "fallback_place_mode", "device_model", "devices"):
                if key in status_dict:
                    cur[key] = status_dict[key]
            cur["updated_at"] = _utc_now()
            self._data["remarkable_status"] = cur
            self._save_library()
            return dict(cur)

    def get_remarkable_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data.get("remarkable_status") or {})

    def known_ink_images(self) -> set[str]:
        """Return normalized vault-relative `ink_image` paths referenced by stored marks."""
        out: set[str] = set()
        with self._lock:
            for book in (self._data.get("books") or {}).values():
                for m in book.get("marks") or []:
                    raw = str(m.get("ink_image") or "").replace("\\", "/").lstrip("/").strip()
                    if raw:
                        out.add(raw)
        return out

    def get_voice(self) -> str:
        """Return the server-saved narration voice, falling back to config default (Aoede)."""
        with self._lock:
            raw = self._data.get("voice")
            if isinstance(raw, str) and raw.strip():
                canon = VOICE_CANONICAL.get(raw.strip().lower())
                if canon:
                    return canon
        return VOICE_CANONICAL.get(self.config.default_voice.lower(), self.config.default_voice)

    def set_voice(self, voice: str) -> str:
        """Validate and persist the narration voice in 99_SYSTEM/Loam/data/reading/library.json."""
        canon = validate_voice(voice)
        with self._lock:
            self._data["voice"] = canon
            self._save_library()
            return canon

    def pick_sample_passage(
        self,
        *,
        book_id: str | None = None,
        unit_id: str | None = None,
    ) -> dict[str, Any]:
        """Choose a real book paragraph for voice auditioning:
        - When in a book (`book_id` + `unit_id`), use the current paragraph (or nearest prose paragraph).
        - When none is open, use the first narration paragraph of the most recent book.
        - Falls back to a short literary passage only when the library has no readable books.
        """
        bid = self.resolve_book_id(book_id) if book_id else None
        explicit_book = bid is not None
        if not bid:
            books = self.list_books()
            if books:
                bid = books[0]["id"]

        if bid:
            try:
                bmap = self.get_book_map(bid)
                summary = self.get_book_summary(bid) or {}
                units = bmap.get("units") or []
                if units:
                    fm_chapters = {
                        c["index"] for c in (bmap.get("chapters") or []) if c.get("is_front_matter")
                    }

                    def _is_narration(u: dict[str, Any]) -> bool:
                        if u.get("kind") in ("heading", "figure", "table"):
                            return False
                        words = normalize_whitespace(u.get("spoken_text") or "").split()
                        return len(words) >= 6

                    chosen: dict[str, Any] | None = None
                    if explicit_book and unit_id:
                        idx = next((i for i, u in enumerate(units) if u.get("id") == unit_id), None)
                        if idx is not None and units[idx].get("chapter_index") not in fm_chapters:
                            if _is_narration(units[idx]):
                                chosen = units[idx]
                            else:
                                for j in range(idx + 1, min(len(units), idx + 30)):
                                    if _is_narration(units[j]):
                                        chosen = units[j]
                                        break
                                if chosen is None:
                                    for j in range(idx - 1, max(-1, idx - 20), -1):
                                        if _is_narration(units[j]):
                                            chosen = units[j]
                                            break

                    if chosen is None:
                        start_idx = int(bmap.get("start_unit_index") or 0)
                        start_idx = max(0, min(len(units) - 1, start_idx))
                        for j in range(start_idx, len(units)):
                            if _is_narration(units[j]):
                                chosen = units[j]
                                break
                        if chosen is None:
                            for u in units:
                                if _is_narration(u):
                                    chosen = u
                                    break
                        if chosen is None:
                            chosen = next((u for u in units if normalize_whitespace(u.get("spoken_text") or "")), None)

                    if chosen is not None:
                        sent_by_id = {
                            s["id"]: s for p in (bmap.get("paragraphs") or []) for s in (p.get("sentences") or [])
                        }
                        sent_texts = [
                            normalize_whitespace(sent_by_id[sid].get("spoken_text") or sent_by_id[sid].get("text") or "")
                            for sid in (chosen.get("sentence_ids") or [])
                            if sid in sent_by_id
                        ]
                        sent_texts = [t for t in sent_texts if t]
                        sample_text = _trim_sample_sentences(sent_texts) if sent_texts else normalize_whitespace(chosen.get("spoken_text") or "")
                        if sample_text:
                            return {
                                "book_id": bid,
                                "book_title": summary.get("clean_title") or summary.get("display_title") or summary.get("title") or "",
                                "book_author": summary.get("display_author") or summary.get("author") or "",
                                "unit_id": chosen["id"],
                                "text": sample_text,
                            }
            except Exception:
                pass

        return {
            "book_id": None,
            "book_title": None,
            "book_author": None,
            "unit_id": None,
            "text": _FALLBACK_SAMPLE_TEXT,
        }

    def _write_note_unlocked(self, book: dict[str, Any]) -> Path:
        np = self.note_path_for(book)
        preserved = _extract_preserved_custom(np)
        removed_rm = bool((book.get("remarkable") or {}).get("removed_from_remarkable"))
        if not (book.get("marks") or []) and not (book.get("general_notes") or []) and not preserved.strip() and not removed_rm:
            np.unlink(missing_ok=True)
            return np
        md = _render_book_note(
            book,
            preserved_custom=preserved,
            note_dir=self.config.books_dir,
            vault_root=self.config.vault_root,
        )
        np.parent.mkdir(parents=True, exist_ok=True)
        tmp = np.with_suffix(".md.tmp")
        tmp.write_text(md, encoding="utf-8")
        os.replace(tmp, np)
        return np

    def _resolve_anchor(
        self,
        bmap: dict[str, Any],
        *,
        sent_id: str | None = None,
        para_id: str | None = None,
        scope: int = 1,
    ) -> dict[str, Any]:
        """Compute anchored mark geometry (sentence, +previous sentence, or whole paragraph)."""
        paras = bmap["paragraphs"]
        ch_titles = {c["index"]: c["title"] for c in bmap["chapters"]}
        flat_sents: list[tuple[dict[str, Any], dict[str, Any]]] = []
        sent_pos: dict[str, int] = {}
        para_by_id: dict[str, dict[str, Any]] = {}
        for p in paras:
            para_by_id[p["id"]] = p
            for s in p["sentences"]:
                sent_pos[s["id"]] = len(flat_sents)
                flat_sents.append((p, s))

        if sent_id and sent_id in sent_pos:
            idx = sent_pos[sent_id]
            target_para, target_sent = flat_sents[idx]
        elif para_id and para_id in para_by_id:
            target_para = para_by_id[para_id]
            target_sent = target_para["sentences"][0]
            idx = sent_pos[target_sent["id"]]
        else:
            raise KeyError(f"Unknown anchor sent_id={sent_id!r}, para_id={para_id!r}")

        def _is_non_markable(p: dict[str, Any], s: dict[str, Any]) -> bool:
            if p.get("kind") in ("figure", "table"):
                return True
            t = (s.get("text") or "").strip()
            return bool(re.fullmatch(r"\[(?:Figure|Table)[^\]]*\]", t, re.IGNORECASE))

        if _is_non_markable(target_para, target_sent):
            raise ValueError("Figure and table placeholders cannot be marked.")

        scope = max(1, min(3, int(scope)))
        if scope == 1:
            chosen_sents = [target_sent]
            text = target_sent["text"]
            para_text = target_para["text"]
        elif scope == 2:
            # Find the closest preceding markable sentence (never pull a [Figure]/[Table] into a 2-sentence mark)
            prev_pair: tuple[dict[str, Any], dict[str, Any]] | None = None
            j = idx - 1
            while j >= 0:
                cand_p, cand_s = flat_sents[j]
                if not _is_non_markable(cand_p, cand_s):
                    prev_pair = (cand_p, cand_s)
                    break
                j -= 1
            if prev_pair is not None:
                prev_para, prev_sent = prev_pair
                chosen_sents = [prev_sent, target_sent]
                text = f"{prev_sent['text']} {target_sent['text']}"
                if prev_para["id"] == target_para["id"]:
                    para_text = target_para["text"]
                else:
                    para_text = f"{prev_para['text']}\n\n{target_para['text']}"
            else:
                chosen_sents = [target_sent]
                text = target_sent["text"]
                para_text = target_para["text"]
        else:
            chosen_sents = list(target_para["sentences"])
            text = target_para["text"]
            para_text = target_para["text"]

        return {
            "para_id": target_para["id"],
            "para_index": target_para["index"],
            "sent_id": target_sent["id"],
            "sent_index": target_sent["index"],
            "sent_ids": [s["id"] for s in chosen_sents],
            "scope": scope,
            "chapter_index": target_para["chapter_index"],
            "chapter_title": ch_titles.get(target_para["chapter_index"], f"Section {target_para['chapter_index'] + 1}"),
            "text": text,
            "paragraph_text": para_text,
            "page": target_para.get("page"),
        }

    def add_mark(
        self,
        book_id: str,
        *,
        sent_id: str | None = None,
        para_id: str | None = None,
        scope: int = 1,
        kind: str = "mark",
        source: str = "phone",
        color: str = "rust",
        spoken_text: str | None = None,
        custom_text: str | None = None,
        page: int | None = None,
        ink_image: str | None = None,
        needs_review: bool = False,
        page_tags: list[str] | None = None,
        external_id: str | None = None,
        highlight_color: str | None = None,
        input_mode: str | None = None,
        device: str | None = None,
        joined_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if color not in VALID_COLORS:
            color = "green" if source == "remarkable" else "rust"
        valid_kind = kind if kind in ("mark", "spoken", "margin_note", "inserted_page") else "mark"
        raw_input = str(input_mode).strip().lower() if input_mode is not None else ""
        clean_input = raw_input if raw_input in VALID_NOTE_INPUTS else ("spoken" if valid_kind == "spoken" else None)
        bmap = self.get_book_map(book_id)
        anchor = self._resolve_anchor(bmap, sent_id=sent_id, para_id=para_id, scope=scope)
        now = _utc_now()
        clean_text = normalize_whitespace(custom_text) if custom_text else anchor["text"]
        clean_spoken = normalize_whitespace(spoken_text) if spoken_text else None
        clean_ptags = list(dict.fromkeys(str(t).strip() for t in (page_tags or []) if str(t).strip()))

        with self._lock:
            book = self._data["books"][book_id]
            marks = book.setdefault("marks", [])
            if external_id and joined_ids:
                self._join_marks_unlocked(book, external_id, joined_ids, anchor)
                marks = book["marks"]
            if external_id:
                twin = next((m for m in marks if external_id in (m.get("same_as") or [])), None)
                if twin is None and not any(m.get("external_id") == external_id for m in marks):
                    twin = next(
                        (m for m in marks if _same_tablet_mark(m, external_id, valid_kind, anchor["sent_id"], clean_text, ink_image)),
                        None,
                    )
                    if twin is not None:
                        twin.setdefault("same_as", []).append(external_id)
                        self._save_library()
                if twin is not None:
                    # Marked on two tablets, or carried over to a new copy: one mark in the note
                    return {
                        "mark": json.loads(json.dumps(twin)),
                        "created": False,
                        "note_path": self.note_vault_rel(book),
                        "note_file": str(self.note_path_for(book)),
                    }
                existing = next((m for m in marks if m.get("external_id") == external_id), None)
                if existing is not None:
                    existing["kind"] = valid_kind
                    existing["text"] = clean_text
                    existing["page"] = page if page is not None else anchor["page"]
                    existing["ink_image"] = ink_image or existing.get("ink_image")
                    existing["page_tags"] = clean_ptags
                    if highlight_color is not None:
                        existing["highlight_color"] = highlight_color
                    # Never clobber a transcription the owner manually corrected
                    if not existing.get("user_edited"):
                        if clean_spoken is not None:
                            existing["spoken_text"] = clean_spoken
                        existing["needs_review"] = bool(needs_review)
                    existing["updated_at"] = now
                    self._save_library()
                    note_file = self._write_note_unlocked(book)
                    return {
                        "mark": json.loads(json.dumps(existing)),
                        "created": False,
                        "note_path": self.note_vault_rel(book),
                        "note_file": str(note_file),
                    }

            mid = f"m_{hashlib.sha256(f'{book_id}:{anchor['sent_id']}:{time.time_ns()}:{os.urandom(4).hex()}'.encode()).hexdigest()[:12]}"
            mark = {
                "id": mid,
                "external_id": external_id,
                "kind": valid_kind,
                "source": source,
                "para_id": anchor["para_id"],
                "para_index": anchor["para_index"],
                "sent_id": anchor["sent_id"],
                "sent_index": anchor["sent_index"],
                "sent_ids": anchor["sent_ids"],
                "scope": anchor["scope"],
                "chapter_index": anchor["chapter_index"],
                "chapter_title": anchor["chapter_title"],
                "text": clean_text,
                "paragraph_text": anchor["paragraph_text"],
                "spoken_text": clean_spoken,
                "color": color,
                "highlight_color": highlight_color,
                "page": page if page is not None else anchor["page"],
                "ink_image": ink_image,
                "needs_review": bool(needs_review),
                "page_tags": clean_ptags,
                "created_at": now,
                "updated_at": now,
            }
            if clean_input is not None:
                mark["input"] = clean_input
            if device:
                mark["device"] = device
            marks.append(mark)
            if book.get("status") == "want_to_read":
                book["status"] = "reading"
            self._save_library()
            note_file = self._write_note_unlocked(book)
        return {"mark": mark, "created": True, "note_path": self.note_vault_rel(book), "note_file": str(note_file)}

    @staticmethod
    def _join_marks_unlocked(
        book: dict[str, Any], external_id: str, joined_ids: list[str], anchor: dict[str, Any]
    ) -> None:
        """The tablet's lines kept as separate marks become the one highlight they are.
        The first one stays, moved to the joined highlight's place in the book. A line
        the owner has added words to is never dropped."""
        ids = {external_id, *joined_ids}
        family = [m for m in book["marks"] if m.get("external_id") in ids]
        if not family:
            return
        own = lambda m: bool(m.get("user_edited") or m.get("spoken_text"))
        keep = next((m for m in family if own(m)), None) or next(
            (m for m in family if m.get("external_id") == external_id), family[0]
        )
        drop = [m for m in family if m is not keep and not own(m)]
        for m in family:
            if m is not keep and own(m):
                m["external_id"] = None  # the owner's words stay, as a mark of their own
        keep["external_id"] = external_id
        for key in ("para_id", "para_index", "sent_id", "sent_index", "sent_ids", "scope",
                    "chapter_index", "chapter_title", "paragraph_text"):
            keep[key] = anchor[key]
        same = [i for m in drop for i in (m.get("same_as") or [])]
        if same:
            keep["same_as"] = list(dict.fromkeys([*(keep.get("same_as") or []), *same]))
        gone = {id(m) for m in drop}
        book["marks"] = [m for m in book["marks"] if id(m) not in gone]

    def update_mark(
        self,
        book_id: str,
        mark_id: str,
        *,
        scope: int | None = None,
        color: str | None = None,
        spoken_text: str | None = None,
        needs_review: bool | None = None,
    ) -> dict[str, Any]:
        """Grow an existing mark (tap 2 -> +prev sentence, tap 3 -> whole paragraph),
        widen it from the note view, change its color, or edit/correct its note or transcription."""
        bmap = self.get_book_map(book_id)
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            marks = book.get("marks") or []
            target = next((m for m in marks if m["id"] == mark_id), None)
            if not target:
                raise KeyError(f"Unknown mark: {mark_id}")
            if scope is not None:
                anchor = self._resolve_anchor(
                    bmap, sent_id=target.get("sent_id"), para_id=target.get("para_id"), scope=scope
                )
                target["scope"] = anchor["scope"]
                target["sent_ids"] = anchor["sent_ids"]
                target["text"] = anchor["text"]
                target["paragraph_text"] = anchor["paragraph_text"]
            if color is not None and color in VALID_COLORS:
                target["color"] = color
            if spoken_text is not None:
                cleaned_spoken = normalize_whitespace(spoken_text)
                if target.get("kind") == "spoken" and not cleaned_spoken:
                    raise ValueError("Note text cannot be empty.")
                target["spoken_text"] = cleaned_spoken or None
                target["user_edited"] = True
                if needs_review is None:
                    target["needs_review"] = False
            if needs_review is not None:
                target["needs_review"] = bool(needs_review)
            target["updated_at"] = _utc_now()
            self._save_library()
            self._write_note_unlocked(book)
            return {"mark": json.loads(json.dumps(target)), "note_path": self.note_vault_rel(book)}

    def delete_mark(self, book_id: str, mark_id: str) -> dict[str, Any]:
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            marks = book.get("marks") or []
            before = len(marks)
            book["marks"] = [m for m in marks if m["id"] != mark_id]
            if len(book["marks"]) == before:
                raise KeyError(f"Unknown mark: {mark_id}")
            self._save_library()
            self._write_note_unlocked(book)
            return {"ok": True, "deleted": mark_id, "remaining": len(book["marks"])}

    def add_general_note(self, book_id: str, text: str, *, by: str = "agent", source: str = "agent") -> dict[str, Any]:
        clean = normalize_whitespace(text)
        if not clean:
            raise ValueError("Note text cannot be empty")
        now = _utc_now()
        nid = f"n_{hashlib.sha256(f'{book_id}:{time.time_ns()}'.encode()).hexdigest()[:10]}"
        entry = {"id": nid, "text": clean, "by": by, "source": source, "created_at": now}
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            book.setdefault("general_notes", []).append(entry)
            self._save_library()
            note_file = self._write_note_unlocked(book)
        return {"note": entry, "note_path": self.note_vault_rel(book), "note_file": str(note_file)}

    def read_book_note(self, book_id: str) -> dict[str, Any]:
        with self._lock:
            book = self._data["books"].get(book_id)
            if not book:
                raise KeyError(f"Unknown book: {book_id}")
            np = self.note_path_for(book)
            rel = self.note_vault_rel(book)
            marks = sorted(
                list(book.get("marks") or []),
                key=lambda m: (int(m.get("para_index") or 0), int(m.get("sent_index") or 0), str(m.get("created_at") or "")),
            )
            general_notes = list(book.get("general_notes") or [])
            summary = self._public_book_summary(book)
        markdown = (
            np.read_text(encoding="utf-8")
            if np.is_file()
            else _render_book_note(book, note_dir=self.config.books_dir, vault_root=self.config.vault_root)
        )
        return {
            "book": summary,
            "note_path": rel,
            "note_exists": np.is_file(),
            "markdown": markdown,
            "marks": marks,
            "general_notes": general_notes,
        }

    def add_book_bytes(self, filename: str, data: bytes, *, source: str = "upload") -> dict[str, Any]:
        """Validate and save a newly uploaded or shared EPUB/PDF into the library folder."""
        if not data:
            raise ValueError("Empty file.")
        if len(data) > self.config.max_upload_bytes:
            raise ValueError(f"File exceeds {self.config.max_upload_bytes // (1024 * 1024)} MB limit.")

        is_pdf = data[:5] == b"%PDF-"
        is_zip = data[:4] in (b"PK\x03\x04", b"PK\x05\x06")
        if not (is_pdf or is_zip):
            raise ValueError("Only EPUB and PDF files can be added to the library.")

        ext = ".pdf" if is_pdf else ".epub"
        safe_name = safe_upload_filename(filename, default_ext=ext)
        if not safe_name.lower().endswith(ext):
            safe_name = re.sub(r"\.[^.]+$", "", safe_name) + ext

        self.config.books_dir.mkdir(parents=True, exist_ok=True)
        dest = self.config.books_dir / safe_name
        # Never overwrite an existing book file in the library.
        if dest.exists():
            # If exact same content already exists, return that existing book cleanly
            if dest.stat().st_size == len(data) and hashlib.sha256(dest.read_bytes()).digest() == hashlib.sha256(data).digest():
                self.scan_library()
                bid = stable_book_id(dest.name)
                return {"book": self.get_book_summary(bid), "duplicate": True}
            stem = dest.stem
            n = 2
            while dest.exists():
                dest = self.config.books_dir / f"{stem} ({n}){ext}"
                n += 1

        tmp = dest.with_name(f".{dest.name}.tmp-{os.urandom(4).hex()}")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

        self.scan_library()
        bid = stable_book_id(dest.name)
        with self._lock:
            changed_meta = False
            if not self.config.books_dir_from_env and not self._data.get("books_folder") and self._folder_source == "default":
                self._data["books_folder"] = self._folder_rel
                self._folder_source = "setting"
                self._folder_configured = True
                changed_meta = True
            if bid in self._data["books"]:
                self._data["books"][bid]["source"] = source
                self._data["books"][bid]["status"] = "want_to_read"
                changed_meta = True
            if changed_meta:
                self._save_library()
        return {"book": self.get_book_summary(bid), "duplicate": False}

    def add_book_from_path(self, src_path: str, *, source: str = "agent") -> dict[str, Any]:
        p = Path(src_path).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {src_path}")
        if p.parent == self.config.books_dir.resolve():
            self.scan_library()
            bid = stable_book_id(p.name)
            return {"book": self.get_book_summary(bid), "duplicate": True}
        return self.add_book_bytes(p.name, p.read_bytes(), source=source)

    def search_library_and_notes(self, query: str, *, search_text: bool = False, limit: int = 20) -> dict[str, Any]:
        """Search books by metadata, notes/marks, and optionally parsed book passages."""
        q = (query or "").strip().lower()
        if not q:
            return {"books": [], "notes": [], "passages": []}
        book_hits = self.list_books(query=q)[:limit]
        note_hits: list[dict[str, Any]] = []
        with self._lock:
            for b in self._data["books"].values():
                if b.get("missing"):
                    continue
                for m in b.get("marks") or []:
                    hay = f"{m.get('text', '')} {m.get('spoken_text', '')} {m.get('paragraph_text', '')}".lower()
                    if q in hay:
                        note_hits.append({
                            "book_id": b["id"],
                            "book_title": b["title"],
                            "mark_id": m["id"],
                            "chapter_title": m.get("chapter_title"),
                            "text": m.get("text"),
                            "spoken_text": m.get("spoken_text"),
                            "source": m.get("source"),
                            "para_id": m.get("para_id"),
                            "sent_id": m.get("sent_id"),
                        })
                        if len(note_hits) >= limit:
                            break
        passage_hits: list[dict[str, Any]] = []
        if search_text:
            # Every book whose text has been read (its cached map), not only the first few
            # in list order. A map is large, so it is parsed only when its raw text holds
            # the phrase (plain-ASCII phrases only: other characters may be escaped in JSON).
            prefilter = q.isascii() and '"' not in q and "\\" not in q
            for b in self.list_books():
                mp = self.map_path(b["id"])
                if not mp.is_file():
                    continue
                try:
                    raw = mp.read_text(encoding="utf-8")
                    if prefilter and q not in raw.lower():
                        continue
                    bmap = json.loads(raw)
                except (OSError, ValueError):
                    continue
                for p in bmap.get("paragraphs") or []:
                    if q in p["text"].lower():
                        passage_hits.append({
                            "book_id": b["id"],
                            "book_title": b["title"],
                            "para_id": p["id"],
                            "chapter_index": p["chapter_index"],
                            "text": p["text"][:320],
                        })
                        if len(passage_hits) >= limit:
                            break
                if len(passage_hits) >= limit:
                    break
        return {"books": book_hits, "notes": note_hits, "passages": passage_hits}


def visual_key(para: dict[str, Any]) -> str | None:
    """Where a figure's or table's description is kept in `figure_descriptions`:
    a figure by its own id, a table by its paragraph's stable id."""
    if para.get("figure"):
        return para["figure"]["id"]
    if para.get("table") is not None:
        return f"table:{para['id']}"
    return None


def described_speech(caption: str, description: str) -> str:
    """What is said for a described visual: its caption, then the description."""
    caption = (caption or "").strip()
    if caption and not caption.endswith((".", "!", "?")):
        caption += "."
    return f"{caption} {description}".strip() if caption else description


def _apply_figure_descriptions(bmap: dict[str, Any], fig_descs: dict[str, str]) -> None:
    """Overlay persisted figure and table descriptions onto parsed paragraphs &
    speech units. A figure judged decorative keeps what the parser said."""
    from tts import DECORATIVE
    updated_para_spoken: dict[str, str] = {}
    for p in bmap.get("paragraphs") or []:
        key = visual_key(p)
        desc = fig_descs.get(key) if key else None
        if not desc or desc == DECORATIVE:
            continue
        visual = p.get("figure") or p.get("table")
        visual["description"] = desc
        spoken = described_speech(visual.get("caption") or "", desc)
        for s in p.get("sentences") or []:
            s["spoken_text"] = spoken
        updated_para_spoken[p["id"]] = spoken
    if updated_para_spoken:
        for u in bmap.get("units") or []:
            if len(u.get("para_ids") or []) == 1 and u["para_ids"][0] in updated_para_spoken:
                u["spoken_text"] = updated_para_spoken[u["para_ids"][0]]