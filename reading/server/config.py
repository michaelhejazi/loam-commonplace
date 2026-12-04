"""Reading plugin configuration and environment paths."""
from __future__ import annotations

import os
import re
from pathlib import Path

DEFAULT_BOOKS_FOLDER = "Books"
LEGACY_BOOKS_FOLDER = "30_LIBRARY/Books"
_RESERVED_TOP_DIRS = frozenset({".git", "Conversations", "15_CONVERSATIONS"})
_RESERVED_PREFIXES = ("System/Loam", "99_SYSTEM/Loam")


def normalize_vault_folder(raw: str, vault_root: Path) -> tuple[str, Path]:
    """Validate and normalize a vault-relative folder path for the reading library.

    Returns `(normalized_posix_rel, absolute_path)` inside `vault_root`, or raises
    `ValueError` with a plain owner-facing message.
    """
    if not isinstance(raw, str):
        raise ValueError("Enter a folder path inside your vault (for example, Books).")
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned:
        raise ValueError("Enter a folder path inside your vault (for example, Books).")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Folder path contains unsupported control characters.")
    if cleaned.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", cleaned):
        raise ValueError("Choose a folder inside your vault (for example, Books or Library/Books).")
    parts = [seg.strip() for seg in cleaned.split("/") if seg != ""]
    if not parts:
        raise ValueError("Choose a subfolder inside your vault (for example, Books).")
    for seg in parts:
        if seg in (".", ".."):
            raise ValueError("Folder path cannot contain '.' or '..'.")
        if seg == ".git":
            raise ValueError("That system folder cannot be used as your library folder.")
    norm = "/".join(parts)
    if parts[0] in _RESERVED_TOP_DIRS or any(
        norm.lower() == p.lower() or norm.lower().startswith(p.lower() + "/")
        for p in _RESERVED_PREFIXES
    ):
        raise ValueError("That system folder cannot be used as your library folder.")

    root_resolved = vault_root.resolve()
    target = vault_root / Path(*parts)
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise ValueError(f"Could not inspect that folder: {exc}") from None
    if resolved == root_resolved or not resolved.is_relative_to(root_resolved):
        raise ValueError("Choose a subfolder inside your vault.")
    return norm, target


def _vault_root() -> Path:
    env = os.environ.get("LOAM_VAULT", "").strip()
    if env:
        return Path(env)
    vdata = os.environ.get("LOAM_VAULT_DATA_DIR", "").strip()
    if vdata:
        # <vault>/99_SYSTEM/Loam/data/reading -> go up 4 levels
        p = Path(vdata).resolve()
        if len(p.parents) >= 4:
            return p.parents[3]
    return Path.home() / "vault"


def _private_dir() -> Path:
    env = os.environ.get("LOAM_PLUGIN_PRIVATE", "").strip()
    if env:
        return Path(env)
    return Path.home() / ".local" / "state" / "loam" / "plugins" / "private" / "reading"


def _vault_data_dir() -> Path:
    env = os.environ.get("LOAM_VAULT_DATA_DIR", "").strip()
    if env:
        return Path(env)
    return _vault_root() / "99_SYSTEM" / "Loam" / "data" / "reading"


def _plugin_data_dir() -> Path:
    env = os.environ.get("LOAM_PLUGIN_DATA", "").strip()
    if env:
        return Path(env)
    return Path.home() / "plugins" / "_data" / "reading"


class Config:
    def __init__(self) -> None:
        self.plugin_dir = Path(os.environ.get("LOAM_PLUGIN_DIR") or Path(__file__).resolve().parents[1])
        self.vault_root = _vault_root()
        env_books = os.environ.get("READING_BOOKS_DIR", "").strip()
        self.books_dir_from_env = bool(env_books)
        if env_books:
            self.books_dir = Path(env_books)
        elif (self.vault_root / LEGACY_BOOKS_FOLDER).is_dir():
            self.books_dir = self.vault_root / LEGACY_BOOKS_FOLDER
        else:
            self.books_dir = self.vault_root / DEFAULT_BOOKS_FOLDER
        self.vault_data_dir = _vault_data_dir()
        self.plugin_data_dir = _plugin_data_dir()
        self.private_dir = _private_dir()
        self.keys_file = Path(os.environ.get("LOAM_PLUGIN_KEYS") or (self.private_dir / "keys.env"))
        self.audio_dir = Path(os.environ.get("READING_AUDIO_DIR") or (self.private_dir / "audio"))
        self.maps_dir = Path(os.environ.get("READING_MAPS_DIR") or (self.private_dir / "maps"))
        self.tocs_dir = Path(os.environ.get("READING_TOCS_DIR") or (self.private_dir / "tocs"))
        self.covers_dir = Path(os.environ.get("READING_COVERS_DIR") or (self.private_dir / "covers"))
        self.figures_dir = Path(os.environ.get("READING_FIGURES_DIR") or (self.private_dir / "figures"))
        self.library_path = self.vault_data_dir / "library.json"

        self.port = int(os.environ.get("PORT") or os.environ.get("LOAM_PLUGIN_PORT") or "0")
        self.base_path = (os.environ.get("LOAM_PLUGIN_BASE") or "/x/reading/").rstrip("/") + "/"
        self.gemini_url = (os.environ.get("GEMINI_API_URL") or "https://generativelanguage.googleapis.com").rstrip("/")
        self.openai_url = (os.environ.get("OPENAI_API_URL") or "https://api.openai.com").rstrip("/")
        self.tts_model = (os.environ.get("READING_TTS_MODEL") or os.environ.get("SPEECH_TTS_MODEL") or "gemini-3.8-flash-tts").strip()
        self.tts_model_named = bool((os.environ.get("READING_TTS_MODEL") or os.environ.get("SPEECH_TTS_MODEL") or "").strip())
        self.text_model = (os.environ.get("READING_TEXT_MODEL") or "gemini-flash-latest").strip()
        self.transcribe_model = (os.environ.get("READING_TRANSCRIBE_MODEL") or "gemini-3.5-transcribe").strip()
        self.openai_transcribe_model = (os.environ.get("READING_OPENAI_TRANSCRIBE_MODEL") or "gpt-transcribe").strip()
        self.ffmpeg_bin = (os.environ.get("READING_FFMPEG") or "ffmpeg").strip()
        self.tesseract_bin = (os.environ.get("READING_TESSERACT") or "tesseract").strip()
        self.audio_ttl_hours = float(os.environ.get("READING_AUDIO_TTL_HOURS") or "48")
        self.default_voice = (os.environ.get("READING_DEFAULT_VOICE") or "Aoede").strip()
        self.default_style = (os.environ.get("READING_DEFAULT_STYLE") or "warm, natural and unhurried").strip()
        self.fallback_samples_dir = Path(
            os.environ.get("READING_FALLBACK_SAMPLES_DIR")
            or (self.plugin_dir / "assets" / "samples")
        )
        self.max_upload_bytes = int(os.environ.get("READING_MAX_UPLOAD_BYTES") or str(100 * 1024 * 1024))

    def ensure_dirs(self) -> None:
        for d in (
            self.vault_data_dir,
            self.private_dir,
            self.audio_dir,
            self.maps_dir,
            self.tocs_dir,
            self.covers_dir,
            self.figures_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    def read_key(self, name: str) -> str:
        """Read a declared provider key fresh from LOAM_PLUGIN_KEYS."""
        env_val = os.environ.get(f"READING_OVERRIDE_{name}", "").strip()
        if env_val:
            return env_val
        try:
            text = self.keys_file.read_text(encoding="utf-8")
        except OSError:
            return ""
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == name:
                return v.strip().strip('"').strip("'")
        return ""
