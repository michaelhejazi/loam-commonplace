"""Deterministic text normalization, sentence splitting, and stable IDs."""
from __future__ import annotations

import hashlib
import re
import unicodedata

# Abbreviations that end in a period without ending a sentence.
_ABBREV = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "rev", "gen", "col",
    "lt", "sgt", "capt", "gov", "sen", "rep", "pres", "hon", "messrs",
    "fig", "figs", "ch", "chap", "sec", "vol", "no", "nos", "p", "pp", "ed",
    "eds", "et", "al", "vs", "etc", "approx", "est", "inc", "ltd", "corp",
    "co", "dept", "univ", "jan", "feb", "mar", "apr", "jun", "jul", "aug",
    "sep", "sept", "oct", "nov", "dec", "mon", "tue", "wed", "thu", "fri",
    "sat", "sun", "eq", "eqs", "ref", "refs", "ex", "e.g", "i.e", "cf", "viz",
    "ph.d", "m.d", "b.a", "m.a", "u.s", "u.k", "u.s.a", "a.m", "p.m", "b.c", "a.d",
})

# Multi-dot abbreviations protected before splitting.
_MULTI_DOT_RE = re.compile(
    r"\b(?:e\.g|i\.e|U\.S\.A|U\.S|U\.K|Ph\.D|M\.D|B\.A|M\.A|A\.M|P\.M|a\.m|p\.m|B\.C|A\.D|et\s+al)\.",
    re.IGNORECASE,
)

# Characters illegal on Android filesystems (must never appear in generated filenames).
_ANDROID_ILLEGAL_RE = re.compile(r'[?:*"<>|/\\\x00-\x1f]')

# Prefixes that legitimately keep their hyphen across a PDF line wrap.
_KEEP_HYPHEN_PREFIXES = frozenset({
    "self", "well", "co", "non", "pre", "post", "re", "ex", "anti", "multi",
    "cross", "long", "short", "high", "low", "full", "half", "semi", "quasi",
    "mid", "sub", "super", "over", "under", "inter", "intra", "counter", "all",
    "one", "two", "three", "four", "five", "ten", "first", "second", "third",
    "decision", "real", "open", "closed", "user", "data", "time", "human",
})


def normalize_whitespace(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "")
    return re.sub(r"[ \t\r\n]+", " ", text).strip()


def stable_book_id(filename: str) -> str:
    """Deterministic book ID derived solely from the original filename in Books/."""
    stem = re.sub(r"\.(?:epub|pdf)$", "", filename, flags=re.IGNORECASE)
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")[:36].strip("-") or "book"
    digest = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:10]
    return f"{slug}-{digest}"


def stable_para_id(index: int, text: str) -> str:
    norm = normalize_whitespace(text).lower()
    h = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:6]
    return f"p{index:05d}_{h}"


def stable_sent_id(index: int, text: str) -> str:
    norm = normalize_whitespace(text).lower()
    h = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:6]
    return f"s{index:06d}_{h}"


def stable_unit_id(index: int, sent_ids: list[str]) -> str:
    h = hashlib.sha1(",".join(sent_ids).encode("utf-8")).hexdigest()[:8]
    return f"u{index:05d}_{h}"


def safe_note_title(title: str) -> str:
    """Clean a book title for use in `<Title> — notes.md` (Android-safe)."""
    t = normalize_whitespace(title)
    t = _ANDROID_ILLEGAL_RE.sub("", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    return t[:140] or "Untitled"


def safe_upload_filename(name: str, default_ext: str = ".epub") -> str:
    """Sanitize an uploaded filename to be Android-safe and flat (no path traversal)."""
    base = name.replace("\\", "/").split("/")[-1]
    base = unicodedata.normalize("NFC", base)
    base = _ANDROID_ILLEGAL_RE.sub(" ", base)
    base = re.sub(r"\s+", " ", base).strip(" .")
    if not base:
        return f"book{default_ext}"
    if not re.search(r"\.(?:epub|pdf)$", base, re.IGNORECASE):
        base += default_ext
    return base[:180]


def clean_book_title_from_filename(filename: str) -> tuple[str, str]:
    """Best-effort fallback (title, author) parsed from a library filename."""
    stem = re.sub(r"\.(?:epub|pdf)$", "", filename, flags=re.IGNORECASE)
    stem = re.sub(r"\s*\(z-lib\.org\)\s*$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"\s*\(\d{4}\)\s*$", "", stem)
    stem = stem.replace("_", " ").strip()
    # Pattern: "Title by Author"
    m = re.match(r"^(.+?)\s+by\s+([A-Z][^()]{2,60})$", stem)
    if m:
        return normalize_whitespace(m.group(1)), normalize_whitespace(m.group(2))
    # Pattern: "Author - Title" or "Title - Author"
    if " - " in stem:
        parts = [p.strip() for p in stem.split(" - ", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            return normalize_whitespace(parts[0]), normalize_whitespace(parts[1])
    return normalize_whitespace(stem) or filename, ""


_TITLE_SMALL_WORDS = frozenset({
    "a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into",
    "nor", "of", "on", "or", "over", "per", "the", "to", "up", "via", "with",
})
_TITLE_PRESERVE_CASE = {
    "defi": "DeFi",
    "hbr": "HBR",
    "hbr's": "HBR’s",
    "hbr’s": "HBR’s",
    "storybrand": "StoryBrand",
    "seals": "SEALs",
    "u.s.": "U.S.",
    "ph.d.": "Ph.D.",
    "ed": "Ed.",
    "ed.": "Ed.",
    "2nd": "2nd",
    "3rd": "3rd",
    "10th": "10th",
    "30th": "30th",
    "60th": "60th",
}
_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "ph.d", "phd", "m.d", "md", "esq"})
_SURNAME_PARTICLES = frozenset({"von", "van", "de", "del", "della", "da", "di", "la", "le", "du", "st.", "st"})


def smart_title_case(text: str) -> str:
    """Apply clean English title case while preserving acronyms and brand casing."""
    words = normalize_whitespace(text).split()
    out: list[str] = []
    for i, w in enumerate(words):
        low = w.lower()
        if low in _TITLE_PRESERVE_CASE:
            out.append(_TITLE_PRESERVE_CASE[low])
            continue
        if 0 < i < len(words) - 1 and low in _TITLE_SMALL_WORDS:
            out.append(low)
            continue
        if "-" in w and not w.startswith("-"):
            parts = w.split("-")
            out.append("-".join(p[:1].upper() + p[1:].lower() if p else "" for p in parts))
        else:
            out.append(w[:1].upper() + w[1:].lower() if w else w)
    return " ".join(out)


def _flip_last_first(name: str) -> str:
    if "," not in name:
        return name.strip()
    parts = [p.strip() for p in name.split(",") if p.strip()]
    if len(parts) != 2:
        return name.strip()
    left, right = parts
    if right.lower().strip(".") in _NAME_SUFFIXES:
        return f"{left} {right}".strip()
    lwords = left.split()
    rwords = right.split()
    is_surname = len(lwords) == 1 or (len(lwords) == 2 and lwords[0].lower() in _SURNAME_PARTICLES)
    if is_surname and 1 <= len(rwords) <= 3:
        if left.lower() == right.lower():
            return left
        return f"{right} {left}".strip()
    return name.strip()


def clean_author_display(raw: str) -> str:
    """Format raw author metadata into clean `First Last` names joined with commas and `and`.

    Handles `Last, First` inversion, semicolon lists, stray punctuation, and duplicate names
    without modifying underlying files.
    """
    s = normalize_whitespace(raw or "").strip(" ;,")
    if not s:
        return ""

    if ";" in s:
        raw_parts = [p.strip(" ,;") for p in s.split(";") if p.strip(" ,;")]
        expanded = [_flip_last_first(p) for p in raw_parts]
    elif s.count(",") == 1:
        left, right = [x.strip() for x in s.split(",", 1)]
        lwords = left.split()
        rwords = right.split()
        is_surname = len(lwords) == 1 or (len(lwords) == 2 and lwords[0].lower() in _SURNAME_PARTICLES)
        if is_surname and 1 <= len(rwords) <= 3 and right.lower().strip(".") not in _NAME_SUFFIXES:
            expanded = [left] if left.lower() == right.lower() else [f"{right} {left}"]
        elif right.lower().strip(".") in _NAME_SUFFIXES:
            expanded = [f"{left} {right}"]
        else:
            expanded = [left, right]
    else:
        raw_parts = [p.strip() for p in re.split(r"\s*,\s*", s) if p.strip()]
        expanded = []
        for p in raw_parts:
            expanded.extend(x.strip() for x in re.split(r"\s+(?:and|&)\s+", p, flags=re.IGNORECASE) if x.strip())

    final_list: list[str] = []
    for item in expanded:
        for sub in re.split(r"\s+(?:and|&)\s+", item, flags=re.IGNORECASE):
            sub = normalize_whitespace(sub).strip(" ,;")
            if sub:
                final_list.append(sub)

    deduped: list[str] = []
    seen_full: set[str] = set()
    seen_surnames: set[str] = set()
    for name in final_list:
        low = name.lower()
        if low in seen_full:
            continue
        words = name.split()
        if len(words) == 1 and low in seen_surnames:
            continue
        seen_full.add(low)
        if len(words) >= 2:
            seen_surnames.add(words[-1].lower().strip("."))
        deduped.append(name)

    if not deduped:
        return ""
    if len(deduped) == 1:
        return deduped[0]
    if len(deduped) == 2:
        return f"{deduped[0]} and {deduped[1]}"
    return ", ".join(deduped[:-1]) + f", and {deduped[-1]}"


def clean_title_and_subtitle(raw_title: str, filename: str = "") -> tuple[str, str]:
    """Return `(clean_title, subtitle)` for calm UI presentation without altering files."""
    t = normalize_whitespace(raw_title or "")
    if not t:
        t = re.sub(r"\.(?:epub|pdf)$", "", filename or "", flags=re.IGNORECASE)
    # Filename slug (all lowercase, e.g. `conversational-design`, `getting-real`)
    if t == t.lower() and re.search(r"[a-z]", t):
        t = re.sub(r"[-_]+", " ", t)
        t = smart_title_case(t)
    # All-caps title (e.g. `EMPOWERED`, `INSPIRED`) -> calm title case
    letters = re.sub(r"[^A-Za-z]", "", t)
    if len(letters) >= 4 and letters == letters.upper():
        t = smart_title_case(t)

    subtitle = ""
    if ": " in t:
        main, sub = t.split(": ", 1)
        t, subtitle = main.strip(), sub.strip()

    # Strip series/collection/bundle parentheticals from main title or subtitle
    m_paren = re.search(r"\s*\(([^)]{4,})\)\s*$", t)
    if m_paren:
        inner = m_paren.group(1).strip()
        if re.search(r"\b(?:edition|essentials|classic|collection|books?|bonus|series|revised|updated|volume)\b", inner, re.I):
            t = t[:m_paren.start()].strip()
            if not subtitle and len(inner) >= 12:
                subtitle = inner
    if subtitle:
        m_sub_p = re.search(r"\s*\(([^)]*(?:essentials|editions?|series|books?)[^)]*)\)\s*$", subtitle, re.I)
        if m_sub_p:
            subtitle = subtitle[:m_sub_p.start()].strip()

    # Move edition suffixes off main title into subtitle
    m_ed = re.search(
        r"(?:,\s*|\s+-\s+|\s+)(?:(?:expanded\s+)?\d+(?:st|nd|rd|th)\s+(?:anniversary\s+)?ed(?:ition|\.)?|(?:updated|revised)(?:\s+and\s+expanded)?\s+ed(?:ition|\.)?|2-volume\s+collection)\s*$",
        t,
        re.IGNORECASE,
    )
    if m_ed and m_ed.start() >= 4:
        ed_txt = m_ed.group(0).lstrip(" ,-").strip()
        t = t[:m_ed.start()].strip(" ,-")
        if not subtitle:
            subtitle = ed_txt

    # Run-on subtitle without a colon (e.g. `Lean Analytics Use Data to Build a Better Startup Faster`)
    if not subtitle and len(t.split()) >= 7:
        m_run = re.search(
            r"\s+((?:Use\s+\w+\s+to|How\s+(?:to|an|the)\b|A\s+Guide\s+to\b|The\s+(?:Story|Power|Art|Science|Secret|New)\s+of\b)\s+.+)$",
            t,
        )
        if m_run and len(t[:m_run.start()].split()) >= 2:
            subtitle = m_run.group(1).strip()
            t = t[:m_run.start()].strip()

    # Normalize broken mixed-case words inside subtitles (e.g. `Changing The Way You think To Fulfil`)
    if subtitle and re.search(r"\b(?:The|To|Of|In|For)\b\s+[A-Z]\w+\s+[a-z]{4,}\s+(?:To|Of|In)\b", subtitle):
        subtitle = smart_title_case(subtitle)

    return t, subtitle


def split_sentences(text: str) -> list[str]:
    """Split a paragraph into clean sentences without breaking abbreviations,
    initials, decimals, ellipses, or dialogue attributions."""
    raw = normalize_whitespace(text)
    if not raw:
        return []

    # Protect multi-dot abbreviations and decimal numbers with sentinel.
    sentinel = "\u2060"
    work = _MULTI_DOT_RE.sub(lambda m: m.group(0).replace(".", sentinel), raw)
    # Protect decimals (e.g. 3.14, $1.5) and numbered sections (e.g. 3.2.1)
    work = re.sub(r"(?<=\d)\.(?=\d)", sentinel, work)
    # Protect single-letter initials followed by space + capitalized word (e.g. "Clayton M. Christensen", "J. K. Rowling")
    work = re.sub(r"\b([A-Z])\.(?=\s+[A-Z])", rf"\1{sentinel}", work)
    # Protect ellipses "..." when followed by lowercase
    work = re.sub(r"\.\.\.(?=\s+[a-z])", sentinel * 3, work)

    # Candidate split points: sentence-ending punctuation + optional closing quotes/parens + whitespace
    pattern = re.compile(r'([.!?…]+(?:["\'”’)\]]+)?)\s+')
    parts: list[str] = []
    start = 0
    for m in pattern.finditer(work):
        end = m.end()
        punct = m.group(1)
        chunk = work[start : m.start() + len(punct)]
        rest = work[end:]

        # Check if ending in a plain period after a known abbreviation.
        if punct == ".":
            word_m = re.search(r"([A-Za-z]+)\.$", chunk)
            if word_m and word_m.group(1).lower() in _ABBREV:
                continue
            # Also skip single lowercase letter or number list marker like "1. " at very start
            if re.fullmatch(r"(?:\d{1,3}|[A-Za-z])\.", chunk.strip()):
                continue

        # Don't split on ! or ? inside an open quotation that continues
        # (e.g. `“HELP! MY OCEAN IS TURNING RED” captures the sentiment…`).
        if re.fullmatch(r"[!?]+", punct):
            prefix = work[: m.start() + len(punct)]
            in_curly = prefix.count("\u201c") > prefix.count("\u201d")
            in_straight = (prefix.count('"') % 2) == 1
            if in_curly or in_straight:
                continue

        # Dialogue attribution: `"What?" he asked.` -> keep together when followed by lowercase!
        if re.search(r'[!?]["\'”’]$', punct) and rest and rest[0].islower():
            continue

        # If next token starts with lowercase after a period (e.g. stray abbreviation), don't split
        # unless the chunk itself ends with ? or ! or closing quote after period.
        if punct == "." and rest and rest[0].islower():
            continue

        parts.append(chunk)
        start = end

    tail = work[start:].strip()
    if tail:
        parts.append(tail)

    out = [p.replace(sentinel, ".").strip() for p in parts if p.strip()]
    return out or [raw]


def rejoin_broken_hyphens(lines: list[str]) -> str:
    """Join PDF text lines within a paragraph, healing line-break hyphenation."""
    if not lines:
        return ""
    acc = lines[0].strip()
    for nxt in lines[1:]:
        nxt = nxt.strip()
        if not nxt:
            continue
        if acc.endswith("\u00ad"):
            acc = acc[:-1] + nxt
        elif acc.endswith("-") and not acc.endswith("--") and nxt and nxt[0].islower():
            # Inspect the word before the hyphen
            m = re.search(r"([A-Za-z]+)-$", acc)
            if m and m.group(1).lower() in _KEEP_HYPHEN_PREFIXES:
                acc = acc + nxt
            else:
                acc = acc[:-1] + nxt
        else:
            acc = acc + " " + nxt
    return normalize_whitespace(acc)


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def spoken_weight(text: str) -> float:
    """Estimate relative speaking duration weight of a sentence for DP alignment
    and pre-synthesis time estimation. Accounts for syllables, words, digits,
    and internal punctuation pauses (commas, colons, dashes)."""
    s = normalize_whitespace(text)
    if not s:
        return 0.5
    words = re.findall(r"[A-Za-z0-9']+", s)
    if not words:
        return max(0.5, len(s) * 0.05)
    syllables = 0.0
    for w in words:
        if w.isdigit():
            # Numbers take longer spoken ("2026" -> ~4 syllables)
            syllables += max(1.5, len(w) * 1.1)
        else:
            groups = re.findall(r"[aeiouyAEIOUY]+", w)
            cnt = max(1, len(groups))
            if w.lower().endswith("e") and cnt > 1:
                cnt -= 1
            syllables += cnt
    # Punctuation pauses inside the sentence (in syllable-equivalents)
    commas = s.count(",") + s.count(";")
    colons_dashes = s.count(":") + s.count("—") + s.count("–") + s.count(" - ")
    # Base weight in ~seconds at 150 wpm (~3.8 syllables/sec)
    return max(0.35, syllables / 3.9 + commas * 0.16 + colons_dashes * 0.24)


def estimate_duration_s(text: str, wpm: float = 150.0) -> float:
    wc = word_count(text)
    if wc == 0:
        return 0.5
    # Blend word count and spoken_weight for realistic time estimates
    by_words = wc * 60.0 / wpm
    by_syl = spoken_weight(text)
    return round(max(0.6, 0.55 * by_words + 0.45 * by_syl), 2)


def clean_for_speech(text: str) -> str:
    """Make book prose clean for TTS (strip footnote markers, stray brackets, control chars)."""
    s = normalize_whitespace(text)
    # Strip inline footnote brackets like [1], [23]
    s = re.sub(r"\s*\[\d{1,3}\]", "", s)
    # Normalize fancy ligatures
    s = (
        s.replace("\ufb01", "fi")
        .replace("\ufb02", "fl")
        .replace("\ufb00", "ff")
        .replace("\ufb03", "ffi")
        .replace("\ufb04", "ffl")
    )
    return normalize_whitespace(s)
