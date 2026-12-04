"""EPUB 2/3 metadata, cover, figure, and structured paragraph/sentence parser."""
from __future__ import annotations

import hashlib
import io
import posixpath
import re
import warnings
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from text_utils import (
    clean_book_title_from_filename,
    clean_for_speech,
    estimate_duration_s,
    normalize_whitespace,
    split_sentences,
    stable_para_id,
    stable_sent_id,
    word_count,
)
from units import build_speech_units

PARSER_VERSION = 3

_FIGURE_CAPTION_RE = re.compile(
    r"^(?:figure|fig\.?|chart|diagram|exhibit|graph|map|illustration|plate|scheme)\s*[\dA-Za-z.\-:]+",
    re.IGNORECASE,
)
_TABLE_CAPTION_RE = re.compile(r"^table\s*[\dA-Za-z.\-:]+", re.IGNORECASE)
_DECORATIVE_NAME_RE = re.compile(
    r"(?:cover|logo|publisher|colophon|ornament|dingbat|divider|flourish|bullet|icon|spacer|bar|line|star|arrow|backad|advertisement|promo|title[\s_-]*page|sign[\s_-]*up)",
    re.IGNORECASE,
)
_FILENAME_ALT_RE = re.compile(r"^[\w\-./]+\.(?:jpe?g|png|gif|svg|webp|bmp|tif|tiff)$", re.IGNORECASE)

_NOTEREF_HINT_RE = re.compile(r"(?:noteref|fnref|footnote|endnote|ftn|nts|_fn|fn\d|note[_-]?\d)", re.IGNORECASE)
_SHORT_NOTE_MARKER_RE = re.compile(
    r"^\s*(?:[\*\†\‡§#]+|[\[\(]?[\*\†\‡§#]?\d{1,4}(?:[\s,–-]+\d{1,4})*[\]\)]?)\s*$"
)
_ORDINAL_OR_TM_RE = re.compile(r"^\s*(?:st|nd|rd|th|®|™|©)\s*$", re.IGNORECASE)
_MATH_PRECEDE_RE = re.compile(
    r"(?:\d|[=^×·/\(]|\b(?:cm|mm|km|ft|in|yd|mi|mc|kg|mg|ms|hz|m|x|y|z|n|r|R|e|c|π))\s*$"
)
_SPACE_BEFORE_PUNCT_RE = re.compile(r"(?<=[^\s.])\s+([,.;:!?])(?=\s|$|[”’\"'\)\]])")

_FRONT_MATTER_TITLE_RE = re.compile(
    r"^(?:"
    r"cover(?:\s+page|\s+image)?|half[\s-]*title(?:\s+page)?|title(?:\s+page)?|"
    r"copyright(?:\s+page)?|colophon|imprint|credits|permissions|"
    r"(?:table\s+of\s+)?contents|toc|navigation|"
    r"dedication|epigraph|praise(?:\s+for\b.*)?|acclaim(?:\s+for\b.*)?|"
    r"advance\s+praise(?:\s+for\b.*)?|endorsements|blurb|"
    r"also\s+by\b.*|other\s+books\b.*|books\s+by\b.*|by\s+the\s+same\s+author|"
    r"about\s+the\s+publisher|front\s*matter|"
    r"(?:table|list)\s+of\s+(?:illustrations|figures|tables|maps|charts)"
    r")$",
    re.IGNORECASE,
)
_FRONT_MATTER_FILE_RE = re.compile(
    r"(?:^|[_/-])(?:cvi|cov|cover|tp|title|titlepage|halftitle|htp|cop|copy|copyright|"
    r"toc|contents|nav|ded|dedication|praise|acclaim|also|backad|ad|ads|frontmatter|"
    r"table_of_illustration|illustrations|list_of_figures)(?:[_.-]|$)",
    re.IGNORECASE,
)
_COPYRIGHT_PROSE_RE = re.compile(
    r"(?:^\s*published\s+by\b|\bcopyright\s*(?:©|\(c\)|\d{4})|\ball\s+rights\s+reserved\b|"
    r"\blibrary\s+of\s+congress\b|\bcataloging-in-publication\b|\bisbn[\s:-]*97[89]\b)",
    re.IGNORECASE,
)


def _is_noteref_element(el: Tag) -> bool:
    epub_type = str(el.get("epub:type") or el.get("type") or "").lower()
    role = str(el.get("role") or "").lower()
    if "noteref" in epub_type or role == "doc-noteref":
        return True
    if "pagebreak" in epub_type or role == "doc-pagebreak":
        return True
    return False


def _preceding_text_in_block(node: Tag, root: Tag) -> str:
    """Return text immediately preceding `node` inside `root` (up to 16 chars)."""
    chunks: list[str] = []
    cur: Any = node
    while cur is not None and cur is not root:
        sib = cur.previous_sibling
        while sib is not None:
            if isinstance(sib, NavigableString):
                chunks.append(str(sib))
            elif isinstance(sib, Tag):
                chunks.append(sib.get_text("", strip=False))
            if sum(len(c) for c in chunks) >= 16:
                break
            sib = sib.previous_sibling
        if sum(len(c) for c in chunks) >= 16:
            break
        cur = cur.parent
    return "".join(reversed(chunks))[-16:]


def _clean_inline_tree_in_place(root: Tag) -> None:
    """Strip pagebreaks, EPUB3/ARIA noterefs, superscript footnote links, and
    prose footnote superscripts from `root` in-place (preserving ordinals like
    `20th`, trademarks `®`, and math exponents like `10²` / `mc²`), and replace
    `<br>` with a single space."""
    # 1. Explicit pagebreaks and EPUB3/ARIA noterefs
    for el in list(root.find_all(True)):
        if el.parent is None:
            continue
        if _is_noteref_element(el):
            el.decompose()

    # 2. Anchor links wrapping superscripts or marked as footnote/endnote refs
    for a in list(root.find_all("a")):
        if a.parent is None:
            continue
        txt = normalize_whitespace(a.get_text("", strip=False))
        if not txt:
            continue
        has_sup_only = bool(a.find("sup")) and normalize_whitespace(
            "".join(s.get_text("", strip=False) for s in a.find_all("sup"))
        ) == txt
        href = str(a.get("href") or "")
        cls = " ".join(a.get("class") or [])
        aid = str(a.get("id") or "")
        hint = _NOTEREF_HINT_RE.search(f"{href} {cls} {aid}") is not None
        if (has_sup_only and len(txt) <= 10 and not _ORDINAL_OR_TM_RE.match(txt)) or (
            hint and _SHORT_NOTE_MARKER_RE.match(txt)
        ):
            a.decompose()

    # 3. Remaining <sup> tags (either wrapping an <a> note link or bare prose note number)
    for sup in list(root.find_all("sup")):
        if sup.parent is None:
            continue
        txt = normalize_whitespace(sup.get_text("", strip=False))
        if not txt or _ORDINAL_OR_TM_RE.match(txt):
            continue
        if sup.find("a") and _SHORT_NOTE_MARKER_RE.match(txt):
            sup.decompose()
            continue
        if _SHORT_NOTE_MARKER_RE.match(txt):
            if re.match(r"^[\*\†\‡§#\[\(]", txt):
                sup.decompose()
                continue
            prev = _preceding_text_in_block(sup, root)
            if not _MATH_PRECEDE_RE.search(prev):
                sup.decompose()

    # 4. Convert <br> to spaces so line breaks inside headings/poems don't glue words together
    for br in list(root.find_all("br")):
        br.replace_with(" ")


def _extract_inline_text(tag: Tag, *, already_cleaned: bool = False) -> str:
    """Extract clean text joining inline spans without bogus spaces before punctuation."""
    target = tag
    if not already_cleaned:
        work = BeautifulSoup(str(tag), "lxml")
        target = work.body.contents[0] if (work.body and work.body.contents) else work
        _clean_inline_tree_in_place(target)
    raw = target.get_text("", strip=False)
    cleaned = normalize_whitespace(raw)
    cleaned = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", cleaned)
    return cleaned


def _is_front_matter_chapter(
    title: str,
    doc_path: str,
    prose_blocks: list[str],
    ch_index: int,
    book_title: str = "",
) -> bool:
    t = normalize_whitespace(title)
    if _FRONT_MATTER_TITLE_RE.match(t):
        return True
    # Purely figure/cover-image spine doc with zero prose text
    if not prose_blocks:
        return True
    first_para_text = prose_blocks[0]
    # Acknowledgements in the opening front-matter positions (not back-matter)
    if ch_index < 6 and re.fullmatch(r"acknowledg(?:e)?ments", t, re.IGNORECASE):
        return True
    base = posixpath.basename(doc_path or "")
    # Protect actual foreword / introduction / overture / preface / prologue files
    if not re.search(r"(?:^|[_-])(?:frw|foreword|intro|preface|pro|overture|ch\d|c\d)(?:[_.-]|$)", base, re.IGNORECASE):
        if _FRONT_MATTER_FILE_RE.search(base):
            return True
    if first_para_text and _COPYRIGHT_PROSE_RE.search(first_para_text[:400]):
        return True
    # Bare title page / half-title page in the first 4 spine docs (very short, no sentence prose)
    joined = " ".join(prose_blocks)
    if ch_index < 4 and word_count(joined) <= 25 and not re.search(r"[.!?]", joined):
        bt = re.sub(r"[^a-z0-9]+", " ", book_title.lower()).strip()
        jt = re.sub(r"[^a-z0-9]+", " ", joined.lower()).strip()
        first_words = " ".join(bt.split()[:3])
        if first_words and first_words in jt:
            return True
        if re.search(r"\b(?:translation|translated\s+by|edition|press|publishing|books)\b", joined, re.IGNORECASE):
            return True
    return False

_BLOCK_TAGS = frozenset({
    "h1", "h2", "h3", "h4", "h5", "h6",
    "p", "blockquote", "li", "figure", "table", "pre",
})
_CONTAINER_TAGS = frozenset({
    "html", "body", "div", "section", "article", "main", "aside", "header",
    "footer", "nav", "ul", "ol", "dl", "dd", "dt", "center", "span",
})


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _resolve_zip_path(base_dir: str, href: str) -> str:
    href_clean = unquote(href.split("#", 1)[0].split("?", 1)[0]).strip()
    if not href_clean:
        return ""
    if base_dir:
        joined = posixpath.normpath(posixpath.join(base_dir, href_clean))
    else:
        joined = posixpath.normpath(href_clean)
    return joined.lstrip("/")


def _find_opf(zf: zipfile.ZipFile) -> tuple[str, ET.Element]:
    names = set(zf.namelist())
    opf_path = ""
    if "META-INF/container.xml" in names:
        try:
            root = ET.fromstring(zf.read("META-INF/container.xml"))
            for el in root.iter():
                if _local(el.tag) == "rootfile":
                    fp = el.attrib.get("full-path", "").strip()
                    if fp and fp in names:
                        opf_path = fp
                        break
        except ET.ParseError:
            pass
    if not opf_path:
        for n in zf.namelist():
            if n.lower().endswith(".opf"):
                opf_path = n
                break
    if not opf_path:
        raise ValueError("EPUB has no OPF package document")
    return opf_path, ET.fromstring(zf.read(opf_path))


def _parse_opf(zf: zipfile.ZipFile) -> dict[str, Any]:
    opf_path, root = _find_opf(zf)
    opf_dir = posixpath.dirname(opf_path)

    titles: list[str] = []
    authors: list[str] = []
    languages: list[str] = []
    cover_meta_id: str | None = None
    manifest: dict[str, dict[str, str]] = {}
    spine_ids: list[str] = []
    toc_id: str | None = None
    guide_refs: list[dict[str, str]] = []

    for el in root:
        lt = _local(el.tag)
        if lt == "metadata":
            for child in el:
                ct = _local(child.tag)
                txt = normalize_whitespace(child.text or "")
                if ct == "title" and txt:
                    titles.append(txt)
                elif ct == "creator" and txt:
                    authors.append(txt)
                elif ct == "language" and txt:
                    languages.append(txt)
                elif ct == "meta":
                    if child.attrib.get("name", "").lower() == "cover" and child.attrib.get("content"):
                        cover_meta_id = child.attrib["content"].strip()
        elif lt == "manifest":
            for item in el:
                if _local(item.tag) != "item":
                    continue
                iid = item.attrib.get("id", "").strip()
                href = item.attrib.get("href", "").strip()
                if not iid or not href:
                    continue
                manifest[iid] = {
                    "id": iid,
                    "href": href,
                    "path": _resolve_zip_path(opf_dir, href),
                    "media_type": item.attrib.get("media-type", "").lower(),
                    "properties": item.attrib.get("properties", ""),
                }
        elif lt == "spine":
            toc_id = el.attrib.get("toc")
            for itemref in el:
                if _local(itemref.tag) != "itemref":
                    continue
                idref = itemref.attrib.get("idref", "").strip()
                if idref:
                    spine_ids.append(idref)
        elif lt == "guide":
            for ref in el:
                if _local(ref.tag) != "reference":
                    continue
                rtype = (ref.attrib.get("type") or "").strip().lower()
                href = (ref.attrib.get("href") or "").strip()
                rtitle = normalize_whitespace(ref.attrib.get("title") or "")
                if rtype and href:
                    guide_refs.append({
                        "type": rtype,
                        "title": rtitle,
                        "path": _resolve_zip_path(opf_dir, href),
                    })

    # Locate cover image path
    cover_path: str | None = None
    for item in manifest.values():
        props = set(item["properties"].split())
        if "cover-image" in props and item["media_type"].startswith("image/"):
            cover_path = item["path"]
            break
    if not cover_path and cover_meta_id:
        if cover_meta_id in manifest and manifest[cover_meta_id]["media_type"].startswith("image/"):
            cover_path = manifest[cover_meta_id]["path"]
        else:
            # Some EPUBs put the href/path directly in meta[name=cover]
            cand = _resolve_zip_path(opf_dir, cover_meta_id)
            if cand in zf.namelist():
                cover_path = cand
    if not cover_path:
        for item in manifest.values():
            if item["media_type"].startswith("image/") and "cover" in (item["id"] + " " + item["href"]).lower():
                cover_path = item["path"]
                break

    return {
        "opf_dir": opf_dir,
        "title": titles[0] if titles else "",
        "author": ", ".join(a.strip(" ;,") for a in authors if a.strip(" ;,")) if authors else "",
        "language": languages[0] if languages else "en",
        "manifest": manifest,
        "spine_ids": spine_ids,
        "toc_id": toc_id,
        "cover_path": cover_path,
        "guide_refs": guide_refs,
    }


def _parse_landmarks(zf: zipfile.ZipFile, opf: dict[str, Any]) -> list[dict[str, str]]:
    """Extract EPUB 3 `<nav epub:type="landmarks">` entries in document order."""
    names = set(zf.namelist())
    out: list[dict[str, str]] = []
    for item in opf["manifest"].values():
        if "nav" not in item["properties"].split() or item["path"] not in names:
            continue
        try:
            soup = BeautifulSoup(zf.read(item["path"]), "lxml")
            base = posixpath.dirname(item["path"])
            for nav in soup.find_all("nav"):
                nt = str(nav.get("epub:type") or nav.get("type") or "").lower()
                if "landmarks" not in nt:
                    continue
                for a in nav.find_all("a", href=True):
                    ltype = str(a.get("epub:type") or a.get("type") or "").strip().lower()
                    target = _resolve_zip_path(base, a["href"])
                    label = _extract_inline_text(a)
                    if ltype and target:
                        out.append({"type": ltype, "title": label, "path": target})
        except Exception:
            pass
    return out


def _parse_toc(zf: zipfile.ZipFile, opf: dict[str, Any]) -> dict[str, str]:
    """Map normalized spine document path -> TOC chapter title (first seen wins)."""
    mapping: dict[str, str] = {}
    names = set(zf.namelist())

    # 1. Try EPUB3 nav document
    for item in opf["manifest"].values():
        if "nav" in item["properties"].split() and item["path"] in names:
            try:
                soup = BeautifulSoup(zf.read(item["path"]), "lxml")
                nav = soup.find("nav", attrs={"epub:type": re.compile(r"\btoc\b", re.I)}) or soup.find("nav")
                if nav:
                    base = posixpath.dirname(item["path"])
                    for a in nav.find_all("a", href=True):
                        label = _extract_inline_text(a)
                        target = _resolve_zip_path(base, a["href"])
                        if label and target:
                            mapping.setdefault(target, label)
            except Exception:
                pass
            if mapping:
                return mapping

    # 2. Try EPUB2 NCX
    ncx_path: str | None = None
    if opf.get("toc_id") and opf["toc_id"] in opf["manifest"]:
        ncx_path = opf["manifest"][opf["toc_id"]]["path"]
    if not ncx_path:
        for item in opf["manifest"].values():
            if "ncx" in item["media_type"] or item["path"].lower().endswith(".ncx"):
                ncx_path = item["path"]
                break
    if ncx_path and ncx_path in names:
        try:
            root = ET.fromstring(zf.read(ncx_path))
            base = posixpath.dirname(ncx_path)
            for np in root.iter():
                if _local(np.tag) != "navpoint":
                    continue
                label = ""
                src = ""
                for child in np:
                    ct = _local(child.tag)
                    if ct == "navlabel":
                        for sub in child.iter():
                            if _local(sub.tag) == "text" and sub.text:
                                label = normalize_whitespace(sub.text)
                                break
                    elif ct == "content":
                        src = child.attrib.get("src", "")
                if label and src:
                    target = _resolve_zip_path(base, src)
                    if target:
                        mapping.setdefault(target, label)
        except Exception:
            pass
    return mapping


def _save_cover_webp(raw_bytes: bytes, dest: Path) -> bool:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as img:
            img = img.convert("RGB")
            img.thumbnail((420, 640))
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".tmp.webp")
            img.save(tmp, format="WEBP", quality=84)
            tmp.replace(dest)
            return True
    except Exception:
        return False


def extract_epub_meta(epub_path: Path, cover_dest: Path | None = None) -> dict[str, Any]:
    """Fast metadata + cover extraction for library indexing."""
    fallback_title, fallback_author = clean_book_title_from_filename(epub_path.name)
    title, author, language = fallback_title, fallback_author, "en"
    has_cover = False
    try:
        with zipfile.ZipFile(epub_path, "r") as zf:
            opf = _parse_opf(zf)
            if opf["title"]:
                title = opf["title"]
            if opf["author"]:
                author = opf["author"]
            if opf["language"]:
                language = opf["language"]
            cpath = opf.get("cover_path")
            if cover_dest is not None and cpath and cpath in zf.namelist():
                has_cover = _save_cover_webp(zf.read(cpath), cover_dest)
            elif cover_dest is not None and cover_dest.is_file():
                has_cover = True
    except Exception:
        pass
    return {
        "title": title,
        "author": author,
        "language": language,
        "has_cover": has_cover,
    }


def _image_dimensions(raw: bytes) -> tuple[int, int]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            return img.size
    except Exception:
        return (0, 0)


def _number_words(n: int) -> str:
    ones = [
        "no", "one", "two", "three", "four", "five", "six", "seven", "eight",
        "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
        "sixteen", "seventeen", "eighteen", "nineteen",
    ]
    tens = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
    if n < 0 or n >= 100:
        return str(n)
    if n < 20:
        return ones[n]
    r = n % 10
    return tens[n // 10] + (f"-{ones[r]}" if r else "")


def _extract_table_info(tag: Tag, *, already_cleaned: bool = False) -> tuple[int, str, str]:
    rows = tag.find_all("tr")
    caption_tag = tag.find("caption")
    caption = _extract_inline_text(caption_tag, already_cleaned=already_cleaned) if caption_tag else ""
    # Skip header row from data-row count if thead or th-only first row
    data_rows = len(rows)
    if rows and rows[0].find("th") and not rows[0].find("td"):
        data_rows = max(0, data_rows - 1)
    lines: list[str] = []
    for r in rows[:25]:
        cells = [_extract_inline_text(c, already_cleaned=already_cleaned) for c in r.find_all(["th", "td"])]
        if any(cells):
            lines.append(" | ".join(cells))
    return data_rows, caption, "\n".join(lines)[:3000]


def _save_figure_image(raw: bytes, dest: Path) -> bool:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            img.thumbnail((1024, 1024))
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".tmp.png")
            img.save(tmp, format="PNG")
            tmp.replace(dest)
            return True
    except Exception:
        return False


def parse_epub(
    epub_path: Path,
    book_id: str,
    *,
    cover_dest: Path | None = None,
    figures_dir: Path | None = None,
) -> dict[str, Any]:
    """Parse an EPUB into stable chapters, paragraphs, sentences, figures, and speech units."""
    fallback_title, fallback_author = clean_book_title_from_filename(epub_path.name)
    paragraphs: list[dict[str, Any]] = []
    chapters: list[dict[str, Any]] = []
    sent_global_idx = 0
    fig_counter = 0

    def add_para(
        chapter_index: int,
        kind: str,
        text: str,
        *,
        spoken_override: str | None = None,
        figure: dict[str, Any] | None = None,
        table: dict[str, Any] | None = None,
    ) -> None:
        nonlocal sent_global_idx
        disp = normalize_whitespace(text)
        spoken_src = normalize_whitespace(spoken_override) if spoken_override is not None else clean_for_speech(disp)
        if not disp and not spoken_src:
            return
        p_idx = len(paragraphs)
        pid = stable_para_id(p_idx, disp or spoken_src)
        raw_sents = split_sentences(disp or spoken_src) if kind not in ("figure", "table") else [disp or spoken_src]
        spoken_sents = split_sentences(spoken_src) if kind not in ("figure", "table") else [spoken_src]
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
            "chapter_index": chapter_index,
            "kind": kind,
            "page": None,
            "text": disp or spoken_src,
            "sentences": sents,
        }
        if figure is not None:
            entry["figure"] = figure
        if table is not None:
            entry["table"] = table
        paragraphs.append(entry)

    with zipfile.ZipFile(epub_path, "r") as zf:
        opf = _parse_opf(zf)
        toc = _parse_toc(zf, opf)
        landmarks = _parse_landmarks(zf, opf)
        names = set(zf.namelist())
        title = opf["title"] or fallback_title
        author = opf["author"] or fallback_author
        language = opf["language"] or "en"
        cover_path = opf.get("cover_path")
        if cover_dest is not None and cover_path and cover_path in names and not cover_dest.is_file():
            _save_cover_webp(zf.read(cover_path), cover_dest)

        for spine_id in opf["spine_ids"]:
            item = opf["manifest"].get(spine_id)
            if not item:
                continue
            mt = item["media_type"]
            if "html" not in mt and "xml" not in mt:
                continue
            doc_path = item["path"]
            if doc_path not in names:
                continue
            doc_dir = posixpath.dirname(doc_path)
            raw_html = zf.read(doc_path)
            soup = BeautifulSoup(raw_html, "lxml")
            for dead in soup(["script", "style", "head", "noscript"]):
                dead.decompose()
            body = soup.body or soup
            _clean_inline_tree_in_place(body)

            # Collect ordered semantic items from this spine doc
            doc_blocks: list[dict[str, Any]] = []

            def inspect_img(img_tag: Tag, explicit_caption: str = "") -> dict[str, Any] | None:
                nonlocal fig_counter
                src = (img_tag.get("src") or img_tag.get("xlink:href") or "").strip()
                alt = normalize_whitespace(img_tag.get("alt") or "")
                img_zip = _resolve_zip_path(doc_dir, src) if src else ""
                if img_zip and cover_path and img_zip == cover_path:
                    return None
                if _DECORATIVE_NAME_RE.search(posixpath.basename(img_zip or src) + " " + alt) and not explicit_caption:
                    return None
                if _FILENAME_ALT_RE.match(alt):
                    alt = ""
                w, h = (0, 0)
                saved_rel: str | None = None
                if img_zip and img_zip in names:
                    raw_img = zf.read(img_zip)
                    w, h = _image_dimensions(raw_img)
                    if (w and h) and (w < 120 or h < 120) and not explicit_caption:
                        return None
                    fig_counter += 1
                    fid = f"fig_{fig_counter:04d}_{hashlib.sha1(img_zip.encode()).hexdigest()[:6]}"
                    if figures_dir is not None:
                        out_img = figures_dir / book_id / f"{fid}.png"
                        if _save_figure_image(raw_img, out_img):
                            saved_rel = f"{book_id}/{fid}.png"
                else:
                    if not explicit_caption and not alt:
                        return None
                    fig_counter += 1
                    fid = f"fig_{fig_counter:04d}"

                caption = normalize_whitespace(explicit_caption)
                carries = bool(
                    caption
                    or (w >= 220 and h >= 160)
                    or (alt and len(alt.split()) >= 5)
                )
                return {
                    "id": fid,
                    "image_path": saved_rel,
                    "caption": caption,
                    "alt": alt,
                    "width": w,
                    "height": h,
                    "carries_argument": carries,
                }

            def walk(node: Tag) -> None:
                for child in node.children:
                    if isinstance(child, NavigableString):
                        continue
                    if not isinstance(child, Tag):
                        continue
                    name = (child.name or "").lower()
                    if name in ("script", "style", "svg"):
                        continue
                    if name == "figure":
                        cap_tag = child.find("figcaption")
                        cap_text = _extract_inline_text(cap_tag, already_cleaned=True) if cap_tag else ""
                        img = child.find("img")
                        fig = inspect_img(img, cap_text) if img else None
                        if fig:
                            doc_blocks.append({"kind": "figure", "figure": fig})
                        elif cap_text:
                            doc_blocks.append({"kind": "paragraph", "text": cap_text})
                        continue
                    if name == "table":
                        data_rows, cap, raw_tbl = _extract_table_info(child, already_cleaned=True)
                        if data_rows > 0 or raw_tbl:
                            doc_blocks.append({
                                "kind": "table",
                                "table": {"rows": data_rows, "caption": cap, "raw_text": raw_tbl},
                            })
                        continue
                    if name == "img":
                        fig = inspect_img(child)
                        if fig:
                            doc_blocks.append({"kind": "figure", "figure": fig})
                        continue
                    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                        txt = _extract_inline_text(child, already_cleaned=True)
                        if txt:
                            doc_blocks.append({"kind": "heading", "text": txt})
                        continue
                    if name in ("p", "blockquote", "li", "pre"):
                        # If a block wraps nested block elements (e.g. blockquote > p), descend
                        if name in ("blockquote", "li") and child.find(["p", "figure", "table"]):
                            walk(child)
                            continue
                        # Check for standalone image inside <p>
                        imgs = child.find_all("img")
                        txt = _extract_inline_text(child, already_cleaned=True)
                        if imgs and not txt:
                            for im in imgs:
                                fig = inspect_img(im)
                                if fig:
                                    doc_blocks.append({"kind": "figure", "figure": fig})
                            continue
                        if txt:
                            kind = "blockquote" if name == "blockquote" else ("list_item" if name == "li" else "paragraph")
                            doc_blocks.append({"kind": kind, "text": txt})
                        if imgs and txt:
                            for im in imgs:
                                fig = inspect_img(im, txt if _FIGURE_CAPTION_RE.match(txt) else "")
                                if fig:
                                    doc_blocks.append({"kind": "figure", "figure": fig})
                        continue
                    # Generic container (div, section, ul, ol, etc.)
                    has_block_desc = child.find(list(_BLOCK_TAGS | {"img"})) is not None
                    if has_block_desc:
                        walk(child)
                    else:
                        txt = _extract_inline_text(child, already_cleaned=True)
                        if txt:
                            doc_blocks.append({"kind": "paragraph", "text": txt})

            walk(body)
            if not doc_blocks:
                continue

            # Attach adjacent figure caption paragraphs (`Figure 3.1: ...`) to preceding figure
            merged_blocks: list[dict[str, Any]] = []
            for blk in doc_blocks:
                if (
                    blk["kind"] == "paragraph"
                    and merged_blocks
                    and merged_blocks[-1]["kind"] == "figure"
                    and not merged_blocks[-1]["figure"].get("caption")
                    and _FIGURE_CAPTION_RE.match(blk["text"])
                ):
                    merged_blocks[-1]["figure"]["caption"] = blk["text"]
                    merged_blocks[-1]["figure"]["carries_argument"] = True
                    continue
                if (
                    blk["kind"] == "table"
                    and merged_blocks
                    and merged_blocks[-1]["kind"] == "paragraph"
                    and not blk["table"].get("caption")
                    and _TABLE_CAPTION_RE.match(merged_blocks[-1]["text"])
                ):
                    blk["table"]["caption"] = merged_blocks[-1]["text"]
                merged_blocks.append(blk)

            ch_idx = len(chapters)
            first_heading = next((b["text"] for b in merged_blocks if b["kind"] == "heading"), None)
            prose_blocks = [b["text"] for b in merged_blocks if b["kind"] not in ("figure", "table")]
            ch_title = toc.get(doc_path) or first_heading or f"Section {ch_idx + 1}"
            first_para_idx = len(paragraphs)
            chapters.append({
                "index": ch_idx,
                "title": ch_title,
                "doc_path": doc_path,
                "is_front_matter": _is_front_matter_chapter(ch_title, doc_path, prose_blocks, ch_idx, title),
                "first_para_index": first_para_idx,
                "first_unit_index": 0,
                "first_text_unit_index": 0,
                "page": None,
            })

            for blk in merged_blocks:
                k = blk["kind"]
                if k == "figure":
                    fig = blk["figure"]
                    cap = fig.get("caption") or ""
                    alt = fig.get("alt") or ""
                    if cap:
                        disp = f"[Figure] {cap}"
                        spoken = f"Figure. {cap}"
                        if not spoken.endswith((".", "!", "?")):
                            spoken += "."
                    elif alt:
                        disp = f"[Figure] {alt}"
                        spoken = f"Figure: {alt}."
                    else:
                        disp = "[Figure]"
                        spoken = "A figure, skipped."
                    add_para(ch_idx, "figure", disp, spoken_override=spoken, figure=fig)
                elif k == "table":
                    tbl = blk["table"]
                    n_rows = tbl["rows"]
                    cap = tbl.get("caption") or ""
                    row_word = "row" if n_rows == 1 else "rows"
                    base_spoken = f"A table of {_number_words(n_rows)} {row_word}, skipped."
                    if cap:
                        disp = f"[Table] {cap}"
                        spoken = f"{cap}. {base_spoken}" if not cap.endswith((".", "!", "?")) else f"{cap} {base_spoken}"
                    else:
                        disp = f"[Table · {n_rows} {row_word}]"
                        spoken = base_spoken
                    add_para(ch_idx, "table", disp, spoken_override=spoken, table=tbl)
                else:
                    txt = blk["text"]
                    spoken = clean_for_speech(txt)
                    if k == "heading" and spoken and not spoken.endswith((".", "!", "?", ":")):
                        spoken += "."
                    add_para(ch_idx, k, txt, spoken_override=spoken)

    units = build_speech_units(paragraphs)
    # Backfill first_unit_index and first_text_unit_index (first non-figure/table unit) per chapter
    ch_first_unit: dict[int, int] = {}
    ch_first_text_unit: dict[int, int] = {}
    for u in units:
        ci = u["chapter_index"]
        ch_first_unit.setdefault(ci, u["unit_index"])
        if u.get("kind") not in ("figure", "table"):
            ch_first_text_unit.setdefault(ci, u["unit_index"])
    for ch in chapters:
        fu = ch_first_unit.get(ch["index"], 0)
        ch["first_unit_index"] = fu
        ch["first_text_unit_index"] = ch_first_text_unit.get(ch["index"], fu)

    # Determine where reading starts for a book with no saved place:
    # 1. EPUB 3 bodymatter landmark (if it resolves to a real non-front-matter chapter)
    # 2. EPUB 2 <guide> text / start / bodymatter entry (if not front matter)
    # 3. First chapter after front matter (copyright, contents, dedication, praise, title pages)
    path_to_ch = {ch.get("doc_path", ""): ch for ch in chapters if ch.get("doc_path")}
    start_ch: dict[str, Any] | None = None
    start_source = "fallback"

    for lm in landmarks:
        lt = lm["type"]
        if any(tok in lt.split() for tok in ("bodymatter", "start")) or "bodymatter" in lt:
            cand = path_to_ch.get(lm["path"])
            if cand and not cand.get("is_front_matter"):
                start_ch = cand
                start_source = f"landmark:{lt}"
                break

    if start_ch is None:
        for ref in opf.get("guide_refs") or []:
            if ref["type"] in ("text", "start", "bodymatter"):
                cand = path_to_ch.get(ref["path"])
                if cand and not cand.get("is_front_matter"):
                    start_ch = cand
                    start_source = f"guide:{ref['type']}"
                    break

    if start_ch is None:
        for cand in chapters:
            if not cand.get("is_front_matter"):
                start_ch = cand
                start_source = "after_front_matter"
                break

    if start_ch is None and chapters:
        start_ch = chapters[0]
        start_source = "first_chapter"

    start_chapter_index = start_ch["index"] if start_ch else 0
    start_unit_index = (start_ch.get("first_text_unit_index", start_ch["first_unit_index"]) if start_ch else 0)

    total_words = sum(u["words"] for u in units)
    est_total_s = round(sum(u["est_duration_s"] for u in units), 1)
    return {
        "parser_version": PARSER_VERSION,
        "book_id": book_id,
        "filename": epub_path.name,
        "format": "epub",
        "title": title,
        "author": author,
        "language": language,
        "chapters": chapters,
        "start_chapter_index": start_chapter_index,
        "start_unit_index": start_unit_index,
        "start_source": start_source,
        "paragraphs": paragraphs,
        "units": units,
        "total_words": total_words,
        "est_total_s": est_total_s,
        "ocr_pages": [],
        "stripped_headers": [],
    }
