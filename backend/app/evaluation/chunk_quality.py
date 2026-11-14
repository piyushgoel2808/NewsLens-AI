"""Chunk quality evaluation gate and diagnostics.

Protects: REQ-C1, REQ-E1, REQ-J7.
Evaluates chunking output prior to or after indexing against:
- Min/max word counts (stubs < 20 words, oversized > 800 words)
- Sentence boundary integrity (mid-sentence start/end)
- Near-duplicate detection via Jaccard token similarity (> 0.85)
- OCR noise scoring (garbled Unicode, unprintable chars, consonant clusters)
- Aggregated quality metrics and automated needs_review gate trigger.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Common lowercase conjunctions / relatives that indicate mid-sentence start
_MID_SENTENCE_STARTS = frozenset({
    "and", "but", "or", "so", "because", "although", "which", "whose", "whom",
    "that", "wherever", "whereas", "therefore", "subsequently", "meanwhile",
})

# Terminal punctuation characters
_TERMINAL_PUNCTUATION = (".", "!", "?", "”", '"', "’", "'", "|")


@dataclass
class ChunkQualityReport:
    """Detailed quality report for an individual chunk."""

    chunk_id: Any | None = None
    article_id: int | None = None
    page_number: int | None = None
    word_count: int = 0
    is_stub: bool = False
    is_oversized: bool = False
    starts_mid_sentence: bool = False
    ends_mid_sentence: bool = False
    sentence_boundary_valid: bool = True
    duplicate_of_chunk_id: Any | None = None
    jaccard_max_sim: float = 0.0
    ocr_noise_score: float = 0.0
    quality_score: float = 1.0
    status: str = "pass"  # "pass", "warn", "reject"
    issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AggregateQualityReport:
    """Aggregate quality evaluation across an issue or broadsheet page."""

    issue_id: int | None = None
    total_chunks: int = 0
    passed_count: int = 0
    warn_count: int = 0
    reject_count: int = 0
    stub_count: int = 0
    oversized_count: int = 0
    duplicate_count: int = 0
    avg_ocr_noise: float = 0.0
    overall_quality_score: float = 1.0
    needs_review: bool = False
    chunk_reports: list[ChunkQualityReport] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        res = asdict(self)
        res["chunk_reports"] = [r.to_dict() if hasattr(r, "to_dict") else r for r in self.chunk_reports]
        return res


class ChunkQualityGate:
    """Config-driven evaluator for text chunk quality and boundary integrity."""

    def __init__(
        self,
        settings: Settings | None = None,
        min_words: int | None = None,
        max_words: int | None = None,
        jaccard_threshold: float | None = None,
        ocr_noise_threshold: float | None = None,
        review_threshold: float | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self.min_words = min_words if min_words is not None else getattr(cfg, "chunk_quality_min_words", 20)
        self.max_words = max_words if max_words is not None else getattr(cfg, "chunk_quality_max_words", 800)
        self.jaccard_threshold = (
            jaccard_threshold
            if jaccard_threshold is not None
            else getattr(cfg, "chunk_quality_jaccard_threshold", 0.85)
        )
        self.ocr_noise_threshold = (
            ocr_noise_threshold
            if ocr_noise_threshold is not None
            else getattr(cfg, "chunk_quality_ocr_noise_threshold", 0.25)
        )
        self.review_threshold = (
            review_threshold
            if review_threshold is not None
            else getattr(cfg, "chunk_quality_review_threshold", 0.60)
        )

    @staticmethod
    def compute_ocr_noise(text: str) -> float:
        """Calculate OCR noise ratio based on broken tokens, excessive consonants, and invalid chars."""
        if not text or not text.strip():
            return 1.0

        clean_text = text.strip()
        total_len = len(clean_text)

        # 1. Replacement or unprintable control characters
        replacement_count = clean_text.count("\ufffd") + clean_text.count("\x00")
        control_chars = sum(
            1 for c in clean_text if unicodedata.category(c).startswith("C") and c not in ("\n", "\t", "\r")
        )

        # 2. Non-standard symbol count (unusual unprintable or noise symbols)
        symbol_count = sum(
            1
            for c in clean_text
            if not c.isalnum() and not c.isspace() and c not in ".,!?;:'\"-–—()[]/\\%@#&*+=$₹€£|"
        )

        char_noise = (replacement_count * 5.0 + control_chars * 3.0 + symbol_count * 0.2) / max(total_len, 1)

        # 3. Word token checks: excessive consonant runs (> 5 consecutive consonants) or digit/letter interleaving
        words = clean_text.split()
        if not words:
            return 1.0

        noisy_words = 0
        for w in words:
            w_strip = re.sub(r"[^\w]", "", w)
            if not w_strip:
                continue
            # Long consonant run
            if re.search(r"[bcdfghjklmnpqrstvwxyzBCDFGHJKLMNPQRSTVWXYZ]{6,}", w_strip):
                noisy_words += 1
            # Interleaved digits and letters (e.g. g0v3rnm3nt, pr0j3ct)
            elif re.search(r"[a-zA-Z]\d+[a-zA-Z]|\d+[a-zA-Z]+\d+", w_strip):
                noisy_words += 1

        word_noise = noisy_words / max(len(words), 1)
        composite_noise = min(1.0, max(0.0, char_noise * 0.5 + word_noise * 0.5))
        return round(composite_noise, 4)

    @staticmethod
    def check_sentence_boundaries(text: str) -> tuple[bool, bool]:
        """Detect whether chunk starts or ends mid-sentence.

        Returns: (starts_mid_sentence, ends_mid_sentence)
        """
        trimmed = text.strip()
        if not trimmed:
            return False, False

        # Check start
        starts_mid = False
        first_token = trimmed.split()[0].rstrip(",:;)")
        first_char = trimmed[0]

        if first_char.islower():
            starts_mid = True
        elif first_token.lower() in _MID_SENTENCE_STARTS and first_char.islower():
            starts_mid = True
        elif first_char in (",", ";", ":", ")", "]", "}", ">"):
            starts_mid = True

        # Check end
        ends_mid = False
        last_char = trimmed[-1]
        if last_char not in _TERMINAL_PUNCTUATION:
            ends_mid = True

        return starts_mid, ends_mid

    def evaluate_chunk(
        self,
        text: str,
        chunk_id: Any | None = None,
        article_id: int | None = None,
        page_number: int | None = None,
    ) -> ChunkQualityReport:
        """Evaluate a single chunk in isolation (without cross-chunk duplicates)."""
        words = text.split()
        word_count = len(words)
        is_stub = word_count < self.min_words
        is_oversized = word_count > self.max_words

        starts_mid, ends_mid = self.check_sentence_boundaries(text)
        boundary_valid = not (starts_mid or ends_mid)
        ocr_noise = self.compute_ocr_noise(text)

        issues: list[str] = []
        penalties = 0.0

        if is_stub:
            issues.append(f"Stub chunk: {word_count} words < {self.min_words} min")
            penalties += 0.35
        if is_oversized:
            issues.append(f"Oversized chunk: {word_count} words > {self.max_words} max")
            penalties += 0.25
        if starts_mid:
            issues.append("Chunk starts mid-sentence")
            penalties += 0.10
        if ends_mid:
            issues.append("Chunk ends mid-sentence")
            penalties += 0.10
        if ocr_noise >= self.ocr_noise_threshold:
            issues.append(f"High OCR noise score: {ocr_noise:.2f} >= {self.ocr_noise_threshold:.2f}")
            penalties += min(0.60, ocr_noise * 1.2)

        quality_score = max(0.0, round(1.0 - penalties, 4))

        if quality_score < 0.45 or ocr_noise >= 0.50:
            status = "reject"
        elif quality_score < 0.75 or is_stub or is_oversized or not boundary_valid:
            status = "warn"
        else:
            status = "pass"

        return ChunkQualityReport(
            chunk_id=chunk_id,
            article_id=article_id,
            page_number=page_number,
            word_count=word_count,
            is_stub=is_stub,
            is_oversized=is_oversized,
            starts_mid_sentence=starts_mid,
            ends_mid_sentence=ends_mid,
            sentence_boundary_valid=boundary_valid,
            ocr_noise_score=ocr_noise,
            quality_score=quality_score,
            status=status,
            issues=issues,
        )

    def evaluate_chunks(
        self,
        chunks: Sequence[dict[str, Any] | Any],
    ) -> list[ChunkQualityReport]:
        """Evaluate a collection of chunks with pairwise Jaccard duplicate detection."""
        parsed_chunks: list[tuple[Any, str, int | None, int | None]] = []
        for idx, item in enumerate(chunks):
            if isinstance(item, dict):
                c_id = item.get("id", item.get("chunk_id", idx))
                c_text = item.get("text", item.get("chunk_text", ""))
                c_art = item.get("article_id")
                c_page = item.get("page_number")
            else:
                c_id = getattr(item, "id", getattr(item, "chunk_id", idx))
                c_text = getattr(item, "text", getattr(item, "chunk_text", ""))
                c_art = getattr(item, "article_id", None)
                c_page = getattr(item, "page_number", None)
            parsed_chunks.append((c_id, str(c_text), c_art, c_page))

        # 1. Base evaluation per chunk
        reports: list[ChunkQualityReport] = [
            self.evaluate_chunk(text=txt, chunk_id=cid, article_id=art, page_number=page)
            for cid, txt, art, page in parsed_chunks
        ]

        # 2. Tokenize for duplicate detection
        token_sets: list[set[str]] = [
            set(re.findall(r"\b[a-zA-Z0-9]{3,}\b", txt.lower()))
            for _, txt, _, _ in parsed_chunks
        ]

        for i in range(len(reports)):
            s_i = token_sets[i]
            if not s_i:
                continue
            for j in range(i):
                s_j = token_sets[j]
                if not s_j:
                    continue
                intersection = len(s_i & s_j)
                union = len(s_i | s_j)
                if union == 0:
                    continue
                sim = intersection / union
                if sim > reports[i].jaccard_max_sim:
                    reports[i].jaccard_max_sim = round(sim, 4)

                if sim >= self.jaccard_threshold and reports[i].duplicate_of_chunk_id is None:
                    reports[i].duplicate_of_chunk_id = reports[j].chunk_id
                    reports[i].issues.append(
                        f"Duplicate chunk: Jaccard similarity {sim:.2f} >= {self.jaccard_threshold:.2f} with chunk {reports[j].chunk_id}"
                    )
                    reports[i].quality_score = max(0.0, round(reports[i].quality_score - 0.50, 4))
                    reports[i].status = "reject"

        return reports

    def evaluate_collection(
        self,
        chunks: Sequence[dict[str, Any] | Any],
        issue_id: int | None = None,
    ) -> AggregateQualityReport:
        """Produce aggregate quality metrics and review recommendations across chunks."""
        reports = self.evaluate_chunks(chunks)
        total = len(reports)
        if total == 0:
            return AggregateQualityReport(
                issue_id=issue_id,
                total_chunks=0,
                passed_count=0,
                warn_count=0,
                reject_count=0,
                overall_quality_score=1.0,
                needs_review=False,
                chunk_reports=[],
            )

        passed = sum(1 for r in reports if r.status == "pass")
        warn = sum(1 for r in reports if r.status == "warn")
        reject = sum(1 for r in reports if r.status == "reject")
        stubs = sum(1 for r in reports if r.is_stub)
        oversized = sum(1 for r in reports if r.is_oversized)
        duplicates = sum(1 for r in reports if r.duplicate_of_chunk_id is not None)

        avg_noise = round(sum(r.ocr_noise_score for r in reports) / total, 4)
        avg_score = round(sum(r.quality_score for r in reports) / total, 4)
        needs_review = avg_score < self.review_threshold or (reject / total) > 0.15

        return AggregateQualityReport(
            issue_id=issue_id,
            total_chunks=total,
            passed_count=passed,
            warn_count=warn,
            reject_count=reject,
            stub_count=stubs,
            oversized_count=oversized,
            duplicate_count=duplicates,
            avg_ocr_noise=avg_noise,
            overall_quality_score=avg_score,
            needs_review=needs_review,
            chunk_reports=reports,
        )


def evaluate_chunk_quality(
    text: str,
    chunk_id: Any | None = None,
    article_id: int | None = None,
    page_number: int | None = None,
    gate: ChunkQualityGate | None = None,
) -> ChunkQualityReport:
    """Convenience helper to evaluate a single chunk."""
    g = gate or ChunkQualityGate()
    return g.evaluate_chunk(text=text, chunk_id=chunk_id, article_id=article_id, page_number=page_number)


def evaluate_chunks_collection(
    chunks: Sequence[dict[str, Any] | Any],
    issue_id: int | None = None,
    gate: ChunkQualityGate | None = None,
) -> AggregateQualityReport:
    """Convenience helper to evaluate a collection of chunks."""
    g = gate or ChunkQualityGate()
    return g.evaluate_collection(chunks=chunks, issue_id=issue_id)
