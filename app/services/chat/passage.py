import math
import re
from collections import Counter
from dataclasses import dataclass

from app.core.text_norm import (
    extract_exact_tokens,
    extract_query_tokens,
    normalize_search_text,
)

LONG_PARAGRAPH_CHARS = 600
LONG_PARAGRAPH_WORDS = 85
ADJACENT_SCORE_RATIO = 0.80
MAX_ADJACENT_UNITS = 3
MIN_PASSAGE_SCORE = 0.18

_BLANK_LINE_RE = re.compile(r"(?:\r?\n[ \t]*\r?\n)+")
_SENTENCE_END_RE = re.compile(r'(?<=[.!?…])[»"\'\)\]]*(?:\s+|$)')
_PAGE_MARKER_RE = re.compile(r"^<!--\s*page:\d+\s*-->$")
_IMAGE_MARKER_RE = re.compile(r"^\*(?:Изображение|Image)\*$")
_HEADING_RE = re.compile(r"^#{1,6}\s+")
_CITATION_MARKER_RE = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")
_MD_DECORATION_RE = re.compile(r"(\*\*|__|~~|`|[*|])")


@dataclass(frozen=True, slots=True)
class _PassageUnit:
    start: int
    end: int
    text: str
    is_heading: bool


def _light_stem(token: str) -> str:
    """Return a lightweight language-agnostic stem for Russian/English inflections."""
    if not token.isalpha() or len(token) < 5:
        return token
    if len(token) >= 8:
        return token[:-2]
    if len(token) >= 6:
        return token[:-1]
    return token


def _extract_unit_features(text: str) -> tuple[set[str], set[str], set[str], int]:
    """Extract (words, stems, exact_codes, word_count) for a passage or claim."""
    words = extract_query_tokens(text, drop_stopwords=True)
    word_set = set(words)
    stem_set = {_light_stem(w) for w in word_set if len(w) >= 5}
    exact_set = set(extract_exact_tokens(text))
    total_words = len(normalize_search_text(text).split())
    return word_set, stem_set, exact_set, total_words


def _split_sentences_with_offsets(text: str, base_offset: int) -> list[tuple[int, int, str]]:
    """Split a long paragraph into sentence spans with absolute markdown offsets."""
    spans: list[tuple[int, int, str]] = []
    pos = 0
    for match in _SENTENCE_END_RE.finditer(text):
        raw = text[pos : match.end()]
        stripped_left = raw.lstrip()
        lead = len(raw) - len(stripped_left)
        trimmed = stripped_left.rstrip()
        if trimmed:
            s_start = base_offset + pos + lead
            spans.append((s_start, s_start + len(trimmed), trimmed))
        pos = match.end()

    if pos < len(text):
        raw = text[pos:]
        stripped_left = raw.lstrip()
        lead = len(raw) - len(stripped_left)
        trimmed = stripped_left.rstrip()
        if trimmed:
            s_start = base_offset + pos + lead
            spans.append((s_start, s_start + len(trimmed), trimmed))

    return spans


def _split_lines_with_offsets(text: str, base_offset: int) -> list[tuple[int, int, str]]:
    """Split a block by single newlines when sentence splitting produced a single large block."""
    spans: list[tuple[int, int, str]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        trimmed = stripped.strip()
        if trimmed:
            lead = len(stripped) - len(stripped.lstrip())
            s_start = base_offset + offset + lead
            spans.append((s_start, s_start + len(trimmed), trimmed))
        offset += len(line)
    return spans


def _split_chunk_into_units(
    markdown: str,
    chunk_start: int,
    chunk_end: int,
) -> list[_PassageUnit]:
    """Split a chunk slice into paragraph (or sentence) units with absolute markdown offsets."""
    chunk_text = markdown[chunk_start:chunk_end]
    raw_blocks: list[tuple[int, int, str]] = []

    pos = 0
    for match in _BLANK_LINE_RE.finditer(chunk_text):
        raw = chunk_text[pos : match.start()]
        trimmed = raw.strip()
        if trimmed:
            lead = len(raw) - len(raw.lstrip())
            b_start = chunk_start + pos + lead
            raw_blocks.append((b_start, b_start + len(trimmed), trimmed))
        pos = match.end()

    if pos < len(chunk_text):
        raw = chunk_text[pos:]
        trimmed = raw.strip()
        if trimmed:
            lead = len(raw) - len(raw.lstrip())
            b_start = chunk_start + pos + lead
            raw_blocks.append((b_start, b_start + len(trimmed), trimmed))

    units: list[_PassageUnit] = []
    for b_start, b_end, block in raw_blocks:
        if _PAGE_MARKER_RE.match(block) or _IMAGE_MARKER_RE.match(block):
            continue

        is_heading = "\n" not in block and bool(_HEADING_RE.match(block))
        if is_heading:
            units.append(_PassageUnit(start=b_start, end=b_end, text=block, is_heading=True))
            continue

        word_count = len(block.split())
        if len(block) <= LONG_PARAGRAPH_CHARS and word_count <= LONG_PARAGRAPH_WORDS:
            units.append(_PassageUnit(start=b_start, end=b_end, text=block, is_heading=False))
            continue

        # Long paragraph without blank lines: split by sentences (or lines as fallback).
        sub_spans = _split_sentences_with_offsets(block, b_start)
        if len(sub_spans) <= 1 and "\n" in block:
            sub_spans = _split_lines_with_offsets(block, b_start)

        for s_start, s_end, s_text in sub_spans:
            if _PAGE_MARKER_RE.match(s_text) or _IMAGE_MARKER_RE.match(s_text):
                continue
            units.append(_PassageUnit(start=s_start, end=s_end, text=s_text, is_heading=False))

    return units


def extract_claim_around_marker(text: str, marker_start: int, marker_end: int) -> str:
    """Extract the sentence or line supporting a citation marker [n] in an assistant answer."""
    if not text or marker_start < 0 or marker_start >= len(text):
        return ""

    # Narrow to the paragraph or single line (for list items / table rows).
    para_start = text.rfind("\n\n", 0, marker_start)
    para_start = para_start + 2 if para_start != -1 else 0
    para_end = text.find("\n\n", marker_end)
    if para_end == -1:
        para_end = len(text)

    line_start = text.rfind("\n", para_start, marker_start)
    line_start = line_start + 1 if line_start != -1 else para_start
    line_end = text.find("\n", marker_end, para_end)
    if line_end == -1:
        line_end = para_end

    segment = text[line_start:line_end]
    rel_start = marker_start - line_start
    rel_end = marker_end - line_start

    # Within the segment, pick the sentence containing the marker.
    sent_bounds = _split_sentences_with_offsets(segment, 0)
    chosen = segment
    for s_start, s_end, s_text in sent_bounds:
        if s_start <= rel_start <= s_end or s_start <= rel_end <= s_end:
            chosen = s_text
            break

    cleaned = _CITATION_MARKER_RE.sub(" ", chosen)
    cleaned = _MD_DECORATION_RE.sub(" ", cleaned)
    return " ".join(cleaned.split()).strip()


def select_best_passage(
    claim_text: str,
    markdown: str,
    chunk_start: int,
    chunk_end: int,
) -> tuple[int, int] | None:
    """Select the most relevant paragraph/sentence span inside [chunk_start, chunk_end).

    Returns absolute ``(hl_start, hl_end)`` offsets in ``markdown``, or ``None`` if no
    passage clears the relevance threshold (caller should fall back to the whole chunk).
    """
    md_len = len(markdown)
    if md_len <= 0 or not claim_text or not claim_text.strip():
        return None

    c_start = max(0, chunk_start)
    c_end = min(md_len, chunk_end)
    if c_start >= c_end:
        return None

    units = _split_chunk_into_units(markdown, c_start, c_end)
    if not units:
        return None

    claim_words, claim_stems, claim_exact, _ = _extract_unit_features(claim_text)
    if not claim_words and not claim_exact:
        return None

    unit_features = [_extract_unit_features(u.text) for u in units]
    num_units = len(units)
    avg_len = max(1.0, sum(f[3] for f in unit_features) / num_units)

    # Document frequency across units in this chunk for lightweight IDF weighting.
    df_words: Counter[str] = Counter()
    df_stems: Counter[str] = Counter()
    df_exact: Counter[str] = Counter()
    for u_words, u_stems, u_exact, _ in unit_features:
        for w in u_words:
            df_words[w] += 1
        for st in u_stems:
            df_stems[st] += 1
        for ex in u_exact:
            df_exact[ex] += 1

    def _idf(df: int) -> float:
        return math.log(1.0 + (num_units - df + 0.5) / (df + 0.5))

    max_possible = 0.0
    for ex in claim_exact:
        max_possible += 1.5 * _idf(df_exact.get(ex, 0))
    for w in claim_words:
        if w not in claim_exact:
            max_possible += 1.0 * _idf(df_words.get(w, 0))
    if max_possible <= 0.0:
        return None

    scores: list[float] = []
    match_counts: list[int] = []
    exact_hit_counts: list[int] = []

    for unit, (u_words, u_stems, u_exact, u_len) in zip(units, unit_features, strict=True):
        raw_score = 0.0
        matched = 0
        exact_hits = 0

        for ex in claim_exact:
            if ex in u_exact or ex in u_words:
                raw_score += 1.5 * _idf(df_exact.get(ex, 0))
                matched += 1
                exact_hits += 1

        for w in claim_words:
            if w in claim_exact:
                continue
            if w in u_words:
                raw_score += 1.0 * _idf(df_words.get(w, 0))
                matched += 1
            elif len(w) >= 5 and _light_stem(w) in u_stems:
                raw_score += 0.7 * _idf(df_stems.get(_light_stem(w), 0))
                matched += 1

        # Mild BM25-style length normalization + heading down-weight.
        norm_score = raw_score / max_possible
        len_factor = 1.0 / (0.6 + 0.4 * (max(u_len, 1) / avg_len))
        score = norm_score * min(len_factor, 1.25)
        if unit.is_heading:
            score *= 0.45

        scores.append(score)
        match_counts.append(matched)
        exact_hit_counts.append(exact_hits)

    best_idx = max(range(num_units), key=lambda i: (scores[i], match_counts[i]))
    best_score = scores[best_idx]
    best_matches = match_counts[best_idx]
    best_exact = exact_hit_counts[best_idx]

    if best_matches == 0:
        return None
    if best_score < MIN_PASSAGE_SCORE and best_matches < 2 and best_exact == 0:
        return None

    # Expand to up to MAX_ADJACENT_UNITS contiguous neighbors scoring >= ADJACENT_SCORE_RATIO.
    lo = best_idx
    hi = best_idx
    threshold = best_score * ADJACENT_SCORE_RATIO

    while (hi - lo + 1) < MAX_ADJACENT_UNITS:
        prev_score = scores[lo - 1] if lo > 0 and not units[lo - 1].is_heading else -1.0
        next_score = scores[hi + 1] if hi + 1 < num_units and not units[hi + 1].is_heading else -1.0

        if prev_score < threshold and next_score < threshold:
            break
        if next_score >= prev_score:
            hi += 1
        else:
            lo -= 1

    res_start = max(c_start, units[lo].start)
    res_end = min(c_end, units[hi].end)
    if res_start >= res_end:
        return None
    return res_start, res_end
