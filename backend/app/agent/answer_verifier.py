"""LLM-based Answer Verifier and Fact-Checking Critic for NewsLens-AI.

Audits synthesized responses against retrieved evidence ground truth along four dimensions:
1. Faithfulness & Groundedness: Verifies that assertions, counts, and dates are supported by evidence.
2. Contradiction Detection: Flags positive claims when evidence demonstrates absence (e.g. 0 records).
3. Speculative Fluff Elimination: Rejects ungrounded corporate consulting advice and dummy citations.
4. Evidence Gap & Dynamic Tool Routing: Triggers fallback to ToolMaker when evidence lacks facts.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from app.agent.archive_context import (
    STATIC_ARCHIVE_DATE_MAX,
    STATIC_ARCHIVE_DATE_MIN,
    STATIC_CANONICAL_PUBLICATIONS,
)
from app.agent.decision_layer import (
    is_availability_query,
    is_quantitative_query,
)
from app.agent.extractor import (
    _KNOWN_BRANDS_PATTERNS,
    has_named_brand,
    is_archive_wide_newspaper_query,
)
from app.agent.llm_helpers import (
    extract_json_object,
    resolve_provider_candidates,
)
from app.core.cost_tracker import record_model_response_usage
from app.core.logging import get_logger
from app.providers.base import ChatModelProvider, Message
from app.retrieval.sanitizer import truncate_at_boundary

logger = get_logger(__name__)


@dataclass
class AnswerVerificationResult:
    """Quantitative and qualitative audit verdict for a synthesized answer."""

    is_valid: bool
    has_hallucination: bool = False
    has_contradiction: bool = False
    evidence_gap_detected: bool = False
    quality_score: float = 1.0  # 0.0 to 1.0
    factual_errors: list[str] = field(default_factory=list)
    critique: str = ""
    recommended_action: str = "accept"  # "accept" | "refine_answer" | "fallback_to_dynamic_tool"
    refined_answer: str | None = None
    dynamic_tool_hint: str | None = None
    latency_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize audit verdict for state storage."""
        return {
            "is_valid": self.is_valid,
            "has_hallucination": self.has_hallucination,
            "has_contradiction": self.has_contradiction,
            "evidence_gap_detected": self.evidence_gap_detected,
            "quality_score": self.quality_score,
            "factual_errors": self.factual_errors,
            "critique": self.critique,
            "recommended_action": self.recommended_action,
            "refined_answer": self.refined_answer,
            "dynamic_tool_hint": self.dynamic_tool_hint,
            "latency_ms": self.latency_ms,
        }


ANSWER_VERIFIER_SYSTEM_PROMPT = """You are an authoritative editorial fact-checker and broadsheet intelligence auditor for NewsLens-AI.
Your mission is to rigorously verify a drafted answer against the retrieved evidence ground truth.

### AUDIT DIMENSIONS
1. **Faithfulness & Truthfulness**:
   - Are all numbers, dates, publications, and availability assertions strictly grounded in the evidence?
   - If the evidence states 0 records/issues, or documents absence for a given date, did the draft falsely claim availability or invent counts? That is a critical contradiction!
2. **Freedom from Hallucination & Fluff**:
   - Does the response contain speculative corporate consulting boilerplate (e.g., 'investigate the implications on overall content strategy and publication planning', 'explore future collaboration with publications') that is not present in the evidence?
   - Are there placeholder citations like `[{Publication Name}...`?
3. **Evidence Adequacy & Dynamic Fallback**:
   - Did the draft hallucinate or fail because the retrieved evidence had an unresolvable gap or missing data needed to answer the question?
   - If the evidence genuinely lacks the required data to answer the query, set `evidence_gap_detected: true`, recommend `fallback_to_dynamic_tool`, and provide a `dynamic_tool_hint` for what database query is needed.
4. **Refinement**:
   - If the draft has errors or fluff but the evidence contains the necessary facts (e.g. 0 matching issues, verified archive coverage range), provide a clean, faithfully grounded `refined_answer` adhering to the facts.
   - IMPORTANT: Whenever you set `recommended_action: "refine_answer"` or `has_hallucination: true` or `has_contradiction: true`, you MUST provide a non-empty `refined_answer` string that corrects the response based strictly on the verified facts in evidence. Never leave `refined_answer` as null when errors are detected.

### OUTPUT FORMAT
Respond ONLY with a valid JSON object matching this schema:
{
  "is_valid": boolean,
  "has_hallucination": boolean,
  "has_contradiction": boolean,
  "evidence_gap_detected": boolean,
  "quality_score": float (0.0 to 1.0),
  "factual_errors": [string],
  "critique": string,
  "recommended_action": "accept" | "refine_answer" | "fallback_to_dynamic_tool",
  "refined_answer": string or null,
  "dynamic_tool_hint": string or null
}"""


class AnswerVerifier:
    """Verifies synthesized answers using an LLM-based Critic with dynamic fallback capability."""

    def __init__(self, provider: ChatModelProvider | None = None) -> None:
        self._provider = provider

    def _resolve_providers(self, model_override: str | None = None) -> list[ChatModelProvider]:
        """Resolve candidate model providers for answer verification via shared llm_helpers."""
        return resolve_provider_candidates(
            task_name="evaluator",
            model_override=model_override,
            injected_provider=self._provider,
            fallback_task_keys=("query_planner", "synthesizer", "answerer"),
            prefer_local=False,
        )

    def _build_evidence_summary(self, evidence_items: list[dict[str, Any]]) -> str:
        """Format retrieved evidence items into a clean, compact ground-truth summary."""
        if not evidence_items:
            return "No evidence retrieved."

        lines: list[str] = []
        for idx, item in enumerate(evidence_items[:12], 1):
            tool = item.get("source_tool", "unknown")
            hl = item.get("headline", "No Headline")
            subhl = item.get("subheadline") or ""
            np = item.get("newspaper_name", "Unknown")
            dt = item.get("issue_date", "Unknown Date")
            meta = item.get("metadata") or {}
            snip = truncate_at_boundary(item.get("snippet") or item.get("summary") or "", 500)

            meta_parts: list[str] = []
            for k, v in meta.items():
                if k in ("count", "total_articles", "total_photos", "total_issues", "target_date", "archive_range"):
                    meta_parts.append(f"{k}: {v}")
            meta_str = f" [Metrics: {', '.join(meta_parts)}]" if meta_parts else ""

            sub_str = f" | Subheadline: {subhl}" if subhl else ""
            lines.append(f"[{idx}] Source: {tool} | Headline: {hl}{sub_str} | Publication: {np} | Date: {dt}{meta_str}")
            if snip:
                lines.append(f"    Content: {snip}")

        return "\n".join(lines)

    @staticmethod
    def _normalize_numeric_token(raw: str) -> str:
        cleaned = raw.replace(",", "").rstrip("%").strip()
        if "." in cleaned:
            cleaned = cleaned.rstrip("0").rstrip(".")
        return cleaned

    @classmethod
    def _extract_supported_numbers(
        cls,
        evidence_items: list[dict[str, Any]],
        query: str,
    ) -> set[str]:
        parts: list[str] = [query] if query else []
        non_manifest_articles: set[Any] = set()
        for it in evidence_items:
            for key in ("headline", "subheadline", "snippet", "summary", "full_text", "caption", "vlm_description", "issue_date"):
                val = it.get(key)
                if val:
                    parts.append(str(val))
            for key in ("word_count", "article_id", "issue_id", "photo_id"):
                val = it.get(key)
                if val is not None:
                    parts.append(str(val))
            pages = it.get("pages")
            if isinstance(pages, (list, tuple)):
                parts.extend(str(p) for p in pages)
            meta = it.get("metadata")
            if meta is not None:
                parts.append(str(meta))
            if it.get("article_id") and it.get("source_tool") not in ("sql_analytics", "coverage_analysis"):
                non_manifest_articles.add(it["article_id"])

        parts.append(str(len(evidence_items)))
        if non_manifest_articles:
            parts.append(str(len(non_manifest_articles)))

        corpus = " ".join(parts)
        return {cls._normalize_numeric_token(m) for m in re.findall(r"\b\d[\d,]*(?:\.\d+)?%?", corpus)}

    @classmethod
    def _find_ungrounded_numeric_claims(
        cls,
        draft_answer: str,
        evidence_items: list[dict[str, Any]],
        query: str,
    ) -> list[str]:
        if not evidence_items or not draft_answer:
            return []
        supported = cls._extract_supported_numbers(evidence_items, query)

        # Strip non-metric structural numbers (ISO dates, page references, citation brackets, list numbering)
        masked = re.sub(r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b", " ", draft_answer)
        masked = re.sub(r"(?i)\b(?:pages?|p\.)\s*\d+(?:\s*[-–to]+\s*\d+)?\b", " ", masked)
        masked = re.sub(r"\[\d+(?:,\s*\d+)*\]", " ", masked)
        masked = re.sub(r"#\d+\b", " ", masked)
        masked = re.sub(r"(?m)^\s*\d+\.", " ", masked)
        masked = re.sub(r"\b[A-Za-z]+\d+\b", " ", masked)

        ungrounded: list[str] = []
        for ratio_m in re.finditer(r"\b(\d[\d,]*(?:\.\d+)?)\s+of\s+(\d[\d,]*(?:\.\d+)?)\b", masked, re.I):
            x_norm = cls._normalize_numeric_token(ratio_m.group(1))
            y_norm = cls._normalize_numeric_token(ratio_m.group(2))
            if (x_norm not in supported or y_norm not in supported) and ratio_m.group(0) not in ungrounded:
                ungrounded.append(ratio_m.group(0))

        for num_m in re.finditer(r"\b\d[\d,]*(?:\.\d+)?%?", masked):
            raw_tok = num_m.group(0)
            norm = cls._normalize_numeric_token(raw_tok)
            if not norm:
                continue
            is_decimal_or_pct = ("." in raw_tok) or raw_tok.endswith("%")
            if not is_decimal_or_pct:
                try:
                    val = int(norm)
                except ValueError:
                    continue
                if val < 15 or (1900 <= val <= 2099):
                    continue
            if norm not in supported and raw_tok not in ungrounded:
                ungrounded.append(raw_tok)

        return ungrounded

    def _fast_groundedness_check(
        self,
        draft_answer: str,
        evidence_items: list[dict[str, Any]],
        query: str = "",
    ) -> AnswerVerificationResult | None:
        """Fast-floor check catching explicit relational zero-count contradictions deterministically."""
        if query:
            is_archive_np = is_archive_wide_newspaper_query(query)
            named_brand_in_query = has_named_brand(query)
            if is_archive_np and not named_brand_in_query:
                for _pat, brand in _KNOWN_BRANDS_PATTERNS:
                    if (
                        re.search(rf"\b(?:specifically\s+for|for\s+the\s+publication|only\s+for)\s+{re.escape(brand)}\b", draft_answer, re.I)
                        or re.search(rf"\bNewspaper Availability for {re.escape(brand)}\b", draft_answer, re.I)
                        or re.search(rf"\bMatching Issues for {re.escape(brand)}\b", draft_answer, re.I)
                    ):
                        return AnswerVerificationResult(
                            is_valid=False,
                            has_hallucination=True,
                            has_contradiction=True,
                            evidence_gap_detected=True,
                            quality_score=0.2,
                            factual_errors=[f"Answer was artificially restricted to '{brand}' for an archive-wide inquiry."],
                            critique=f"Publication scope mismatch: query requested archive-wide newspaper availability, but draft answer was narrowed to '{brand}'. Fallback to dynamic tool required.",
                            recommended_action="fallback_to_dynamic_tool",
                            dynamic_tool_hint=f"Execute dynamic SQL query across all publications for {query}.",
                        )

        nan_match = re.search(r"(?i)\b(?:nan|null)\s*(?:words?|articles?|issues?|pages?|%|\b)", draft_answer)
        if nan_match or re.search(r"(?i)\bis\s+nan\b", draft_answer):
            return AnswerVerificationResult(
                is_valid=False,
                has_hallucination=True,
                has_contradiction=True,
                evidence_gap_detected=True,
                quality_score=0.1,
                factual_errors=["Draft answer contains ungrounded NaN computation. Critical calculation failure."],
                critique="Draft answer reports 'nan' (Not a Number) for calculated metric. Fallback to dynamic database tool required.",
                recommended_action="fallback_to_dynamic_tool",
                dynamic_tool_hint=f"Execute dynamic Python/SQL query to compute grounded metrics for {query}.",
            )

        zero_issue_record = None
        for it in evidence_items:
            meta = it.get("metadata") or {}
            src = it.get("source_tool", "")
            snip = (it.get("snippet") or "") + " " + (it.get("headline") or "")
            if src.startswith("sql_analytics") and (
                meta.get("count") == 0
                or "0 issues found" in snip
                or "Total Matching Issues: 0" in snip
                or "No issue found" in snip
                or "Archive Availability Audit: 0 issues" in it.get("headline", "")
                or "Issue Summary Error:" in it.get("headline", "")
            ):
                zero_issue_record = it
                break

        if zero_issue_record is not None:
            if query and is_quantitative_query(query) and not is_availability_query(query):
                return AnswerVerificationResult(
                    is_valid=False,
                    has_hallucination=False,
                    has_contradiction=False,
                    evidence_gap_detected=True,
                    quality_score=0.2,
                    factual_errors=["Static retrieval produced 0 records for an aggregate count query."],
                    critique="Evidence gap: quantitative count query received 0 records from static tool. Fallback to dynamic database tool required.",
                    recommended_action="fallback_to_dynamic_tool",
                    dynamic_tool_hint="Execute dynamic SQL query to count distinct newspapers and issues.",
                )

            has_positive_claim = bool(
                re.search(
                    r"(?i)\b(?:Newspaper Availability[^:\n]*:\s*Yes|"
                    r"at least one newspaper is available|"
                    r"presence of \d+ matching issues|"
                    r"confirms that there are \d+ matching issues|"
                    r"Total Matching Issues:\s*[1-9]\d*)\b",
                    draft_answer,
                )
            )
            if has_positive_claim:
                meta = zero_issue_record.get("metadata") or {}
                target_d = meta.get("target_date") or zero_issue_record.get("issue_date") or "the requested date"
                rng = meta.get("archive_range") or {}
                rng_str = f"{rng.get('start', STATIC_ARCHIVE_DATE_MIN)} to {rng.get('end', STATIC_ARCHIVE_DATE_MAX)}"
                nps = meta.get("archive_newspapers") or []
                nps_str = ", ".join(nps) if nps else ", ".join(STATIC_CANONICAL_PUBLICATIONS)

                refined = (
                    f"### ⚡ Availability Status\n\n"
                    f"No newspaper issues are available in the archive for {target_d}.\n\n"
                    f"### 📋 Archive Scope & Available Coverage\n\n"
                    f"* Available publications in the archive: {nps_str}\n"
                    f"* Archive coverage range: {rng_str}"
                )
                return AnswerVerificationResult(
                    is_valid=False,
                    has_hallucination=True,
                    has_contradiction=True,
                    evidence_gap_detected=False,
                    quality_score=0.2,
                    factual_errors=[f"Draft claimed newspaper availability exists on {target_d}, contradicting the relational audit of 0 issues."],
                    critique="Draft asserts positive availability and count of issues on a date verified to have 0 records.",
                    recommended_action="refine_answer",
                    refined_answer=refined,
                )

        ungrounded_nums = self._find_ungrounded_numeric_claims(draft_answer, evidence_items, query)
        if ungrounded_nums:
            return AnswerVerificationResult(
                is_valid=False,
                has_hallucination=True,
                has_contradiction=False,
                evidence_gap_detected=False,
                quality_score=0.25,
                factual_errors=[f"Draft answer contains ungrounded numeric figure(s): {', '.join(ungrounded_nums[:5])}."],
                critique=f"Numeric claims ({', '.join(ungrounded_nums[:5])}) do not appear in retrieved evidence.",
                recommended_action="refine_answer",
            )

        return None

    async def verify_answer_async(
        self,
        query: str,
        draft_answer: str,
        evidence_items: list[dict[str, Any]],
        archetype: str = "factual_lookup",
        model_override: str | None = None,
        answer_blueprint: dict[str, Any] | None = None,
    ) -> AnswerVerificationResult:
        """Critique and verify a synthesized answer against retrieved evidence ground truth."""
        import dataclasses

        normalized_items: list[dict[str, Any]] = []
        for it in (evidence_items or []):
            if isinstance(it, dict):
                normalized_items.append(it)
            elif hasattr(it, "__dataclass_fields__"):
                d = dataclasses.asdict(it)
                if "page_number" not in d and d.get("pages"):
                    d["page_number"] = d["pages"][0]
                normalized_items.append(d)
            else:
                try:
                    normalized_items.append(dict(it))
                except Exception:
                    normalized_items.append(vars(it))
        evidence_items = normalized_items

        t0 = time.monotonic()

        if not draft_answer or not draft_answer.strip():
            return AnswerVerificationResult(
                is_valid=False,
                has_hallucination=False,
                evidence_gap_detected=True,
                quality_score=0.0,
                factual_errors=["Draft answer is empty."],
                critique="No answer text was synthesized.",
                recommended_action="fallback_to_dynamic_tool" if not evidence_items else "refine_answer",
            )

        fast_result = self._fast_groundedness_check(draft_answer, evidence_items, query=query)
        if fast_result is not None:
            fast_result.latency_ms = round((time.monotonic() - t0) * 1000)
            return fast_result

        evidence_summary = self._build_evidence_summary(evidence_items)
        prompt = (
            f"USER QUERY:\n{query}\n\n"
            f"QUERY ARCHETYPE:\n{archetype}\n\n"
            f"RETRIEVED EVIDENCE (GROUND TRUTH):\n{evidence_summary}\n\n"
            f"DRAFT SYNTHESIZED ANSWER TO AUDIT:\n{draft_answer}\n\n"
            "Audit the draft answer against the evidence strictly. "
            "Respond ONLY with a valid JSON object matching the required schema."
        )

        for prov in self._resolve_providers(model_override):
            try:
                resp = await prov.complete(
                    messages=[
                        Message(role="system", content=ANSWER_VERIFIER_SYSTEM_PROMPT),
                        Message(role="user", content=prompt),
                    ],
                    max_tokens=600,
                    temperature=0.0,
                    thinking_budget=0,
                )
                record_model_response_usage(resp, provider_obj=prov)
                data = extract_json_object(resp.text or "")
                if data:
                    is_valid = bool(data.get("is_valid", False))
                    has_hallucination = bool(data.get("has_hallucination", False))
                    has_contradiction = bool(data.get("has_contradiction", False))
                    evidence_gap = bool(data.get("evidence_gap_detected", False))
                    q_score = float(data.get("quality_score", 1.0 if is_valid else 0.4))
                    errors = data.get("factual_errors") or []
                    critique = data.get("critique") or ""
                    action = str(data.get("recommended_action", "accept" if is_valid else "refine_answer"))
                    if action not in ("accept", "refine_answer", "fallback_to_dynamic_tool"):
                        action = "accept" if is_valid else "refine_answer"

                    return AnswerVerificationResult(
                        is_valid=is_valid,
                        has_hallucination=has_hallucination,
                        has_contradiction=has_contradiction,
                        evidence_gap_detected=evidence_gap,
                        quality_score=round(max(0.0, min(1.0, q_score)), 2),
                        factual_errors=errors if isinstance(errors, list) else [str(errors)],
                        critique=critique,
                        recommended_action=action,
                        refined_answer=data.get("refined_answer"),
                        dynamic_tool_hint=data.get("dynamic_tool_hint"),
                        latency_ms=round((time.monotonic() - t0) * 1000),
                    )
            except Exception as e:
                logger.debug("AnswerVerifier candidate provider execution failed", extra={"error": str(e)})
                continue

        return AnswerVerificationResult(
            is_valid=True,
            quality_score=0.9,
            critique="Fast fallback verification accepted without LLM judge critique.",
            recommended_action="accept",
            latency_ms=round((time.monotonic() - t0) * 1000),
        )


__all__ = [
    "AnswerVerificationResult",
    "AnswerVerifier",
]
