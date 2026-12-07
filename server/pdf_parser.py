"""PDF parser with running-head & page-number removal, broken-hyphen healing,
figure extraction, page-to-paragraph mapping, and local Tesseract OCR for scanned pages."""
from __future__ import annotations

import collections
import hashlib
import io
import re
import subprocess
from pathlib import Path
from typing import Any

from text_utils import (
    clean_book_title_from_filename,
    clean_for_speech,
    estimate_duration_s,
    normalize_whitespace,
    rejoin_broken_hyphens,
    split_sentences,
    stable_para_id,
    stable_sent_id,
    word_count,
)
from units import build_speech_units

PARSER_VERSION = 3

_PDF_FRONT_MATTER_RE = re.compile(
    r"^(?:cover|title(?:\s+page)?|copyright|colophon|(?:table\s+of\s+)?contents|toc|"
    r"dedication|praise(?:\s+for\b.*)?|also\s+by\b.*|list\s+of\s+(?:figures|tables|illustrations))$",
    re.IGNORECASE,
)
_PDF_COPYRIGHT_PROSE_RE = re.compile(
    r"(?:^\s*published\s+by\b|\bcopyright\s*(?:©|\(c\)|\d{4})|\ball\s+rights\s+reserved\b|\bisbn[\s:-]*97[89]\b)",
    re.IGNORECASE,
)

_PAGE_NUM_RE = re.compile(
    r"^(?:[-—–·•\s]*(?:page|p\.?|pg\.?)?\s*(?:\d{1,4}|[ivxlcdm]{1,7})(?:\s*(?:/|of)\s*\d{1,4})?[-—–·•\s]*)$",
    re.IGNORECASE,
)
_FIGURE_CAPTION_RE = re.compile(
    r"^(?:figure|fig\.?|chart|diagram|exhibit|graph|map|illustration|plate)\s*[\dA-Za-z.\-:]+",
    re.IGNORECASE,
)
_CHAPTER_HEADING_RE = re.compile(
    r"^(?:chapter\s+(?:\d+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten)\b|part\s+(?:\d+|[ivxlcdm]+)\b)",
    re.IGNORECASE,
)


def _header_template(text: str) -> str:
    """Normalize a header/footer candidate by masking page numbers and whitespace."""
    s = normalize_whitespace(text).lower()
    s = re.sub(r"\b\d+\b", "#", s)
    s = re.sub(r"\s+", " ", s).strip(" -—–|·•:")
    return s


def _save_pdf_cover(doc: Any, dest: Path) -> bool:
    try:
        from PIL import Image

        if len(doc) == 0:
            return False
        page = doc[0]
        pix = page.get_pixmap(dpi=110, alpha=False)
        with Image.open(io.BytesIO(pix.tobytes("png"))) as img:
            img = img.convert("RGB")
            img.thumbnail((420, 640))
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".tmp.webp")
            img.save(tmp, format="WEBP", quality=84)
            tmp.replace(dest)
            return True
    except Exception:
        return False


_PDF_META_NOISE_RE = re.compile(
    r"\b(?:copyright|published|press|university|department|laboratory|institute|school|"
    r"edition|printing|corrected|revised|foreword|preface|introduction|contents|chapter|"
    r"series|collection|papers|commentary|http|www\.|isbn|all\s+rights|table\s+of|"
    r"first|second|third|fourth|fifth|new\s+york|london|cambridge|stanford|springer|verlag|"
    r"january|february|march|april|may|june|july|august|september|october|oct|november|december|"
    r"no|volume|part|book|guide|smarter|faster|easier|way|build|application|world|real|"
    r"preasymptotics|epistemology|applications|technical|information|systems|electrical|engineering)\b",
    re.IGNORECASE,
)


def _infer_pdf_frontpage_meta(doc: Any, current_title: str, current_author: str, filename: str) -> tuple[str, str]:
    """Recover missing author or slug title from a PDF's opening title pages (read-only)."""
    title = current_title
    author = current_author
    title_is_slug = bool(title) and (title == title.lower() or ("-" in title and title.islower()))
    if author and not title_is_slug:
        return title, author

    t_words = set(re.findall(r"[a-z]{3,}", title.lower()))
    stem_tokens = [t.lower() for t in re.findall(r"[A-Za-z]{4,}", Path(filename).stem)]
    pages_lines: list[list[str]] = []
    for i in range(min(3, len(doc))):
        try:
            txt = doc[i].get_text("text") or ""
        except Exception:
            txt = ""
        lines = [normalize_whitespace(ln) for ln in txt.splitlines() if ln.strip()]
        pages_lines.append(lines)

    if not author:
        for lines in pages_lines:
            for ln in lines[:18]:
                m = re.match(r"^by\s+([A-Z][A-Za-z.\-’']+(?:\s+[A-Z][A-Za-z.\-’']+){0,3})$", ln)
                if m and not _PDF_META_NOISE_RE.search(m.group(1)):
                    author = m.group(1).strip()
                    break
            if author:
                break

    if not author:
        for lines in pages_lines:
            for ln in lines[:20]:
                if len(ln) > 50 or _PDF_META_NOISE_RE.search(ln):
                    continue
                words = ln.split()
                ln_words = set(re.findall(r"[a-z]{3,}", ln.lower()))
                if 2 <= len(words) <= 4 and all(re.match(r"^[A-Z][A-Za-z.\-’']*$", w) for w in words):
                    if any(tok in ln.lower() for tok in stem_tokens) and len(ln_words & t_words) <= 1 and len(ln_words - t_words) >= 1:
                        author = ln
                        break
            if author:
                break

    if not author:
        for lines in pages_lines:
            for ln in lines[:20]:
                if len(ln) < 5 or len(ln) > 42 or _PDF_META_NOISE_RE.search(ln):
                    continue
                if re.search(r"[\d:/@#()\[\]]", ln):
                    continue
                words = ln.split()
                if not (2 <= len(words) <= 3):
                    continue
                ln_words = set(re.findall(r"[a-z]{3,}", ln.lower()))
                if ln_words & t_words:
                    continue
                if all(re.match(r"^[A-Z](?:[a-z’'-]+|\.?)$", w) for w in words):
                    author = ln
                    break
                if all(re.match(r"^[A-Z]{2,}$", w) for w in words):
                    author = " ".join(w.title() for w in words)
                    break
            if author:
                break

    if title_is_slug and pages_lines:
        author_low = author.lower()
        key_toks = [t for t in stem_tokens if t not in author_low]
        if len(key_toks) >= 2:
            for ln in pages_lines[0][:12]:
                if len(ln) <= 85 and not re.search(r"copyright|http|www\.|buy this book", ln, re.I):
                    if sum(1 for t in key_toks if t in ln.lower()) >= 2:
                        title = ln
                        break

    return title, author


def extract_pdf_meta(pdf_path: Path, cover_dest: Path | None = None) -> dict[str, Any]:
    """Fast metadata + first-page cover render for library indexing."""
    import pymupdf

    fallback_title, fallback_author = clean_book_title_from_filename(pdf_path.name)
    title, author = fallback_title, fallback_author
    has_cover = False
    try:
        doc = pymupdf.open(pdf_path)
        try:
            meta = doc.metadata or {}
            t = normalize_whitespace(meta.get("title") or "")
            a = normalize_whitespace(meta.get("author") or "")
            if t and len(t) >= 2 and not re.fullmatch(r"microsoft word.*|untitled.*|document\d*", t, re.I):
                title = t
            if a and len(a) >= 2:
                author = a
            if not author or (title == title.lower()):
                title, author = _infer_pdf_frontpage_meta(doc, title, author, pdf_path.name)
            if cover_dest is not None:
                if cover_dest.is_file():
                    has_cover = True
                else:
                    has_cover = _save_pdf_cover(doc, cover_dest)
        finally:
            doc.close()
    except Exception:
        pass
    return {
        "title": title,
        "author": author,
        "language": "en",
        "has_cover": has_cover,
    }


def _page_needs_ocr(page: Any, text_chars: int) -> bool:
    """Detect scanned/image-only PDF pages: little selectable text plus substantial visual image."""
    if text_chars >= 40:
        return False
    rect = page.rect
    page_area = max(1.0, rect.width * rect.height)
    imgs = page.get_images(full=True)
    if not imgs:
        return False
    for info in imgs:
        xref = info[0]
        try:
            for bbox in page.get_image_rects(xref):
                if (bbox.width * bbox.height) / page_area >= 0.30:
                    return True
        except Exception:
            # If bbox lookup fails but there is an embedded image and ~no text, OCR it
            return True
    return text_chars < 10 and len(imgs) > 0


def _ocr_page_blocks(page: Any, tesseract_bin: str) -> list[dict[str, Any]]:
    """Render a scanned PDF page and run local Tesseract TSV OCR to recover
    positioned text blocks (preserving header/footer coordinates for stripping)."""
    dpi = 220
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    png_bytes = pix.tobytes("png")
    scale_y = page.rect.height / max(1.0, float(pix.height))
    scale_x = page.rect.width / max(1.0, float(pix.width))
    try:
        proc = subprocess.run(
            [tesseract_bin, "stdin", "stdout", "--psm", "3", "-l", "eng", "tsv"],
            input=png_bytes,
            capture_output=True,
            timeout=45,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []

    # Group words into (block_num, par_num, line_num)
    par_lines: dict[tuple[int, int], dict[int, list[tuple[float, float, float, float, str]]]] = (
        collections.defaultdict(lambda: collections.defaultdict(list))
    )
    lines_tsv = proc.stdout.decode("utf-8", errors="replace").splitlines()
    for row in lines_tsv[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        word = cols[11].strip()
        if not word:
            continue
        try:
            conf = float(cols[10])
            if conf < 15:
                continue
            bnum = int(cols[2])
            pnum = int(cols[3])
            lnum = int(cols[4])
            left = float(cols[6]) * scale_x
            top = float(cols[7]) * scale_y
            width = float(cols[8]) * scale_x
            height = float(cols[9]) * scale_y
        except ValueError:
            continue
        par_lines[(bnum, pnum)][lnum].append((left, top, left + width, top + height, word))

    blocks: list[dict[str, Any]] = []
    for key in sorted(par_lines):
        line_map = par_lines[key]
        lines_out: list[str] = []
        y0s, y1s, x0s, x1s = [], [], [], []
        for lnum in sorted(line_map):
            words = sorted(line_map[lnum], key=lambda item: item[0])
            line_text = " ".join(w[4] for w in words).strip()
            if not line_text:
                continue
            lines_out.append(line_text)
            x0s.append(min(w[0] for w in words))
            y0s.append(min(w[1] for w in words))
            x1s.append(max(w[2] for w in words))
            y1s.append(max(w[3] for w in words))
        if lines_out:
            blocks.append({
                "lines": lines_out,
                "x0": min(x0s),
                "y0": min(y0s),
                "x1": max(x1s),
                "y1": max(y1s),
                "font_size": 11.0,
                "ocr": True,
            })
    return blocks


def _extract_native_blocks(page: Any) -> list[dict[str, Any]]:
    """Extract positioned text blocks and dominant font size from a PDF page."""
    raw = page.get_text("dict")
    blocks: list[dict[str, Any]] = []
    for b in raw.get("blocks", []):
        if b.get("type") != 0:
            continue
        lines_out: list[str] = []
        sizes: list[float] = []
        for ln in b.get("lines", []):
            spans = ln.get("spans", [])
            parts = []
            for sp in spans:
                txt = sp.get("text", "")
                if txt:
                    parts.append(txt)
                    sz = sp.get("size")
                    if isinstance(sz, (int, float)) and sz > 0:
                        sizes.append(float(sz))
            line_str = "".join(parts).strip()
            if line_str:
                lines_out.append(line_str)
        if not lines_out:
            continue
        x0, y0, x1, y1 = b.get("bbox", (0.0, 0.0, 0.0, 0.0))
        dom_size = sorted(sizes)[len(sizes) // 2] if sizes else 11.0
        blocks.append({
            "lines": lines_out,
            "x0": float(x0),
            "y0": float(y0),
            "x1": float(x1),
            "y1": float(y1),
            "font_size": dom_size,
            "ocr": False,
        })
    # Reading order: top-to-bottom, left-to-right
    blocks.sort(key=lambda blk: (round(blk["y0"], 1), round(blk["x0"], 1)))
    return blocks


def _save_pdf_figure_crop(page: Any, rect: Any, dest: Path) -> bool:
    try:
        from PIL import Image

        pix = page.get_pixmap(clip=rect, dpi=150, alpha=False)
        with Image.open(io.BytesIO(pix.tobytes("png"))) as img:
            img = img.convert("RGB")
            img.thumbnail((1024, 1024))
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".tmp.png")
            img.save(tmp, format="PNG")
            tmp.replace(dest)
            return True
    except Exception:
        return False


def parse_pdf(
    pdf_path: Path,
    book_id: str,
    *,
    cover_dest: Path | None = None,
    figures_dir: Path | None = None,
    tesseract_bin: str = "tesseract",
) -> dict[str, Any]:
    """Parse a PDF into chapters, cleaned paragraphs, sentences, figures, and speech units."""
    import pymupdf

    fallback_title, fallback_author = clean_book_title_from_filename(pdf_path.name)
    doc = pymupdf.open(pdf_path)
    try:
        meta = doc.metadata or {}
        t = normalize_whitespace(meta.get("title") or "")
        a = normalize_whitespace(meta.get("author") or "")
        title = t if (t and len(t) >= 2 and not re.fullmatch(r"microsoft word.*|untitled.*|document\d*", t, re.I)) else fallback_title
        author = a if (a and len(a) >= 2) else fallback_author

        if cover_dest is not None and not cover_dest.is_file():
            _save_pdf_cover(doc, cover_dest)

        # Build chapter map from PDF TOC (level 1 entries)
        toc = doc.get_toc() or []
        toc_by_page: dict[int, str] = {}
        min_level = min((entry[0] for entry in toc), default=1)
        for level, ch_t, pno in toc:
            if level <= min_level and pno >= 1 and ch_t.strip():
                toc_by_page.setdefault(int(pno), normalize_whitespace(ch_t))

        num_pages = len(doc)
        page_blocks: list[tuple[int, float, list[dict[str, Any]]]] = []
        ocr_pages: list[int] = []
        body_sizes: list[float] = []

        # Pass 1: Extract blocks (running OCR on scanned pages) and collect header/footer statistics
        top_templates: collections.Counter[str] = collections.Counter()
        bot_templates: collections.Counter[str] = collections.Counter()

        # Check if this is primarily a native-text PDF so we don't OCR a cover graphic on page 1
        native_sample = sum(
            1
            for i in range(1, min(num_pages, 10))
            if len(doc[i].get_text().strip()) >= 80
        )
        mostly_native = num_pages >= 4 and native_sample >= 2

        for p_idx in range(num_pages):
            page = doc[p_idx]
            h = max(1.0, float(page.rect.height))
            blocks = _extract_native_blocks(page)
            total_chars = sum(len(" ".join(b["lines"])) for b in blocks)
            if not (p_idx == 0 and mostly_native) and _page_needs_ocr(page, total_chars):
                ocr_blks = _ocr_page_blocks(page, tesseract_bin)
                if ocr_blks:
                    blocks = ocr_blks
                    ocr_pages.append(p_idx + 1)
            page_blocks.append((p_idx + 1, h, blocks))

            for b in blocks:
                txt = rejoin_broken_hyphens(b["lines"])
                if not txt:
                    continue
                if b["y0"] < h * 0.13 and len(txt) <= 120:
                    tpl = _header_template(txt)
                    if tpl:
                        top_templates[tpl] += 1
                elif b["y1"] > h * 0.87 and len(txt) <= 120:
                    tpl = _header_template(txt)
                    if tpl:
                        bot_templates[tpl] += 1
                else:
                    if len(txt) >= 60:
                        body_sizes.append(b["font_size"])

        median_body_size = sorted(body_sizes)[len(body_sizes) // 2] if body_sizes else 11.0
        repeat_threshold = max(2, min(4, int(num_pages * 0.25))) if num_pages >= 3 else 2

        running_top = {tpl for tpl, cnt in top_templates.items() if cnt >= repeat_threshold}
        running_bot = {tpl for tpl, cnt in bot_templates.items() if cnt >= repeat_threshold}
        stripped_headers = sorted(running_top | running_bot)

        # Pass 2: Filter headers/footers/page numbers, detect figures, rejoin cross-page paragraphs
        paragraphs: list[dict[str, Any]] = []
        chapters: list[dict[str, Any]] = []
        sent_global_idx = 0
        fig_counter = 0

        def ensure_chapter(pno: int, heading_text: str | None = None) -> int:
            if pno in toc_by_page:
                want_title = toc_by_page[pno]
                if not chapters or chapters[-1]["title"] != want_title:
                    chapters.append({
                        "index": len(chapters),
                        "title": want_title,
                        "first_para_index": len(paragraphs),
                        "first_unit_index": 0,
                        "page": pno,
                    })
                return chapters[-1]["index"]
            if heading_text and _CHAPTER_HEADING_RE.match(heading_text):
                chapters.append({
                    "index": len(chapters),
                    "title": heading_text,
                    "first_para_index": len(paragraphs),
                    "first_unit_index": 0,
                    "page": pno,
                })
                return chapters[-1]["index"]
            if not chapters:
                chapters.append({
                    "index": 0,
                    "title": title or "Book",
                    "first_para_index": 0,
                    "first_unit_index": 0,
                    "page": pno,
                })
            return chapters[-1]["index"]

        def commit_para(
            ch_idx: int,
            kind: str,
            text: str,
            page_no: int,
            *,
            spoken_override: str | None = None,
            figure: dict[str, Any] | None = None,
        ) -> None:
            nonlocal sent_global_idx
            disp = normalize_whitespace(text)
            spoken_src = normalize_whitespace(spoken_override) if spoken_override is not None else clean_for_speech(disp)
            if not disp and not spoken_src:
                return
            p_idx = len(paragraphs)
            pid = stable_para_id(p_idx, disp or spoken_src)
            raw_sents = split_sentences(disp or spoken_src) if kind != "figure" else [disp or spoken_src]
            spoken_sents = split_sentences(spoken_src) if kind != "figure" else [spoken_src]
            if len(spoken_sents) != len(raw_sents):
                spoken_sents = [clean_for_speech(s) for s in raw_sents]
            sents = []
            for si, (st, sp) in enumerate(zip(raw_sents, spoken_sents)):
                sid = stable_sent_id(sent_global_idx, st)
                sents.append({
                    "id": sid,
                    "index": sent_global_idx,
                    "para_id": pid,
                    "para_sent_idx": si,
                    "text": st,
                    "spoken_text": sp or st,
                    "words": word_count(sp or st),
                    "est_s": estimate_duration_s(sp or st),
                })
                sent_global_idx += 1
            entry: dict[str, Any] = {
                "id": pid,
                "index": p_idx,
                "chapter_index": ch_idx,
                "kind": kind,
                "page": page_no,
                "text": disp or spoken_src,
                "sentences": sents,
            }
            if figure is not None:
                entry["figure"] = figure
            paragraphs.append(entry)

        # Accumulate raw cleaned blocks so we can heal cross-page split paragraphs cleanly
        staged: list[dict[str, Any]] = []

        for pno, h, blocks in page_blocks:
            page = doc[pno - 1]
            # Check for non-full-page embedded images (figures) on non-OCR pages
            page_img_rects: list[Any] = []
            if pno not in ocr_pages and pno > 1:
                page_area = max(1.0, page.rect.width * page.rect.height)
                for info in page.get_images(full=True):
                    try:
                        for r in page.get_image_rects(info[0]):
                            frac = (r.width * r.height) / page_area
                            if r.width >= 100 and r.height >= 80 and 0.03 <= frac <= 0.85:
                                page_img_rects.append(r)
                    except Exception:
                        pass

            used_fig_on_page = False
            for b in blocks:
                txt = rejoin_broken_hyphens(b["lines"])
                if not txt:
                    continue
                in_top = b["y0"] < h * 0.13
                in_bot = b["y1"] > h * 0.87
                if (in_top or in_bot) and _PAGE_NUM_RE.match(txt):
                    continue
                if in_top and len(txt) <= 120 and _header_template(txt) in running_top:
                    continue
                if in_bot and len(txt) <= 120 and _header_template(txt) in running_bot:
                    continue

                # Figure caption detection
                if _FIGURE_CAPTION_RE.match(txt) and len(txt) <= 400:
                    fig_counter += 1
                    fid = f"fig_{fig_counter:04d}_{hashlib.sha1(f'{pno}:{txt}'.encode()).hexdigest()[:6]}"
                    saved_rel: str | None = None
                    if figures_dir is not None and page_img_rects:
                        # Pick closest image rect above or near the caption
                        best_r = min(page_img_rects, key=lambda r: abs(r.y1 - b["y0"]))
                        out_img = figures_dir / book_id / f"{fid}.png"
                        if _save_pdf_figure_crop(page, best_r, out_img):
                            saved_rel = f"{book_id}/{fid}.png"
                    used_fig_on_page = True
                    staged.append({
                        "kind": "figure",
                        "page": pno,
                        "text": f"[Figure] {txt}",
                        "spoken": f"Figure. {txt}" + ("" if txt.endswith((".", "!", "?")) else "."),
                        "figure": {
                            "id": fid,
                            "image_path": saved_rel,
                            "caption": txt,
                            "alt": "",
                            "carries_argument": True,
                        },
                    })
                    continue

                is_heading = (
                    len(txt) <= 110
                    and (
                        b["font_size"] >= median_body_size * 1.22
                        or bool(_CHAPTER_HEADING_RE.match(txt))
                    )
                    and not txt.endswith(",")
                )
                if is_heading:
                    staged.append({"kind": "heading", "page": pno, "text": txt})
                    continue

                # Rejoin paragraph split across a page boundary
                if (
                    staged
                    and staged[-1]["kind"] == "paragraph"
                    and staged[-1]["page"] == pno - 1
                    and not re.search(r'[.!?:"\'”’)\]]$', staged[-1]["text"])
                    and txt[0].islower()
                ):
                    staged[-1]["text"] = rejoin_broken_hyphens([staged[-1]["text"], txt])
                    continue

                staged.append({"kind": "paragraph", "page": pno, "text": txt})

            # If page had a clear figure image with no detected caption text, note it
            if page_img_rects and not used_fig_on_page:
                fig_counter += 1
                fid = f"fig_{fig_counter:04d}_p{pno}"
                saved_rel = None
                if figures_dir is not None:
                    out_img = figures_dir / book_id / f"{fid}.png"
                    if _save_pdf_figure_crop(page, page_img_rects[0], out_img):
                        saved_rel = f"{book_id}/{fid}.png"
                staged.append({
                    "kind": "figure",
                    "page": pno,
                    "text": f"[Figure on page {pno}]",
                    "spoken": f"A figure on page {pno}, skipped.",
                    "figure": {
                        "id": fid,
                        "image_path": saved_rel,
                        "caption": "",
                        "alt": "",
                        "carries_argument": saved_rel is not None,
                    },
                })

        for item in staged:
            pno = item["page"]
            k = item["kind"]
            ch_idx = ensure_chapter(pno, item["text"] if k == "heading" else None)
            if k == "figure":
                commit_para(ch_idx, "figure", item["text"], pno, spoken_override=item["spoken"], figure=item["figure"])
            elif k == "heading":
                sp = clean_for_speech(item["text"])
                if sp and not sp.endswith((".", "!", "?", ":")):
                    sp += "."
                commit_para(ch_idx, "heading", item["text"], pno, spoken_override=sp)
            else:
                commit_para(ch_idx, "paragraph", item["text"], pno)

    finally:
        doc.close()

    units = build_speech_units(paragraphs)
    ch_first_unit: dict[int, int] = {}
    ch_first_text_unit: dict[int, int] = {}
    ch_first_prose: dict[int, str] = {}
    for u in units:
        ci = u["chapter_index"]
        ch_first_unit.setdefault(ci, u["unit_index"])
        if u.get("kind") not in ("figure", "table"):
            ch_first_text_unit.setdefault(ci, u["unit_index"])
            ch_first_prose.setdefault(ci, u.get("spoken_text", ""))
    for ch in chapters:
        ci = ch["index"]
        fu = ch_first_unit.get(ci, 0)
        ch["first_unit_index"] = fu
        ch["first_text_unit_index"] = ch_first_text_unit.get(ci, fu)
        fp = ch_first_prose.get(ci, "")
        ch["is_front_matter"] = bool(
            _PDF_FRONT_MATTER_RE.match(normalize_whitespace(ch.get("title") or ""))
            or (fp and _PDF_COPYRIGHT_PROSE_RE.search(fp[:400]))
        )

    start_ch = next((c for c in chapters if not c.get("is_front_matter")), chapters[0] if chapters else None)
    start_chapter_index = start_ch["index"] if start_ch else 0
    start_unit_index = (start_ch.get("first_text_unit_index", start_ch["first_unit_index"]) if start_ch else 0)

    total_words = sum(u["words"] for u in units)
    est_total_s = round(sum(u["est_duration_s"] for u in units), 1)
    return {
        "parser_version": PARSER_VERSION,
        "book_id": book_id,
        "filename": pdf_path.name,
        "format": "pdf",
        "title": title,
        "author": author,
        "language": "en",
        "chapters": chapters,
        "start_chapter_index": start_chapter_index,
        "start_unit_index": start_unit_index,
        "start_source": "after_front_matter" if start_chapter_index > 0 else "first_chapter",
        "paragraphs": paragraphs,
        "units": units,
        "total_words": total_words,
        "est_total_s": est_total_s,
        "ocr_pages": ocr_pages,
        "stripped_headers": stripped_headers,
    }
