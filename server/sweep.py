#!/usr/bin/env python3
"""Scheduled 48-hour audio cache sweep (runs even while the plugin server sleeps)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import Config
from tts import sweep_audio_dir


def main() -> int:
    cfg = Config()
    result = sweep_audio_dir(cfg.audio_dir, cfg.audio_ttl_hours)
    print(json.dumps({"event": "reading-audio-sweep", "ttl_hours": cfg.audio_ttl_hours, **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
