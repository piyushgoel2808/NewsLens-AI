#!/usr/bin/env python3
"""Evaluate answer quality across live query runs in NewsLens-AI.

Audits synthesized answers against cited evidence:
- Checks factual claims against evidence text (supported, unsupported, missing citation)
- Scores answer vagueness (1=vague to 5=specific with exact stories, numbers, pages)
- Identifies worst 3 answers and diagnoses root cause (retrieval, evidence assembly, prompt, or model)
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
from typing import Any


def evaluate_query_quality(query_record: dict[str, Any]) -> dict[str, Any]:
    """Audit single query answer for factual support, citations, and vagueness."""
    q_slug = query_record.get("id", "")
    query_text = query_record.get("query", "")
    answer_text = query_record.get("answer", "") or ""
    citations = query_record.get("citations", []) or []
    evidence_items = query_record.get("evidence_items", []) or []

    # If query errored out
    if "error" in query_record and query_record["error"]:
        return {
            "id": q_slug,
            "query": query_text,
            "status": "error",
            "error": query_record["error"],
            "vagueness_score": 1,
            "supported_claims": 0,
            "unsupported_claims": 0,
            "missing_citations": 0,
            "root_cause": "runtime_error",
        }

    # Aggregate evidence text
    evidence_texts = [
        str(e.get("snippet_preview") or e.get("snippet") or e.get("text") or "").lower()
        for e in evidence_items
    ]
    combined_evidence = " ".join(evidence_texts)

    # Break answer into sentences / statements
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", answer_text) if len(s.strip()) > 15]

    supported_count = 0
    unsupported_count = 0
    missing_citation_count = 0

    has_citations = len(citations) > 0 or bool(re.search(r"\[.*?p\.\d+.*?\]|\[.*?Page\s*\d+.*?\]", answer_text, re.I))

    # Vagueness heuristics: check presence of specific entities, numbers, page numbers, quoted titles
    has_numbers = bool(re.search(r"\b\d+(?:\.\d+)?%?\b", answer_text))
    has_pages = bool(re.search(r"\bpage\s*\d+\b|\bp\.\s*\d+\b", answer_text, re.I))
    has_specific_titles = bool(re.search(r"\"[^\"]{6,}\"|‘[^’]{6,}’|'[^']{6,}'", answer_text)) or any(
        e.get("headline", "").lower() in answer_text.lower()
        for e in evidence_items
        if len(e.get("headline", "") or "") > 8
    )

    vagueness_score = 1
    if len(answer_text) > 80:
        vagueness_score = 2
    if has_pages or has_numbers:
        vagueness_score = 3
    if (has_pages and has_numbers) or has_specific_titles:
        vagueness_score = 4
    if has_pages and has_numbers and has_specific_titles and len(sentences) >= 3:
        vagueness_score = 5

    for sent in sentences:
        sent_lower = sent.lower()
        # Check if sentence has citation attached
        has_sent_citation = bool(re.search(r"\[.*?\]", sent))

        # Extract informative words (exclude common stopwords)
        words = set(re.findall(r"\b[a-z]{4,}\b", sent_lower))
        meaningful_words = [w for w in words if w not in {"this", "that", "with", "from", "were", "have", "been", "which", "newspaper", "articles", "reported"}]

        if not meaningful_words:
            continue

        overlap = sum(1 for w in meaningful_words if w in combined_evidence)
        overlap_ratio = overlap / len(meaningful_words) if meaningful_words else 0.0

        if overlap_ratio >= 0.35:
            if has_sent_citation or has_citations:
                supported_count += 1
            else:
                missing_citation_count += 1
        else:
            unsupported_count += 1

    total_evaluated = supported_count + unsupported_count + missing_citation_count
    accuracy_ratio = round(supported_count / max(1, total_evaluated), 3)

    return {
        "id": q_slug,
        "query": query_text,
        "status": "success",
        "answer_length": len(answer_text),
        "sentences_count": len(sentences),
        "citations_count": len(citations),
        "evidence_count": len(evidence_items),
        "supported_claims": supported_count,
        "unsupported_claims": unsupported_count,
        "missing_citations": missing_citation_count,
        "vagueness_score": vagueness_score,
        "accuracy_ratio": accuracy_ratio,
        "answer_preview": answer_text[:160].replace("\n", " "),
    }


def analyze_runs_and_diagnose(queries_all_path: pathlib.Path) -> dict[str, Any]:
    """Audit all queries and isolate worst 3 answers with root cause diagnosis."""
    data = json.loads(queries_all_path.read_text(encoding="utf-8"))
    queries = data.get("queries", [])

    evals = [evaluate_query_quality(q) for q in queries]

    # Rank queries by quality score: (accuracy_ratio * 0.6 + (vagueness_score / 5.0) * 0.4)
    for ev in evals:
        if ev.get("status") == "error":
            ev["quality_score"] = 0.0
        else:
            ev["quality_score"] = round(ev["accuracy_ratio"] * 0.6 + (ev["vagueness_score"] / 5.0) * 0.4, 3)

    sorted_evals = sorted(evals, key=lambda x: (x["quality_score"], -x["unsupported_claims"]))
    worst_three = sorted_evals[:3]

    # Diagnose root causes for worst 3
    for w in worst_three:
        if w.get("status") == "error":
            w["root_cause"] = "execution_error"
            w["diagnosis"] = f"Runtime exception during query execution: {w.get('error')}"
        elif w["evidence_count"] == 0:
            w["root_cause"] = "retrieval_failure"
            w["diagnosis"] = "Retrieval returned 0 evidence items due to over-filtering or missing index tokens."
        elif w["citations_count"] == 0 and w["supported_claims"] > 0:
            w["root_cause"] = "evidence_assembly"
            w["diagnosis"] = "Evidence was retrieved but synthesizer failed to anchor bracketed citations in response."
        elif w["unsupported_claims"] > w["supported_claims"]:
            w["root_cause"] = "model_hallucination"
            w["diagnosis"] = "Model generated claims unsupported by retrieved source text."
        elif w["vagueness_score"] <= 2:
            w["root_cause"] = "prompt_vagueness"
            w["diagnosis"] = "Synthesizer prompt did not strictly enforce naming exact page numbers, dates, or headlines."
        else:
            w["root_cause"] = "minor_grounding_gap"
            w["diagnosis"] = "Moderate factual grounding with partial citation coverage."

    return {
        "total_queries_audited": len(evals),
        "average_vagueness_score": round(sum(e["vagueness_score"] for e in evals) / max(1, len(evals)), 2),
        "average_accuracy_ratio": round(sum(e.get("accuracy_ratio", 0) for e in evals) / max(1, len(evals)), 2),
        "evaluations": evals,
        "worst_three_diagnosed": worst_three,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate NewsLens-AI live answer quality")
    parser.add_argument(
        "--queries-file",
        type=pathlib.Path,
        default=pathlib.Path("scripts/demo_runs/after_phase_4_live/queries_all.json"),
        help="Path to queries_all.json",
    )
    args = parser.parse_args()

    results = analyze_runs_and_diagnose(args.queries_file)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
