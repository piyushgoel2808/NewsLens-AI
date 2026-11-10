#!/usr/bin/env python3
"""Compare two NewsLens-AI demo_runs/<dir> folders (sandbox or live mode).

Outputs both a human-readable plain-text diff and a structured JSON diff covering:
1. Per-issue ingestion metrics:
   detected_newspaper, detected_date, brand_votes, date_votes, pages_count,
   articles_count, ads_count, photos_count, orphan_photos_count, tables_count,
   chunks_count, qdrant_points_count, mode.
2. Per-query retrieval & synthesis metrics:
   mode, planned tools & args, evidence item counts by source type
   (manifest_stub vs body_chunk vs sql), cited pages/articles, include_pages,
   exclude_pages, answer length, and whether any retrieved item is on an excluded page.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
from typing import Any


def _classify_evidence_source(item: dict[str, Any]) -> str:
    """Classify an evidence item into manifest_stub, body_chunk, or sql."""
    src_tool = str(item.get("source_tool") or "")
    snippet = str(item.get("snippet") or "")
    if src_tool == "sql_analytics_manifest":
        return "manifest_stub"
    if src_tool in ("hybrid_search", "entity_search", "timeline_builder", "inspect_visual_asset"):
        return "body_chunk"
    if (
        src_tool in ("sql_analytics", "coverage_analysis", "dynamic_analysis")
        or "RELATIONAL ARCHIVE MANIFEST" in snippet
        or int(item.get("article_id") or 0) == 0
    ):
        return "sql"
    return "body_chunk" if item.get("parent_article_text") or len(snippet) > 220 else "manifest_stub"


def _extract_query_include_exclude_pages(query_data: dict[str, Any]) -> tuple[list[int], list[int]]:
    """Extract requested include_pages and exclude_pages from query plan/extracted_params/query text."""
    include_set: set[int] = set()
    exclude_set: set[int] = set()

    ext = query_data.get("extracted_params") or query_data.get("extracted_parameters") or {}
    for p in ext.get("target_pages") or ext.get("include_pages") or []:
        for d in re.findall(r"\b\d{1,3}\b", str(p)):
            include_set.add(int(d))
    if ext.get("page_filter"):
        for d in re.findall(r"\b\d{1,3}\b", str(ext["page_filter"])):
            include_set.add(int(d))
    for p in ext.get("exclude_pages") or []:
        for d in re.findall(r"\b\d{1,3}\b", str(p)):
            exclude_set.add(int(d))
    if ext.get("exclude_page_filter"):
        for d in re.findall(r"\b\d{1,3}\b", str(ext["exclude_page_filter"])):
            exclude_set.add(int(d))

    for call in query_data.get("planned_tools") or query_data.get("enforced_tool_plan") or query_data.get("plan") or []:
        args = call.get("arguments") or {}
        if args.get("page_filter") is not None:
            for d in re.findall(r"\b\d{1,3}\b", str(args["page_filter"])):
                include_set.add(int(d))
        if args.get("exclude_page_filter") is not None:
            for d in re.findall(r"\b\d{1,3}\b", str(args["exclude_page_filter"])):
                exclude_set.add(int(d))
        for p in args.get("exclude_pages") or []:
            for d in re.findall(r"\b\d{1,3}\b", str(p)):
                exclude_set.add(int(d))

    # Also check raw query text for negative page exclusions (e.g. "but not page 6")
    q_text = str(query_data.get("query") or "")
    for m in re.finditer(
        r"\b(?:but\s+not|not\s+on|excluding|exclude|except(?:\s+for)?|without|other\s+than)\s+(?:pages?|pgs?|p\.?)?\s*(\d{1,3})\b",
        q_text,
        re.I,
    ):
        p_excl = int(m.group(1))
        exclude_set.add(p_excl)

    return sorted(include_set), sorted(exclude_set)


def _summarize_issue(issue: dict[str, Any], default_mode: str) -> dict[str, Any]:
    """Extract normalized per-issue summary fields."""
    telem = issue.get("consensus_telemetry") or {}
    return {
        "file": issue.get("source_file") or issue.get("file") or issue.get("filename"),
        "mode": issue.get("mode") or default_mode,
        "detected_newspaper": issue.get("detected_newspaper"),
        "detected_date": issue.get("detected_date"),
        "brand_votes": issue.get("brand_votes") or telem.get("brand_votes") or {},
        "document_brand_votes": telem.get("document_brand_votes") or {},
        "date_votes": issue.get("date_votes") or telem.get("date_votes") or {},
        "needs_review": telem.get("needs_review", issue.get("needs_review")),
        "pages_count": issue.get("total_pages") or issue.get("pages_count") or len(issue.get("pages") or []),
        "articles_count": issue.get(
            "non_ad_article_count",
            issue.get("non_ad_articles_count", issue.get("articles_count", 0)),
        ),
        "ads_count": issue.get(
            "advertisement_count",
            issue.get("ad_articles_count", issue.get("ads_count", 0)),
        ),
        "photos_count": issue.get("photo_count", issue.get("photos_count", 0)),
        "orphan_photos_count": issue.get("orphan_photo_count", issue.get("orphan_photos_count", 0)),
        "tables_count": issue.get("table_count", issue.get("tables_count", 0)),
        "chunks_count": issue.get("chunk_count", issue.get("chunks_count", 0)),
        "qdrant_points_count": issue.get(
            "qdrant_point_count",
            issue.get("qdrant_points_count", issue.get("qdrant_points_count_derived", 0)),
        ),
        "qdrant_point_count_source": issue.get("qdrant_point_count_source", "unknown"),
    }


def _summarize_query(q_file: pathlib.Path) -> dict[str, Any]:
    """Extract normalized per-query summary fields from a q*.json or query_*.json file."""
    data = json.loads(q_file.read_text(encoding="utf-8"))
    evidence = data.get("evidence_items") or data.get("retrieved_items") or []
    source_counts = {"manifest_stub": 0, "body_chunk": 0, "sql": 0}
    evidence_pages: set[int] = set()
    evidence_articles: list[int] = []

    include_pages, exclude_pages = _extract_query_include_exclude_pages(data)
    leaked_excluded_pages: set[int] = set()

    for it in evidence:
        stype = _classify_evidence_source(it)
        source_counts[stype] = source_counts.get(stype, 0) + 1
        art_id = int(it.get("article_id") or 0)
        if art_id > 0 and art_id not in evidence_articles:
            evidence_articles.append(art_id)
        item_pages = it.get("pages") or ([it.get("page_number")] if it.get("page_number") is not None else [])
        for p in item_pages:
            if str(p).strip().isdigit():
                p_int = int(str(p).strip())
                if art_id > 0:
                    evidence_pages.add(p_int)
                if p_int in exclude_pages and art_id > 0:
                    leaked_excluded_pages.add(p_int)

    # Also check sandbox matched_pages_distribution / sample_matched_headlines
    for p_str, cnt in (data.get("matched_pages_distribution") or {}).items():
        if str(p_str).strip().isdigit() and int(cnt or 0) > 0:
            p_int = int(str(p_str).strip())
            evidence_pages.add(p_int)
            if p_int in exclude_pages:
                leaked_excluded_pages.add(p_int)

    for sm in data.get("sample_matched_headlines") or []:
        p_val = sm.get("page")
        if p_val is not None and str(p_val).strip().isdigit():
            p_int = int(str(p_val).strip())
            evidence_pages.add(p_int)
            if p_int in exclude_pages:
                leaked_excluded_pages.add(p_int)

    citations = data.get("citations") or []
    cited_pages = sorted({
        int(c.get("page_number") or (c.get("pages") or [0])[0])
        for c in citations
        if (c.get("page_number") or c.get("pages"))
    } - {0})
    cited_articles = sorted({
        int(c.get("article_id") or 0)
        for c in citations
        if int(c.get("article_id") or 0) > 0
    })

    for cp in cited_pages:
        if cp in exclude_pages:
            leaked_excluded_pages.add(cp)

    answer_text = str(data.get("synthesized_answer") or data.get("final_answer") or data.get("answer") or "")
    raw_plan = data.get("planned_tools") or data.get("enforced_tool_plan") or data.get("plan") or []
    planned_tools = [
        {
            "tool_name": t.get("tool_name") or t.get("tool"),
            "arguments": t.get("arguments", {}),
        }
        for t in raw_plan
    ]

    return {
        "query_id": data.get("id") or data.get("query_id") or q_file.stem,
        "query": data.get("query"),
        "mode": data.get("mode", "unknown"),
        "archetype": data.get("archetype"),
        "planned_tools": planned_tools,
        "evidence_count": len(evidence) or int(data.get("matched_article_count") or 0),
        "evidence_source_types": source_counts,
        "evidence_pages": sorted(evidence_pages),
        "evidence_article_ids": evidence_articles[:20],
        "cited_pages": cited_pages,
        "cited_articles": cited_articles,
        "include_pages": include_pages,
        "exclude_pages": exclude_pages,
        "leaked_excluded_pages": sorted(leaked_excluded_pages),
        "has_excluded_page_leak": bool(leaked_excluded_pages),
        "answer_length_chars": len(answer_text),
        "answer_length_words": len(answer_text.split()),
        "answer_preview": answer_text[:240].replace("\n", " "),
    }


def _discover_query_files(run_dir: pathlib.Path) -> dict[str, pathlib.Path]:
    """Find all per-query JSON files in a demo_runs folder."""
    excluded_names = {"ingestion_summary.json", "queries_all.json", "comparison_diff.json"}
    files: dict[str, pathlib.Path] = {}
    for p in sorted(run_dir.glob("*.json")):
        if p.name in excluded_names:
            continue
        if p.name.startswith("q"):
            files[p.name] = p
    return files


def compare_run_directories(before_dir: pathlib.Path, after_dir: pathlib.Path) -> dict[str, Any]:
    """Compare two demo_runs directories and return a structured diff dictionary."""
    before_ing_path = before_dir / "ingestion_summary.json"
    after_ing_path = after_dir / "ingestion_summary.json"

    before_ing = json.loads(before_ing_path.read_text(encoding="utf-8")) if before_ing_path.exists() else {}
    after_ing = json.loads(after_ing_path.read_text(encoding="utf-8")) if after_ing_path.exists() else {}

    before_mode = str(before_ing.get("mode", "unknown"))
    after_mode = str(after_ing.get("mode", "unknown"))

    before_issues = {
        (iss.get("source_file") or iss.get("file") or iss.get("filename") or f"issue_{i}"): _summarize_issue(iss, before_mode)
        for i, iss in enumerate(before_ing.get("issues") or [])
    }
    after_issues = {
        (iss.get("source_file") or iss.get("file") or iss.get("filename") or f"issue_{i}"): _summarize_issue(iss, after_mode)
        for i, iss in enumerate(after_ing.get("issues") or [])
    }

    all_issue_keys = sorted(set(before_issues.keys()) | set(after_issues.keys()))
    issues_diff: dict[str, Any] = {}
    for k in all_issue_keys:
        b_iss = before_issues.get(k, {})
        a_iss = after_issues.get(k, {})
        field_changes: dict[str, Any] = {}
        for field in (
            "mode",
            "detected_newspaper",
            "detected_date",
            "brand_votes",
            "document_brand_votes",
            "date_votes",
            "needs_review",
            "pages_count",
            "articles_count",
            "ads_count",
            "photos_count",
            "orphan_photos_count",
            "tables_count",
            "chunks_count",
            "qdrant_points_count",
        ):
            if b_iss.get(field) != a_iss.get(field):
                field_changes[field] = {"before": b_iss.get(field), "after": a_iss.get(field)}
        issues_diff[k] = {
            "before": b_iss,
            "after": a_iss,
            "changed_fields": field_changes,
        }

    before_q_files = _discover_query_files(before_dir)
    after_q_files = _discover_query_files(after_dir)
    all_q_names = sorted(set(before_q_files.keys()) | set(after_q_files.keys()))

    queries_diff: dict[str, Any] = {}
    for q_name in all_q_names:
        b_q = _summarize_query(before_q_files[q_name]) if q_name in before_q_files else {}
        a_q = _summarize_query(after_q_files[q_name]) if q_name in after_q_files else {}
        changed: dict[str, Any] = {}
        for q_field in (
            "mode",
            "archetype",
            "planned_tools",
            "evidence_count",
            "evidence_source_types",
            "evidence_pages",
            "cited_pages",
            "include_pages",
            "exclude_pages",
            "leaked_excluded_pages",
            "has_excluded_page_leak",
            "answer_length_chars",
            "answer_length_words",
        ):
            if b_q.get(q_field) != a_q.get(q_field):
                changed[q_field] = {"before": b_q.get(q_field), "after": a_q.get(q_field)}
        queries_diff[q_name] = {
            "query": a_q.get("query") or b_q.get("query"),
            "before": b_q,
            "after": a_q,
            "changed_fields": changed,
        }

    return {
        "before_dir": str(before_dir),
        "after_dir": str(after_dir),
        "before_mode": before_mode,
        "after_mode": after_mode,
        "issues": issues_diff,
        "queries": queries_diff,
    }


def format_plain_text_report(diff: dict[str, Any]) -> str:
    """Render a readable plain-text summary of the comparison diff."""
    lines: list[str] = [
        "=" * 88,
        f"DEMO RUN COMPARISON: {diff['before_dir']} ({diff['before_mode']}) -> {diff['after_dir']} ({diff['after_mode']})",
        "=" * 88,
        "",
        "1. PER-ISSUE INGESTION DIFF",
        "-" * 88,
    ]
    for issue_key, info in diff.get("issues", {}).items():
        b = info.get("before", {})
        a = info.get("after", {})
        lines.append(f"Issue: {issue_key}")
        lines.append(
            f"  Newspaper : {b.get('detected_newspaper')!r} -> {a.get('detected_newspaper')!r} "
            f"(doc_votes: {b.get('document_brand_votes')} -> {a.get('document_brand_votes')})"
        )
        lines.append(
            f"  Date      : {b.get('detected_date')!r} -> {a.get('detected_date')!r} "
            f"(needs_review: {b.get('needs_review')} -> {a.get('needs_review')})"
        )
        lines.append(
            f"  Counts    : pages={b.get('pages_count')}->{a.get('pages_count')}, "
            f"articles={b.get('articles_count')}->{a.get('articles_count')}, "
            f"ads={b.get('ads_count')}->{a.get('ads_count')}, "
            f"photos={b.get('photos_count')}->{a.get('photos_count')} "
            f"(orphans={b.get('orphan_photos_count')}->{a.get('orphan_photos_count')}), "
            f"chunks={b.get('chunks_count')}->{a.get('chunks_count')}, "
            f"qdrant={b.get('qdrant_points_count')}->{a.get('qdrant_points_count')}"
        )
        lines.append("")

    lines.extend([
        "2. PER-QUERY RETRIEVAL & SYNTHESIS DIFF",
        "-" * 88,
    ])
    for q_name, q_info in diff.get("queries", {}).items():
        b = q_info.get("before", {})
        a = q_info.get("after", {})
        lines.append(f"{q_name}: {q_info.get('query')}")
        lines.append(
            f"  Evidence sources : {b.get('evidence_source_types')} -> {a.get('evidence_source_types')}"
        )
        lines.append(
            f"  Include/Exclude  : include={b.get('include_pages')}->{a.get('include_pages')}, "
            f"exclude={b.get('exclude_pages')}->{a.get('exclude_pages')}, "
            f"leaked_excluded={b.get('leaked_excluded_pages')}->{a.get('leaked_excluded_pages')}"
        )
        lines.append(
            f"  Evidence pages   : {b.get('evidence_pages')} -> {a.get('evidence_pages')} | "
            f"Cited pages: {b.get('cited_pages')} -> {a.get('cited_pages')}"
        )
        lines.append(
            f"  Answer length    : {b.get('answer_length_words', 0)}w ({b.get('answer_length_chars', 0)}c) -> "
            f"{a.get('answer_length_words', 0)}w ({a.get('answer_length_chars', 0)}c)"
        )
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare two NewsLens-AI demo_runs directories.")
    parser.add_argument("before_dir", type=pathlib.Path, help="Path to baseline/before demo_runs directory")
    parser.add_argument("after_dir", type=pathlib.Path, help="Path to after demo_runs directory")
    parser.add_argument(
        "--json-out",
        type=pathlib.Path,
        default=None,
        help="Optional path to write JSON diff (defaults to <after_dir>/comparison_diff.json)",
    )
    args = parser.parse_args()

    diff = compare_run_directories(args.before_dir, args.after_dir)
    report_txt = format_plain_text_report(diff)
    print(report_txt)

    out_path = args.json_out or (args.after_dir / "comparison_diff.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(diff, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved JSON diff to: {out_path}")


if __name__ == "__main__":
    main()
