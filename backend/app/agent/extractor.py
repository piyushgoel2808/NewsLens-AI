"""Query Entity Recognition and Parameter Extraction for NewsLens-AI.

Extracts explicit broadsheet parameters (publication brands, publication dates,
issue IDs, page numbers, categories, differential indicators) and cleans conversational queries.
"""

from __future__ import annotations

import calendar
import contextlib
import re
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Deterministic Brand & Section Patterns
# ---------------------------------------------------------------------------

_KNOWN_BRANDS_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:the\s+)?goan(?:\s+everyday)?\b", re.I), "The Goan"),
    (re.compile(r"\b(?:the\s+)?economic\s+times\b|\bthe\s+economics\s+times\b|\beconomics\s+times\b", re.I), "The Economic Times"),
    (re.compile(r"\b(?:the\s+)?new\s+york\s+times\b|\bNYT\b", re.I), "The New York Times"),
    (re.compile(r"\b(?:the\s+)?times\s+of\s+india\b|\bTOI\b", re.I), "The Times of India"),
    (re.compile(r"\b(?:the\s+)?wall\s+street\s+journal\b|\bWSJ\b", re.I), "The Wall Street Journal"),
    (re.compile(r"\b(?:the\s+)?washington\s+post\b|\bWAPO\b", re.I), "The Washington Post"),
    (re.compile(r"\b(?:the\s+)?financial\s+times\b|\bFT\b", re.I), "Financial Times"),
    (re.compile(r"\b(?:the\s+)?guardian\b", re.I), "The Guardian"),
    (re.compile(r"\bbusiness\s+standard\b|\bBS\b", re.I), "Business Standard"),
    (re.compile(r"\b(?:the\s+)?indian\s+express\b|\bIE\b", re.I), "The Indian Express"),
    (re.compile(r"\b(?:the\s+)?hindu\b", re.I), "The Hindu"),
    (re.compile(r"\bhindustan\s+times\b|\bHT\b", re.I), "Hindustan Times"),
    (re.compile(r"\bmint\b|\blivemint\b", re.I), "Mint"),
    (re.compile(r"\b(?:the\s+)?daily\s+tribune\b|\btribune\b", re.I), "The Daily Tribune"),
    (re.compile(r"\b(?:the\s+)?daily\s+chronicle\b|\bchronicle\b", re.I), "The Daily Chronicle"),
    (re.compile(r"\bdaily\s+broadsheet\b", re.I), "Daily Broadsheet"),
    (re.compile(r"\b(?:(?:the|he)\s+)?morning\s+standard\b|\bmorning\s+standard\b", re.I), "The Morning Standard"),
    (re.compile(r"\b(?:the\s+)?financial\s+chronicle\b", re.I), "Financial Chronicle"),
    (re.compile(r"\b(?:the\s+)?daily\s+record\b", re.I), "The Daily Record"),
]

_DYNAMIC_PATTERNS_CACHE: dict[str, Any] = {"pubs_key": None, "patterns": None}


def get_brand_patterns() -> list[tuple[re.Pattern[str], str]]:
    """Return brand patterns combining newspaper_aliases.yaml, predefined regexes, and dynamic publications."""
    try:
        from app.agent.archive_context import get_known_publications

        pubs = get_known_publications()
    except Exception:
        pubs = []

    try:
        from app.core.config import get_settings

        aliases_map = get_settings().load_newspaper_aliases()
    except Exception:
        aliases_map = {}

    pubs_key = (tuple(sorted(pubs)), tuple(sorted(aliases_map.keys())))
    if _DYNAMIC_PATTERNS_CACHE["pubs_key"] == pubs_key and _DYNAMIC_PATTERNS_CACHE["patterns"] is not None:
        return _DYNAMIC_PATTERNS_CACHE["patterns"]  # type: ignore[no-any-return]

    patterns = list(_KNOWN_BRANDS_PATTERNS)
    known_names = {b.lower() for _, b in _KNOWN_BRANDS_PATTERNS}

    for canonical, alias_list in aliases_map.items():
        clean_canon = canonical.strip()
        if not clean_canon:
            continue
        escaped_parts: list[str] = []
        if clean_canon.lower().startswith("the "):
            escaped_parts.append(rf"(?:the\s+)?{re.escape(clean_canon[4:].strip())}")
        else:
            escaped_parts.append(rf"(?:the\s+)?{re.escape(clean_canon)}")
        for al in alias_list:
            al_clean = str(al).strip()
            if len(al_clean) >= 2 and al_clean.lower() != clean_canon.lower():
                escaped_parts.append(re.escape(al_clean))
        combined_pat = re.compile(rf"\b(?:{'|'.join(escaped_parts)})\b", re.I)
        patterns.append((combined_pat, clean_canon))
        known_names.add(clean_canon.lower())

    for pub in pubs:
        clean_pub = pub.strip()
        if clean_pub and clean_pub.lower() not in known_names:
            if clean_pub.lower().startswith("the "):
                base = re.escape(clean_pub[4:].strip())
                pat = re.compile(rf"\b(?:the\s+)?{base}\b", re.I)
            else:
                pat = re.compile(rf"\b(?:the\s+)?{re.escape(clean_pub)}\b", re.I)
            patterns.append((pat, clean_pub))
            known_names.add(clean_pub.lower())

    _DYNAMIC_PATTERNS_CACHE["pubs_key"] = pubs_key
    _DYNAMIC_PATTERNS_CACHE["patterns"] = patterns
    return patterns


def find_matching_brand(text: str) -> str | None:
    """Find the first matching newspaper brand in text."""
    if not text:
        return None
    patterns = get_brand_patterns()
    for pat, brand in patterns:
        if pat.search(text):
            return brand
    return None


def has_named_brand(text: str) -> bool:
    """Check if text contains any recognized broadsheet brand."""
    if not text:
        return False
    patterns = get_brand_patterns()
    return any(pat.search(text) for pat, _ in patterns)


def _resolve_non_overlapping_brand_spans(text: str, patterns: list[tuple[re.Pattern[str], str]]) -> list[str]:
    """Match brand patterns and discard shorter substring matches overlapped by longer brand names."""
    raw_spans: list[tuple[int, int, str]] = []
    for pat, brand in patterns:
        for m in pat.finditer(text):
            raw_spans.append((m.start(), m.end(), brand))
    if not raw_spans:
        return []
    # Sort by span length descending first so longest matches claim their character spans
    raw_spans.sort(key=lambda s: (-(s[1] - s[0]), s[0]))
    accepted: list[tuple[int, int, str]] = []
    for start, end, brand in raw_spans:
        if any(not (end <= a_start or start >= a_end) for a_start, a_end, _ in accepted):
            continue
        accepted.append((start, end, brand))
    accepted.sort(key=lambda s: s[0])
    ordered: list[str] = []
    seen: set[str] = set()
    for _, _, brand in accepted:
        if brand.lower() not in seen:
            seen.add(brand.lower())
            ordered.append(brand)
    return ordered


def find_all_matching_brands(text: str) -> list[str]:
    """Find all unique matching newspaper brands in text preserving appearance order."""
    if not text:
        return []
    return _resolve_non_overlapping_brand_spans(text, get_brand_patterns())


_CATEGORY_ALIASES_PATH = Path(__file__).resolve().parent.parent / "core" / "category_aliases.yaml"
_CATEGORY_SYNONYM_CACHE: dict[str, Any] = {"mtime": None, "patterns": []}


def get_category_synonym_patterns() -> list[tuple[re.Pattern[str], str]]:
    """Build cached regex patterns from category_aliases.yaml user_query_synonyms, canonical names, and section-qualified aliases."""
    try:
        mtime = _CATEGORY_ALIASES_PATH.stat().st_mtime if _CATEGORY_ALIASES_PATH.exists() else None
    except OSError:
        mtime = None

    if mtime is not None and _CATEGORY_SYNONYM_CACHE["mtime"] == mtime:
        return _CATEGORY_SYNONYM_CACHE["patterns"]  # type: ignore[no-any-return]

    phrase_pairs: dict[str, str] = {}
    section_qualified_pairs: dict[str, str] = {}
    if _CATEGORY_ALIASES_PATH.exists():
        try:
            with _CATEGORY_ALIASES_PATH.open("r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            for canon in cfg.get("canonical_categories") or []:
                c_clean = str(canon).strip()
                if c_clean and c_clean != "Other":
                    phrase_pairs[c_clean.lower()] = c_clean
            for phrase, canon in (cfg.get("user_query_synonyms") or {}).items():
                p_clean = str(phrase).strip().lower()
                c_clean = str(canon).strip()
                if p_clean and c_clean:
                    phrase_pairs[p_clean] = c_clean
            for phrase, canon in (cfg.get("printed_section_aliases") or {}).items():
                p_clean = str(phrase).strip().lower()
                c_clean = str(canon).strip()
                if p_clean and c_clean and p_clean not in phrase_pairs:
                    section_qualified_pairs[p_clean] = c_clean
        except Exception:
            pass

    compiled: list[tuple[re.Pattern[str], str]] = []
    for phrase, canon in sorted(phrase_pairs.items(), key=lambda kv: -len(kv[0])):
        compiled.append((re.compile(rf"\b{re.escape(phrase)}\b", re.I), canon))
    for phrase, canon in sorted(section_qualified_pairs.items(), key=lambda kv: -len(kv[0])):
        compiled.append((re.compile(rf"\b{re.escape(phrase)}\s+(?:section|category|stories|news)\b", re.I), canon))

    if mtime is not None:
        _CATEGORY_SYNONYM_CACHE["mtime"] = mtime
        _CATEGORY_SYNONYM_CACHE["patterns"] = compiled
    return compiled


_SECTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(sports?|athletics?|cricket|tennis|football|soccer|olympics?|tournaments?|ipl|bcci|icc|grand\s+slam|badminton|golf)\b", re.I), "Sports"),
    (re.compile(r"\b(entertainment|cinema|movies?|films?|bollywood|hollywood|arts?|music|concerts?|theatre|ott|actors?|actress(?:es)?)\b", re.I), "Entertainment"),
    (re.compile(r"\b(science|space|isro|nasa|satellites?|rockets?|astronomy|climate|environment|wildlife|forest|ocean|ecology)\b", re.I), "Science & Environment"),
    (re.compile(r"\b(tech|technology|ai|startups?|semiconductors?|chips?|software|fintech|gadgets?|cybersecurity|cloud|algorithms?)\b", re.I), "Technology"),
    (re.compile(r"\b(business|markets?|stocks?|shares|sensex|nifty|equities|ipo|corporate|companies|banking|finance|financial)\b", re.I), "Business & Markets"),
    (re.compile(r"\b(economy|economic|macroeconomics?|inflation|gdp|cpi|wpi|taxation|gst|tariffs?|budget|fiscal)\b", re.I), "Economy & Policy"),
    (re.compile(r"\b(politics|political|elections?|voters?|parliament|lok\s+sabha|rajya\s+sabha|ministers?|cabinet|bjp|congress)\b", re.I), "Politics"),
    (re.compile(r"\b(health|healthcare|hospitals?|doctors?|pharma|pharmaceuticals?|medicine|medicines?|vaccines?|diseases?)\b", re.I), "Health"),
    (re.compile(r"\b(crime|courts?|legal|law|supreme\s+court|high\s+court|judges?|verdicts?|bail|cbi|ed|police|arrests?|scams?|fraud)\b", re.I), "Crime & Law"),
    (re.compile(r"\b(opinion|editorials?|columns?|op-ed|commentary|viewpoints?|perspectives?)\b", re.I), "Opinion/Editorial"),
    (re.compile(r"\b(world|international|global|diplomacy|foreign\s+affairs|treaty|summit|united\s+nations|g20|brics)\b", re.I), "World/International"),
    (re.compile(r"\b(lifestyle|travel|tourism|food|dining|wellness|fitness|luxury|automotive)\b", re.I), "Lifestyle"),
]

_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_CONVERSATIONAL_PREFIX_PATTERNS = [
    r"^(?:can\s+you\s+|could\s+you\s+|would\s+you\s+|please\s+)+",
    r"^(?:tell\s+me\s+(?:about|more\s+about)?|summarize|explain|what\s+is|what\s+are|what\s+happened\s+(?:to|with)?|who\s+is|who\s+was|search\s+for|find\s+(?:news\s+about|information\s+on)?|give\s+me\s+(?:a\s+summary\s+of|details\s+about)?|overview\s+of)\s+(?:the\s+|a\s+|an\s+)?",
]


# ---------------------------------------------------------------------------
# Extraction Functions
# ---------------------------------------------------------------------------

def extract_parameters_from_query(query: str) -> dict[str, Any]:
    """Extract explicit entity parameters (newspaper, issue ID, date, section/category, page) from query."""
    params: dict[str, Any] = {}
    if not query:
        return params

    # 1. Multi-Newspaper Brand Extraction
    brand_patterns = get_brand_patterns()
    ordered_brands = _resolve_non_overlapping_brand_spans(query, brand_patterns)

    if ordered_brands:

        params["target_newspapers"] = ordered_brands
        params["newspaper_name"] = ordered_brands[0]
        if len(ordered_brands) >= 2:
            params["comparison_newspaper"] = ordered_brands[1]

        q_lower = query.lower()
        if any(w in q_lower for w in ["but not in", "not in", "absent", "exclusive", "omitted", "missing from"]):
            params["is_differential"] = True
            params["source_newspaper"] = ordered_brands[0]
            if len(ordered_brands) >= 2:
                params["comparison_newspaper"] = ordered_brands[1]

    # Shared / Similar wire coverage detection across publications
    q_lower_all = query.lower()
    _SHARED_TRIGGERS = (
        "similar",
        "shared",
        "common",
        "same article",
        "same articles",
        "same story",
        "same stories",
        "both newspaper",
        "both newspapers",
        "both paper",
        "both papers",
        "in both",
        "covered by both",
        "both carried",
        "syndicated",
        "wire stories",
        "wire story",
        "wire report",
        "wire reports",
    )
    if any(trig in q_lower_all for trig in _SHARED_TRIGGERS):
        params["is_shared"] = True
        if params.get("target_newspapers") and len(params["target_newspapers"]) >= 2:
            params["source_newspaper"] = params["target_newspapers"][0]
            params["comparison_newspaper"] = params["target_newspapers"][1]

    # 2. Issue ID Extraction
    iss_match = re.search(r"\bissue\s*(?:id\s*[:=]?\s*|\#\s*|no\.?\s*|number\s*)?(\d+)\b", query, re.I)
    if iss_match:
        with contextlib.suppress(ValueError):
            params["issue_id"] = int(iss_match.group(1))

    # 3. Date Extraction
    found_dates: list[str] = []
    # YYYY-MM-DD
    for iso_m in re.finditer(r"\b(\d{4})[/-](\d{1,2})[/-](\d{1,2})\b", query):
        year_val, month_val, day_val = int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3))
        iso_str = f"{year_val:04d}-{month_val:02d}-{day_val:02d}"
        if iso_str not in found_dates:
            found_dates.append(iso_str)

    # DD/MM/YYYY or DD-MM-YYYY
    for dmy_m in re.finditer(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", query):
        day_val, month_val, year_val = int(dmy_m.group(1)), int(dmy_m.group(2)), int(dmy_m.group(3))
        iso_str = f"{year_val:04d}-{month_val:02d}-{day_val:02d}"
        if iso_str not in found_dates:
            found_dates.append(iso_str)

    # Named months (e.g. 1st August 2026 or August 1, 2026)
    for m1 in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-zA-Z]+)(?:,)?\s+(\d{4})\b", query):
        if m1.group(2).lower() in _MONTH_MAP:
            day_val, month_val, year_val = int(m1.group(1)), _MONTH_MAP[m1.group(2).lower()], int(m1.group(3))
            iso_str = f"{year_val:04d}-{month_val:02d}-{day_val:02d}"
            if iso_str not in found_dates:
                found_dates.append(iso_str)

    for m2 in re.finditer(r"\b([a-zA-Z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,)?\s+(\d{4})\b", query):
        if m2.group(1).lower() in _MONTH_MAP:
            month_val, day_val, year_val = _MONTH_MAP[m2.group(1).lower()], int(m2.group(2)), int(m2.group(3))
            iso_str = f"{year_val:04d}-{month_val:02d}-{day_val:02d}"
            if iso_str not in found_dates:
                found_dates.append(iso_str)

    if found_dates:
        params["target_dates"] = found_dates
        params["issue_date"] = found_dates[0]
        if len(found_dates) >= 2:
            sorted_dates = sorted(found_dates)
            params["date_from"] = sorted_dates[0]
            params["date_to"] = sorted_dates[-1]
    else:
        # Named month + year without explicit day (e.g. "August 2026", "during August 2026")
        matched_month = False
        for my_m in re.finditer(r"\b([a-zA-Z]+)\s+(\d{4})\b", query):
            m_name = my_m.group(1).lower()
            if m_name in _MONTH_MAP:
                month_val = _MONTH_MAP[m_name]
                year_val = int(my_m.group(2))
                _, last_day = calendar.monthrange(year_val, month_val)
                d_from = f"{year_val:04d}-{month_val:02d}-01"
                d_to = f"{year_val:04d}-{month_val:02d}-{last_day:02d}"
                params["date_from"] = d_from
                params["date_to"] = d_to
                params["target_dates"] = [d_from, d_to]
                params["issue_date"] = None
                matched_month = True
                break

        if not matched_month:
            # Bare named month without explicit year: exclude ambiguous modal verb 'may' unless preceded by a temporal preposition
            for bare_m in re.finditer(
                r"(?:\b(?:in|during|for|from|of|throughout|across|since|until)\s+(may)\b|\b(january|february|march|april|june|july|august|september|october|november|december)\b)",
                query,
                re.I,
            ):
                m_name = (bare_m.group(1) or bare_m.group(2) or "").lower()
                if m_name in _MONTH_MAP:
                    month_val = _MONTH_MAP[m_name]
                    year_val = 2026
                    _, last_day = calendar.monthrange(year_val, month_val)
                    d_from = f"{year_val:04d}-{month_val:02d}-01"
                    d_to = f"{year_val:04d}-{month_val:02d}-{last_day:02d}"
                    params["date_from"] = d_from
                    params["date_to"] = d_to
                    params["target_dates"] = [d_from, d_to]
                    params["issue_date"] = None
                    break

    # 4. Section / Category Extraction (mask matched brands to avoid false bleed like 'The Economic Times' matching 'Economy')
    query_for_sections = query
    for pat, _ in brand_patterns:
        query_for_sections = pat.sub(" ", query_for_sections)

    for pat, cat_name in [*get_category_synonym_patterns(), *_SECTION_PATTERNS]:
        if pat.search(query_for_sections):
            params["category_filter"] = cat_name
            break

    # 5. Explicit Headline Extraction from quotes or titles (e.g. article "Headline" or quoted string >= 8 chars)
    hl_match = re.search(r"(?:article|story|headline|titled|report)?\s*[\"“]([^\"”]{8,150})[\"”]", query, re.I)
    if hl_match:
        cand_hl = hl_match.group(1).strip()
        if not any(pat.fullmatch(cand_hl) for pat, _ in brand_patterns):
            params["headline"] = cand_hl

    # 6. Page Filter Extraction (including negative page exclusions, front page, and multi-page sequences)
    exclude_pages_list: list[int] = []
    query_for_positive_pages = query

    # Match negative page exclusion clauses when in page context:
    # e.g., "but not page 6", "excluding page 3", "except page 5", ", not on page 6", "without page 4"
    neg_page_pattern = re.compile(
        r"(?:\b(?:but\s+not|not\s+on|excluding|except(?:\s+for|\s+on)?|without|other\s+than)\s+(?:on\s+|from\s+)?"
        r"(?:(?:pages?|pgs?|p\.?)\s*)?(\d{1,3}(?:\s*(?:,|and|&|\/|or)\s*(?:(?:pages?|pgs?|p\.?)\s*)?\d{1,3})*)"
        r"|(?:,\s*|\s+)\bnot\s+(?:on\s+|from\s+)?(?:pages?|pgs?|p\.?)\s*(\d{1,3}(?:\s*(?:,|and|&|\/|or)\s*(?:(?:pages?|pgs?|p\.?)\s*)?\d{1,3})*))\b",
        re.I,
    )
    if re.search(r"\b(?:pages?|pgs?|p\.?|front[\s-]*page|cover[\s-]*page)\b", query, re.I):
        spans_to_mask: list[tuple[int, int]] = []
        for neg_m in neg_page_pattern.finditer(query):
            grp = neg_m.group(1) or neg_m.group(2) or ""
            for num_str in re.findall(r"\b\d{1,3}\b", grp):
                p_int = int(num_str)
                if 1 <= p_int <= 200 and p_int not in exclude_pages_list:
                    exclude_pages_list.append(p_int)
            spans_to_mask.append((neg_m.start(), neg_m.end()))
        if spans_to_mask:
            chars = list(query_for_positive_pages)
            for s_idx, e_idx in spans_to_mask:
                for i in range(s_idx, e_idx):
                    chars[i] = " "
            query_for_positive_pages = "".join(chars)

    target_pages: list[str] = []

    # Check for front page / cover page
    if (
        re.search(r"\b(?:front[\s-]*page|cover[\s-]*page|page\s*(?:1|one))\b", query_for_positive_pages, re.I)
        and "1" not in target_pages
        and 1 not in exclude_pages_list
    ):
        target_pages.append("1")

    # Match compound page specifications e.g. "pages 1, 2 and 4", "pages 1 and 3", "pg 2 and pg 4"
    for m in re.finditer(r"\b(?:pages?|pgs?|p\.?)\s*(\d{1,3}(?:\s*(?:,|and|&|\/)\s*\d{1,3})*)\b", query_for_positive_pages, re.I):
        for num in re.findall(r"\b\d{1,3}\b", m.group(1)):
            if num not in target_pages and int(num) not in exclude_pages_list:
                target_pages.append(num)

    # Match "between page X and Y"
    m_between = re.search(r"\b(?:between\s+page\s*(\d{1,3})\s+and\s+(\d{1,3}))\b", query_for_positive_pages, re.I)
    if m_between:
        for num in (m_between.group(1), m_between.group(2)):
            if num not in target_pages and int(num) not in exclude_pages_list:
                target_pages.append(num)

    # Match "page X to Y" or "pages X-Y"
    m_range = re.search(r"\b(?:pages?|pgs?)\s*(\d{1,3})\s*(?:to|-)\s*(\d{1,3})\b", query_for_positive_pages, re.I)
    if m_range:
        start_p, end_p = int(m_range.group(1)), int(m_range.group(2))
        if 1 <= start_p < end_p <= 60 and (end_p - start_p) <= 6:
            for p_i in range(start_p, end_p + 1):
                p_str = str(p_i)
                if p_str not in target_pages and p_i not in exclude_pages_list:
                    target_pages.append(p_str)

    # Catch any remaining standalone "page <N>" occurrences
    for m in re.finditer(r"\b(?:page|pg|p\.?)\s*(\d{1,3})\b", query_for_positive_pages, re.I):
        num = m.group(1)
        if num not in target_pages and int(num) not in exclude_pages_list:
            target_pages.append(num)

    if target_pages:
        params["target_pages"] = target_pages
        params["include_pages"] = [int(p) for p in target_pages]
        params["page_filter"] = target_pages[0]
        with contextlib.suppress(ValueError):
            params["page_number"] = int(target_pages[0])

    if exclude_pages_list:
        params["exclude_pages"] = exclude_pages_list
        params["exclude_page_filter"] = ",".join(str(p) for p in exclude_pages_list)

    return params


def is_archive_wide_newspaper_query(query: str) -> bool:
    """Determine whether a query is asking about the roster, availability, or count of newspapers across the archive."""
    if not query:
        return False
    q_low = query.lower()

    # Exclude topic-specific prominence or coverage queries asking about news content
    if any(term in q_low for term in ("prominence", "prioritize", "most prominent", "more prominent", "page number", "page numbers", "headlines on", "articles on", "stories on")):
        return False
    if re.search(r"\b(?:covered|reporting\s+on|reported\s+on|wrote\s+about|articles?\s+about)\s+([a-zA-Z0-9\"\'\s]{2,})\b", q_low):
        if not re.search(r"\bcovered\s+(?:by|in)\s+(?:the\s+)?(?:archive|database|collection|system)\b", q_low):
            return False

    patterns = [
        r"\b(?:list|show|get|find|display|tell\s+me|see)\b.*?\b(?:newspapers?|publications?|dailies)\b",
        r"\b(?:which|what)\b\s+(?:are\s+the\s+)?(?:available\s+)?(?:newspapers?|publications?|dailies)\b.*?\b(?:available|in\s+the\s+archive|database|exist|published|roster)\b",
        r"\b(?:which|what)\b\s+(?:are\s+the\s+)?(?:available\s+)?(?:newspapers?|publications?|dailies)\b(?:\s+for\s+\d{4}-\d{2}-\d{2})?$",
        r"\b(?:which|what)\b\s+(?:newspapers?|publications?|dailies)\s+do\s+you\s+have\b",
        r"\b(?:how\s+many|no\s+of|number\s+of|count\s+of|total)\b.*?\b(?:newspapers?|publications?|dailies|issues?)\b",
        r"\b(?:distinct|different|all|available)\b.*?\b(?:newspapers?|publications?|dailies)\b",
        r"\b(?:newspapers?|publications?|dailies)\b.*?\b(?:names?|available|availability|published)\b",
        r"\b(?:is\s+(?:any\s+)?newspaper\s+available|are\s+there\s+(?:any\s+)?newspapers)\b",
    ]
    return any(bool(re.search(p, q_low, re.I)) for p in patterns)


def build_targeted_web_query(query: str) -> str:
    """Transform conversational prompts into high-precision search queries."""
    if not query:
        return ""
    cleaned = query.strip()
    for _ in range(3):
        prev = cleaned
        for pattern in _CONVERSATIONAL_PREFIX_PATTERNS:
            cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE).strip()
        if cleaned == prev:
            break
    cleaned = re.sub(r"[\?\.\!]+$", "", cleaned).strip()
    return cleaned if len(cleaned) >= 3 else query.strip()


# Backward compatibility alias
_build_targeted_web_query = build_targeted_web_query

__all__ = [
    "_CONVERSATIONAL_PREFIX_PATTERNS",
    "_KNOWN_BRANDS_PATTERNS",
    "_MONTH_MAP",
    "_SECTION_PATTERNS",
    "_build_targeted_web_query",
    "build_targeted_web_query",
    "extract_parameters_from_query",
    "find_all_matching_brands",
    "find_matching_brand",
    "get_brand_patterns",
    "has_named_brand",
    "is_archive_wide_newspaper_query",
]
