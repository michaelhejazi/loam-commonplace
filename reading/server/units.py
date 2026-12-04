"""Pack logical book paragraphs into natural TTS speech units.

Rules (from Reading — design.md):
- Default: one paragraph = one speech unit so prosody sounds natural.
- Very long paragraphs (> MAX_UNIT_WORDS or > MAX_UNIT_CHARS, e.g. a 400-word
  paragraph) are split cleanly at sentence boundaries into balanced sub-units.
- Very short consecutive paragraphs (<= SHORT_PARA_WORDS, e.g. one-line dialogue)
  within the same chapter are joined into a single unit up to JOIN_TARGET_WORDS.
- Figures, tables, and chapter headings stay clean boundaries and never merge
  across chapters.
- Every sentence keeps its own stable `sent_id` and parent `para_id` so Mark
  (1-tap sentence, 2-tap + previous, 3-tap whole logical paragraph) always maps
  back to the true logical paragraph.
"""
from __future__ import annotations

from typing import Any

from text_utils import estimate_duration_s, stable_unit_id, word_count

MAX_UNIT_WORDS = 175
MAX_UNIT_CHARS = 1000
SHORT_PARA_WORDS = 24
JOIN_TARGET_WORDS = 95
JOIN_MAX_CHARS = 650


def _split_long_paragraph(para: dict[str, Any]) -> list[dict[str, Any]]:
    """Split a long paragraph's sentences into balanced speech sub-units."""
    sents = para["sentences"]
    if not sents:
        return []

    total_words = sum(s["words"] for s in sents)
    total_chars = sum(len(s["spoken_text"]) + 1 for s in sents)
    n_chunks = max(
        2,
        (total_words + MAX_UNIT_WORDS - 1) // MAX_UNIT_WORDS,
        (total_chars + MAX_UNIT_CHARS - 1) // MAX_UNIT_CHARS,
    )
    target_words = max(40, (total_words + n_chunks - 1) // n_chunks)
    target_chars = min(MAX_UNIT_CHARS, max(350, (total_chars + n_chunks - 1) // n_chunks))

    groups: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_w = 0
    cur_c = 0
    for s in sents:
        sw = s["words"]
        sc = len(s["spoken_text"])
        if cur and (
            cur_w + sw > MAX_UNIT_WORDS
            or cur_c + sc + 1 > MAX_UNIT_CHARS
            or (cur_w >= target_words * 0.78 and cur_w + sw > target_words * 1.15)
            or (cur_c >= target_chars * 0.80 and cur_c + sc > target_chars * 1.15)
        ):
            groups.append(cur)
            cur = []
            cur_w = 0
            cur_c = 0
        cur.append(s)
        cur_w += sw
        cur_c += sc + 1
    if cur:
        groups.append(cur)

    # Avoid a tiny trailing orphan sentence if it fits under the hard limit
    if len(groups) >= 2:
        last_w = sum(s["words"] for s in groups[-1])
        prev_w = sum(s["words"] for s in groups[-2])
        last_c = sum(len(s["spoken_text"]) + 1 for s in groups[-1])
        prev_c = sum(len(s["spoken_text"]) + 1 for s in groups[-2])
        if last_w <= 15 and prev_w + last_w <= MAX_UNIT_WORDS + 20 and prev_c + last_c <= MAX_UNIT_CHARS + 80:
            groups[-2].extend(groups[-1])
            groups.pop()

    out = []
    for g in groups:
        spoken = " ".join(s["spoken_text"] for s in g if s["spoken_text"]).strip()
        out.append({
            "chapter_index": para["chapter_index"],
            "para_ids": [para["id"]],
            "sentence_ids": [s["id"] for s in g],
            "spoken_text": spoken,
            "words": word_count(spoken),
            "est_duration_s": estimate_duration_s(spoken),
            "kind": "split_paragraph",
        })
    return out


def build_speech_units(paragraphs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pack logical paragraphs into ordered speech units."""
    raw_units: list[dict[str, Any]] = []
    pending_paras: list[dict[str, Any]] = []
    pending_words = 0
    pending_chars = 0
    pending_ch: int | None = None

    def flush_pending() -> None:
        nonlocal pending_paras, pending_words, pending_chars, pending_ch
        if not pending_paras:
            return
        para_ids = [p["id"] for p in pending_paras]
        sent_ids = [s["id"] for p in pending_paras for s in p["sentences"]]
        # Join short paragraphs with double newline so TTS gives a natural beat between speakers
        spoken_parts = [
            " ".join(s["spoken_text"] for s in p["sentences"] if s["spoken_text"]).strip()
            for p in pending_paras
        ]
        spoken = "\n\n".join(part for part in spoken_parts if part)
        kind = "joined_short" if len(pending_paras) > 1 else pending_paras[0]["kind"]
        raw_units.append({
            "chapter_index": pending_paras[0]["chapter_index"],
            "para_ids": para_ids,
            "sentence_ids": sent_ids,
            "spoken_text": spoken,
            "words": word_count(spoken),
            "est_duration_s": estimate_duration_s(spoken),
            "kind": kind,
        })
        pending_paras = []
        pending_words = 0
        pending_chars = 0
        pending_ch = None

    for para in paragraphs:
        sents = para.get("sentences") or []
        if not sents:
            continue
        spoken = " ".join(s["spoken_text"] for s in sents if s["spoken_text"]).strip()
        if not spoken:
            continue
        wc = word_count(spoken)
        ch = para["chapter_index"]
        kind = para.get("kind", "paragraph")

        # Figures, tables, and headings are clean standalone seams (never merged with adjacent prose)
        if kind in ("figure", "table", "heading"):
            flush_pending()
            raw_units.append({
                "chapter_index": ch,
                "para_ids": [para["id"]],
                "sentence_ids": [s["id"] for s in sents],
                "spoken_text": spoken,
                "words": wc,
                "est_duration_s": estimate_duration_s(spoken),
                "kind": kind,
            })
            continue

        # Long paragraph -> split at sentence boundaries
        if wc > MAX_UNIT_WORDS or len(spoken) > MAX_UNIT_CHARS:
            flush_pending()
            raw_units.extend(_split_long_paragraph(para))
            continue

        # Short paragraph (e.g. one-line dialogue) -> eligible for joining with consecutive short paragraphs
        if wc <= SHORT_PARA_WORDS:
            if (
                pending_paras
                and pending_ch == ch
                and pending_words + wc <= JOIN_TARGET_WORDS
                and pending_chars + len(spoken) + 2 <= JOIN_MAX_CHARS
            ):
                pending_paras.append(para)
                pending_words += wc
                pending_chars += len(spoken) + 2
            else:
                flush_pending()
                pending_paras = [para]
                pending_words = wc
                pending_chars = len(spoken)
                pending_ch = ch
            continue

        # Normal-sized paragraph -> flush any short buffer, then emit standalone
        flush_pending()
        raw_units.append({
            "chapter_index": ch,
            "para_ids": [para["id"]],
            "sentence_ids": [s["id"] for s in sents],
            "spoken_text": spoken,
            "words": wc,
            "est_duration_s": estimate_duration_s(spoken),
            "kind": "paragraph",
        })

    flush_pending()

    # Assign deterministic IDs and unit indices
    units: list[dict[str, Any]] = []
    for idx, u in enumerate(raw_units):
        u["unit_index"] = idx
        u["id"] = stable_unit_id(idx, u["sentence_ids"])
        units.append(u)
    return units
