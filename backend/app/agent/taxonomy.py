"""Centralized Domain Taxonomy and Classification Engine for NewsLens-AI."""

from __future__ import annotations

import re
from typing import Any

DOMAIN_TAXONOMY: dict[str, dict[str, Any]] = {
    "Economics & Finance": {
        "regex": r"\b(econom(?:y|ic|ics)?|financ(?:e|ial)?|business|markets?|trade|tax(?:es|ation)?|budget|fiscal|monetary|bank(?:s|ing)?|corporate|revenue|gdp|stocks?|shares?)\b",
        "stems": [
            "econom", "financ", "business", "market", "trade", "tax", "solar",
            "power", "seabed", "fund", "money", "bank", "stock", "rupee", "dollar",
            "gdp", "rbi", "corp", "profit",
        ],
        "metric_col": "Key Figures & Metrics",
        "negative_hl": [],
        "required_override": [],
    },
    "Health & Medicine": {
        "regex": r"\b(health|hospitals?|pharma(?:ceutical)?|medicines?|vaccines?|diseases?|doctors?)\b",
        "stems": [
            "health", "hospital", "pharma", "medicine", "doctor", "patient",
            "disease", "vaccin", "virus", "treatment", "care", "clinic", "surgery",
            "drug", "medical", "heart", "infect", "liver", "blood", "cancer",
            "illness", "symptom", "organ", "diet", "nutrition", "wellness", "therapy",
        ],
        "metric_col": "Key Findings & Medical Focus",
        "negative_hl": [],
        "required_override": [],
    },
    "Sports": {
        "regex": r"\b(sports?|cricket|football|tennis|olympics?|tournaments?|match(?:es)?|boxing)\b",
        "stems": [
            "sport", "cricket", "football", "tennis", "olympic", "tournament",
            "match", "boxing", "player", "game",
        ],
        "metric_col": "Key Match Results & Scores",
        "negative_hl": [],
        "required_override": [],
    },
    "Politics & Governance": {
        "regex": r"\b(politic(?:s|al)?|elections?|parliament|assembly|ministers?|cabinet|governance|policy|bills?)\b",
        "stems": [
            "politic", "election", "parliament", "assembly", "minister", "cabinet",
            "governance", "policy", "bill", "party", "vote",
        ],
        "metric_col": "Key Policy Decisions & Statements",
        "negative_hl": [],
        "required_override": [],
    },
    "Crime & Law": {
        "regex": r"\b(crimes?|courts?|legal|law|police|arrest(?:s|ed)?|investigations?|verdicts?|bail)\b",
        "stems": [
            "crime", "court", "legal", "law", "police", "arrest", "investigation",
            "verdict", "bail", "judge", "jail",
        ],
        "metric_col": "Key Legal Proceedings & Verdicts",
        "negative_hl": [],
        "required_override": [],
    },
    "Technology & AI": {
        "regex": r"\b(tech|technology|ai|artificial\s+intelligence|cyber|software)\b",
        "stems": [
            "tech", "technology", "ai", "artificial intelligence", "cyber",
            "software", "digital", "chip",
        ],
        "metric_col": "Key Technical Innovations & Specs",
        "negative_hl": [],
        "required_override": [],
    },
    "World & Geopolitics": {
        "regex": r"\b(geopolitic(?:s|al)?|international|global(?:\s+south)?|brics|multipolar(?:ity)?|bipolar(?:ity)?|foreign\s+policy|diplomacy|diplomatic|treaty|\bun\b|united\s+nations|g7|g20|summit)\b",
        "stems": [
            "geopolitic", "international", "global", "brics", "multipolar", "bipolar",
            "foreign policy", "diplomacy", "diplomatic", "treaty", "united nations",
            "g7", "g20", "summit", "world", "bilateral", "sanctions",
        ],
        "metric_col": "Key Geopolitical Developments & Strategic Takeaways",
        "negative_hl": [],
        "required_override": [],
    },
    "Science & Environment": {
        "regex": r"\b(science|environment(?:al)?|climate\s+change|emissions?|biodiversity|isro|nasa|space|satellites?|astronomy|ecology|wildlife|pollution)\b",
        "stems": [
            "science", "environment", "climate", "emission", "biodiversity", "isro",
            "nasa", "space", "satellite", "lunar", "solar", "orbit", "ecology",
            "wildlife", "forest", "pollution", "warming",
        ],
        "metric_col": "Key Scientific & Environmental Findings",
        "negative_hl": [],
        "required_override": [],
    },
    "Entertainment": {
        "regex": r"\b(entertainment|cinema|movies?|films?|bollywood|hollywood|box\s+office|theatre|music|concerts?|celebrity|ott)\b",
        "stems": [
            "entertainment", "cinema", "movie", "film", "bollywood", "hollywood",
            "box office", "actor", "director", "music", "concert", "ott", "series",
        ],
        "metric_col": "Key Cultural & Box Office Highlights",
        "negative_hl": [],
        "required_override": [],
    },
    "Opinion/Editorial": {
        "regex": r"\b(opinion|editorials?|op-ed|columns?|columnists?|commentary|viewpoints?|letters\s+to\s+the\s+editor)\b",
        "stems": [
            "opinion", "editorial", "op-ed", "column", "commentary", "viewpoint",
            "perspective", "our view", "my view",
        ],
        "metric_col": "Core Editorial Arguments & Positions",
        "negative_hl": [],
        "required_override": [],
    },
}


def detect_domain_from_query(query: str, evidence_items: list[dict[str, Any]] | None = None) -> str | None:
    """Detect specific single domain/sector from user query without false-positive lock-in on general overviews."""
    if not query:
        return None
    q_lower = query.lower()

    # Do not lock onto a single domain if the user is asking for a general issue/page/edition summary
    is_general_edition_overview = bool(
        re.search(
            r"\b(?:all\s+(?:stories|articles|news|sections)|top\s+(?:stories|news|headlines)|"
            r"main\s+(?:stories|news|headlines)|summarize\s+(?:the\s+)?(?:issue|edition|newspaper|front\s+page|page)|"
            r"what\s+is\s+on\s+(?:the\s+)?(?:front\s+page|page\s+\d+))\b",
            q_lower,
        )
    )
    if is_general_edition_overview:
        return None

    matched_domains = [
        domain for domain, spec in DOMAIN_TAXONOMY.items()
        if re.search(spec["regex"], q_lower)
    ]
    if len(matched_domains) == 1:
        return matched_domains[0]
    if len(matched_domains) > 1:
        # Multi-domain query (e.g., "compare business and politics news"): do not filter out one of them
        return None

    # Only fall back to evidence items if an explicit CATEGORY_FILTER was applied on the manifest
    if evidence_items:
        for item in evidence_items:
            snip = item.get("snippet", "") if isinstance(item, dict) else getattr(item, "snippet", "")
            m = re.search(r"CATEGORY[_\s]+FILTER:\s*([A-Za-z &/]+)", snip, re.IGNORECASE)
            if m:
                cat = m.group(1).strip()
                if any(w in cat.lower() for w in ["econom", "financ", "business", "market"]):
                    return "Economics & Finance"
                if cat in DOMAIN_TAXONOMY:
                    return cat
                for dom in DOMAIN_TAXONOMY:
                    if cat.lower() in dom.lower() or dom.lower() in cat.lower():
                        return dom
                return cat
    return None


def get_domain_terms(domain: str | None) -> list[str]:
    """Retrieve search token stems for a domain."""
    if not domain:
        return []
    spec = DOMAIN_TAXONOMY.get(domain)
    if spec:
        return list(spec["stems"])
    return [w.lower() for w in re.findall(r"\b\w{3,}\b", domain.lower()) if w.lower() not in {"and", "the", "for"}]


def is_domain_match(item: dict[str, Any], domain: str | None) -> bool:
    """Check if an evidence item strictly matches the target domain."""
    if not domain:
        return True
    spec = DOMAIN_TAXONOMY.get(domain)
    domain_terms = get_domain_terms(domain)

    text_corpus = (
        (item.get("headline") or "")
        + " "
        + (item.get("snippet") or "")
        + " "
        + (item.get("summary") or "")
        + " "
        + (item.get("section") or "")
    ).lower()
    hl = (item.get("headline") or "").lower()

    if spec:
        negative_patterns = spec.get("negative_hl", [])
        required_override = spec.get("required_override", [])
        if (
            negative_patterns
            and any(x in hl for x in negative_patterns)
            and (not required_override or not any(h in hl for h in required_override))
        ):
            return False

    return any(dt in text_corpus for dt in domain_terms)


def score_evidence_item(item: dict[str, Any] | Any, domain: str | None) -> int:
    """Score an evidence item for relevance budgeting under a target domain."""
    if isinstance(item, dict):
        headline = item.get("headline", "") or ""
        snippet = item.get("snippet", "") or ""
        summary = item.get("summary", "") or ""
        source_tool = item.get("source_tool", "") or ""
    else:
        headline = getattr(item, "headline", "") or ""
        snippet = getattr(item, "snippet", "") or ""
        summary = getattr(item, "summary", "") or ""
        source_tool = getattr(item, "source_tool", "") or ""
    t = (headline + " " + snippet + " " + summary).lower()
    hl = headline.lower()

    if source_tool in ("sql_analytics", "coverage_analysis") or "MANIFEST" in t or "RECONCILIATION" in t:
        return 100

    if domain:
        spec = DOMAIN_TAXONOMY.get(domain)
        if (
            spec
            and spec.get("negative_hl")
            and any(x in hl for x in spec["negative_hl"])
            and not any(h in hl for h in spec.get("required_override", []))
        ):
            return -50

        domain_terms = get_domain_terms(domain)
        if any(dt in t for dt in domain_terms):
            return 50

    return 0


__all__ = [
    "DOMAIN_TAXONOMY",
    "detect_domain_from_query",
    "get_domain_terms",
    "is_domain_match",
    "score_evidence_item",
]
