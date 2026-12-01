import re
import unicodedata

# Russian 'ё', Tajik Cyrillic letters, and typographic dashes mapped to match Postgres unaccent.
_CYRILLIC_TRANSLATION = str.maketrans(
    {
        "ё": "е",
        "ӣ": "и",
        "ӯ": "у",
        "ҳ": "х",
        "ҷ": "ч",
        "қ": "к",
        "ғ": "г",
        "—": "-",
        "–": "-",
    }
)

_TOKEN_RE = re.compile(r"[^\W_]+(?:[-/.,№#][^\W_]+)*", re.UNICODE)
_WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
_EXACT_CODE_RE = re.compile(
    r"(?:№\s*\d[\w./-]*)"
    r"|(?:\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b)"
    r"|(?:\b\d{4}-\d{1,2}-\d{1,2}\b)"
    r"|(?:\b[a-zа-яёӣӯҳҷқғ]{1,8}[-/#]?\d[\w./-]*\b)"
    r"|(?:\b\d[\d./-]*[a-zа-яёӣӯҳҷқғ]+[\w./-]*\b)"
    r"|(?:\b\d{2,}\b)",
    re.IGNORECASE | re.UNICODE,
)

# Stopwords across Russian, English, and Tajik (stored in normalized form).
SEARCH_STOPWORDS: frozenset[str] = frozenset(
    {
        # Russian
        "а",
        "без",
        "бы",
        "в",
        "во",
        "вот",
        "все",
        "для",
        "до",
        "его",
        "ее",
        "если",
        "есть",
        "еще",
        "же",
        "за",
        "и",
        "из",
        "или",
        "их",
        "к",
        "как",
        "ко",
        "когда",
        "кто",
        "ли",
        "между",
        "мы",
        "на",
        "над",
        "не",
        "нет",
        "ни",
        "но",
        "о",
        "об",
        "он",
        "она",
        "они",
        "оно",
        "от",
        "по",
        "под",
        "при",
        "про",
        "с",
        "со",
        "так",
        "то",
        "только",
        "у",
        "уже",
        "что",
        "чтобы",
        "это",
        "этот",
        "эта",
        "эти",
        # English
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "with",
        # Tajik (normalized)
        "аз",
        "ба",
        "бар",
        "бо",
        "ва",
        "дар",
        "ин",
        "ки",
        "хам",
        "ё",
    }
)


def normalize_search_text(text: str) -> str:
    """Normalize multilingual text identically to Postgres app.normalize_search_text().

    Steps:
    1. Unicode NFC normalization and lowercase folding.
    2. Strip Latin/general diacritics (via NFD combining marks) while preserving Russian 'й'.
    3. Map Russian 'ё' -> 'е' and Tajik Cyrillic letters (ӣ ӯ ҳ ҷ қ ғ -> и у х ч к г).
    """
    if not text:
        return ""
    nfc = unicodedata.normalize("NFC", text).lower()
    out_chars: list[str] = []
    for ch in nfc:
        if ch == "\x01":
            out_chars.append(" ")
            continue
        if ch == "й":
            out_chars.append("й")
            continue
        mapped = ch.translate(_CYRILLIC_TRANSLATION)
        if mapped != ch:
            out_chars.append(mapped)
            continue
        decomposed = unicodedata.normalize("NFD", ch)
        if len(decomposed) > 1:
            stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
            out_chars.append(stripped.translate(_CYRILLIC_TRANSLATION))
        else:
            out_chars.append(ch)
    return "".join(out_chars)


def normalize_identifier(text: str) -> str:
    """Normalize and collapse whitespace for comparing column names and cell values."""
    collapsed = " ".join(normalize_search_text(text).split())
    return collapsed.strip()


def extract_exact_tokens(query: str) -> list[str]:
    """Extract numbers, dates, contract numbers, and alphanumeric codes from a query."""
    norm = normalize_search_text(query)
    seen: set[str] = set()
    tokens: list[str] = []
    for match in _EXACT_CODE_RE.finditer(norm):
        raw = match.group(0).strip(".,;:-/")
        # Normalize spaces after '№' -> e.g. '№ 45' and '№45' both extract '45' and '№45'
        compact = re.sub(r"№\s+", "№", raw)
        if not compact:
            continue
        if compact not in seen:
            seen.add(compact)
            tokens.append(compact)
        # Also include bare numeric part if prefixed with № so '45' matches '№ 45' or 'No. 45'
        if compact.startswith("№") and len(compact) > 1:
            bare = compact[1:]
            if bare not in seen and len(bare) >= 2:
                seen.add(bare)
                tokens.append(bare)
    return tokens


def extract_query_tokens(query: str, *, drop_stopwords: bool = True) -> list[str]:
    """Extract deduplicated normalized search tokens from a query."""
    norm = normalize_search_text(query)
    seen: set[str] = set()
    tokens: list[str] = []
    for match in _WORD_RE.finditer(norm):
        tok = match.group(0).strip("-")
        if not tok:
            continue
        if drop_stopwords and tok in SEARCH_STOPWORDS:
            continue
        if tok in seen:
            continue
        seen.add(tok)
        tokens.append(tok)
    return tokens


def is_stopword_or_punctuation_only(query: str) -> bool:
    """Return True if the query has no meaningful alphanumeric tokens outside stopwords."""
    norm = normalize_search_text(query)
    words = [m.group(0).strip("-") for m in _WORD_RE.finditer(norm) if m.group(0).strip("-")]
    if not words:
        return True
    if extract_exact_tokens(query):
        return False
    return all(w in SEARCH_STOPWORDS or len(w) < 2 for w in words)
