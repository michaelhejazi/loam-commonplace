"""Minimal fallback note transcription when the Dictation plugin is off.

When the Dictation plugin is enabled, the browser uses Dictation directly
(`/x/dictation/transcribe` and its own preferences and terms note). This route
is only the plain fallback: Google Gemini if `GEMINI_API_KEY` is present, else
OpenAI if `OPENAI_API_KEY` is present, else 503 (so the browser falls back to
its own speech recognition or hides the mic)."""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from typing import Any

from config import Config

MAX_AUDIO_BYTES = 12 * 1024 * 1024

_AUDIO_MIME_MAP = {
    "audio/webm": "audio/webm",
    "audio/ogg": "audio/ogg",
    "audio/opus": "audio/opus",
    "audio/mp4": "audio/m4a",
    "audio/m4a": "audio/m4a",
    "audio/x-m4a": "audio/m4a",
    "audio/aac": "audio/aac",
    "audio/mpeg": "audio/mpeg",
    "audio/wav": "audio/wav",
}

_OPENAI_EXT_MAP = {
    "audio/mpeg": "mp3",
    "audio/m4a": "m4a",
    "audio/opus": "ogg",
}


def transcribe_status(config: Config) -> dict[str, Any]:
    """Report whether Commonplace's own fallback server transcription has a key."""
    if config.read_key("GEMINI_API_KEY"):
        return {"available": True, "provider": "google", "model": config.transcribe_model}
    if config.read_key("OPENAI_API_KEY"):
        return {"available": True, "provider": "openai", "model": config.openai_transcribe_model}
    return {"available": False, "provider": "none"}


def _encode_multipart(fields: list[tuple[str, str]], file_field: tuple[str, str, str, bytes]) -> tuple[bytes, str]:
    boundary = f"----loam-reading-{os.urandom(12).hex()}"
    chunks: list[bytes] = []
    for name, val in fields:
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(val.encode("utf-8"))
        chunks.append(b"\r\n")
    fname, filename, content_type, data = file_field
    chunks.append(f"--{boundary}\r\n".encode("ascii"))
    chunks.append(
        f'Content-Disposition: form-data; name="{fname}"; filename="{filename}"\r\n'.encode("utf-8")
    )
    chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("ascii"))
    chunks.append(data)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _transcribe_openai(
    config: Config,
    audio_bytes: bytes,
    mime: str,
    terms: list[str],
    api_key: str,
) -> dict[str, Any]:
    ext = _OPENAI_EXT_MAP.get(mime) or mime.split("/", 1)[-1]
    fields: list[tuple[str, str]] = [("model", config.openai_transcribe_model)]
    for term in terms:
        if "<" not in term and ">" not in term:
            fields.append(("keywords[]", term))
    payload, ctype = _encode_multipart(fields, ("file", f"recording.{ext}", mime, audio_bytes))
    req = urllib.request.Request(
        f"{config.openai_url}/v1/audio/transcriptions",
        data=payload,
        method="POST",
        headers={
            "Content-Type": ctype,
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as res:
            parsed = json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status = 429 if exc.code == 429 else 502
        return {"ok": False, "status": status, "error": f"OpenAI transcription failed ({exc.code})."}
    except (urllib.error.URLError, OSError) as exc:
        return {"ok": False, "status": 502, "error": f"Transcription connection failed: {exc}"}
    except ValueError:
        return {"ok": False, "status": 502, "error": "OpenAI returned an unreadable response."}

    text = str(parsed.get("text") or "").strip()
    if not text:
        return {"ok": False, "status": 422, "error": "No words were heard in this recording."}
    return {"ok": True, "status": 200, "text": text, "model": config.openai_transcribe_model, "provider": "openai"}


def transcribe_audio(
    config: Config,
    audio_bytes: bytes,
    content_type: str,
    vocabulary: list[str] | None = None,
) -> dict[str, Any]:
    if not audio_bytes:
        return {"ok": False, "status": 400, "error": "The recording was empty."}
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        return {"ok": False, "status": 413, "error": "The recording is over 12 MB."}
    bare = (content_type or "").split(";", 1)[0].strip().lower()
    mime = _AUDIO_MIME_MAP.get(bare)
    if not mime:
        return {"ok": False, "status": 415, "error": f"Unsupported recording format: {bare or 'unknown'}."}

    terms = [t.strip() for t in (vocabulary or []) if isinstance(t, str) and 1 <= len(t.strip()) <= 80][:500]

    gkey = config.read_key("GEMINI_API_KEY")
    if not gkey:
        okey = config.read_key("OPENAI_API_KEY")
        if okey:
            return _transcribe_openai(config, audio_bytes, mime, terms, okey)
        return {
            "ok": False,
            "status": 503,
            "error": "No Google Gemini or OpenAI API key is configured for transcription.",
        }

    tcfg: dict[str, Any] = {"mode": "smart"}
    if terms:
        tcfg["custom_vocabulary"] = terms
    body = {
        "model": config.transcribe_model,
        "input": [{"type": "audio", "mime_type": mime, "data": base64.b64encode(audio_bytes).decode("ascii")}],
        "generation_config": {"transcription_config": tcfg},
    }
    req = urllib.request.Request(
        f"{config.gemini_url}/v1beta/interactions",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": gkey},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as res:
            parsed = json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status = 429 if exc.code == 429 else 502
        return {"ok": False, "status": status, "error": f"Transcription failed ({exc.code})."}
    except (urllib.error.URLError, OSError) as exc:
        return {"ok": False, "status": 502, "error": f"Transcription connection failed: {exc}"}
    except ValueError:
        return {"ok": False, "status": 502, "error": "Transcription returned an unreadable response."}

    parts = []
    for step in parsed.get("steps") or []:
        if step.get("type") != "model_output":
            continue
        for item in step.get("content") or []:
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
    text = "\n".join(parts).strip()
    if not text:
        return {"ok": False, "status": 422, "error": "No words were heard in this recording."}
    return {"ok": True, "status": 200, "text": text, "model": config.transcribe_model, "provider": "google"}
