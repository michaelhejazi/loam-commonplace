#!/usr/bin/env python3
"""Unit and integration tests for the personal Reading plugin.

Covers all required happy paths and fallback paths:
- EPUB parsing with figures, captions, tables, one-line dialogue joining, 400-word splitting
- PDF with running heads, page numbers, broken hyphens, cross-page paragraphs
- Scanned image-only PDF recovered via local Tesseract OCR
- Stable para_id / sent_id across restarts
- Local PCM pause-DP sentence alignment
- 48-hour last-play audio sweep (touch on play survives; >48h deleted)
- Marks (1/2/3-tap grow, Undo, highlight colors recorded only), spoken notes, book-order vault note
- Part 2 loopback `reading.library` v1 service (and 403 refusal on browser headers)
- Book upload / share handler (never renames/rewrites existing files)
- Stdlib stdio MCP tool server round-trip
"""
from __future__ import annotations

import array
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_DIR / "server"))

from aligner import align_sentences
from config import Config
from epub_parser import parse_epub
from main import create_app
from pdf_parser import parse_pdf
from store import LibraryStore
from text_utils import (
    clean_author_display,
    clean_title_and_subtitle,
    rejoin_broken_hyphens,
    split_sentences,
    stable_book_id,
)
from tts import SpeechEngine, sweep_audio_dir
from units import build_speech_units


def _make_png_bytes(width: int = 320, height: int = 240, text: str = "") -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    if text:
        font = None
        for fpath in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        ):
            if os.path.isfile(fpath):
                font = ImageFont.truetype(fpath, 34)
                break
        if font is None:
            font = ImageFont.load_default(size=34)
        y = 60
        for line in text.splitlines():
            draw.text((70, y), line, fill=(10, 10, 10), font=font)
            y += 56
    else:
        draw.rectangle([20, 20, width - 20, height - 20], outline=(184, 87, 47), width=4)
        draw.line([40, height - 40, width - 40, 40], fill=(47, 107, 95), width=4)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_sample_epub(dest: Path) -> None:
    """Create a rich test EPUB with figures, a table, one-line dialogue, and a 400-word paragraph."""
    long_sents = [
        f"Sentence number {i} explores how organizations adapt their core processes when customers hire products for unexpected progress in everyday life."
        for i in range(1, 21)
    ]
    long_400_para = " ".join(long_sents)  # ~400 words!
    fig_png = _make_png_bytes(360, 220)
    cover_png = _make_png_bytes(300, 440)

    xhtml_ch1 = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Chapter 1</title></head>
<body>
<h1>Chapter 1: Dialogue and Theory</h1>
<p>“Did you bring the notebook?” she asked.</p>
<p>“Right here in my coat.”</p>
<p>“Good, because we have miles to walk.”</p>
<p>“Then let us start.”</p>
<p>The customer had a reason to come in that morning, and it had little to do with the product itself. What they wanted was progress in a particular circumstance, and the product was only what they hired to get it. Seen this way, the competition looks entirely different.</p>
<figure>
  <img src="images/diagram.png" alt="Jobs to Be Done matrix" />
  <figcaption>Figure 1.1: The Jobs to Be Done forces diagram.</figcaption>
</figure>
<table>
  <thead><tr><th>Dimension</th><th>Old view</th><th>Jobs view</th></tr></thead>
  <tbody>
    <tr><td>Focus</td><td>Demographics</td><td>Circumstance</td></tr>
    <tr><td>Rivals</td><td>Category peers</td><td>Anything hired instead</td></tr>
  </tbody>
</table>
</body>
</html>"""

    xhtml_ch2 = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Chapter 2</title></head>
<body>
<h1>Chapter 2: The Long Argument</h1>
<p>{long_400_para}</p>
</body>
</html>"""

    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Test Jobs Book: A Walking Reader Fixture</dc:title>
    <dc:creator>Clayton M. Christensen</dc:creator>
    <dc:language>en</dc:language>
    <meta name="cover" content="cov"/>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="cov" href="images/cover.png" media-type="image/png" properties="cover-image"/>
    <item id="diag" href="images/diagram.png" media-type="image/png"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="ch1"/>
    <itemref idref="ch2"/>
  </spine>
</package>"""

    ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="np1" playOrder="1"><navLabel><text>Chapter 1: Dialogue and Theory</text></navLabel><content src="ch1.xhtml"/></navPoint>
    <navPoint id="np2" playOrder="2"><navLabel><text>Chapter 2: The Long Argument</text></navLabel><content src="ch2.xhtml"/></navPoint>
  </navMap>
</ncx>"""

    container = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/toc.ncx", ncx)
        zf.writestr("OEBPS/ch1.xhtml", xhtml_ch1)
        zf.writestr("OEBPS/ch2.xhtml", xhtml_ch2)
        zf.writestr("OEBPS/images/diagram.png", fig_png)
        zf.writestr("OEBPS/images/cover.png", cover_png)


def _make_running_head_pdf(dest: Path) -> None:
    """Create a 5-page PDF with repeating running heads, page numbers, broken hyphens, and a cross-page paragraph."""
    import pymupdf

    doc = pymupdf.open()
    doc.set_metadata({"title": "Running Heads Treatise", "author": "Ada Lovelace"})
    pages_body = [
        ("Chapter 1: Foundations", "Algorithms transform raw obser-\nvations into structured understanding across every domain of inquiry."),
        ("", "This sentence continues a thoughtful investiga-\ntion that deliberately crosses onto the next page without"),
        ("", "stopping at the page margin. Once joined, listeners hear one seamless paragraph."),
        ("", "Careful typography includes running headers and page numbers that must never be spoken aloud."),
        ("", "Figure 2.1: Signal flow across pages.\n\nFinally, clean text extraction yields accurate sentence anchors."),
    ]
    for idx, (heading, body) in enumerate(pages_body, start=1):
        page = doc.new_page(width=595, height=842)
        # Running header at very top (< 11% height)
        page.insert_text((72, 42), "RUNNING HEADS TREATISE", fontsize=9)
        y = 140
        if heading:
            page.insert_text((72, y), heading, fontsize=16)
            y += 38
        page.insert_textbox(pymupdf.Rect(72, y, 520, 680), body, fontsize=11)
        # Page number in footer (> 89% height)
        page.insert_text((290, 805), str(idx), fontsize=9)
    doc.save(dest)
    doc.close()


def _make_scanned_pdf(dest: Path) -> None:
    """Create a genuine image-only scanned PDF with ZERO selectable text layer."""
    import pymupdf

    png = _make_png_bytes(
        1400, 1800,
        text=(
            "SCANNED ARCHIVE HEADER\n\n\n"
            "The quiet walker learns more by listening\n"
            "carefully to each paragraph than by rushing\n"
            "through twenty pages at a desk.\n\n"
            "Every clear thought deserves a single place\n"
            "in the notebook.\n"
        ),
    )
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=png)
    doc.save(dest)
    doc.close()


def _fake_pcm_for_sentences(text: str, rate: int = 24000) -> tuple[bytes, int]:
    """Generate synthetic 24 kHz 16-bit mono PCM with clear 400 ms pauses between sentences."""
    sents = split_sentences(text.replace("\n\n", " "))
    samples = array.array("h")
    lead = int(0.08 * rate)
    samples.extend([0] * lead)
    for idx, s in enumerate(sents):
        dur_s = max(0.8, min(3.5, len(s.split()) * 0.14))
        n = int(dur_s * rate)
        for i in range(n):
            v = int(8000 * math.sin(2.0 * math.pi * (220 + idx * 40) * i / rate))
            samples.append(v)
        if idx < len(sents) - 1:
            samples.extend([0] * int(0.45 * rate))
    samples.extend([0] * int(0.08 * rate))
    return samples.tobytes(), rate


class ReadingPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="reading-test-"))
        self.vault = self.tmp / "vault"
        self.books_dir = self.vault / "30_LIBRARY" / "Books"
        self.books_dir.mkdir(parents=True)
        os.environ["LOAM_VAULT"] = str(self.vault)
        os.environ["LOAM_VAULT_DATA_DIR"] = str(self.vault / "99_SYSTEM" / "Loam" / "data" / "reading")
        os.environ["LOAM_PLUGIN_PRIVATE"] = str(self.tmp / "private")
        os.environ["LOAM_PLUGIN_DATA"] = str(self.tmp / "data")
        os.environ["PORT"] = "0"

        self.epub_path = self.books_dir / "Test Jobs Book.epub"
        _make_sample_epub(self.epub_path)
        self.pdf_rh_path = self.books_dir / "Running Heads Treatise.pdf"
        _make_running_head_pdf(self.pdf_rh_path)
        self.pdf_scan_path = self.books_dir / "Scanned Archive.pdf"
        _make_scanned_pdf(self.pdf_scan_path)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sentence_splitter_and_hyphens(self) -> None:
        s = split_sentences('Dr. Clayton M. Christensen wrote in the U.S. about 3.14 metrics. "Really?" she asked. Yes!')
        self.assertEqual(len(s), 3)
        self.assertIn("Dr. Clayton M. Christensen", s[0])
        self.assertEqual(s[1], '"Really?" she asked.')
        self.assertEqual(s[2], "Yes!")

        joined = rejoin_broken_hyphens(["obser-", "vations and self-", "driving cars"])
        self.assertEqual(joined, "observations and self-driving cars")

    def test_epub_dialogue_joining_400_word_split_and_figures(self) -> None:
        bid = stable_book_id(self.epub_path.name)
        fig_dir = self.tmp / "private" / "figures"
        parsed = parse_epub(self.epub_path, bid, figures_dir=fig_dir)
        # Parse a second time to verify stable IDs survive restarts
        parsed2 = parse_epub(self.epub_path, bid, figures_dir=fig_dir)
        self.assertEqual([p["id"] for p in parsed["paragraphs"]], [p["id"] for p in parsed2["paragraphs"]])
        self.assertEqual([u["id"] for u in parsed["units"]], [u["id"] for u in parsed2["units"]])

        # 1. One-line dialogue paragraphs joined into one natural unit while preserving individual para_ids!
        joined_units = [u for u in parsed["units"] if u["kind"] == "joined_short"]
        self.assertTrue(joined_units, "Expected consecutive one-line dialogue paragraphs to be joined")
        self.assertGreaterEqual(len(joined_units[0]["para_ids"]), 3)
        self.assertEqual(len(joined_units[0]["sentence_ids"]), len(joined_units[0]["para_ids"]))

        # 2. 400-word paragraph split at sentence breaks into balanced sub-units pointing to SAME para_id!
        split_units = [u for u in parsed["units"] if u["kind"] == "split_paragraph"]
        self.assertGreaterEqual(len(split_units), 2, "Expected 400-word paragraph to split into >= 2 units")
        parent_pids = {u["para_ids"][0] for u in split_units}
        self.assertEqual(len(parent_pids), 1, "All split chunks must anchor back to the same logical para_id")
        for u in split_units:
            self.assertLessEqual(u["words"], 190)

        # 3. Book with figure + caption + table
        figs = [p for p in parsed["paragraphs"] if p["kind"] == "figure"]
        self.assertEqual(len(figs), 1)
        self.assertIn("Figure 1.1: The Jobs to Be Done forces diagram.", figs[0]["text"])
        self.assertTrue(figs[0]["figure"]["carries_argument"])
        self.assertTrue((fig_dir / figs[0]["figure"]["image_path"]).is_file())

        tables = [p for p in parsed["paragraphs"] if p["kind"] == "table"]
        self.assertEqual(len(tables), 1)
        self.assertIn("two rows, skipped", tables[0]["sentences"][0]["spoken_text"])

    def test_pdf_running_heads_and_broken_hyphens(self) -> None:
        bid = stable_book_id(self.pdf_rh_path.name)
        parsed = parse_pdf(self.pdf_rh_path, bid)
        all_text = "\n".join(p["text"] for p in parsed["paragraphs"])
        # Running heads stripped!
        self.assertIn("running heads treatise", parsed["stripped_headers"])
        self.assertNotIn("RUNNING HEADS TREATISE", all_text)
        # Broken hyphens healed!
        self.assertIn("observations", all_text)
        self.assertIn("investigation", all_text)
        # Cross-page paragraph rejoined!
        self.assertIn("without stopping at the page margin", all_text)
        # Standalone page numbers stripped
        self.assertFalse(any(p["text"].strip() in {"1", "2", "3", "4", "5"} for p in parsed["paragraphs"]))

    def test_scanned_pdf_ocr(self) -> None:
        bid = stable_book_id(self.pdf_scan_path.name)
        parsed = parse_pdf(self.pdf_scan_path, bid)
        self.assertEqual(parsed["ocr_pages"], [1], "Image-only scanned PDF must invoke local Tesseract OCR")
        joined = " ".join(p["text"] for p in parsed["paragraphs"]).lower()
        self.assertIn("quiet walker", joined)
        self.assertIn("listening", joined)
        self.assertIn("notebook", joined)

    def test_pcm_alignment_and_48h_sweep_and_figure_description_cached(self) -> None:
        cfg = Config()
        desc_calls = []

        def fake_desc(inst, prompt, img_bytes):
            desc_calls.append((prompt, bool(img_bytes)))
            return "A four-forces diagram balancing push and pull against anxiety and habit."

        speech = SpeechEngine(
            cfg,
            synthesize_fn=lambda text, voice, style: _fake_pcm_for_sentences(text),
            describe_fn=fake_desc,
        )
        store = LibraryStore(cfg)
        srv, _ctx = create_app(cfg, store=store, speech=speech)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            bid = stable_book_id(self.epub_path.name)

            # Find the 3-sentence paragraph unit & the figure unit
            units = json.loads(urllib.request.urlopen(f"{base}/api/books/{bid}/units?from=0&count=50").read())["units"]
            para_unit = next(u for u in units if len(u["sentences"]) == 3 and "progress" in u["spoken_text"])
            fig_unit = next(u for u in units if u["kind"] == "figure")

            # Voice paragraph on demand & verify exact sentence start_s > previous end_s
            req = urllib.request.Request(
                f"{base}/api/books/{bid}/units/{para_unit['id']}/audio",
                data=json.dumps({"voice": "Aoede"}).encode(),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            meta = json.loads(urllib.request.urlopen(req).read())
            self.assertEqual(len(meta["sentences"]), 3)
            self.assertEqual(meta["sentences"][0]["start_s"], 0.0)
            self.assertGreater(meta["sentences"][1]["start_s"], meta["sentences"][0]["end_s"])
            self.assertGreater(meta["sentences"][2]["start_s"], meta["sentences"][1]["end_s"])

            # Voice figure unit twice: Gemini description must be generated ONCE and persisted!
            for _ in range(2):
                freq = urllib.request.Request(
                    f"{base}/api/books/{bid}/units/{fig_unit['id']}/audio",
                    data=json.dumps({"voice": "Aoede"}).encode(),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                fmeta = json.loads(urllib.request.urlopen(freq).read())
                self.assertEqual(len(fmeta["sentences"]), 1)
            self.assertEqual(len(desc_calls), 1, "Figure description must be generated once and kept")
            self.assertTrue(desc_calls[0][1], "Figure PNG image bytes must be passed to visual describer")

            # 48-hour sweep test:
            # Make para audio appear 49 hours old, keep figure audio fresh by playing it now
            old_take = meta["take_id"]
            fresh_take = fmeta["take_id"]
            old_mp3 = cfg.audio_dir / f"{old_take}.mp3"
            old_json = cfg.audio_dir / f"{old_take}.json"
            past = time.time() - 49 * 3600
            os.utime(old_mp3, (past, past))
            os.utime(old_json, (past, past))

            # Playing fresh_take bumps its mtime to now
            r = urllib.request.urlopen(f"{base}/api/audio/{fresh_take}.mp3")
            self.assertEqual(r.status, 200)
            self.assertGreater(len(r.read()), 500)

            sw = sweep_audio_dir(cfg.audio_dir, ttl_hours=48.0)
            self.assertEqual(sw["removed"], 1)
            self.assertEqual(sw["kept"], 1)
            self.assertFalse(old_mp3.exists())
            self.assertFalse(old_json.exists())
            self.assertTrue((cfg.audio_dir / f"{fresh_take}.mp3").is_file())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_marks_grow_undo_spoken_note_book_order_and_part2_service(self) -> None:
        cfg = Config()
        speech = SpeechEngine(cfg, synthesize_fn=lambda text, voice, style: _fake_pcm_for_sentences(text))
        store = LibraryStore(cfg)
        srv, _ctx = create_app(cfg, store=store, speech=speech)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            bid = stable_book_id(self.epub_path.name)
            bmap = store.get_book_map(bid)

            # Find our 3-sentence paragraph in Chapter 1 & the 400-word paragraph in Chapter 2
            p_ch1 = next(p for p in bmap["paragraphs"] if "particular circumstance" in p["text"])
            p_ch2 = next(p for p in bmap["paragraphs"] if p["chapter_index"] == 1 and p["kind"] == "paragraph")
            s_ch1_mid = p_ch1["sentences"][1]["id"]
            s_ch2_last = p_ch2["sentences"][-1]["id"]

            # 1. Mark Chapter 2 FIRST, then Chapter 1 — note must stay in BOOK ORDER!
            m2 = store.add_mark(bid, sent_id=s_ch2_last, scope=1, color="yellow", source="phone")["mark"]
            # Grow Chapter 2 mark to scope=3 (whole 400-word logical paragraph!)
            m2_grown = store.update_mark(bid, m2["id"], scope=3)["mark"]
            self.assertEqual(m2_grown["scope"], 3)
            self.assertEqual(len(m2_grown["sent_ids"]), 20)

            # 2. Mark Chapter 1 middle sentence: tap 1 -> tap 2 (+prev) -> tap 3 (whole para)
            m1 = store.add_mark(bid, sent_id=s_ch1_mid, scope=1, color="rust", source="phone")["mark"]
            self.assertEqual(len(m1["sent_ids"]), 1)
            m1_s2 = store.update_mark(bid, m1["id"], scope=2)["mark"]
            self.assertEqual(len(m1_s2["sent_ids"]), 2)
            self.assertIn("The customer had a reason", m1_s2["text"])
            self.assertIn("particular circumstance", m1_s2["text"])

            # 3. Spoken note anchored to same sentence in Chapter 1
            store.add_mark(
                bid,
                sent_id=s_ch1_mid,
                kind="spoken",
                source="phone",
                spoken_text="This is Loam onboarding in one sentence.",
            )

            # 4. Temporary mark created and immediately Undone
            m_tmp = store.add_mark(bid, sent_id=p_ch1["sentences"][0]["id"], scope=1)["mark"]
            store.delete_mark(bid, m_tmp["id"])

            # 5. Part 2 reMarkable service on loopback adds a green highlight; browser headers refused 403!
            rm_req = urllib.request.Request(
                f"{base}/service/books/{bid}/marks",
                data=json.dumps({
                    "para_id": p_ch1["id"],
                    "sent_id": p_ch1["sentences"][2]["id"],
                    "source": "remarkable",
                    "color": "green",
                    "page": 61,
                    "transcription": "ask Alex what she hired it for",
                }).encode(),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            rm_res = json.loads(urllib.request.urlopen(rm_req).read())
            self.assertEqual(rm_res["mark"]["source"], "remarkable")

            # Gateway/browser header must be rejected on /service/*
            bad_req = urllib.request.Request(
                f"{base}/service/books",
                headers={"X-Forwarded-Prefix": "/x/reading"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                urllib.request.urlopen(bad_req)
            self.assertEqual(ctx_err.exception.code, 403)

            # 6. Inspect real book note on disk
            note_path = self.books_dir / "Test Jobs Book — notes.md"
            self.assertTrue(note_path.is_file())
            md = note_path.read_text(encoding="utf-8")
            self.assertTrue(md.startswith('---\ncreated_by: "[[Reading]]"\nlast_modified_by: "[[Reading]]"\n---'))
            # Chapter 1 appears BEFORE Chapter 2 despite being marked second!
            self.assertLess(md.index("## Chapter 1"), md.index("## Chapter 2"))
            self.assertIn("🎙 This is Loam onboarding in one sentence.", md)
            self.assertIn("<details><summary>Full paragraph</summary>", md)
            self.assertIn("reMarkable · p. 61 · green", md)
            self.assertIn("phone · yellow", md)

            # 7. Test stdio MCP tool server round-trip against live loopback test server
            env = dict(os.environ)
            env["LOAM_PLUGIN_URL"] = base
            env["LOAM_AGENT"] = "reader"
            proc = subprocess.Popen(
                [sys.executable, str(PLUGIN_DIR / "tools" / "reading_mcp.py")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, env=env,
            )
            try:
                assert proc.stdin and proc.stdout
                msgs = [
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "reading_read_note", "arguments": {"book": "Test Jobs Book"}}},
                ]
                for msg in msgs:
                    proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                replies = [json.loads(proc.stdout.readline()) for _ in msgs]
                tool_names = [t["name"] for t in replies[1]["result"]["tools"]]
                self.assertIn("reading_read_note", tool_names)
                self.assertIn("reading_add_book", tool_names)
                note_out = replies[2]["result"]["content"][0]["text"]
                self.assertIn("This is Loam onboarding in one sentence.", note_out)
                self.assertIn("Test Jobs Book — notes.md", note_out)
            finally:
                proc.terminate()
                proc.wait(timeout=5)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_existing_book_files_never_modified_and_upload_works(self) -> None:
        before = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in self.books_dir.iterdir()}
        cfg = Config()
        store = LibraryStore(cfg)
        store.get_book_map(stable_book_id(self.epub_path.name))
        after = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in self.books_dir.iterdir()}
        self.assertEqual(before, after, "Original book files must never be renamed, moved, or rewritten")

        # Upload a new book via add_book_bytes -> lands as want_to_read
        new_epub = self.tmp / "Shared Walk Book.epub"
        _make_sample_epub(new_epub)
        res = store.add_book_bytes("Shared Walk Book.epub", new_epub.read_bytes(), source="share")
        self.assertFalse(res["duplicate"])
        self.assertEqual(res["book"]["status"], "want_to_read")
        self.assertTrue((self.books_dir / "Shared Walk Book.epub").is_file())

    def test_figure_never_marked_and_scope2_skips_figure_before_sentence(self) -> None:
        """A figure placeholder must never be a mark target, and scope=2 growing
        backwards across a preceding figure skips `[Figure]` instead of capturing it."""
        cfg = Config()
        store = LibraryStore(cfg)
        bid = stable_book_id(self.epub_path.name)
        bmap = store.get_book_map(bid)

        # Find a figure paragraph and the real paragraph immediately after it
        fig_idx = next(i for i, p in enumerate(bmap["paragraphs"]) if p["kind"] == "figure")
        fig_para = bmap["paragraphs"][fig_idx]
        after_para = next(
            p for p in bmap["paragraphs"][fig_idx + 1 :] if p["kind"] not in ("figure", "table") and p["sentences"]
        )
        # 1. Trying to mark the figure directly must be refused
        with self.assertRaises(ValueError):
            store.add_mark(bid, sent_id=fig_para["sentences"][0]["id"], scope=1, source="phone")

        # 2. Marking the first sentence right after the figure and growing to scope=2 must NEVER include `[Figure]`
        res1 = store.add_mark(bid, sent_id=after_para["sentences"][0]["id"], scope=1, source="phone")
        m = res1["mark"]
        self.assertNotIn("[Figure]", m["text"])
        res2 = store.update_mark(bid, m["id"], scope=2)
        m2 = res2["mark"]
        self.assertNotIn("[Figure]", m2["text"])
        self.assertNotIn("[Figure]", m2["paragraph_text"])

    def test_bodymatter_start_and_footnote_and_inline_span_cleanup(self) -> None:
        """EPUB starts at bodymatter (or first non-frontmatter chapter), keeps front
        matter in chapters list, strips noteref/superscript footnote markers, and
        joins inline spans without spaces before punctuation."""
        ep = self.books_dir / "Frontmatter And Notes Book.epub"
        with zipfile.ZipFile(ep, "w") as zf:
            zf.writestr("mimetype", "application/epub+zip")
            zf.writestr(
                "META-INF/container.xml",
                '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
            )
            zf.writestr(
                "OEBPS/content.opf",
                '<?xml version="1.0"?><package version="3.0" xmlns="http://www.idpf.org/2007/opf">'
                '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                '<dc:title>Frontmatter And Notes Book</dc:title><dc:creator>Test Author</dc:creator></metadata>'
                '<manifest>'
                '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
                '<item id="cop" href="copyright.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="ded" href="dedication.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
                '</manifest>'
                '<spine><itemref idref="cop"/><itemref idref="ded"/><itemref idref="ch1"/></spine>'
                '</package>',
            )
            zf.writestr(
                "OEBPS/nav.xhtml",
                '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                '<body>'
                '<nav epub:type="toc"><ol>'
                '<li><a href="copyright.xhtml">Copyright</a></li>'
                '<li><a href="dedication.xhtml">Dedication</a></li>'
                '<li><a href="ch1.xhtml">RULE 1 / Stand up straight</a></li>'
                '</ol></nav>'
                '<nav epub:type="landmarks"><ol>'
                '<li><a epub:type="bodymatter" href="ch1.xhtml">Start</a></li>'
                '</ol></nav>'
                '</body></html>',
            )
            zf.writestr(
                "OEBPS/copyright.xhtml",
                '<html><body><p>PUBLISHED BY TEST PRESS. Copyright © 2026 All rights reserved.</p></body></html>',
            )
            zf.writestr(
                "OEBPS/dedication.xhtml",
                '<html><body><h1>Dedication</h1><p>For curious readers everywhere.</p></body></html>',
            )
            zf.writestr(
                "OEBPS/ch1.xhtml",
                '<html xmlns:epub="http://www.idpf.org/2007/ops"><body>'
                '<h1>RULE 1</h1>'
                '<p><span class="smallcaps">IF YOU ARE LIKE MOST PEOPLE</span>, you don’t often think about '
                'lobsters<a href="notes.xhtml#c01_nts2" id="c01_nts2a"><sup>2</sup></a>—unless you’re eating one.</p>'
                '<p><sup><a href="#fn2">*2</a></sup> A 20<sup>th</sup>-century philosopher wrote <i>Faust</i>, '
                'which cites Getting to Yes,<sup class="calibre11">3</sup> and mentions 10<sup>6</sup> stars'
                '<a epub:type="noteref" href="#n4">4</a>.</p>'
                '</body></html>',
            )

        bmap = parse_epub(ep, stable_book_id(ep.name))
        # Front matter stays in the chapter list, but start jumps straight to RULE 1!
        self.assertEqual([c["title"] for c in bmap["chapters"]], ["Copyright", "Dedication", "RULE 1 / Stand up straight"])
        self.assertEqual(bmap["start_chapter_index"], 2)
        self.assertEqual(bmap["start_source"], "landmark:bodymatter")
        self.assertNotIn("Copyright", bmap["units"][bmap["start_unit_index"]]["spoken_text"])

        ch1_texts = [p["text"] for p in bmap["paragraphs"] if p["chapter_index"] == 2]
        self.assertIn(
            "IF YOU ARE LIKE MOST PEOPLE, you don’t often think about lobsters—unless you’re eating one.",
            ch1_texts,
        )
        p2 = ch1_texts[-1]
        self.assertNotIn("*2", p2)
        self.assertIn("20th-century", p2)
        self.assertIn("Faust, which cites Getting to Yes, and mentions 106 stars.", p2)

        # Also test front-matter fallback when an EPUB has NO landmarks or <guide>
        ep_no_lm = self.books_dir / "No Landmarks Book.epub"
        with zipfile.ZipFile(ep_no_lm, "w") as zf:
            zf.writestr("mimetype", "application/epub+zip")
            zf.writestr(
                "META-INF/container.xml",
                '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
            )
            zf.writestr(
                "OEBPS/content.opf",
                '<?xml version="1.0"?><package version="2.0" xmlns="http://www.idpf.org/2007/opf">'
                '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                '<dc:title>No Landmarks Book</dc:title><dc:creator>Author</dc:creator></metadata>'
                '<manifest>'
                '<item id="cop" href="cop.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="praise" href="praise.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
                '</manifest>'
                '<spine><itemref idref="cop"/><itemref idref="praise"/><itemref idref="ch1"/></spine>'
                '</package>',
            )
            zf.writestr("OEBPS/cop.xhtml", "<html><body><h1>Copyright</h1><p>Copyright © 2026 Test Press.</p></body></html>")
            zf.writestr("OEBPS/praise.xhtml", "<html><body><h1>Praise for No Landmarks Book</h1><p>Great book!</p></body></html>")
            zf.writestr("OEBPS/ch1.xhtml", "<html><body><h1>Chapter 1</h1><p>Real prose begins right here.</p></body></html>")

        bmap2 = parse_epub(ep_no_lm, stable_book_id(ep_no_lm.name))
        self.assertEqual(bmap2["start_chapter_index"], 2)
        self.assertEqual(bmap2["start_source"], "after_front_matter")
        self.assertEqual(len(bmap2["chapters"]), 3)

    def test_http11_mirrors_connection_close_header(self) -> None:
        """When plugin-gateway forwards HTTP/1.1 requests with `Connection: close`,
        the server must echo `Connection: close` so Caddy never pools closed sockets."""
        import http.client

        os.environ["LOAM_PLUGIN_PORT"] = "0"
        os.environ["LOAM_PLUGIN_BASE_PATH"] = "/x/reading/"
        cfg = Config()
        srv, _ctx = create_app(cfg)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            for method, path in (("GET", "/api/status"), ("GET", "/api/no-such-route")):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(method, path, headers={"Connection": "close"})
                res = conn.getresponse()
                res.read()
                self.assertEqual(
                    (res.getheader("Connection") or "").lower(),
                    "close",
                    f"{method} {path} must echo Connection: close on HTTP/1.1",
                )
                conn.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_place_update_does_not_flip_want_to_read_until_promoted(self) -> None:
        """#6: Merely saving/opening a book place never flips want_to_read to reading;
        only explicit promote_reading=True (after audio actually played) promotes it."""
        cfg = Config()
        store = LibraryStore(cfg)
        srv, _ctx = create_app(cfg, store=store)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            bid = stable_book_id(self.epub_path.name)
            self.assertEqual(store.get_book_summary(bid)["status"], "want_to_read")

            # Opening / writing place without promote_reading keeps status = want_to_read
            req1 = urllib.request.Request(
                f"{base}/api/books/{bid}",
                data=json.dumps({"place": {"unit_index": 0, "progress_pct": 0.5}}).encode(),
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            res1 = json.loads(urllib.request.urlopen(req1).read())
            self.assertEqual(res1["book"]["status"], "want_to_read")

            # Explicit promote_reading=True (after real playback) flips want_to_read -> reading
            req2 = urllib.request.Request(
                f"{base}/api/books/{bid}",
                data=json.dumps({"place": {"unit_index": 1, "progress_pct": 1.2}, "promote_reading": True}).encode(),
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            res2 = json.loads(urllib.request.urlopen(req2).read())
            self.assertEqual(res2["book"]["status"], "reading")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_display_metadata_cleanup_and_blank_cover_fallback(self) -> None:
        """#3 & #4: Clean display titles/subtitles/authors without modifying book files,
        and fall back cleanly to typographic cover SVG when a cover is missing or blank."""
        self.assertEqual(clean_title_and_subtitle("conversational-design"), ("Conversational Design", ""))
        self.assertEqual(
            clean_title_and_subtitle("Lean Analytics Use Data to Build a Better Startup Faster"),
            ("Lean Analytics", "Use Data to Build a Better Startup Faster"),
        )
        self.assertEqual(
            clean_title_and_subtitle("Crossing the Chasm, 3rd Edition: Marketing and Selling Disruptive Products to Mainstream Customers (Collins Business Essentials)"),
            ("Crossing the Chasm", "Marketing and Selling Disruptive Products to Mainstream Customers"),
        )
        self.assertEqual(clean_author_display("Moore, Geoffrey A."), "Geoffrey A. Moore")
        self.assertEqual(
            clean_author_display("Harvey, Campbell R.;Ramachandran, Ashwin;Santoro, Joey;Ehrsam, Fred;Buterin, Vitalik"),
            "Campbell R. Harvey, Ashwin Ramachandran, Joey Santoro, Fred Ehrsam, and Vitalik Buterin",
        )
        self.assertEqual(clean_author_display("Marty Cagan;Chris Jones;, Chris Jones"), "Marty Cagan and Chris Jones")
        self.assertEqual(clean_author_display("Marcus Buckingham, Marcus Buckingham"), "Marcus Buckingham")
        self.assertEqual(clean_author_display("Anthony Scaramucci, Scaramucci"), "Anthony Scaramucci")
        self.assertEqual(clean_author_display("W. Chan Kim, Renée Mauborgne"), "W. Chan Kim and Renée Mauborgne")

        # Solid blank cover webp is detected as unusable and falls back to typographic SVG
        from PIL import Image

        cfg = Config()
        store = LibraryStore(cfg)
        bid = stable_book_id(self.epub_path.name)
        blank = Image.new("RGB", (180, 260), color=(184, 88, 47))
        blank.save(store.cover_path(bid), format="WEBP")
        store._cover_usable_cache.clear()
        self.assertFalse(store.get_book_summary(bid)["has_cover"])

        srv, _ctx = create_app(cfg, store=store)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            r = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/books/{bid}/cover")
            self.assertEqual(r.status, 200)
            self.assertIn("image/svg+xml", r.headers.get("Content-Type", ""))
            body = r.read().decode("utf-8")
            self.assertIn("Test Jobs Book", body)
            self.assertIn("Clayton M. Christensen", body)

            # Bundled Newsreader font stylesheet serves cleanly
            rf = urllib.request.urlopen(f"http://127.0.0.1:{port}/fonts/fonts.css")
            self.assertEqual(rf.status, 200)
            self.assertIn("Newsreader", rf.read().decode("utf-8"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_quote_sentence_split_empty_note_deletion_and_continue_chapter_title(self) -> None:
        """1) Don't split on ! or ? inside an open quotation that continues;
        2) Deleting the last mark removes an empty note file unless custom user notes exist;
        3) Reading book summary exposes place.chapter_title for the Continue card."""
        # 1. Open-quote ! / ? should not split a continuing sentence
        sents = split_sentences("“HELP! MY OCEAN IS TURNING RED” captures the sentiment of many managers. Next sentence.")
        self.assertEqual(
            sents,
            [
                "“HELP! MY OCEAN IS TURNING RED” captures the sentiment of many managers.",
                "Next sentence.",
            ],
        )
        sents2 = split_sentences('"Why? Because it works!" she said. Another line.')
        self.assertEqual(sents2, ['"Why? Because it works!" she said.', "Another line."])

        # 2. Deleting last mark deletes empty note file, but keeps file if user custom content exists
        cfg = Config()
        store = LibraryStore(cfg)
        bid = stable_book_id(self.epub_path.name)
        bmap = store.get_book_map(bid)
        first_para = next(p for p in bmap["paragraphs"] if p["sentences"])
        sid = first_para["sentences"][0]["id"]

        res = store.add_mark(bid, sent_id=sid, scope=1, source="phone")
        note_file = Path(res["note_file"])
        self.assertTrue(note_file.is_file())
        store.delete_mark(bid, res["mark"]["id"])
        self.assertFalse(note_file.exists(), "Empty note file must be deleted after last mark is removed")

        # Now add a mark, append custom user notes, delete the mark -> file MUST be preserved
        res2 = store.add_mark(bid, sent_id=sid, scope=1, source="phone")
        note_file.write_text(
            note_file.read_text(encoding="utf-8") + "\n<!-- reading:custom-notes -->\nMy own reflection.\n",
            encoding="utf-8",
        )
        store.delete_mark(bid, res2["mark"]["id"])
        self.assertTrue(note_file.is_file(), "Note file with custom user content must be kept")
        self.assertIn("My own reflection.", note_file.read_text(encoding="utf-8"))

        # 3. Continue card chapter title resolved from cached map on reading summary
        store.update_place(bid, {"unit_index": 0, "chapter_index": 0, "progress_pct": 3.0}, promote_reading=True)
        summary = store.get_book_summary(bid)
        self.assertTrue(summary["place"].get("chapter_title"))

    def test_voice_setting_persistence_samples_and_fallback(self) -> None:
        """Server-side voice setting defaults to Aoede, persists across restarts,
        is reported in /api/status, generates & caches real book narration samples,
        and falls back to prerecorded read-aloud clips when no API key is configured."""
        cfg = Config()
        synth_calls: list[tuple[str, str, str]] = []

        def fake_synth(text: str, voice: str, style: str) -> tuple[bytes, int]:
            synth_calls.append((text, voice, style))
            return _fake_pcm_for_sentences(text)

        speech = SpeechEngine(cfg, synthesize_fn=fake_synth)
        store = LibraryStore(cfg)
        srv, _ctx = create_app(cfg, store=store, speech=speech)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            bid = stable_book_id(self.epub_path.name)

            # 1. Default voice is Aoede in /api/status and /api/voice
            st0 = json.loads(urllib.request.urlopen(f"{base}/api/status").read())
            self.assertEqual(st0["voice"], "Aoede")
            self.assertEqual(st0["default_voice"], "Aoede")

            v0 = json.loads(urllib.request.urlopen(f"{base}/api/voice").read())
            self.assertEqual(v0["voice"], "Aoede")
            self.assertEqual(len(v0["voices"]), 30)
            self.assertTrue(all(row["gender"] in ("Female", "Male") for row in v0["voices"]))
            self.assertTrue(v0["sample_preview"]["text"])
            self.assertEqual(v0["sample_preview"]["mode"], "tts")

            # 2. Invalid voice rejected with 400
            bad_req = urllib.request.Request(
                f"{base}/api/voice",
                data=json.dumps({"voice": "NotARealVoice"}).encode(),
                method="PUT",
                headers={"Content-Type": "application/json"},
            )
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(bad_req)
            self.assertEqual(cm.exception.code, 400)

            # 3. Saving a voice persists in library.json and shows in /api/status
            put_req = urllib.request.Request(
                f"{base}/api/voice",
                data=json.dumps({"voice": "charon"}).encode(),
                method="PUT",
                headers={"Content-Type": "application/json"},
            )
            saved = json.loads(urllib.request.urlopen(put_req).read())
            self.assertEqual(saved["voice"], "Charon")

            st1 = json.loads(urllib.request.urlopen(f"{base}/api/status").read())
            self.assertEqual(st1["voice"], "Charon")

            # Reload LibraryStore from disk -> saved voice survives restart
            store_reloaded = LibraryStore(cfg)
            self.assertEqual(store_reloaded.get_voice(), "Charon")

            # Unit synthesis without explicit voice uses server-saved Charon
            units = json.loads(urllib.request.urlopen(f"{base}/api/books/{bid}/units?from=0&count=20").read())["units"]
            para_unit = next(u for u in units if u["kind"] == "paragraph" and "customer" in u["spoken_text"].lower())
            ureq = urllib.request.Request(
                f"{base}/api/books/{bid}/units/{para_unit['id']}/audio",
                data=json.dumps({}).encode(),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            umeta = json.loads(urllib.request.urlopen(ureq).read())
            self.assertEqual(umeta["voice"], "Charon")

            # 4. Sample generation uses real book narration & caches on second tap
            synth_calls.clear()
            sreq = urllib.request.Request(
                f"{base}/api/voice/sample",
                data=json.dumps({"voice": "Kore", "book_id": bid, "unit_id": para_unit["id"]}).encode(),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            s1 = json.loads(urllib.request.urlopen(sreq).read())
            self.assertEqual(s1["voice"], "Kore")
            self.assertEqual(s1["source"], "tts")
            self.assertFalse(s1["cached"])
            self.assertIn("customer", s1["text"].lower())
            self.assertEqual(len(synth_calls), 1)
            self.assertIn("natural book narration", synth_calls[0][2])

            # Audio URL streams a real MP3
            audio_res = urllib.request.urlopen(f"{base}/{s1['audio_url']}")
            self.assertEqual(audio_res.status, 200)
            self.assertIn("audio/mpeg", audio_res.headers.get("Content-Type", ""))
            self.assertGreater(len(audio_res.read()), 500)

            # Second tap is a cache hit (no extra TTS synthesis call)
            sreq2 = urllib.request.Request(
                f"{base}/api/voice/sample",
                data=json.dumps({"voice": "Kore", "book_id": bid, "unit_id": para_unit["id"]}).encode(),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            s2 = json.loads(urllib.request.urlopen(sreq2).read())
            self.assertTrue(s2["cached"])
            self.assertEqual(s2["audio_url"], s1["audio_url"])
            self.assertEqual(len(synth_calls), 1)
        finally:
            srv.shutdown()
            srv.server_close()

        # 5. Fallback to prerecorded read-aloud clips when NO API key is configured
        fb_dir = self.tmp / "fallback-samples"
        fb_dir.mkdir(parents=True)
        fake_mp3 = b"ID3" + b"\x00" * 64 + b"\xff\xfb\x90\x00" + b"\x11" * 256
        (fb_dir / "Aoede-e4eb15a43ad3.mp3").write_bytes(fake_mp3)

        prev_fb = os.environ.get("READING_FALLBACK_SAMPLES_DIR")
        os.environ["READING_FALLBACK_SAMPLES_DIR"] = str(fb_dir)
        try:
            cfg_nokey = Config()
            speech_nokey = SpeechEngine(cfg_nokey)  # no keys.env -> provider "none"
            self.assertFalse(speech_nokey.provider_status()["available"])
            srv2, _ctx2 = create_app(cfg_nokey, store=LibraryStore(cfg_nokey), speech=speech_nokey)
            port2 = srv2.server_address[1]
            t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
            t2.start()
            try:
                base2 = f"http://127.0.0.1:{port2}"
                freq = urllib.request.Request(
                    f"{base2}/api/voice/sample",
                    data=json.dumps({"voice": "Aoede"}).encode(),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                fres = json.loads(urllib.request.urlopen(freq).read())
                self.assertEqual(fres["source"], "prerecorded")
                self.assertEqual(fres["audio_url"], "api/voice/fallback/Aoede.mp3")
                fbytes = urllib.request.urlopen(f"{base2}/{fres['audio_url']}").read()
                self.assertEqual(fbytes, fake_mp3)
            finally:
                srv2.shutdown()
                srv2.server_close()
        finally:
            if prev_fb is None:
                os.environ.pop("READING_FALLBACK_SAMPLES_DIR", None)
            else:
                os.environ["READING_FALLBACK_SAMPLES_DIR"] = prev_fb

    def test_lazy_contents_cache_and_remarkable_send_remove_routes(self) -> None:
        """GET /api/books/<id>/contents caches TOC lightly so repeat opens skip full map parse;
        per-book send/move/place/remove call remarkable.sync v2; want_to_read sends/removes nothing."""
        from http.server import BaseHTTPRequestHandler, HTTPServer

        calls: list[tuple[str, str, dict]] = []

        class FakeRmHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def _send(self, code: int, out: dict):
                raw = json.dumps(out).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                calls.append(("GET", self.path, {}))
                if self.path.startswith("/service/status"):
                    return self._send(200, {"version": 2, "paired": True, "device_model": "paper_pro", "revision": 1})
                if self.path.startswith("/service/documents"):
                    return self._send(200, {"version": 2, "revision": 1, "status": {"paired": True, "device_model": "paper_pro"}, "documents": []})
                return self._send(404, {"ok": False})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                calls.append(("POST", self.path, body))
                if self.path == "/service/consumers/register":
                    return self._send(200, {"ok": True, "consumer": body.get("consumer"), "claimed": []})
                if self.path == "/service/documents/send":
                    return self._send(202, {"ok": True, "external_id": body.get("external_id"), "state": "preparing"})
                if self.path.endswith("/move"):
                    return self._send(200, {"ok": True, "moved": True})
                if self.path.endswith("/place"):
                    return self._send(200, {"ok": True, "mode": "fallback", "fallback_page": 7})
                if self.path.endswith("/remove"):
                    return self._send(200, {"ok": True, "trashed": True})
                return self._send(200, {"ok": True})

        fake_rm = HTTPServer(("127.0.0.1", 0), FakeRmHandler)
        rm_port = fake_rm.server_address[1]
        threading.Thread(target=fake_rm.serve_forever, daemon=True).start()

        prev_rm_url = os.environ.get("REMARKABLE_SERVICE_URL")
        os.environ["REMARKABLE_SERVICE_URL"] = f"http://127.0.0.1:{rm_port}/service"
        srv = None
        ctx = None
        try:
            cfg = Config()
            store = LibraryStore(cfg)
            srv, ctx = create_app(cfg, store=store)
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"

            def req_json(method: str, path: str, payload: dict | None = None):
                data = json.dumps(payload).encode("utf-8") if payload is not None else None
                hdrs = {"Content-Type": "application/json"} if data is not None else {}
                req = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            bid = stable_book_id(self.epub_path.name)
            toc_file = cfg.tocs_dir / f"{bid}.json"
            self.assertFalse(toc_file.exists())

            # 1. Lazy contents endpoint builds & caches lightweight TOC JSON + persists chapter_count
            st_code, toc1 = req_json("GET", f"/api/books/{bid}/contents")
            self.assertEqual(st_code, 200)
            self.assertEqual(toc1["book_id"], bid)
            self.assertGreaterEqual(toc1["chapter_count"], 2)
            self.assertTrue(toc_file.is_file())

            _, books_out = req_json("GET", "/api/books")
            book_row = next(b for b in books_out["books"] if b["id"] == bid)
            self.assertEqual(book_row["chapter_count"], toc1["chapter_count"])

            # Clear in-memory caches and poison get_book_map to prove disk TOC cache answers directly
            store._contents_cache.clear()
            store._map_cache.clear()
            orig_get_map = store.get_book_map
            store.get_book_map = lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not parse full book map"))
            try:
                st_code2, toc2 = req_json("GET", f"/api/books/{bid}/contents")
                self.assertEqual(st_code2, 200)
                self.assertEqual(toc2["chapters"], toc1["chapters"])
            finally:
                store.get_book_map = orig_get_map

            # 2. Setting status to reading or want_to_read triggers NO send/move/remove!
            calls.clear()
            req_json("PATCH", f"/api/books/{bid}", {"status": "reading"})
            req_json("PATCH", f"/api/books/{bid}", {"status": "want_to_read"})
            time.sleep(0.15)
            mut_calls = [(m, p) for m, p, _ in calls if m == "POST" and p != "/service/consumers/register"]
            self.assertEqual(mut_calls, [])

            # 3. Explicit POST /api/books/<id>/remarkable/send sends file_path + anchor_map to v2 service
            st_send, send_out = req_json("POST", f"/api/books/{bid}/remarkable/send", {})
            self.assertEqual(st_send, 200)
            self.assertTrue(send_out["ok"])
            self.assertEqual(send_out["state"], "preparing")
            for _ in range(30):
                if any(p == "/service/documents/send" for _, p, _ in calls):
                    break
                time.sleep(0.05)
            send_call = next((b for _, p, b in calls if p == "/service/documents/send"), None)
            self.assertIsNotNone(send_call)
            self.assertEqual(send_call["consumer"], "reading")
            self.assertEqual(send_call["external_id"], bid)
            self.assertEqual(send_call["folder"], "Loam")
            self.assertTrue(send_call["typeset"])
            self.assertIn("paragraphs", send_call["anchor_map"])

            # Simulate remarkable synced, verify want_to_read still sends/removes nothing
            store.update_book_remarkable_meta(bid, {"on_remarkable": True, "state": "synced", "remarkable_doc_id": "doc-1"})
            calls.clear()
            req_json("PATCH", f"/api/books/{bid}", {"status": "want_to_read"})
            time.sleep(0.15)
            mut_calls2 = [(m, p) for m, p, _ in calls if m == "POST" and p != "/service/consumers/register"]
            self.assertEqual(mut_calls2, [])

            # Place update while reading calls /service/documents/<bid>/place
            req_json("PATCH", f"/api/books/{bid}", {"status": "reading"})
            bmap = store.get_book_map(bid)
            p0 = next(p for p in bmap["paragraphs"] if p["kind"] != "heading")
            req_json("PATCH", f"/api/books/{bid}", {"place": {"para_id": p0["id"], "unit_index": 0, "progress_pct": 10}})
            for _ in range(25):
                if any(p.endswith(f"/documents/{bid}/place") for _, p, _ in calls):
                    break
                time.sleep(0.05)
            self.assertTrue(any(p.endswith(f"/documents/{bid}/place") and b.get("para_id") == p0["id"] for _, p, b in calls))

            # Finished while on_remarkable calls /service/documents/<bid>/move
            req_json("PATCH", f"/api/books/{bid}", {"status": "finished"})
            for _ in range(25):
                if any(p.endswith(f"/documents/{bid}/move") for _, p, _ in calls):
                    break
                time.sleep(0.05)
            self.assertTrue(any(
                p.endswith(f"/documents/{bid}/move") and b.get("folder") == "Loam/Finished" and b.get("only_if_auto_move_finished")
                for _, p, b in calls
            ))

            # 4. Explicit POST /api/books/<id>/remarkable/remove calls v2 remove & clears local meta
            calls.clear()
            st_rem, rem_out = req_json("POST", f"/api/books/{bid}/remarkable/remove", {})
            self.assertEqual(st_rem, 200)
            self.assertTrue(rem_out["ok"])
            self.assertTrue(any(p.endswith(f"/documents/{bid}/remove") and b.get("consumer") == "reading" for _, p, b in calls))
            self.assertFalse(rem_out["book"]["remarkable"]["on_remarkable"])
            self.assertEqual(rem_out["book"]["remarkable"]["state"], "none")
        finally:
            if ctx is not None:
                ctx["stop_sweep"].set()
                ctx["lookahead"].shutdown()
            if srv is not None:
                srv.shutdown()
                srv.server_close()
            fake_rm.shutdown()
            fake_rm.server_close()
            if prev_rm_url is None:
                os.environ.pop("REMARKABLE_SERVICE_URL", None)
            else:
                os.environ["REMARKABLE_SERVICE_URL"] = prev_rm_url

    def test_tablet_lines_become_one_mark(self) -> None:
        bid = stable_book_id(self.epub_path.name)
        cfg = Config()
        store = LibraryStore(cfg)
        bmap = store.get_book_map(bid)
        para = next(p for p in bmap["paragraphs"] if p["kind"] != "heading" and p.get("sentences"))
        sent = para["sentences"][0]
        words = sent["text"].split()
        half = len(words) // 2
        line = lambda key, text, **kw: store.add_mark(
            bid, sent_id=sent["id"], para_id=para["id"], source="remarkable", custom_text=text,
            external_id=f"rm:doc:hl:pg:{key}", device="move", **kw,
        )
        first = line("a", " ".join(words[:half]))["mark"]
        line("b", " ".join(words[half:]))
        phone = store.add_mark(bid, sent_id=sent["id"], para_id=para["id"], source="phone")["mark"]

        for _ in range(2):  # and again at the next sync
            res = line("a", sent["text"], joined_ids=["rm:doc:hl:pg:b"])
            self.assertFalse(res["created"])
        marks = store.read_book_note(bid)["marks"]
        self.assertEqual({m["id"] for m in marks}, {first["id"], phone["id"]})
        self.assertEqual(next(m for m in marks if m["id"] == first["id"])["text"], sent["text"])

        # A line added above changes which piece comes first: still the same mark
        line("z", sent["text"], joined_ids=["rm:doc:hl:pg:a", "rm:doc:hl:pg:b"])
        self.assertEqual({m["id"] for m in store.read_book_note(bid)["marks"]}, {first["id"], phone["id"]})

        # A line the owner wrote on is never dropped
        line("q", " ".join(words[:2]))
        noted = line("r", " ".join(words[2:]))["mark"]
        store.update_mark(bid, noted["id"], spoken_text="Mine")
        line("q", sent["text"], joined_ids=["rm:doc:hl:pg:r"])
        kept = {m["id"]: m for m in store.read_book_note(bid)["marks"]}
        self.assertEqual(kept[noted["id"]]["spoken_text"], "Mine")
        self.assertEqual(len(kept), 3)

    def test_remarkable_sync_v2_pull_merge_dedup_ink_and_version_check(self) -> None:
        """Commonplace requires remarkable.sync >= v2, claims legacy book IDs, merges tablet
        annotations locally (restoring quotes and resolving sent_id even when omitted),
        deduplicates on repeat pulls, serves ink from Attachments/ and custom vault paths,
        maps `too_large` to a plain error, and exposes ocr.available when tesseract is absent."""
        from http.server import BaseHTTPRequestHandler, HTTPServer

        bid = stable_book_id(self.epub_path.name)
        cfg = Config()
        cfg.tesseract_bin = "/nonexistent/tesseract-bin"
        store = LibraryStore(cfg)
        bmap = store.get_book_map(bid)
        body_p = next(p for p in bmap["paragraphs"] if p["kind"] != "heading" and p.get("sentences"))
        s0 = body_p["sentences"][0]

        # Seed a phone rust mark to prove phone (rust) + tablet (green) coexist in one note
        store.add_mark(bid, sent_id=s0["id"], para_id=body_p["id"], source="phone", color="rust")
        # Seed existing legacy on_remarkable record so register claims it
        store.update_book_remarkable_meta(bid, {"on_remarkable": True, "remarkable_doc_id": "rm-doc-9", "state": "synced"})

        # Seed ink PNG under fresh-vault Attachments/remarkable/ and a custom folder
        att_ink = cfg.vault_root / "Attachments" / "remarkable" / bid / "m1.png"
        att_ink.parent.mkdir(parents=True, exist_ok=True)
        att_ink.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-1")
        cust_ink = cfg.vault_root / "MyInk" / "ins1.png"
        cust_ink.parent.mkdir(parents=True, exist_ok=True)
        cust_ink.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-2")

        claimed_seen: list[list[str]] = []
        raw_hl_no_space = s0["text"].replace(" ", "", 1) if " " in s0["text"] else s0["text"]
        mock_state = {
            "rev": 5,
            "doc": {
                "consumer": "reading",
                "external_id": bid,
                "doc_id": "rm-doc-9",
                "device_model": "paper_pro",
                "on_device": True,
                "in_finished": False,
                "marked_finished": True,
                "removed_on_device": False,
                "state": "synced",
                "place": {"page": 4, "para_id": body_p["id"], "first_line": s0["text"][:60], "at": "2026-12-04T20:00:00Z"},
                "fallback_page": None,
                "revision": 5,
                "annotations_revision": 2,
                "annotations": [
                    {
                        "external_id": "rm:rm-doc-9:hl:pg1:aaa111",
                        "kind": "highlight",
                        "page": 2,
                        "para_id": None,
                        "sent_id": None,
                        "scope": 1,
                        "candidate_para_ids": [body_p["id"]],
                        "text": raw_hl_no_space,
                        "raw_text": raw_hl_no_space,
                        "highlight_color": "yellow",
                        "page_tags": ["key"],
                    },
                    {
                        "external_id": "rm:rm-doc-9:ink:pg2:bbb222",
                        "kind": "margin_note",
                        "page": 2,
                        "para_id": body_p["id"],
                        "candidate_para_ids": [body_p["id"]],
                        "text": "",
                        "transcription": "Sharp observation",
                        "ink_image": f"Attachments/remarkable/{bid}/m1.png",
                        "needs_review": True,
                        "page_tags": [],
                    },
                    {
                        "external_id": "rm:rm-doc-9:ins:pg2b",
                        "kind": "inserted_page",
                        "page": 2,
                        "para_id": body_p["id"],
                        "candidate_para_ids": [body_p["id"]],
                        "text": "Inserted page after p. 2",
                        "transcription": "Full sketch",
                        "ink_image": "MyInk/ins1.png",
                        "needs_review": False,
                        "page_tags": [],
                    },
                ],
            },
        }
        svc_ver = {"v": 1}
        discovery_auth_headers: list[str | None] = []

        class _RmV2Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def _send(self, code: int, obj: dict):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.startswith("/v1/plugin-services"):
                    discovery_auth_headers.append(self.headers.get("Authorization"))
                    return self._send(200, {"services": [{
                        "plugin": "remarkable",
                        "interface": "remarkable.sync",
                        "version": svc_ver["v"],
                        "url": f"http://127.0.0.1:{rm_port}/service",
                    }]})
                if self.path.startswith("/service/documents"):
                    return self._send(200, {
                        "version": 2,
                        "revision": mock_state["rev"],
                        "status": {"paired": True, "device_model": "paper_pro", "last_sync_at": "2026-12-04T20:00:00Z"},
                        "documents": [mock_state["doc"]],
                    })
                return self._send(200, {"version": 2, "paired": True})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
                if self.path == "/service/consumers/register":
                    claimed_seen.append(list(body.get("claim_external_ids") or []))
                    return self._send(200, {"ok": True, "claimed": body.get("claim_external_ids") or []})
                return self._send(200, {"ok": True})

        rm_srv = HTTPServer(("127.0.0.1", 0), _RmV2Handler)
        rm_port = rm_srv.server_address[1]
        threading.Thread(target=rm_srv.serve_forever, daemon=True).start()

        prev_services = os.environ.get("LOAM_PLUGIN_SERVICES_URL")
        prev_rm = os.environ.pop("REMARKABLE_SERVICE_URL", None)
        os.environ["LOAM_PLUGIN_SERVICES_URL"] = f"http://127.0.0.1:{rm_port}/v1/plugin-services"
        srv = None
        ctx = None
        try:
            srv, ctx = create_app(cfg, store=store)
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"

            # v1 service is ignored (requires v2), and discovery sends no Authorization header
            st1 = json.loads(urllib.request.urlopen(f"{base}/api/status", timeout=10).read())
            self.assertFalse(st1["remarkable_available"])
            self.assertFalse(st1["ocr"]["available"])
            self.assertTrue(discovery_auth_headers)
            self.assertTrue(all(h is None for h in discovery_auth_headers))

            # Switch gateway service advertisement to v2 -> available & pulls cleanly
            svc_ver["v"] = 2
            ctx["remarkable"]._cache["known"] = False
            res = ctx["remarkable"].pull_updates(force_full=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["new_marks"], 3)
            self.assertTrue(claimed_seen and bid in claimed_seen[0])

            bsum = store.get_book_summary(bid)
            self.assertEqual(bsum["status"], "finished")
            self.assertEqual(bsum["remarkable_place"]["page"], 4)
            self.assertEqual(bsum["remarkable"]["new_from_remarkable"], 3)

            note_data = store.read_book_note(bid)
            self.assertEqual(len(note_data["marks"]), 4)  # 1 rust phone + 3 green tablet
            hl_mark = next(m for m in note_data["marks"] if m.get("external_id") == "rm:rm-doc-9:hl:pg1:aaa111")
            self.assertEqual(hl_mark["sent_id"], s0["id"])
            self.assertEqual(hl_mark["color"], "green")
            self.assertEqual(hl_mark["text"], s0["text"])  # Quote restored locally!
            self.assertIn("../Attachments/remarkable/", note_data["markdown"])

            # Repeat full pull produces ZERO duplicate marks!
            res2 = ctx["remarkable"].pull_updates(force_full=True)
            self.assertEqual(res2["new_marks"], 0)
            self.assertEqual(len(store.read_book_note(bid)["marks"]), 4)

            # /api/ink serves Attachments/remarkable/ and referenced custom folder, blocks secret files
            r1 = urllib.request.urlopen(f"{base}/api/ink/Attachments/remarkable/{bid}/m1.png", timeout=10).read()
            self.assertTrue(r1.startswith(b"\x89PNG"))
            r2 = urllib.request.urlopen(f"{base}/api/ink/MyInk/ins1.png", timeout=10).read()
            self.assertTrue(r2.startswith(b"\x89PNG"))
            (cfg.vault_root / "MyInk" / "unreferenced.png").write_bytes(b"\x89PNGsecret")
            with self.assertRaises(urllib.error.HTTPError) as ctx_404:
                urllib.request.urlopen(f"{base}/api/ink/MyInk/unreferenced.png", timeout=10)
            self.assertEqual(ctx_404.exception.code, 404)

            # `too_large` maps to plain owner-facing message via webhook POST /service/events
            mock_state["rev"] = 6
            mock_state["doc"] = {
                **mock_state["doc"],
                "revision": 6,
                "state": "failed",
                "error_code": "too_large",
                "error_stage": "prepare",
                "error": "oom raw",
            }
            ev_req = urllib.request.Request(
                f"{base}/service/events",
                data=json.dumps({"event": "document_updated", "revision": 6}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            ev_resp = json.loads(urllib.request.urlopen(ev_req, timeout=10).read())
            self.assertTrue(ev_resp["accepted"])
            for _ in range(30):
                if (store.get_book_summary(bid)["remarkable"].get("state")) == "failed":
                    break
                time.sleep(0.05)
            self.assertEqual(store.get_book_summary(bid)["remarkable"]["error"], "Too large to typeset on this server.")
        finally:
            if ctx is not None:
                ctx["stop_sweep"].set()
                ctx["lookahead"].shutdown()
            if srv is not None:
                srv.shutdown()
                srv.server_close()
            rm_srv.shutdown()
            rm_srv.server_close()
            if prev_services is None:
                os.environ.pop("LOAM_PLUGIN_SERVICES_URL", None)
            else:
                os.environ["LOAM_PLUGIN_SERVICES_URL"] = prev_services
            if prev_rm is not None:
                os.environ["REMARKABLE_SERVICE_URL"] = prev_rm

    def test_server_lookahead_comfort_mp3_and_diag_log(self) -> None:
        """Server-side lookahead synthesizes upcoming units asynchronously ahead of playback,
        comfort.mp3 serves a valid MP3 outside audio_dir, and /api/diag logs rolling events with zero book text."""
        from diag import PlaybackDiagLog

        cfg = Config()
        synth_calls: list[str] = []
        synth_lock = threading.Lock()

        def fake_synth(text: str, voice: str, style: str) -> tuple[bytes, int]:
            with synth_lock:
                synth_calls.append(text)
            return _fake_pcm_for_sentences(text)

        def fake_describe(_img: bytes, _mime: str, caption: str) -> str:
            return f"Spoken figure summary: {caption or 'chart'}."

        speech = SpeechEngine(cfg, synthesize_fn=fake_synth, describe_fn=fake_describe)
        store = LibraryStore(cfg)
        srv, ctx = create_app(cfg, store=store, speech=speech)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{port}"
            bid = stable_book_id(self.epub_path.name)

            def req_json(method: str, path: str, payload: dict | None = None):
                data = json.dumps(payload).encode("utf-8") if payload is not None else None
                hdrs = {"Content-Type": "application/json"} if data is not None else {}
                req = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            # 1. Comfort MP3 serves valid MPEG bytes with Range support and stays outside audio_dir
            c_res = urllib.request.urlopen(f"{base}/api/audio/comfort.mp3")
            self.assertEqual(c_res.status, 200)
            self.assertIn("audio/mpeg", c_res.headers.get("Content-Type", ""))
            c_bytes = c_res.read()
            self.assertGreater(len(c_bytes), 1000)
            self.assertTrue((cfg.private_dir / "comfort-v1.mp3").is_file())
            self.assertFalse(any(cfg.audio_dir.glob("*comfort*")))

            r_req = urllib.request.Request(f"{base}/api/audio/comfort.mp3", headers={"Range": "bytes=0-63"})
            with urllib.request.urlopen(r_req) as r_resp:
                self.assertEqual(r_resp.status, 206)
                self.assertEqual(r_resp.read(), c_bytes[:64])

            # 2. Requesting unit 0 with lookahead=False (default) synthesizes ONLY unit 0
            _, units_out = req_json("GET", f"/api/books/{bid}/units?from=0&count=50")
            units = units_out["units"]
            self.assertGreaterEqual(len(units), 4)
            u0 = units[0]
            _, m0 = req_json("POST", f"/api/books/{bid}/units/{u0['id']}/audio", {"voice": "Aoede"})
            self.assertFalse(m0["cached"])
            time.sleep(0.15)
            with synth_lock:
                self.assertEqual(len(synth_calls), 1, "lookahead=False must synthesize only the requested unit")

            # 3. Requesting with lookahead=True triggers asynchronous server-side synthesis ahead of playback
            _, m0_again = req_json(
                "POST",
                f"/api/books/{bid}/units/{u0['id']}/audio",
                {"voice": "Aoede", "lookahead": True},
            )
            self.assertTrue(m0_again["cached"])

            # Wait for all server-queued background lookahead workers to finish
            deadline = time.time() + 10.0
            queued_indices: list[int] = []
            while time.time() < deadline:
                _, diag_poll = req_json("GET", "/api/diag?limit=100")
                q_events = [e for e in diag_poll["events"] if e.get("event") == "server_lookahead_queued"]
                if q_events:
                    queued_indices = q_events[-1].get("queued") or []
                done_indices = {
                    e.get("unit_index")
                    for e in diag_poll["events"]
                    if e.get("event") == "server_lookahead_done" and e.get("ok") is True
                }
                if queued_indices and all(idx in done_indices for idx in queued_indices):
                    break
                time.sleep(0.05)

            self.assertGreaterEqual(len(queued_indices), 3)
            # Subsequent client requests for units 1..3 are instant cache hits (no extra synth calls)!
            with synth_lock:
                synth_count_after_la = len(synth_calls)
            for u in units[1:4]:
                _, meta_u = req_json("POST", f"/api/books/{bid}/units/{u['id']}/audio", {"voice": "Aoede"})
                self.assertTrue(
                    meta_u["cached"],
                    f"Expected server lookahead to pre-synthesize {u['id']} ahead of client",
                )
            with synth_lock:
                self.assertEqual(len(synth_calls), synth_count_after_la)

            # Explicit POST /api/books/<id>/prefetch also returns queued count cleanly
            st_pf, pf_out = req_json(
                "POST",
                f"/api/books/{bid}/prefetch",
                {"from_unit_index": 0, "voice": "Aoede", "ahead_s": 600},
            )
            self.assertEqual(st_pf, 200)
            self.assertTrue(pf_out["ok"])
            self.assertGreaterEqual(pf_out["already_cached"], 3)

            # 4. POST /api/diag & GET /api/diag persist compact events with NO book text
            secret_prose = "SUPER_SECRET_BOOK_SENTENCE_NEVER_LOGGED"
            st_post, post_out = req_json(
                "POST",
                "/api/diag",
                {
                    "events": [
                        {
                            "event": "visibility_change",
                            "book_id": bid,
                            "unit_index": 1,
                            "buf_ahead_s": 420.5,
                            "detail": "hidden",
                            "text": secret_prose,
                            "spoken_text": secret_prose,
                            "title": secret_prose,
                        }
                    ]
                },
            )
            self.assertEqual(st_post, 200)
            self.assertEqual(post_out["recorded"], 1)

            st_get, diag_out = req_json("GET", "/api/diag?limit=100")
            self.assertEqual(st_get, 200)
            events = diag_out["events"]
            ev_names = [e.get("event") for e in events]
            self.assertIn("server_lookahead_queued", ev_names)
            self.assertIn("server_lookahead_done", ev_names)
            self.assertIn("visibility_change", ev_names)

            raw_log = (cfg.private_dir / "playback.log").read_text(encoding="utf-8")
            self.assertNotIn(secret_prose, raw_log)
            # No unit prose text from the book should appear anywhere in playback.log
            for u in units[:4]:
                snippet = (u.get("spoken_text") or "").strip()[:24]
                if len(snippet) >= 12:
                    self.assertNotIn(snippet, raw_log)

            # 5. Rolling cap trims playback.log to max_lines once slack is exceeded
            tiny_log_path = self.tmp / "tiny-playback.log"
            tiny = PlaybackDiagLog(tiny_log_path, max_lines=20)
            for i in range(135):
                tiny.record({"event": "unit_advance", "unit_index": i})
            on_disk_lines = tiny_log_path.read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(on_disk_lines), 120)
            rows = tiny.tail(20)
            self.assertEqual(len(rows), 20)
            self.assertEqual(rows[-1]["unit_index"], 134)
        finally:
            ctx["lookahead"].shutdown()
            srv.shutdown()
            srv.server_close()

    def test_typed_note_save_edit_spoken_note_and_vault_note_render(self) -> None:
        """Typed notes anchor and pair identically to spoken ones with input='typed',
        and spoken notes can be edited via PATCH while updating the vault note."""
        cfg = Config()
        speech = SpeechEngine(cfg, synthesize_fn=lambda text, voice, style: _fake_pcm_for_sentences(text))
        store = LibraryStore(cfg)
        srv, ctx = create_app(cfg, store=store, speech=speech)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"

            def req_json(method: str, path: str, body=None):
                data = json.dumps(body).encode("utf-8") if body is not None else None
                headers = {"Content-Type": "application/json"} if data is not None else {}
                req = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
                try:
                    with urllib.request.urlopen(req, timeout=10) as res:
                        return res.status, json.loads(res.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read().decode("utf-8"))

            # Static asset /note_voice.js is served with JavaScript content type
            with urllib.request.urlopen(f"{base}/note_voice.js", timeout=5) as js_res:
                self.assertEqual(js_res.status, 200)
                self.assertIn("javascript", js_res.headers.get("Content-Type", ""))

            bid = stable_book_id(self.epub_path.name)
            bmap = store.get_book_map(bid)
            p_ch1 = next(p for p in bmap["paragraphs"] if "particular circumstance" in p["text"])
            s0 = p_ch1["sentences"][0]["id"]
            s1 = p_ch1["sentences"][1]["id"]

            # Reject empty note text
            st_empty, _ = req_json("POST", f"/api/books/{bid}/spoken-note", {"sent_id": s0, "spoken_text": "   ", "input": "typed"})
            self.assertEqual(st_empty, 400)

            # Save a typed note anchored to s0
            st_typed, typed_res = req_json("POST", f"/api/books/{bid}/spoken-note", {
                "sent_id": s0,
                "spoken_text": "Airplane thought about demand-side pull.",
                "source": "phone",
                "input": "typed",
            })
            self.assertEqual(st_typed, 201)
            tm = typed_res["mark"]
            self.assertEqual(tm["kind"], "spoken")
            self.assertEqual(tm["input"], "typed")
            self.assertEqual(tm["sent_id"], s0)

            summary = store.get_book_summary(bid)
            self.assertEqual(summary["spoken_count"], 1)
            self.assertEqual(summary["typed_count"], 1)
            self.assertEqual(summary["mark_count"], 0)

            note_file = self.books_dir / "Test Jobs Book — notes.md"
            md1 = note_file.read_text(encoding="utf-8")
            self.assertIn("✎ Airplane thought about demand-side pull.", md1)
            self.assertIn('"input": "typed"', md1)
            self.assertIn("1 note", md1)

            # Save a spoken note on s1 (also pair with a highlight mark on s1)
            req_json("POST", f"/api/books/{bid}/marks", {"sent_id": s1, "scope": 1, "color": "rust", "source": "phone"})
            st_sp, sp_res = req_json("POST", f"/api/books/{bid}/spoken-note", {
                "sent_id": s1,
                "spoken_text": "Ask Sam about Northstar.",
                "source": "phone",
            })
            self.assertEqual(st_sp, 201)
            sm = sp_res["mark"]
            self.assertEqual(sm["kind"], "spoken")
            self.assertEqual(sm["input"], "spoken")

            md2 = note_file.read_text(encoding="utf-8")
            self.assertIn("🎙 Ask Sam about Northstar.", md2)
            self.assertIn("2 notes", md2)

            # Reject blank edit on standalone spoken note
            st_blank, _ = req_json("PATCH", f"/api/books/{bid}/marks/{sm['id']}", {"spoken_text": "   "})
            self.assertEqual(st_blank, 400)

            # Edit the spoken note via PATCH (same path the Edit button on confirmation toast calls)
            st_edit, edit_res = req_json("PATCH", f"/api/books/{bid}/marks/{sm['id']}", {
                "spoken_text": "Ask Sam about Northstar onboarding.",
            })
            self.assertEqual(st_edit, 200)
            self.assertEqual(edit_res["mark"]["spoken_text"], "Ask Sam about Northstar onboarding.")
            self.assertEqual(edit_res["mark"]["input"], "spoken")
            self.assertTrue(edit_res["mark"]["user_edited"])

            md3 = note_file.read_text(encoding="utf-8")
            self.assertIn("🎙 Ask Sam about Northstar onboarding.", md3)
            self.assertNotIn("Ask Sam about Northstar.\n", md3)
        finally:
            ctx["lookahead"].shutdown()
            srv.shutdown()
            srv.server_close()

    def test_fallback_transcribe_status_google_openai_and_none(self) -> None:
        """Minimal fallback server transcription reports key presence accurately and
        prefers Google Gemini over OpenAI, returning 503 when neither key is set."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from transcribe import transcribe_audio, transcribe_status

        captured = {"gemini": [], "openai": []}

        class FakeUpstream(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length)
                if self.path == "/v1beta/interactions":
                    body = json.loads(raw.decode("utf-8"))
                    captured["gemini"].append((self.headers.get("x-goog-api-key"), body))
                    out = {
                        "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Gemini fallback words."}]}]
                    }
                    payload = json.dumps(out).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if self.path == "/v1/audio/transcriptions":
                    captured["openai"].append((self.headers.get("Authorization"), self.headers.get("Content-Type"), raw))
                    payload = json.dumps({"text": "OpenAI fallback words."}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(404)
                self.end_headers()

        up = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        up_port = up.server_address[1]
        up_thread = threading.Thread(target=up.serve_forever, daemon=True)
        up_thread.start()
        keys_file = self.tmp / "private" / "test_keys.env"
        keys_file.parent.mkdir(parents=True, exist_ok=True)
        keys_file.write_text("", encoding="utf-8")
        try:
            cfg = Config()
            cfg.keys_file = keys_file
            cfg.gemini_url = f"http://127.0.0.1:{up_port}"
            cfg.openai_url = f"http://127.0.0.1:{up_port}"

            # Clear any override env vars during test
            saved_env = {k: os.environ.pop(k, None) for k in ("READING_OVERRIDE_GEMINI_API_KEY", "READING_OVERRIDE_OPENAI_API_KEY")}
            try:
                # 1. No keys -> unavailable + 503
                self.assertEqual(transcribe_status(cfg), {"available": False, "provider": "none"})
                r_none = transcribe_audio(cfg, b"OggS" + b"\x00" * 300, "audio/webm", ["Northstar"])
                self.assertEqual(r_none["status"], 503)
                self.assertFalse(r_none["ok"])

                # /api/status exposes transcribe.available=False even with fake TTS
                speech = SpeechEngine(cfg, synthesize_fn=lambda text, voice, style: _fake_pcm_for_sentences(text))
                srv, ctx = create_app(cfg, store=LibraryStore(cfg), speech=speech)
                st_thread = threading.Thread(target=srv.serve_forever, daemon=True)
                st_thread.start()
                try:
                    status_json = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/status").read())
                    self.assertEqual(status_json["transcribe"], {"available": False, "provider": "none"})
                finally:
                    ctx["lookahead"].shutdown()
                    srv.shutdown()
                    srv.server_close()

                # 2. Only OPENAI_API_KEY -> uses OpenAI fallback with keywords[] (filtering <bad>)
                keys_file.write_text("OPENAI_API_KEY=sk-test-openai\n", encoding="utf-8")
                self.assertEqual(transcribe_status(cfg)["provider"], "openai")
                self.assertTrue(transcribe_status(cfg)["available"])
                r_oa = transcribe_audio(cfg, b"\x1aE\xdf\xa3" + b"\x01" * 300, "audio/webm;codecs=opus", ["Northstar", "<bad>"])
                self.assertEqual(r_oa["status"], 200)
                self.assertEqual(r_oa["provider"], "openai")
                self.assertEqual(r_oa["text"], "OpenAI fallback words.")
                self.assertEqual(len(captured["openai"]), 1)
                auth, _ct, body_bytes = captured["openai"][0]
                self.assertEqual(auth, "Bearer sk-test-openai")
                self.assertIn(b'name="model"\r\n\r\ngpt-transcribe', body_bytes)
                self.assertIn(b'name="keywords[]"\r\n\r\nNorthstar', body_bytes)
                self.assertNotIn(b"<bad>", body_bytes)

                # 3. Both GEMINI_API_KEY and OPENAI_API_KEY -> prefers Google Gemini
                keys_file.write_text("GEMINI_API_KEY=gm-test-key\nOPENAI_API_KEY=sk-test-openai\n", encoding="utf-8")
                self.assertEqual(transcribe_status(cfg)["provider"], "google")
                r_gm = transcribe_audio(cfg, b"\x1aE\xdf\xa3" + b"\x02" * 300, "audio/webm", ["Northstar", "Elena Vance"])
                self.assertEqual(r_gm["status"], 200)
                self.assertEqual(r_gm["provider"], "google")
                self.assertEqual(r_gm["model"], "gemini-transcribe-1")
                self.assertEqual(r_gm["text"], "Gemini fallback words.")
                self.assertEqual(len(captured["gemini"]), 1)
                g_key, g_body = captured["gemini"][0]
                self.assertEqual(g_key, "gm-test-key")
                self.assertEqual(g_body["model"], "gemini-transcribe-1")
                self.assertEqual(g_body["generation_config"]["transcription_config"]["custom_vocabulary"], ["Northstar", "Elena Vance"])
            finally:
                for k, v in saved_env.items():
                    if v is not None:
                        os.environ[k] = v
        finally:
            up.shutdown()
            up.server_close()

    def test_library_folder_default_preserved_rescan_and_never_touches_files(self) -> None:
        """Existing 30_LIBRARY/Books stays default without rewriting library.json;
        fresh vaults default to Books without creating it on boot; switching folders
        rescans, persists across restarts, keeps notes beside books, and never moves,
        renames, or deletes any book files."""
        # 1. Existing legacy vault (from setUp: 30_LIBRARY/Books exists with 3 books)
        cfg_legacy = Config()
        store_legacy = LibraryStore(cfg_legacy)
        info = store_legacy.get_folder_info()
        self.assertEqual(info["path"], "30_LIBRARY/Books")
        self.assertEqual(info["source"], "legacy")
        self.assertTrue(info["configured"])
        self.assertTrue(info["exists"])
        self.assertEqual(info["book_count"], 3)

        # Save a place + mark on one book, record raw library.json bytes, and verify reboot leaves it untouched
        epub_id = stable_book_id(self.epub_path.name)
        bmap = store_legacy.get_book_map(epub_id)
        first_sent = next(s["id"] for p in bmap["paragraphs"] if p["kind"] not in ("figure", "table", "heading") for s in p["sentences"])
        store_legacy.update_place(epub_id, {"unit_index": 2, "progress_pct": 12.5}, promote_reading=True)
        store_legacy.add_mark(epub_id, sent_id=first_sent, scope=1, color="rust", source="phone")
        raw_before_reboot = cfg_legacy.library_path.read_bytes()
        self.assertNotIn(b"books_folder", raw_before_reboot)

        store_legacy_2 = LibraryStore(Config())
        self.assertEqual(store_legacy_2.get_folder_info()["path"], "30_LIBRARY/Books")
        self.assertEqual(cfg_legacy.library_path.read_bytes(), raw_before_reboot)

        # Snapshot original book files (names + sha256) in 30_LIBRARY/Books
        def _dir_snapshot(d: Path) -> dict[str, str]:
            return {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(d.iterdir())
                if p.is_file()
            }

        orig_legacy_snap = _dir_snapshot(self.books_dir)

        # Create a second folder in the vault with its own book, plus system/hidden dirs to ignore
        alt_dir = self.vault / "Reading" / "Shelf"
        alt_dir.mkdir(parents=True)
        alt_epub = alt_dir / "Alt Shelf Book.epub"
        _make_sample_epub(alt_epub)
        empty_dir = self.vault / "EmptyNotes"
        empty_dir.mkdir(parents=True)
        (self.vault / ".git").mkdir()
        (self.vault / "15_CONVERSATIONS").mkdir()
        (self.vault / "99_SYSTEM" / "secret").mkdir(parents=True)
        orig_alt_snap = _dir_snapshot(alt_dir)

        srv, ctx = create_app(Config(), store=store_legacy_2, speech=SpeechEngine(Config()))
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{port}"

        def _req(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urllib.request.Request(
                f"{base}{path}", data=data, method=method,
                headers={"Content-Type": "application/json"} if data is not None else {},
            )
            try:
                with urllib.request.urlopen(r, timeout=10) as res:
                    return int(res.status), json.loads(res.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return int(exc.code), json.loads(exc.read().decode("utf-8"))

        try:
            # GET /api/folder skips hidden & system dirs, ranks folders with books first
            st, fdata = _req("GET", "/api/folder")
            self.assertEqual(st, 200)
            self.assertEqual(fdata["folder"]["path"], "30_LIBRARY/Books")
            listed_paths = [row["path"] for row in fdata["folders"]]
            self.assertIn("30_LIBRARY/Books", listed_paths)
            self.assertIn("Reading/Shelf", listed_paths)
            self.assertIn("EmptyNotes", listed_paths)
            self.assertFalse(any(p.startswith((".git", "15_CONVERSATIONS", "99_SYSTEM")) for p in listed_paths))
            counts_by_path = {row["path"]: row["book_count"] for row in fdata["folders"]}
            self.assertEqual(counts_by_path["30_LIBRARY/Books"], 3)
            self.assertEqual(counts_by_path["Reading/Shelf"], 1)
            self.assertEqual(counts_by_path["EmptyNotes"], 0)
            self.assertLess(listed_paths.index("Reading/Shelf"), listed_paths.index("EmptyNotes"))

            # Reject unsafe/invalid paths and missing folders when create=False
            for bad in ("", " ", "/etc/passwd", "../outside", "Books/../../etc", "15_CONVERSATIONS", "99_SYSTEM/Loam", ".git"):
                bst, _ = _req("PUT", "/api/folder", {"path": bad, "create": True})
                self.assertEqual(bst, 400, f"Expected 400 for {bad!r}")

            nst, nbody = _req("PUT", "/api/folder", {"path": "BrandNewShelf", "create": False})
            self.assertEqual(nst, 400)
            self.assertEqual(nbody.get("code"), "folder_not_found")
            self.assertFalse((self.vault / "BrandNewShelf").exists())

            # Switch to Reading/Shelf -> rescans, shows only Alt Shelf Book, leaves 30_LIBRARY/Books untouched
            sst, sbody = _req("PUT", "/api/folder", {"path": "Reading/Shelf"})
            self.assertEqual(sst, 200)
            self.assertEqual(sbody["folder"]["path"], "Reading/Shelf")
            self.assertEqual(sbody["total"], 1)
            alt_book = sbody["books"][0]
            self.assertEqual(alt_book["filename"], "Alt Shelf Book.epub")
            self.assertEqual(alt_book["file_path"], "Reading/Shelf/Alt Shelf Book.epub")
            self.assertTrue(alt_book["note_path"].startswith("Reading/Shelf/"))

            # Files in BOTH folders are byte-identical (nothing moved, renamed, or deleted)
            self.assertEqual(_dir_snapshot(self.books_dir), orig_legacy_snap)
            self.assertEqual(_dir_snapshot(alt_dir), orig_alt_snap)

            # Adding a mark writes the book note beside Alt Shelf Book in Reading/Shelf, with relative ink path
            alt_id = alt_book["id"]
            alt_map = ctx["store"].get_book_map(alt_id)
            alt_sent = next(s["id"] for p in alt_map["paragraphs"] if p["kind"] not in ("figure", "table", "heading") for s in p["sentences"])
            mst, mbody = _req("POST", f"/api/books/{alt_id}/marks", {
                "sent_id": alt_sent,
                "source": "remarkable",
                "kind": "margin_note",
                "ink_image": "98_ATTACHMENTS/remarkable/test/p1.png",
                "spoken_text": "Margin note",
            })
            self.assertEqual(mst, 201)
            self.assertTrue(mbody["note_path"].startswith("Reading/Shelf/"))
            self.assertTrue((self.vault / mbody["note_path"]).is_file())
            self.assertIn("../../98_ATTACHMENTS/remarkable/test/p1.png", (self.vault / mbody["note_path"]).read_text(encoding="utf-8"))

            # MCP stdio tool list & responses contain zero "Michael" and zero "30_LIBRARY/Books"
            mcp_env = dict(os.environ)
            mcp_env["LOAM_PLUGIN_URL"] = base
            mcp_env["LOAM_AGENT"] = "reader"
            proc = subprocess.Popen(
                [sys.executable, str(PLUGIN_DIR / "tools" / "reading_mcp.py")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, env=mcp_env,
            )
            try:
                assert proc.stdin and proc.stdout
                msgs = [
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "reading_list", "arguments": {}}},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "reading_book", "arguments": {"book": alt_id}}},
                ]
                for m in msgs:
                    proc.stdin.write(json.dumps(m) + "\n")
                proc.stdin.flush()
                replies = {r["id"]: r for r in (json.loads(proc.stdout.readline()) for _ in msgs)}
                tools_blob = json.dumps(replies[2]["result"]["tools"])
                self.assertNotIn("michael", tools_blob.lower())
                self.assertNotIn("30_library/books", tools_blob.lower())
                list_text = replies[3]["result"]["content"][0]["text"]
                self.assertIn("Reading/Shelf", list_text)
                self.assertNotIn("30_LIBRARY/Books", list_text)
                book_text = replies[4]["result"]["content"][0]["text"]
                self.assertIn("File: Reading/Shelf/Alt Shelf Book.epub", book_text)
                self.assertNotIn("30_LIBRARY/Books", book_text)
            finally:
                proc.terminate()
                proc.wait(timeout=5)

            # Create a 1-level folder with create=True and verify 1-level relative ink link
            cst, cbody = _req("PUT", "/api/folder", {"path": "Books", "create": True})
            self.assertEqual(cst, 200)
            self.assertTrue((self.vault / "Books").is_dir())
            self.assertEqual(cbody["total"], 0)
            # Persists across restart
            restarted = LibraryStore(Config())
            self.assertEqual(restarted.get_folder_info()["path"], "Books")

            # Add book into 1-level Books and verify ink relpath uses ../98_ATTACHMENTS/
            one_epub = self.vault / "Books" / "One Level.epub"
            _make_sample_epub(one_epub)
            restarted.scan_library()
            one_id = stable_book_id(one_epub.name)
            one_map = restarted.get_book_map(one_id)
            one_sent = next(s["id"] for p in one_map["paragraphs"] if p["kind"] not in ("figure", "table", "heading") for s in p["sentences"])
            one_mark = restarted.add_mark(
                one_id, sent_id=one_sent, source="remarkable", kind="margin_note",
                ink_image="98_ATTACHMENTS/remarkable/test/p2.png", spoken_text="One level",
            )
            self.assertIn("../98_ATTACHMENTS/remarkable/test/p2.png", Path(one_mark["note_file"]).read_text(encoding="utf-8"))
            self.assertNotIn("../../98_ATTACHMENTS/", Path(one_mark["note_file"]).read_text(encoding="utf-8"))

            # Switch back to 30_LIBRARY/Books -> original place, status, marks restored, files untouched!
            bst, bbody = _req("PUT", "/api/folder", {"path": "30_LIBRARY/Books"})
            self.assertEqual(bst, 200)
            self.assertEqual(bbody["total"], 3)
            restored = next(b for b in bbody["books"] if b["id"] == epub_id)
            self.assertEqual(restored["status"], "reading")
            self.assertEqual(restored["place"]["unit_index"], 2)
            self.assertEqual(restored["mark_count"], 1)
            self.assertEqual(_dir_snapshot(self.books_dir), orig_legacy_snap)
            self.assertEqual(alt_epub.read_bytes(), (alt_dir / "Alt Shelf Book.epub").read_bytes())
        finally:
            ctx["lookahead"].shutdown()
            srv.shutdown()
            srv.server_close()

        # 2. Brand-new empty vault: defaults to Books without auto-creating Books or 30_LIBRARY/Books,
        # standalone without read-aloud samples, service discovery, or API keys (also simulates older Loam)
        fresh_tmp = Path(tempfile.mkdtemp(prefix="reading-fresh-"))
        saved_env = {k: os.environ.get(k) for k in ("LOAM_VAULT", "LOAM_VAULT_DATA_DIR", "LOAM_PLUGIN_PRIVATE", "LOAM_PLUGIN_DATA", "LOAM_PLUGIN_SERVICES_URL", "REMARKABLE_SERVICE_URL", "READING_BOOKS_DIR", "READING_FALLBACK_SAMPLES_DIR")}
        try:
            fresh_vault = fresh_tmp / "vault"
            fresh_vault.mkdir()
            os.environ["LOAM_VAULT"] = str(fresh_vault)
            os.environ["LOAM_VAULT_DATA_DIR"] = str(fresh_vault / "99_SYSTEM" / "Loam" / "data" / "reading")
            os.environ["LOAM_PLUGIN_PRIVATE"] = str(fresh_tmp / "private")
            os.environ["LOAM_PLUGIN_DATA"] = str(fresh_tmp / "data")
            for k in ("LOAM_PLUGIN_SERVICES_URL", "REMARKABLE_SERVICE_URL", "READING_BOOKS_DIR", "READING_FALLBACK_SAMPLES_DIR"):
                os.environ.pop(k, None)

            fcfg = Config()
            fsrv, fctx = create_app(fcfg)
            fport = fsrv.server_address[1]
            ft = threading.Thread(target=fsrv.serve_forever, daemon=True)
            ft.start()
            fbase = f"http://127.0.0.1:{fport}"
            try:
                self.assertFalse((fresh_vault / "Books").exists())
                self.assertFalse((fresh_vault / "30_LIBRARY").exists())

                status_body = json.loads(urllib.request.urlopen(f"{fbase}/api/status").read())
                self.assertFalse(status_body["speech"]["available"])
                self.assertFalse(status_body["remarkable_available"])
                self.assertEqual(status_body["library_folder"]["path"], "Books")
                self.assertFalse(status_body["library_folder"]["exists"])
                self.assertFalse(status_body["library_folder"]["configured"])
                self.assertEqual(status_body["book_count"], 0)

                voice_body = json.loads(urllib.request.urlopen(f"{fbase}/api/voice").read())
                self.assertEqual(voice_body["sample_preview"]["mode"], "none")
                self.assertIsNone(voice_body["sample_preview"]["text"])
                self.assertTrue(all(not v["has_fallback_sample"] for v in voice_body["voices"]))

                # Gateway returning empty services list or 404 (older Loam) must keep remarkable_available=False with no errors
                gw_mode = {"status": 200}

                class StubGateway(BaseHTTPRequestHandler):
                    def log_message(self, fmt, *args):
                        pass
                    def do_GET(self):
                        if gw_mode["status"] == 404:
                            raw = b"a plugin's address is /x/<id>/\n"
                            self.send_response(404)
                            self.send_header("Content-Type", "text/plain; charset=utf-8")
                        else:
                            raw = json.dumps({"services": []}).encode()
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)

                gsrv = ThreadingHTTPServer(("127.0.0.1", 0), StubGateway)
                gt = threading.Thread(target=gsrv.serve_forever, daemon=True)
                gt.start()
                try:
                    os.environ["LOAM_PLUGIN_SERVICES_URL"] = f"http://127.0.0.1:{gsrv.server_address[1]}/v1/plugin-services"
                    st_after_gw = json.loads(urllib.request.urlopen(f"{fbase}/api/status").read())
                    self.assertTrue(st_after_gw["ok"])
                    self.assertFalse(st_after_gw["remarkable_available"])

                    gw_mode["status"] = 404
                    fctx["remarkable"]._cache["known"] = False
                    st_old_gw = json.loads(urllib.request.urlopen(f"{fbase}/api/status").read())
                    self.assertTrue(st_old_gw["ok"])
                    self.assertFalse(st_old_gw["remarkable_available"])
                    self.assertIsNone(fctx["remarkable"].discover())
                finally:
                    os.environ.pop("LOAM_PLUGIN_SERVICES_URL", None)
                    gsrv.shutdown()
                    gsrv.server_close()

                # Uploading a book into fresh vault creates Books, pins books_folder, and returns no_key on /audio
                sample_file = fresh_tmp / "First Book.epub"
                _make_sample_epub(sample_file)
                up_req = urllib.request.Request(
                    f"{fbase}/api/books/upload?source=upload",
                    data=sample_file.read_bytes(),
                    method="POST",
                    headers={"Content-Type": "application/epub+zip", "X-Filename": "First Book.epub"},
                )
                up_res = json.loads(urllib.request.urlopen(up_req).read())
                self.assertTrue((fresh_vault / "Books" / "First Book.epub").is_file())
                self.assertEqual(up_res["book"]["file_path"], "Books/First Book.epub")
                lib_doc = json.loads(fcfg.library_path.read_text(encoding="utf-8"))
                self.assertEqual(lib_doc.get("books_folder"), "Books")

                units_res = json.loads(urllib.request.urlopen(f"{fbase}/api/books/{up_res['book']['id']}/units?from=0&count=5").read())
                uid = units_res["units"][0]["id"]
                areq = urllib.request.Request(
                    f"{fbase}/api/books/{up_res['book']['id']}/units/{uid}/audio",
                    data=json.dumps({"voice": "Aoede"}).encode(),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(areq)
                self.assertEqual(cm.exception.code, 503)
                err_body = json.loads(cm.exception.read().decode("utf-8"))
                self.assertEqual(err_body.get("code"), "no_key")
                self.assertIn("OpenAI", err_body.get("error", ""))

                # READING_BOOKS_DIR locks folder (409 on PUT /api/folder)
                os.environ["READING_BOOKS_DIR"] = str(fresh_vault / "LockedBooks")
                lcfg = Config()
                lsrv, lctx = create_app(lcfg)
                lt = threading.Thread(target=lsrv.serve_forever, daemon=True)
                lt.start()
                try:
                    lbase = f"http://127.0.0.1:{lsrv.server_address[1]}"
                    lst = json.loads(urllib.request.urlopen(f"{lbase}/api/folder").read())
                    self.assertTrue(lst["folder"]["from_env"])
                    lreq = urllib.request.Request(
                        f"{lbase}/api/folder",
                        data=json.dumps({"path": "Other", "create": True}).encode(),
                        method="PUT",
                        headers={"Content-Type": "application/json"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as lcm:
                        urllib.request.urlopen(lreq)
                    self.assertEqual(lcm.exception.code, 409)
                finally:
                    lctx["lookahead"].shutdown()
                    lsrv.shutdown()
                    lsrv.server_close()
            finally:
                fctx["lookahead"].shutdown()
                fsrv.shutdown()
                fsrv.server_close()

            # Check prompt.md contains zero "Michael" and zero "30_LIBRARY/Books"
            prompt_text = (PLUGIN_DIR / "prompt.md").read_text(encoding="utf-8")
            self.assertNotIn("michael", prompt_text.lower())
            self.assertNotIn("30_library/books", prompt_text.lower())
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            shutil.rmtree(fresh_tmp, ignore_errors=True)

    def test_two_tablets_one_book(self) -> None:
        """One book on two tablets: a state each, one shared place, and one mark for the same
        sentence highlighted on both."""
        from remarkable_client import RemarkableClient

        cfg = Config()
        store = LibraryStore(cfg)
        bid = store.list_books()[0]["id"]
        paras = [p for p in store.get_book_map(bid)["paragraphs"] if p.get("sentences") and p.get("kind") == "body"] or [
            p for p in store.get_book_map(bid)["paragraphs"] if p.get("sentences")
        ]
        p0, p1 = paras[0], paras[1]
        client = RemarkableClient(store)

        def merge(doc: dict) -> None:
            client._merge_doc(bid, store.get_book_record(bid), {"external_id": bid, "on_device": True, "state": "synced", **doc})

        def hl(doc_id: str, page: int, p: dict, h: str = "aa") -> dict:
            s = p["sentences"][0]
            return {
                "external_id": f"rm:{doc_id}:hl:pg{page}:{h}", "kind": "highlight", "page": page, "para_id": p["id"],
                "sent_id": s["id"], "scope": 1, "text": s["text"], "raw_text": s["text"], "candidate_para_ids": [p["id"]],
            }

        # A record from before tablets had their own becomes the first tablet's copy
        with store._lock:
            store._data["books"][bid]["remarkable"] = {
                "on_remarkable": True, "remarkable_doc_id": "D1", "state": "synced", "device_model": "paper_pro",
                "tablet_page": 12, "annotations_revision": 0,
            }
            store._data["books"][bid]["remarkable_place"] = {"page": 12, "para_id": p1["id"], "at": "2098-01-01T00:00:00Z"}
        merge({"doc_id": None, "device_model": "move", "on_device": False, "state": "preparing"})
        self.assertEqual(store.get_book_summary(bid)["remarkable_place"]["device"], "paper_pro")
        self.assertEqual(store.get_book_summary(bid)["remarkable"]["copies"]["paper_pro"]["tablet_page"], 12)

        store.set_remarkable_status({"devices": [{"id": "paper_pro"}, {"id": "move"}]})
        pro = {"doc_id": "D1", "device_model": "paper_pro", "tablet_page": 12}
        move = {"doc_id": "D2", "device_model": "move", "tablet_page": 20}
        merge({**pro, "annotations_revision": 1, "annotations": [hl("D1", 12, p0)]})
        note = store.note_path_for(store.get_book_record(bid))
        self.assertIn("reMarkable · p. 12", note.read_text(encoding="utf-8"))
        merge({**move, "annotations_revision": 1, "annotations": [hl("D2", 20, p0, "bb"), hl("D2", 21, p1, "cc")]})
        marks = [m for m in store.get_book_record(bid)["marks"] if m.get("source") == "remarkable"]
        self.assertEqual([(m["device"], m["page"]) for m in marks], [("paper_pro", 12), ("move", 21)])
        md = note.read_text(encoding="utf-8")
        self.assertIn("reMarkable Paper Pro · p. 12", md)
        self.assertIn("reMarkable Move · p. 21", md)
        # Seen again, still one
        merge({**move, "annotations_revision": 2, "annotations": [hl("D2", 20, p0, "bb"), hl("D2", 21, p1, "cc")]})
        self.assertEqual(len([m for m in store.get_book_record(bid)["marks"] if m.get("source") == "remarkable"]), 2)

        rm = store.get_book_summary(bid)["remarkable"]
        self.assertEqual((rm["copies"]["paper_pro"]["tablet_page"], rm["copies"]["move"]["tablet_page"]), (12, 20))

        # The Move's page is offered; the Pro having none does not clear it, nor does an older one replace it
        at = lambda d: f"2099-01-0{d}T00:00:00Z"
        merge({**move, "place": {"page": 30, "para_id": p1["id"], "at": at(2)}})
        merge(pro)
        merge({**pro, "place": {"page": 5, "para_id": p0["id"], "at": at(1)}})
        place = store.get_book_summary(bid)["remarkable_place"]
        self.assertEqual((place["page"], place["device"]), (30, "move"))
        self.assertIsNotNone(place["progress_pct"])
        self.assertIn("chapter_title", place)

        # One copy failing is said once, and the other stays usable
        merge({**move, "state": "failed", "error": "Couldn't send"})
        rm = store.get_book_summary(bid)["remarkable"]
        self.assertEqual((rm["state"], rm["copies"]["paper_pro"]["state"]), ("failed", "synced"))
        self.assertTrue(rm["on_remarkable"])

        # Taking it off one tablet leaves the other, and a fresh copy's marks count from the start
        calls: list[dict] = []
        client.call = lambda m, rest, body=None, **k: (calls.append(body) or (200, {"ok": True}))  # type: ignore[method-assign]
        self.assertEqual(client.remove_book(bid, device="move")[0], 200)
        self.assertEqual(calls[-1]["device"], "move")
        summary = store.get_book_summary(bid)
        self.assertEqual((list(summary["remarkable"]["copies"]), summary["remarkable"]["state"]), (["paper_pro"], "synced"))
        self.assertIsNone(summary["remarkable_place"])
        merge({"doc_id": "D3", "device_model": "paper_pro", "annotations_revision": 1, "annotations": [hl("D3", 12, p0, "zz"), hl("D3", 14, p1, "yy")]})
        self.assertEqual(len([m for m in store.get_book_record(bid)["marks"] if m.get("source") == "remarkable"]), 2)
        self.assertEqual(store.get_book_summary(bid)["remarkable"]["copies"]["paper_pro"]["annotations_revision"], 1)

        # Deleted on the only tablet: the note says so; still on another: it does not
        merge({**move, "doc_id": "D4"})
        merge({"doc_id": "D3", "device_model": "paper_pro", "on_device": False, "removed_on_device": True, "state": "none"})
        self.assertFalse(store.get_book_summary(bid)["remarkable"]["removed_from_remarkable"])
        merge({**move, "doc_id": "D4", "on_device": False, "removed_on_device": True, "state": "none"})
        self.assertTrue(store.get_book_summary(bid)["remarkable"]["removed_from_remarkable"])

    def test_remarkable_place_lifecycle_dismiss_reconcile_and_tablet_page(self) -> None:
        """update_place & remove_book clear remarkable_place; _merge_doc validates freshness,
        same-paragraph, off-device, dismissed (page, at), and tablet_page; push_place_async
        updates tablet_page; dismiss endpoint persists across pulls until a genuine tablet move."""
        from remarkable_client import RemarkableClient

        cfg = Config()
        store = LibraryStore(cfg)
        books = store.list_books()
        self.assertTrue(books)
        bid = books[0]["id"]
        bmap = store.get_book_map(bid)
        paras = [p for p in bmap["paragraphs"] if p.get("sentences")]
        self.assertGreaterEqual(len(paras), 3)
        p0, p1, p2 = paras[0], paras[1], paras[2]

        # Mock remarkable.sync v2 service for remove_book, push_place_async, and dismiss endpoint
        push_response = {"ok": True, "mode": "write", "page": 114, "tablet_page": 114, "fallback_page": None}
        rm_calls: list[tuple[str, str, dict]] = []

        class _MockRmHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(n).decode("utf-8") if n else "{}"
                body = json.loads(raw) if raw else {}
                rm_calls.append(("POST", self.path, body))
                if self.path.endswith("/remove"):
                    out = {"ok": True, "trashed": True}
                elif self.path.endswith("/place"):
                    out = dict(push_response)
                else:
                    out = {"ok": True}
                data = json.dumps(out).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        rm_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockRmHandler)
        rm_port = rm_srv.server_address[1]
        threading.Thread(target=rm_srv.serve_forever, daemon=True).start()

        prev_rm_url = os.environ.get("REMARKABLE_SERVICE_URL")
        os.environ["REMARKABLE_SERVICE_URL"] = f"http://127.0.0.1:{rm_port}"
        srv = None
        ctx = None
        try:
            srv, ctx = create_app(cfg, store=store)
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            rm_client: RemarkableClient = ctx["remarkable"]

            # 1. Start synced on device with a valid newer tablet place -> accepted & sets tablet_page
            doc_new = {
                "external_id": bid,
                "doc_id": "rm-doc-life",
                "on_device": True,
                "removed_on_device": False,
                "state": "synced",
                "tablet_page": 87,
                "last_rm_page": 87,
                "place": {
                    "page": 87,
                    "para_id": p1["id"],
                    "first_line": p1["text"][:80],
                    "at": "2026-12-06T18:51:36Z",
                },
            }
            rec = store.get_book_record(bid)
            assert rec is not None
            rm_client._merge_doc(bid, rec, doc_new)
            bsum = store.get_book_summary(bid)
            self.assertEqual(bsum["remarkable_place"]["page"], 87)
            self.assertEqual(bsum["remarkable"]["tablet_page"], 87)

            # 2. store.update_place clears remarkable_place immediately
            bsum2 = store.update_place(
                bid,
                {"unit_index": 0, "para_id": p0["id"], "sent_id": p0["sentences"][0]["id"], "progress_pct": 12.0},
                promote_reading=True,
            )
            self.assertIsNone(bsum2["remarkable_place"])

            # 3. _merge_doc ignores stale/older remote_place (Dec 6 < local updated_at now) while syncing tablet_page
            rec = store.get_book_record(bid)
            assert rec is not None
            rm_client._merge_doc(bid, rec, {
                **doc_new,
                "tablet_page": 114,
                "last_pushed_at": "2026-12-07T17:05:57Z",
            })
            bsum3 = store.get_book_summary(bid)
            self.assertIsNone(bsum3["remarkable_place"])
            self.assertEqual(bsum3["remarkable"]["tablet_page"], 114)

            # 4. _merge_doc ignores remote_place at the SAME para_id even with a future timestamp
            rec = store.get_book_record(bid)
            assert rec is not None
            rm_client._merge_doc(bid, rec, {
                **doc_new,
                "tablet_page": 114,
                "place": {
                    "page": 114,
                    "para_id": p0["id"],
                    "first_line": p0["text"][:80],
                    "at": "2099-01-01T00:00:00Z",
                },
            })
            self.assertIsNone(store.get_book_summary(bid)["remarkable_place"])

            # 5. _merge_doc accepts a genuinely newer tablet move on a different para_id
            rec = store.get_book_record(bid)
            assert rec is not None
            newer_place = {
                "page": 120,
                "para_id": p2["id"],
                "first_line": p2["text"][:80],
                "at": "2099-01-02T00:00:00Z",
            }
            rm_client._merge_doc(bid, rec, {
                **doc_new,
                "tablet_page": 120,
                "last_rm_page": 120,
                "place": newer_place,
            })
            bsum5 = store.get_book_summary(bid)
            self.assertEqual(bsum5["remarkable_place"]["page"], 120)
            self.assertEqual(bsum5["remarkable"]["tablet_page"], 120)

            # 6. POST /api/books/<id>/remarkable/place/dismiss clears banner and blocks repeat polls of same (page, at)
            dismiss_req = urllib.request.Request(
                f"{base}/api/books/{bid}/remarkable/place/dismiss",
                data=json.dumps({}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            dismiss_out = json.loads(urllib.request.urlopen(dismiss_req, timeout=10).read())
            self.assertTrue(dismiss_out["ok"])
            self.assertIsNone(dismiss_out["book"]["remarkable_place"])

            # Repeat pull of the exact same (page=120, at=2099-01-02...) does NOT resurface banner
            rec = store.get_book_record(bid)
            assert rec is not None
            rm_client._merge_doc(bid, rec, {
                **doc_new,
                "tablet_page": 120,
                "last_rm_page": 120,
                "place": newer_place,
            })
            self.assertIsNone(store.get_book_summary(bid)["remarkable_place"])

            # A genuine newer tablet move to page 125 DOES resurface the banner
            rec = store.get_book_record(bid)
            assert rec is not None
            moved_place = {
                "page": 125,
                "para_id": p1["id"],
                "first_line": p1["text"][:80],
                "at": "2099-01-03T00:00:00Z",
            }
            rm_client._merge_doc(bid, rec, {
                **doc_new,
                "tablet_page": 125,
                "last_rm_page": 125,
                "place": moved_place,
            })
            self.assertEqual(store.get_book_summary(bid)["remarkable_place"]["page"], 125)

            # 7. push_place_async updates book['remarkable']['tablet_page'] immediately on write response
            push_response.update({"ok": True, "mode": "write", "page": 132, "tablet_page": 132, "fallback_page": None})
            rm_client.push_place_async(bid, {"para_id": p2["id"], "updated_at": "2099-01-04T00:00:00Z"})
            for _ in range(40):
                if (store.get_book_summary(bid)["remarkable"] or {}).get("tablet_page") == 132:
                    break
                time.sleep(0.05)
            self.assertEqual(store.get_book_summary(bid)["remarkable"]["tablet_page"], 132)

            # 8. remove_book clears remarkable_place and tablet_page
            code, _out = rm_client.remove_book(bid)
            self.assertEqual(code, 200)
            bsum8 = store.get_book_summary(bid)
            self.assertFalse(bsum8["remarkable"]["on_remarkable"])
            self.assertIsNone(bsum8["remarkable_place"])
            self.assertIsNone(bsum8["remarkable"].get("tablet_page"))

            # 9. _merge_doc ignores remote_place when on_device is False
            rec = store.get_book_record(bid)
            assert rec is not None
            rm_client._merge_doc(bid, rec, {
                **doc_new,
                "on_device": False,
                "state": "none",
                "tablet_page": 10,
                "place": moved_place,
            })
            bsum9 = store.get_book_summary(bid)
            self.assertIsNone(bsum9["remarkable_place"])
            self.assertIsNone(bsum9["remarkable"].get("tablet_page"))

            # 10. reconcile_remarkable_places clears off-device stale remarkable_place & preserves valid untouched ones
            store.update_book_remarkable_meta(bid, {"on_remarkable": False, "tablet_page": 10})
            store.update_remarkable_place(bid, {"page": 10, "para_id": p1["id"], "first_line": "Old", "at": "2026-11-29T05:30:35Z"})
            cleaned = store.reconcile_remarkable_places()
            self.assertGreaterEqual(cleaned, 1)
            bsum10 = store.get_book_summary(bid)
            self.assertIsNone(bsum10["remarkable_place"])
            self.assertIsNone(bsum10["remarkable"].get("tablet_page"))

            # Valid untouched book (place=None, on_remarkable=True, pre-v2 migrated doc with place=None & last_rm_page=38)
            with store._lock:
                store._data["books"][bid]["place"] = None
                store._save_library()
            store.update_book_remarkable_meta(bid, {"on_remarkable": True, "state": "synced"})
            store.update_remarkable_place(bid, {"page": 38, "para_id": p1["id"], "first_line": "Legacy valid", "at": "2026-12-03T17:48:28Z"})
            self.assertEqual(store.reconcile_remarkable_places(), 0)
            rec = store.get_book_record(bid)
            assert rec is not None
            rm_client._merge_doc(bid, rec, {
                "external_id": bid,
                "doc_id": "rm-doc-legacy",
                "on_device": True,
                "removed_on_device": False,
                "state": "synced",
                "last_rm_page": 38,
                "last_pushed_at": None,
                "tablet_page": 38,
                "place": None,
            })
            bsum_leg = store.get_book_summary(bid)
            self.assertEqual(bsum_leg["remarkable_place"]["page"], 38)
            self.assertEqual(bsum_leg["remarkable"]["tablet_page"], 38)
        finally:
            if ctx is not None:
                ctx["stop_sweep"].set()
                ctx["lookahead"].shutdown()
            if srv is not None:
                srv.shutdown()
                srv.server_close()
            rm_srv.shutdown()
            rm_srv.server_close()
            if prev_rm_url is None:
                os.environ.pop("REMARKABLE_SERVICE_URL", None)
            else:
                os.environ["REMARKABLE_SERVICE_URL"] = prev_rm_url

    def test_openai_realtime_tts_fallback_status_and_synth(self) -> None:
        """OpenAI fallback uses gpt-realtime-2.1-mini over /v1/realtime and reports it in provider_status."""
        import base64
        import websockets.sync.server as ws_server
        from tts import OPENAI_TTS_MODEL, SpeechEngine, TTSError

        captured: dict[str, Any] = {}
        pcm_sample = b"\x01\x02" * 480  # 20ms of 24kHz 16-bit PCM

        def handler(ws: Any) -> None:
            captured["path"] = ws.request.path
            captured["auth"] = ws.request.headers.get("Authorization")
            ws.send(json.dumps({"type": "session.created", "session": {"id": "sess_test"}}))
            req_msg = json.loads(ws.recv(timeout=5))
            captured["req"] = req_msg
            if "trigger-error" in json.dumps(req_msg):
                ws.send(json.dumps({"type": "error", "error": {"code": "invalid_request", "message": "bad input"}}))
                return
            mid = len(pcm_sample) // 2
            ws.send(json.dumps({"type": "response.output_audio.delta", "delta": base64.b64encode(pcm_sample[:mid]).decode("ascii")}))
            ws.send(json.dumps({"type": "response.output_audio.delta", "delta": base64.b64encode(pcm_sample[mid:]).decode("ascii")}))
            ws.send(json.dumps({"type": "response.done", "response": {"status": "completed"}}))

        with ws_server.serve(handler, "127.0.0.1", 0) as srv:
            port = srv.socket.getsockname()[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                keys_file = self.tmp / "private" / "openai_only_keys.env"
                keys_file.parent.mkdir(parents=True, exist_ok=True)
                keys_file.write_text("OPENAI_API_KEY=sk-test-realtime\n", encoding="utf-8")
                cfg = Config()
                cfg.keys_file = keys_file
                cfg.openai_url = f"http://127.0.0.1:{port}"
                saved_env = {k: os.environ.pop(k, None) for k in ("READING_OVERRIDE_GEMINI_API_KEY", "READING_OVERRIDE_OPENAI_API_KEY")}
                try:
                    eng = SpeechEngine(cfg)
                    st = eng.provider_status()
                    self.assertEqual(st, {"available": True, "provider": "openai", "tts_model": OPENAI_TTS_MODEL})
                    self.assertEqual(OPENAI_TTS_MODEL, "gpt-realtime-2.1-mini")

                    pcm, rate = eng._openai_tts("Hello from the harbor.", "Aoede", "calm")
                    self.assertEqual(rate, 24000)
                    self.assertEqual(pcm, pcm_sample)
                    self.assertEqual(captured["path"], "/v1/realtime?model=gpt-realtime-2.1-mini")
                    self.assertEqual(captured["auth"], "Bearer sk-test-realtime")
                    self.assertEqual(captured["req"]["type"], "response.create")
                    self.assertEqual(captured["req"]["response"]["output_modalities"], ["audio"])
                    self.assertEqual(captured["req"]["response"]["audio"]["output"]["voice"], "marin")
                    self.assertEqual(captured["req"]["response"]["audio"]["output"]["format"], {"type": "audio/pcm", "rate": 24000})

                    with self.assertRaises(TTSError) as cm:
                        eng._openai_tts("Please trigger-error now.", "Charon", "calm")
                    self.assertIn("invalid_request", str(cm.exception))
                finally:
                    for k, v in saved_env.items():
                        if v is not None:
                            os.environ[k] = v
            finally:
                srv.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
