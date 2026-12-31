# Commonplace

<!-- loam:hero -->
**Listen to your book library on walks, mark sentences from the lock screen, and collect spoken notes in one vault note per book.**
<!-- /loam:hero -->

An independent book-reading and walking-audio app for [Loam](https://github.com/loamhq/loam) (plugin id `reading`). Point it at any folder of `.epub` or `.pdf` files in your vault, listen with natural on-demand narration using your own API key, tap from your phone or earbuds to mark the exact sentence you just heard, record anchored spoken notes, and keep everything together in a single readable Markdown note beside each book.

<!-- loam:gallery -->
![The library, with the books you are reading up top](assets/shots/commonplace-library-light.webp)
*Pick up any book where you left off. Your books stay in your vault, untouched.*

![The library and the player on a phone](assets/shots/commonplace-phone-light.webp)
*Made for walks: the player on your phone, with Mark and Note under your thumb.*

![The player on a desktop, with the table of contents](assets/shots/commonplace-listen-light.webp)
*Listen with the text beside you. With the reMarkable plugin, it knows where you stopped on the tablet.*

![The finished shelf](assets/shots/commonplace-shelf-light.webp)
*Your shelf, by reading, want to read and finished.*

![The library in dark mode](assets/shots/commonplace-library-dark.webp)
*Dark mode follows Loam.*
<!-- /loam:gallery -->

## Who it is for

Readers who already keep `.epub` and `.pdf` files in their vault and want to turn walks and commutes into active reading — without locking highlights inside a proprietary app or splitting audio notes away from text notes.

## What you can do

- **Use any vault folder.** Defaults to `Books` on a fresh vault (never auto-created until you upload a book or pick it). Switch folders anytime in Settings without moving, renaming, or modifying any book file.
- **Listen on walks.** Per-paragraph narration generated on demand with a 2-minute-behind / 10-minute-ahead buffer, exact sentence-by-sentence skipping (`⏮` / `⏭`), playback speed control, a built-in **Voice** picker with live book-passage samples, and automatic short descriptions for argument-carrying figures.
- **Drive mode.** One tap on the car in the top bar turns Listen into a remote: no text, a Mark button the size of half the screen that shows the sentence it will save, and a big Note: tap it and speak (the book pauses), then tap **End note** to save it and keep listening. Tap the car again for the normal player, with the text and two tall Mark and Note buttons. Each device remembers its own choice.
- **Jump to any section.** The card at the top shows where you are; **Jump to** lists every chapter with its length and the sections inside it. Picking one shows its first sentence and asks before moving, and for ten seconds after a jump you can go **Back to where you were**.
- **Mark from the lock screen or earbuds.** Press **Next track** on headphones or the lock screen to mark the sentence you just heard (with a subtle chime and a generous Undo window). Tap **Mark** repeatedly to grow the selection: `●○○` sentence → `●●○` add sentence before → `●●●` whole paragraph.
- **Spoken or typed notes anchored to sentences.** Hold **Note** to speak a thought anchored directly under the playing sentence, or tap to type. Automatically uses Loam's optional Dictation plugin when enabled, or falls back to your saved API key, browser speech recognition, or typing.
- **Read in text view.** Follow along with full typography (`Newsreader`), jump chapters via a lazily cached table of contents, inspect marks in context, and widen highlights later.
- **One vault Markdown note per book.** Every mark and note writes to `<Title> — notes.md` right beside the book, folded next to its full paragraph context so every highlight stays durable and searchable in plain Markdown.
- **Share target on mobile.** Install Loam as a PWA and share `.epub` or `.pdf` files straight into Commonplace.

## Install from a link

In **Settings › Plugins › Install from a link**, paste this repository's tagged release URL:

```text
https://github.com/michaelhejazi/loam-commonplace
```

Turn the plugin on and open **Commonplace** from Loam's Apps menu.

## Keys

Browsing your library, reading in text view, highlighting passages, typing notes, and using the agent tools all work **with no API key**.

**Listening needs a Google Gemini or OpenAI key** of your own, saved in **Settings › Connections › API keys**; Google is used when both are saved. Narration is billed to that key by the provider. Commonplace keeps the bill small by design:

- Audio is made **on demand**, only for the paragraphs you play and about ten minutes ahead of where you are. Chapters you never reach are never sent.
- Each paragraph's audio is **cached on your server for 48 hours** after you last play it, so going back over a passage costs nothing.
- Figure descriptions are made once per figure and kept.

The same key transcribes spoken notes when the Dictation plugin is not installed.

## What leaves your server (every contacted host)

Every outbound host matches `touches.network` in [PLUGIN.md](PLUGIN.md):

- **`generativelanguage.googleapis.com`** *(optional)* — Receives individual book paragraphs when generating narration, figure images once when generating a short description, and short audio clips when transcribing spoken notes (if Dictation is off).
- **`api.openai.com`** *(optional)* — Fallback for paragraph narration and spoken-note transcription only when no Google Gemini key is configured.
- *Browser speech services (client-side only):* If neither Dictation nor an API key is configured and you press the microphone button, your browser's built-in `SpeechRecognition` API may contact its vendor service.

No full book file is ever uploaded to any TTS provider; only the paragraphs you listen to are sent.

## Optional integrations

Commonplace works completely standalone and shows zero extra UI when optional plugins are absent:

- **Dictation plugin:** Used automatically for spoken notes (respecting your preferred microphone, polish level, and vault vocabulary terms).
- **reMarkable plugin (`remarkable.sync` v2):** When the standalone **reMarkable** plugin is installed and paired, Commonplace discovers it over loopback via Loam's token-free `LOAM_PLUGIN_SERVICES_URL` endpoint (`GET /v1/plugin-services` on the plugin gateway, without reading any broker token) and gives each of your tablets its own row on the book sheet, with **Send** and **Remove**. A book can be on one tablet or several; each gets pages set for its own screen. Reading places stay in sync, and tablet highlights, handwritten notes, inserted pages, and page tags merge directly into the same `<Title> — notes.md` (phone marks in rust, tablet marks in green) with idempotent deduplication. When reMarkable is not installed — or on an older Loam without token-free service discovery — all tablet controls stay hidden with zero errors.

## System dependencies

- **`uv` (Python environment):** Loam creates `.venv` automatically from `pyproject.toml` and `uv.lock` (`uv sync --frozen --no-dev`). Includes `pymupdf`, `beautifulsoup4`, `lxml`, and `pillow`.
- **`ffmpeg` (for audio narration):** Encodes 24 kHz PCM narration into loudness-normalized 64 kbps MP3 clips. Preinstalled on hosted Loam servers; on self-hosted Debian/Ubuntu install with `sudo apt install ffmpeg`.
- **`tesseract` (optional, for scanned PDFs only):** Text-based PDFs and all EPUBs work without `tesseract`. If you add an image-only scanned PDF and `tesseract` is not installed (`sudo apt install tesseract-ocr`), Commonplace degrades cleanly without crashing or failing install and reports OCR status in `/api/status`.

## Audio cache cleanup

Cached MP3 segments live in private local storage (`$LOAM_PLUGIN_PRIVATE/audio/`) and are swept automatically **48 hours after last play** both in-process and by a 6-hourly timer (`server/sweep.py`).

## Agent tools (`reading_*`)

Available on both `persona` and `engineer` lanes (`tools/reading_mcp.py`):

| Tool | Purpose |
| --- | --- |
| `reading_list` | List books in your configured library folder (filterable by `reading`, `want_to_read`, `finished`, or `all`) |
| `reading_search` | Search across titles, authors, and notes |
| `reading_book` | Inspect a book's metadata, status, reading progress, chapters, and mark counts |
| `reading_read` | Read a chapter or paragraph slice from an EPUB or PDF |
| `reading_read_note` | Read the full `<Title> — notes.md` Markdown note for a book |
| `reading_add_note` | Append an anchored or general note to a book's note |
| `reading_set_status` | Change a book's status (`want_to_read`, `reading`, `finished`) |
| `reading_add_book` | Copy or register an EPUB/PDF into the configured library folder |

Commonplace also advertises the generic loopback service `reading.library` v1 at `/service` (read-only book listing and rescanning for companion importers).

## Running tests

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
node --test tests/test_buffer_and_mark.mjs tests/test_note_voice.mjs
```

## Made by

Michael Hejazi. Under the MIT license ([LICENSE](LICENSE)).
