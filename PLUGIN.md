---
id: reading
name: Commonplace
version: 1.3.1
author: Michael Hejazi
api: 0
kind: [app]
description: "Listen to your book library on walks, mark sentences from the lock screen, and collect spoken notes in one vault note per book."
icon: assets/icon.svg
screenshots:
  - src: assets/shots/commonplace-library-light.webp
    src_dark: assets/shots/commonplace-library-dark.webp
    caption: Pick up any book where you left off
  - src: assets/shots/commonplace-phone-light.webp
    src_dark: assets/shots/commonplace-phone-dark.webp
    caption: Made for walks, on your phone
  - src: assets/shots/commonplace-listen-light.webp
    src_dark: assets/shots/commonplace-listen-dark.webp
    caption: Listen with the text beside you, and mark the sentence you just heard
  - src: assets/shots/commonplace-shelf-light.webp
    src_dark: assets/shots/commonplace-shelf-dark.webp
    caption: Your shelf, by reading, want to read and finished
places: [apps.icon]
overrides: []
keys:
  - provider: google
    optional: true
    why: Voices book paragraphs on demand, writes one-line figure descriptions, and transcribes spoken notes if Dictation is off
  - provider: openai
    optional: true
    why: Voices book paragraphs and transcribes spoken notes when no Google Gemini key is configured
server:
  run: .venv/bin/python server/main.py
touches:
  network:
    - host: generativelanguage.googleapis.com
      why: Voices book paragraphs on demand with Google Gemini, describes argument-carrying figures once, and transcribes spoken notes if Dictation is off
    - host: api.openai.com
      why: Fallback voice synthesis and note transcription when no Google Gemini key is configured
  record: none
  memory: none
  server: true
contributes:
  plugin.service:
    - interface: reading.library
      version: 1
      mount: /service
  schedule.kind:
    - name: audio-sweep
      calendar: "*-*-* 00/6:15:00 UTC"
      run: python3 server/sweep.py
  agent.tool:
    - name: reading
      run: python3 tools/reading_mcp.py
      lanes: [persona, engineer]
  agent.prompt:
    - lanes: [persona, engineer]
      file: prompt.md
  web.share_target:
    - label: Commonplace
      description: Add an EPUB or PDF to your reading library
      endpoint: /api/books/upload?source=share
      field: file
      accept:
        - application/epub+zip
        - application/pdf
        - .epub
        - .pdf
      redirect: /?added={book.id}
      error_redirect: /?share_error={error}
  web.shortcut:
    - id: continue
      name: Continue reading
      short_name: Continue
      description: Open your current book where you left off
      icon: assets/shortcut-continue.svg
---

Listen to your EPUB and PDF library on walks, mark sentences from your phone or earbuds, record spoken notes anchored to the sentence that was playing, and keep every highlight and note in one vault note per book.

## What you can do

- **Browse your library** in any vault folder you choose (defaults to `Books`, or your existing folder) with covers, status (*Want to read*, *Reading*, *Finished*), lazy cached table of contents, reading progress, and search. Your book files are never renamed, moved, or rewritten.
- **Listen on walks** with natural per-paragraph audio generated on demand using your own Google (Gemini) or OpenAI API key (billed per book to your key), a built-in Voice picker with live book-passage samples, exact sentence-by-sentence skipping (`⏮`/`⏭`), a 2-minute-behind / 10-minute-ahead buffer, and lock-screen / earbud controls where **Next track** marks the sentence you just heard.
- **Mark and speak** with tap-to-grow marks (one tap = sentence, two = + sentence before, three = whole paragraph) and **Note** (hold to speak, tap to write) to anchor spoken or typed notes to the current sentence. Uses Loam's Dictation plugin when enabled, or falls back to your API key, browser speech recognition, or typing.
- **Read in text view and review notes** beside each book as `<Title> — notes.md`, with every mark folded beside its full paragraph so it can be widened later.

---

## Technical details

- **Library & notes:** Scans your chosen vault folder without modifying existing `.epub` or `.pdf` files; switching folders rescans without moving, renaming, or deleting anything. Book index, library folder setting, statuses, positions, marks, and cached figure descriptions live in Loam's plugin data folder (`$LOAM_VAULT_DATA_DIR/library.json`); each book's human-readable note is synced beside the book as `<Title> — notes.md`.
- **Audio & cleanup:** Commonplace keeps its own narration voice setting (default `Aoede`, chosen in the app with live book-passage samples and persisted in `library.json`). Paragraph audio is synthesized on demand with Gemini TTS (or OpenAI fallback), aligned locally on 24 kHz PCM into exact sentence start/end timestamps, encoded to 64 kbps loudnorm MP3 via `ffmpeg`, and swept 48 hours after last play (both in-process and via the 6-hourly `audio-sweep` timer).
- **PDF & OCR:** Cleans running heads, page numbers, and broken hyphens via PyMuPDF bounding boxes, and runs local `tesseract` OCR on scanned pages when `tesseract` is installed on the host (degrading cleanly without error when absent).
- **Agents & optional tablet sync:** Exposes lightweight stdlib MCP tools (`reading_list`, `reading_search`, `reading_book`, `reading_read`, `reading_read_note`, `reading_add_note`, `reading_set_status`, `reading_add_book`) on persona and engineer lanes, offers the generic loopback `reading.library` v1 service at `/service`, and acts as an optional client of `remarkable.sync` v2 when the standalone reMarkable plugin is installed (one row per tablet on each book, or no tablet UI at all when it is absent). Caches lightweight table-of-contents metadata in `private/reading/tocs/` so book sheets open immediately.
