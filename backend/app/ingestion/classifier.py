"""Article Type Classifier, Multi-Signal Taxonomy Classifier & Prominence Scorer.

Classifies articles into 8 standardized types:
- 'news'
- 'editorial'
- 'sidebar'
- 'advertisement'
- 'photo_caption'
- 'table_content'
- 'continuation'
- 'unknown'

Provides multi-signal probabilistic taxonomy scoring across 12 canonical domains:
Sports, Entertainment, Science & Environment, Technology, Business & Markets,
Economy & Policy, Politics, Health, Crime & Law, Opinion/Editorial,
World/International, Lifestyle.

Features:
- Headline (3.0x), Subheadline (2.0x), and Body (1.0x) weighted token scoring.
- Domain Context Anchor Dampening for metaphorical keyword collision disambiguation
  (e.g., "Bulls hit market for a six" -> Business & Markets, not Sports).
- Multi-topic secondary tagging for cross-domain stories.
- Physical layout section vs. semantic category decoupling.
- Strict preservation of editorial / op-ed article types.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.core.logging import get_logger
from app.core.metrics import (
    CATEGORY_CLASSIFICATION_DISAGREEMENTS_TOTAL,
    CATEGORY_CLASSIFICATION_LOW_CONFIDENCE_TOTAL,
    CATEGORY_CLASSIFICATIONS_TOTAL,
)
from app.ingestion.layout import AssembledArticle
from app.models.article import _ARTICLE_TYPES

logger = get_logger(__name__)

_NON_TOPICAL_SECTION_LABELS: frozenset[str] = frozenset({
    "front page",
    "frontpage",
    "front-page",
    "cover",
    "cover page",
    "page 1",
    "general",
})

_VALID_TYPES = set(_ARTICLE_TYPES)

_CONFIG_PATH = Path(__file__).resolve().parent.parent / "core" / "category_aliases.yaml"
_CATEGORY_ALIASES: dict[str, str] = {}
_CANONICAL_CATEGORIES: list[str] = [
    "Sports",
    "Entertainment",
    "Science & Environment",
    "Technology",
    "Business & Markets",
    "Economy & Policy",
    "Politics",
    "Health",
    "Crime & Law",
    "Opinion/Editorial",
    "World/International",
    "Lifestyle",
    "Local/Metro",
    "Other",
]
_CATEGORY_KEYWORDS: dict[str, list[str]] = {}
_DOMAIN_ANCHORS: dict[str, list[str]] = {}
_USER_QUERY_SYNONYMS: dict[str, str] = {}


def _load_taxonomy_config() -> None:
    global _CATEGORY_ALIASES, _CANONICAL_CATEGORIES, _CATEGORY_KEYWORDS, _DOMAIN_ANCHORS, _USER_QUERY_SYNONYMS
    if not _CONFIG_PATH.exists():
        return
    try:
        with _CONFIG_PATH.open("r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
            _CATEGORY_ALIASES = {
                k.lower().strip(): v for k, v in cfg.get("printed_section_aliases", {}).items()
            }
            if "canonical_categories" in cfg:
                _CANONICAL_CATEGORIES = cfg["canonical_categories"]
            _CATEGORY_KEYWORDS = cfg.get("category_keywords", {})
            _DOMAIN_ANCHORS = cfg.get("domain_anchors", {})
            _USER_QUERY_SYNONYMS = {
                k.lower().strip(): v for k, v in cfg.get("user_query_synonyms", {}).items()
            }
    except Exception as e:
        logger.warning("Failed to load category_aliases.yaml", extra={"error": str(e)})


_load_taxonomy_config()

EDITORIAL_KEYWORDS = re.compile(
    r"\b(?:editorial|opinion|commentary|op-ed|column|columnist|"
    r"l\s*etters\s+to\s+the\s+e\s*ditor|e\s*ditor['’]s\s+take|2\s*nd\s+opinion|"
    r"perspective|viewpoint|our\s+view|my\s+view|their\s+view|quick\s+edit)\b",
    re.IGNORECASE,
)

HEADLINE_SECTION_KICKER_RE = re.compile(
    r"^(?:\[?(?:page|pg\.?)\s*\d+\]?\s+)?(sports?|global|world|international|nation|national|politics|business|economy|opinion|editorial|analysis|city|metro|tech|technology|techaide|law\s*(?:&|and)?\s*justice|crime|health|science)\b",
    re.IGNORECASE,
)

STRONG_ADVERTISEMENT_KEYWORDS = re.compile(
    r"\b(?:advertisement|advertorial|special\s+promotional\s+feature|sponsored\s+feature|"
    r"red\s+herring\s+prospectus|book\s+running\s+lead\s+manager|"
    r"public\s+notice|statutory\s+notice|tender\s+notice|corrigendum|"
    r"classifieds?|special\s+offer|call\s+now|toll\s+free)\b",
    re.IGNORECASE,
)

COMMERCIAL_OFFER_KEYWORDS = re.compile(
    r"\b(?:for\s+sale|auction\s+sale|discount\s+rates?|inquiries|book\s+now|limited\s+period\s+offer)\b",
    re.IGNORECASE,
)

JOURNALISTIC_DATELINE_RE = re.compile(
    r"^\s*[A-Z][A-Z\s,/.-]{2,30}\s*:\s+|\b(?:correspondent|bureau|reuters|pti|ani|bloomberg|press\s+trust)\b",
    re.IGNORECASE | re.MULTILINE,
)

TABLE_PATTERNS = re.compile(
    r"(?:\d+\.\d{2}|\b(?:high|low|close|volume|yield|prev|change|indices|stock|commodity)\b)",
    re.IGNORECASE,
)

SIDEBAR_KEYWORDS = re.compile(
    r"(?i)\b(?:sidebar|box\s+story|highlights|key\s+takeaways|at\s+a\s+glance|in\s+a\s+nutshell|quick\s+facts)\b"
)


@dataclass
class ClassificationResult:
    """Type classification, canonical category, and prominence assessment."""

    article_type: str
    prominence_score: float
    section: str | None = None
    category: str | None = None
    category_confidence: float = 0.85
    printed_section: str | None = None
    secondary_categories: list[tuple[str, float]] = field(default_factory=list)
    is_front_page: bool = False
    section_category_disagreement: bool = False
    is_low_confidence: bool = False


class ArticleClassifier:
    """Classifies article types, computes multi-signal taxonomy categories and prominence."""

    def __init__(
        self,
        low_confidence_threshold: float = 0.70,
        disagreement_min_score: float = 3.0,
    ) -> None:
        _load_taxonomy_config()
        self._low_confidence_threshold = low_confidence_threshold
        self._disagreement_min_score = disagreement_min_score
        self.stats: dict[str, int] = {
            "classified": 0,
            "disagreements": 0,
            "low_confidence": 0,
        }

    def get_classification_stats(self) -> dict[str, int]:
        """Return classification disagreement and low-confidence counters."""
        return dict(self.stats)

    def reset_classification_stats(self) -> None:
        """Reset cumulative classification counters on this instance."""
        self.stats = {"classified": 0, "disagreements": 0, "low_confidence": 0}

    @staticmethod
    def _canonical_to_section_label(canonical_category: str | None) -> str:
        """Convert a canonical category into a clean display section without using 'Front Page'."""
        if canonical_category in (
            "Sports",
            "Technology",
            "Entertainment",
            "Science & Environment",
            "Health",
            "Crime & Law",
            "Lifestyle",
            "Economy & Policy",
            "Local/Metro",
        ):
            return str(canonical_category)
        if canonical_category == "Business & Markets":
            return "Corporate & Industry"
        if canonical_category == "Opinion/Editorial":
            return "Opinion & Editorial"
        if canonical_category == "World/International":
            return "International"
        return "National"

    def map_section_to_category(self, section_text: str | None) -> tuple[str | None, float]:
        """Map printed section text to canonical category using alias table."""
        if not section_text or not section_text.strip():
            return None, 0.0
        from app.ingestion.layout.slugs import normalize_kerned_text

        norm_sec = normalize_kerned_text(section_text).replace("’", "'")
        sec_clean = re.sub(r"\s+", " ", norm_sec.strip().lower())
        sec_clean = re.sub(r"^\[?(?:page|pg\.?)\s*\d+\]?\s+", "", sec_clean).strip()
        if not sec_clean:
            return None, 0.0
        if sec_clean in _CATEGORY_ALIASES:
            return _CATEGORY_ALIASES[sec_clean], 0.95
        if sec_clean in ("2nd opinion", "second opinion", "letters to the editor", "letter to the editor", "editor's take", "editors take"):
            return "Opinion/Editorial", 0.95
        if sec_clean in ("nation", "national", "india"):
            return "Politics", 0.90
        if sec_clean in ("techaide", "tech aide"):
            return "Technology", 0.95
        if "law" in sec_clean and "justice" in sec_clean:
            return "Crime & Law", 0.95
        if sec_clean == "analysis":
            return "Opinion/Editorial", 0.90
        # Substring search in alias keys
        for alias_key, canon in _CATEGORY_ALIASES.items():
            if len(alias_key) >= 4 and (alias_key in sec_clean or sec_clean in alias_key):
                return canon, 0.90
        return None, 0.0

    def _score_content_categories(
        self,
        headline: str,
        subheadline: str | None = None,
        body: str = "",
    ) -> dict[str, float]:
        """Compute raw domain scores from headline, subheadline, and body signals (excluding printed section boost)."""
        hl = (headline or "").lower()
        sub = (subheadline or "").lower()
        b_sample = (body or "")[:1500].lower()

        # Token bags with weights: Headline 3.0x, Subheadline 2.0x, Body 1.0x
        category_scores: dict[str, float] = {cat: 0.0 for cat in _CANONICAL_CATEGORIES}

        # 0. Explicit Headline Section Kicker (e.g., "SPORTS Atiqa Mir...", "PAGE 8 GLOBAL ...", "PAGE 5 NATION ...")
        kicker_match = HEADLINE_SECTION_KICKER_RE.match((headline or "").strip())
        if kicker_match:
            kicker_cat, _ = self.map_section_to_category(kicker_match.group(1))
            if kicker_cat and kicker_cat in category_scores:
                category_scores[kicker_cat] += 8.0

        # 1. Match Keywords per category
        for cat, kw_list in _CATEGORY_KEYWORDS.items():
            cat_score = 0.0
            for kw in kw_list:
                kw_lower = kw.lower()
                pattern = r"\b" + re.escape(kw_lower) + r"\b"
                if re.search(pattern, hl):
                    cat_score += 3.0
                if sub and re.search(pattern, sub):
                    cat_score += 2.0
                if b_sample and re.search(pattern, b_sample):
                    cat_score += 1.0

            category_scores[cat] = category_scores.get(cat, 0.0) + cat_score

        # Supplemental high-signal domain terms (motorsport/karting & international geopolitics)
        if re.search(r"\b(?:fia|karting|motorsport|c['’]ship|test\s+squad|south\s+africa\s+tests)\b", f"{hl}\n{sub}\n{b_sample}"):
            category_scores["Sports"] = category_scores.get("Sports", 0.0) + 4.5
        has_world_anchors = bool(
            re.search(
                r"\b(?:gaza|israel|netanyahu|iran|amsterdam|dutch|saudi|hajj|ukraine|russia|un\s+summit|ceasefire|migrant|turkiye|crete|athens|krakow|poland|bangladesh)\b",
                f"{hl}\n{sub}",
            )
        )
        if has_world_anchors:
            category_scores["World/International"] = category_scores.get("World/International", 0.0) + 5.0

        # 2. Metaphorical Keyword Collision Disambiguation & Anchor Dampening
        biz_anchors = _DOMAIN_ANCHORS.get("business_anchors", [])
        pol_anchors = _DOMAIN_ANCHORS.get("politics_anchors", [])
        sports_anchors = _DOMAIN_ANCHORS.get("sports_anchors", [])

        hl_sub = f"{hl}\n{sub}"
        biz_hl = any(re.search(r"\b" + re.escape(a) + r"\b", hl_sub) for a in biz_anchors)
        biz_body_hits = sum(1 for a in biz_anchors if re.search(r"\b" + re.escape(a) + r"\b", b_sample))
        has_biz_anchors = biz_hl or biz_body_hits >= 2

        pol_hl = any(re.search(r"\b" + re.escape(a) + r"\b", hl_sub) for a in pol_anchors)
        pol_body_hits = sum(1 for a in pol_anchors if re.search(r"\b" + re.escape(a) + r"\b", b_sample))
        has_pol_anchors = (pol_hl or pol_body_hits >= 2) and not has_world_anchors

        has_sports_anchors = (
            any(re.search(r"\b" + re.escape(a) + r"\b", f"{hl}\n{sub}\n{b_sample}") for a in sports_anchors)
            or category_scores.get("Sports", 0.0) >= 4.0
        )

        if (has_biz_anchors or has_pol_anchors) and not has_sports_anchors:
            category_scores["Sports"] = category_scores.get("Sports", 0.0) * 0.15
            if not has_world_anchors:
                category_scores["World/International"] = category_scores.get("World/International", 0.0) * 0.25

        if has_biz_anchors:
            category_scores["Business & Markets"] = category_scores.get("Business & Markets", 0.0) + (4.0 if biz_hl else 2.0)

        if has_pol_anchors:
            category_scores["Politics"] = category_scores.get("Politics", 0.0) + (4.0 if pol_hl else 2.0)

        return category_scores

    def infer_category_from_content(
        self,
        headline: str,
        subheadline: str | None = None,
        body: str = "",
        printed_section: str | None = None,
    ) -> tuple[str, float, list[tuple[str, float]]]:
        """Multi-signal probabilistic category classification across 12 newsroom domains.

        Returns:
            (primary_category, confidence_score, secondary_categories_list)
        """
        hl = (headline or "").lower()
        sub = (subheadline or "").lower()
        b_sample = (body or "")[:1500].lower()

        category_scores = self._score_content_categories(
            headline=headline,
            subheadline=subheadline,
            body=body,
        )

        # 3. Printed Section Boost
        if printed_section:
            mapped_cat, _mapped_conf = self.map_section_to_category(printed_section)
            if mapped_cat and mapped_cat in category_scores:
                category_scores[mapped_cat] += 6.0

        # Sort categories by score
        sorted_cats = sorted(category_scores.items(), key=lambda x: x[1], reverse=True)
        top_cat, top_score = sorted_cats[0]

        if top_score <= 0.0:
            # Fallback based on generic content cues without blindly forcing Politics
            combined = f"{hl}\n{sub}\n{b_sample}"
            if any(k in combined for k in ("market", "crore", "rupee", "bank", "fund", "shares", "company", "firm", "sector", "industry")):
                top_cat, top_score = "Business & Markets", 2.0
            elif any(k in combined for k in ("minister", "government", "parliament", "assembly", "cabinet", "election", "state")):
                top_cat, top_score = "Politics", 2.0
            elif any(k in combined for k in ("police", "court", "judge", "arrest", "bail", "accused", "verdict")):
                top_cat, top_score = "Crime & Law", 2.0
            elif any(k in combined for k in ("city", "civic", "municipal", "metro", "traffic", "water", "resident")):
                top_cat, top_score = "Local/Metro", 1.5
            else:
                top_cat, top_score = "Local/Metro", 1.0

        # Compute confidence (bounded 0.60 to 0.98)
        confidence = min(0.98, max(0.60, round(0.60 + (top_score / 15.0) * 0.38, 2)))

        # Find secondary categories (score >= 3.0 and within 60% of top score)
        secondary: list[tuple[str, float]] = []
        for cat, sc in sorted_cats[1:]:
            if sc >= 3.0 and sc >= (top_score * 0.40):
                norm_conf = min(0.90, max(0.50, round(0.50 + (sc / 15.0) * 0.40, 2)))
                secondary.append((cat, norm_conf))

        return top_cat, confidence, secondary

    def classify_and_score(
        self,
        article: AssembledArticle,
        total_issue_pages: int = 1,
        vlm_section: str | None = None,
        vlm_article_type: str | None = None,
        vlm_prominence: str | None = None,
        printed_section: str | None = None,
    ) -> ClassificationResult:
        """Classify article type, canonical category, secondary topics, and compute prominence."""
        headline = (article.headline or "").strip()
        subheadline = (article.subheadline or "").strip()
        body = (article.full_text or "").strip()
        combined_text = f"{headline}\n{subheadline}\n{body}"

        # Resolve genuine printed section from assembler or argument
        active_printed_sec = printed_section or article.printed_section

        has_journalistic_signal = bool(
            article.byline_author
            or JOURNALISTIC_DATELINE_RE.search(body[:250])
            or article.word_count >= 180
        )
        is_explicit_ad = (
            headline.upper().startswith("[ADVERTISEMENT]")
            or headline.upper().startswith("[PUBLIC NOTICE]")
            or bool(STRONG_ADVERTISEMENT_KEYWORDS.search(combined_text[:400]))
            or (
                bool(COMMERCIAL_OFFER_KEYWORDS.search(combined_text[:400]))
                and not has_journalistic_signal
            )
        )

        # 1. Determine Article Type
        is_front_page = (article.primary_page_number == 1) or any(
            getattr(m, "page_number", None) == 1 for m in getattr(article, "pages_mapping", [])
        )
        clean_vlm_sec = (
            vlm_section.strip()
            if vlm_section and vlm_section.strip().lower() not in _NON_TOPICAL_SECTION_LABELS
            else None
        )
        printed_sec_cat, _ = self.map_section_to_category(active_printed_sec or clean_vlm_sec)
        section: str | None = None
        if is_explicit_ad:
            article_type = "advertisement"
            section = "Advertisements & Notices"
        elif vlm_article_type and vlm_article_type in _VALID_TYPES:
            article_type = vlm_article_type
            section = clean_vlm_sec or ("Opinion & Editorial" if article_type in ("editorial", "opinion") else None)
        elif EDITORIAL_KEYWORDS.search(headline) or (
            article.primary_page_number in (2, 4, 6)
            and EDITORIAL_KEYWORDS.search(combined_text[:300])
        ):
            article_type = "editorial"
            section = "Opinion & Editorial"
        elif len(TABLE_PATTERNS.findall(body)) > 15 and article.word_count < 400:
            article_type = "table_content"
            section = "Markets & Data"
        elif article.word_count < 40 and not headline:
            article_type = "photo_caption"
            section = "Life & Culture"
        elif (
            headline.upper().startswith("[SIDEBAR]")
            or headline.upper().startswith("[BOX]")
            or SIDEBAR_KEYWORDS.search(headline)
        ):
            article_type = "sidebar"
            section = clean_vlm_sec
        elif printed_sec_cat == "Opinion/Editorial":
            article_type = "editorial"
            section = "Opinion & Editorial"
        elif headline.upper().startswith("[SHORTS]"):
            article_type = "news"
            section = "News Briefs"
        else:
            article_type = "news"
            sub_lower = subheadline.lower()
            editorial_kws = ("our view", "my view", "their view", "column", "curator", "quick edit")
            if any(k in sub_lower for k in editorial_kws):
                article_type = "editorial"
                section = "Opinion & Editorial"
            elif any(k in sub_lower for k in ("mark to market", "plain facts")):
                section = "Markets & Data"
            elif "deals, tech & startups" in sub_lower:
                section = "Deals, Tech & Startups"
            else:
                section = None

        # 2. Determine Canonical Newsroom Category & Secondary Topics
        canonical_category: str | None = None
        category_conf = 0.85
        secondary_cats: list[tuple[str, float]] = []

        if article_type in ("advertisement", "photo_caption") and article.word_count < 40:
            canonical_category = None
            category_conf = 1.0
        else:
            top_cat, conf, secondary = self.infer_category_from_content(
                headline=headline,
                subheadline=subheadline,
                body=body,
                printed_section=active_printed_sec,
            )
            if article_type == "editorial":
                if top_cat != "Opinion/Editorial":
                    secondary = [(top_cat, conf)] + [s for s in secondary if s[0] != "Opinion/Editorial"]
                canonical_category = "Opinion/Editorial"
                category_conf = max(conf, 0.90)
                secondary_cats = secondary
            else:
                canonical_category = top_cat
                category_conf = conf
                secondary_cats = secondary

        # 3. Harmonize Physical Section with Semantic Category (never overwrite with "Front Page")
        if not section or section.strip().lower() in _NON_TOPICAL_SECTION_LABELS:
            resolved_psec: str | None = None
            if active_printed_sec and active_printed_sec.strip().lower() not in _NON_TOPICAL_SECTION_LABELS:
                psec_canon, _ = self.map_section_to_category(active_printed_sec)
                resolved_psec = psec_canon or active_printed_sec.strip()
            section = resolved_psec or clean_vlm_sec or self._canonical_to_section_label(canonical_category)

        # 3b. Detect Section/Category Disagreements and Low-Confidence Classifications
        section_category_disagreement = False
        if canonical_category is not None and active_printed_sec and article_type != "advertisement":
            psec_cat, _ = self.map_section_to_category(active_printed_sec)
            if psec_cat and psec_cat != "Other":
                content_scores = self._score_content_categories(
                    headline=headline,
                    subheadline=subheadline,
                    body=body,
                )
                content_top_cat, content_top_score = max(content_scores.items(), key=lambda x: x[1])
                disagree_from_content = (
                    content_top_score >= self._disagreement_min_score
                    and content_top_cat != psec_cat
                    and not (article_type == "editorial" and content_top_cat == canonical_category)
                )
                disagree_from_final = (
                    canonical_category != psec_cat
                    and not (article_type == "editorial" and canonical_category == "Opinion/Editorial")
                )
                if disagree_from_content or disagree_from_final:
                    section_category_disagreement = True
                    self.stats["disagreements"] += 1
                    CATEGORY_CLASSIFICATION_DISAGREEMENTS_TOTAL.inc()
                    logger.warning(
                        "Section/category disagreement detected during classification",
                        extra={
                            "headline": headline[:120],
                            "printed_section": active_printed_sec,
                            "printed_category": psec_cat,
                            "content_top_category": content_top_cat,
                            "content_top_score": content_top_score,
                            "canonical_category": canonical_category,
                        },
                    )

        is_low_confidence = False
        if canonical_category is not None and category_conf < self._low_confidence_threshold:
            is_low_confidence = True
            self.stats["low_confidence"] += 1
            CATEGORY_CLASSIFICATION_LOW_CONFIDENCE_TOTAL.inc()
            logger.warning(
                "Low-confidence category classification detected",
                extra={
                    "headline": headline[:120],
                    "category": canonical_category,
                    "confidence": category_conf,
                    "threshold": self._low_confidence_threshold,
                },
            )

        self.stats["classified"] += 1
        CATEGORY_CLASSIFICATIONS_TOTAL.inc()

        # 4. Compute Prominence Score (0.05 to 1.0)
        tier_map = {"lead": 0.90, "major": 0.70, "standard": 0.50, "minor": 0.30, "filler": 0.15}
        if vlm_prominence and vlm_prominence in tier_map:
            prominence_score = tier_map[vlm_prominence]
        else:
            if article.primary_page_number == 1:
                page_score = 0.50
            elif article.primary_page_number in (2, 3):
                page_score = 0.30
            else:
                page_score = 0.15

            wc = article.word_count
            if wc > 800:
                wc_score = 0.25
            elif wc > 400:
                wc_score = 0.20
            elif wc > 200:
                wc_score = 0.15
            elif wc > 80:
                wc_score = 0.10
            else:
                wc_score = 0.05

            span_score = 0.05 * len(article.pages_mapping)
            headline_score = 0.15 if len(headline) > 30 else 0.05
            headline_factor = min(0.25, headline_score + span_score)

            raw_prominence = page_score + wc_score + headline_factor
            if article_type in ("advertisement", "photo_caption"):
                raw_prominence *= 0.40
            elif article_type in ("sidebar", "table_content", "table_data"):
                raw_prominence *= 0.70

            prominence_score = round(max(0.05, min(1.0, raw_prominence)), 2)

        return ClassificationResult(
            article_type=article_type,
            prominence_score=prominence_score,
            section=section,
            category=canonical_category,
            category_confidence=category_conf,
            printed_section=active_printed_sec,
            secondary_categories=secondary_cats,
            is_front_page=is_front_page,
            section_category_disagreement=section_category_disagreement,
            is_low_confidence=is_low_confidence,
        )
