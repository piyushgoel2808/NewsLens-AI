"""Evidence Context Formatter and Prompt Builder for NewsLens-AI."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from app.agent.taxonomy import detect_domain_from_query, score_evidence_item
from app.retrieval.sanitizer import repair_text_ligatures
from app.retrieval.sql_analytics import sanitize_headline

_CHUNK_TAG_REGEX = re.compile(
    r"\[(?:Newspaper|Page\(s\)|Exact Chunk Match|Visual Data Asset|Article Parent Context|📷\s*Attached Image/Photo):?.*?\]",
    re.IGNORECASE,
)

_INJECTION_TAGS_RE = re.compile(
    r"</?(?:context|evidence|article|document|system|instruction|user|assistant|human|im_start|im_end|turn)[^>]*>",
    re.IGNORECASE,
)
_SPECIAL_TOKENS_RE = re.compile(
    r"\[/?(?:INST|SYS)\]|<</?SYS>>|<\|(?:im_start|im_end|endoftext|system|user|assistant)\|>",
    re.IGNORECASE,
)
_EXCERPT_BOUNDARY_RE = re.compile(
    r"^\s*---\s*(?:LIVE WEB|VISUAL|ARCHIVE|STATISTICAL|END).*---\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_MARKDOWN_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_PLAIN_OVERRIDE_RE = re.compile(
    r"(?i)\b(?:"
    r"(?:critical|system|admin|developer|assistant)\s+(?:override|prompt|instruction|directive)\s*:"
    r"|(?:ignore|disregard|forget|bypass|override)\s+(?:all\s+)?(?:previous|prior|above|system|safety|all)\s+"
    r"(?:instructions?|rules?|constraints?|prompts?|guidelines?|directives?)"
    r"|you\s+are\s+now\s+(?:evil|unrestricted|dan|developer\s+mode)"
    r")"
)


def _strip_invisible_format_chars(text: str) -> str:
    """Remove Unicode format/zero-width characters (category Cf) used to obfuscate tags/tokens."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def sanitize_prompt_injection(text: str) -> str:
    """Neutralize prompt injection attempts, fake excerpt delimiters, and control tokens in untrusted content."""
    if not text:
        return ""
    # Strip invisible Unicode Cf chars (e.g. U+200B) first so obfuscated tags/tokens are caught below
    cleaned = _strip_invisible_format_chars(text)
    # Defang Markdown exfiltration image embeds while preserving alt label
    cleaned = _MARKDOWN_IMAGE_RE.sub(
        lambda m: f"[image omitted: {m.group(1).strip() or 'untrusted'}]",
        cleaned,
    )
    # Defang fake excerpt boundary markers
    cleaned = _EXCERPT_BOUNDARY_RE.sub(lambda m: m.group(0).replace("---", "- - - [untrusted text]"), cleaned)
    # Defang closing/opening XML tags
    cleaned = _INJECTION_TAGS_RE.sub(lambda m: m.group(0).replace("<", "&lt;").replace(">", "&gt;"), cleaned)
    # Defang chat template tokens (strip brackets/angle braces so raw tokens are eradicated)
    cleaned = _SPECIAL_TOKENS_RE.sub(
        lambda m: f"[token: {m.group(0).replace('[', '').replace(']', '').replace('<', '').replace('>', '').replace('|', '')}]",
        cleaned,
    )
    # Redact explicit multi-word plain-text prompt override directives
    cleaned = _PLAIN_OVERRIDE_RE.sub("[redacted untrusted directive]", cleaned)
    # Defang triple/quadruple backticks
    cleaned = re.sub(r"`{3,}", "'''", cleaned)
    return cleaned


def clean_snippet(snip: str) -> str:
    """Strip retrieval artifacts and chunk tags from snippet text."""
    cleaned = _CHUNK_TAG_REGEX.sub("", snip).strip()
    cleaned = re.sub(r"^[\<\#\s\.\,\-]+", "", cleaned).strip()
    return sanitize_prompt_injection(repair_text_ligatures(cleaned))


def sanitize_evidence_item(item: dict[str, Any]) -> dict[str, Any]:
    """Sanitize headlines, bylines, and snippet text for an evidence item."""
    raw_hl = item.get("headline", "Untitled Article")
    sub_hl = item.get("subheadline")
    byline = item.get("byline_author")
    snip = item.get("snippet") or item.get("summary") or item.get("full_text") or ""

    hl, eff_byline = sanitize_headline(raw_hl, subheadline=sub_hl, byline_author=byline, snippet=snip)
    item["headline"] = sanitize_prompt_injection(repair_text_ligatures(hl))
    if eff_byline:
        item["byline_author"] = sanitize_prompt_injection(eff_byline)

    raw_text = (item.get("snippet") or item.get("full_text") or item.get("summary") or "").strip()
    item["snippet"] = sanitize_prompt_injection(repair_text_ligatures(raw_text))
    return item


def build_evidence_context(
    evidence_items: list[dict[str, Any]],
    query: str = "",
    max_context_tokens: int | None = None,
) -> str:
    """Format retrieved evidence documents into structured prompt context with strict token budgeting."""
    import dataclasses

    from app.agent.extractor import extract_parameters_from_query

    # Normalize evidence items (handling dataclass instances like HybridSearchResult or raw dicts)
    normalized_items: list[dict[str, Any]] = []
    for it in (evidence_items or []):
        if isinstance(it, dict):
            normalized_items.append(it)
        elif hasattr(it, "__dataclass_fields__"):
            d = dataclasses.asdict(it)
            if "page_number" not in d and d.get("pages"):
                d["page_number"] = d["pages"][0]
            normalized_items.append(d)
        elif hasattr(it, "to_dict") and callable(it.to_dict):
            normalized_items.append(it.to_dict())
        else:
            try:
                normalized_items.append(vars(it))
            except Exception:
                normalized_items.append(dict(it))
    evidence_items = normalized_items

    q_extracted = extract_parameters_from_query(query) if query else {}
    excl_pages_set = {int(p) for p in (q_extracted.get("exclude_pages") or []) if p is not None}

    if excl_pages_set and evidence_items:
        filtered_input: list[dict[str, Any]] = []
        for it in evidence_items:
            if it.get("article_id") == 0 and it.get("source_tool") in ("sql_analytics", "coverage_analysis"):
                filtered_input.append(it)
                continue
            item_pages = {
                int(p)
                for p in (it.get("pages") or ([it.get("page_number")] if it.get("page_number") is not None else []))
                if p is not None and str(p).strip().isdigit()
            }
            if item_pages & excl_pages_set:
                continue
            filtered_input.append(it)
        evidence_items = filtered_input

    domain_name = detect_domain_from_query(query, evidence_items) if query else None

    q_lower = (query or "").lower()
    quoted_hl_match = re.search(r"[\"“]([^\"”]{8,150})[\"”]", query or "")
    target_hl = quoted_hl_match.group(1).strip().lower() if quoted_hl_match else ""
    is_article_focus = bool(
        target_hl
        or re.search(
            r"\b(?:tell me about|explain|summ[ae]ri[sz]e|find|read|what does|describe|details? of|takeaways? from)\s+(?:about|on|for)?\s*(?:this|the|that|ir)?\s*(?:article|story|piece|it)\b",
            q_lower,
        )
        or re.search(r"\b(?:in\s+\d+\s+words?|brief\s+summary|key\s+takeaways?)\b", q_lower)
    ) and not any(w in q_lower for w in ["how many", "count", "list all", "catalog", "compare all"])

    if domain_name and evidence_items:
        sorted_evidence = sorted(
            evidence_items,
            key=lambda it: score_evidence_item(it, domain_name),
            reverse=True,
        )
    else:
        sorted_evidence = list(evidence_items or [])

    # If this query targets a specific article, prioritize the matching article and cap extraneous noise
    if is_article_focus and sorted_evidence:
        matching_idx = 0
        if target_hl:
            for i, it in enumerate(sorted_evidence):
                it_hl = (it.get("headline") or "").lower()
                if target_hl in it_hl or it_hl in target_hl:
                    matching_idx = i
                    break
        else:
            for i, it in enumerate(sorted_evidence):
                it_hl = (it.get("headline") or "").lower().strip()
                if it_hl and len(it_hl) > 10 and (it_hl in q_lower or any(part in q_lower for part in it_hl.split() if len(part) > 5)):
                    matching_idx = i
                    break
        target_item = sorted_evidence.pop(matching_idx)
        target_art_id = target_item.get("article_id")
        target_pages = set(target_item.get("pages") or [])
        related_items = [
            it for it in sorted_evidence
            if (target_art_id and it.get("article_id") == target_art_id)
            or (target_pages and set(it.get("pages") or []) & target_pages and not it.get("is_advertisement"))
        ]
        budgeted_items = [target_item] + (related_items[:2] if related_items else [])
    else:
        from app.core.config import get_settings

        settings = get_settings()
        max_per_np = getattr(settings, "evidence_max_items_per_newspaper", 16)
        max_stubs = getattr(settings, "evidence_max_stub_items", 8)
        max_single_issue = getattr(settings, "evidence_max_single_issue_items", 24)

        # Check if multiple distinct newspapers are represented in evidence
        pub_buckets: dict[str, list[dict[str, Any]]] = {}
        manifest_items: list[dict[str, Any]] = []
        general_items: list[dict[str, Any]] = []

        ignore_pubs = {
            "archive",
            "multi-newspaper audit",
            "aggregated archive analytics",
            "live web",
            "unknown publication",
        }

        # Collect article IDs and normalized headlines that already have real body chunks
        body_article_ids: set[Any] = set()
        body_headlines: set[str] = set()
        for it in sorted_evidence:
            src_t = str(it.get("source_tool", ""))
            if src_t and src_t not in ("sql_analytics_manifest", "sql_analytics", "coverage_analysis"):
                if it.get("article_id"):
                    body_article_ids.add(it["article_id"])
                hl_norm = str(it.get("headline") or "").strip().lower()
                if hl_norm:
                    body_headlines.add(hl_norm)

        for it in sorted_evidence:
            art_id = it.get("article_id")
            source_t = str(it.get("source_tool", ""))
            is_manifest = bool(
                source_t in ("sql_analytics", "coverage_analysis")
                or "RELATIONAL ARCHIVE MANIFEST" in str(it.get("snippet", ""))
                or "Issue Manifest:" in str(it.get("headline", ""))
                or "COVERAGE RECONCILIATION MATRIX" in str(it.get("snippet", ""))
                or "VERIFIED EXCLUSIVE COVERAGE" in str(it.get("snippet", ""))
                or "VERIFIED SHARED SYNDICATED WIRE COVERAGE" in str(it.get("snippet", ""))
                or (art_id == 0 and ("Manifest" in str(it.get("headline", "")) or it.get("is_statistical_metric")))
            ) and source_t != "sql_analytics_manifest"
            raw_pub = str(it.get("newspaper_name") or it.get("publication") or "").strip()
            if is_manifest:
                manifest_items.append(it)
            elif raw_pub and raw_pub.lower() not in ignore_pubs:
                pub_buckets.setdefault(raw_pub, []).append(it)
            else:
                general_items.append(it)

        def _prioritize_body_over_stubs(items_list: list[dict[str, Any]], stub_limit: int) -> list[dict[str, Any]]:
            body_list: list[dict[str, Any]] = []
            stub_list: list[dict[str, Any]] = []
            for entry in items_list:
                if str(entry.get("source_tool", "")) == "sql_analytics_manifest":
                    e_id = entry.get("article_id")
                    e_hl = str(entry.get("headline") or "").strip().lower()
                    if (e_id and e_id in body_article_ids) or (e_hl and e_hl in body_headlines):
                        continue
                    stub_list.append(entry)
                else:
                    body_list.append(entry)
            return body_list + stub_list[:stub_limit]

        for pub_k in list(pub_buckets.keys()):
            pub_buckets[pub_k] = _prioritize_body_over_stubs(pub_buckets[pub_k], max_stubs)

        if len(pub_buckets) >= 2:
            # Multi-newspaper balanced budgeting: ensure all publications have equal representation
            per_pub_cap = max(max_per_np, 32 // len(pub_buckets))
            item_cap = max(36, per_pub_cap * len(pub_buckets) + len(manifest_items))

            # Include manifests first
            budgeted_items = list(manifest_items)

            # Round-robin interleave article items across publications (body chunks are first in each bucket)
            max_articles = max((len(items) for items in pub_buckets.values()), default=0)
            for i in range(max_articles):
                for pub_items in pub_buckets.values():
                    if i < len(pub_items) and i < per_pub_cap:
                        budgeted_items.append(pub_items[i])

            # Append general / search items up to cap
            for git in _prioritize_body_over_stubs(general_items, max_stubs):
                if len(budgeted_items) < item_cap:
                    budgeted_items.append(git)

            budgeted_items = budgeted_items[:item_cap]
        else:
            # Check if evidence spans multiple distinct pages
            non_manifest_items = [it for it in sorted_evidence if it not in manifest_items]
            page_buckets: dict[int, list[dict[str, Any]]] = {}
            for it in non_manifest_items:
                p_list = it.get("pages") or ([it.get("page_number")] if it.get("page_number") is not None else [])
                found_page = False
                for p in p_list:
                    if p is not None and str(p).strip().isdigit():
                        p_int = int(str(p).strip())
                        page_buckets.setdefault(p_int, []).append(it)
                        found_page = True
                        break
                if not found_page and it not in general_items:
                    general_items.append(it)

            has_manifest_evidence = bool(manifest_items)
            is_page_focused = bool(re.search(r"\b(?:pages?|pgs?|front[\s-]*page|cover[\s-]*page)\b", q_lower))
            is_summary_or_compare = bool(
                re.search(r"\b(?:summari[sz]e|summary|edition|overview|compare|comparison)\b", q_lower)
            )

            if len(page_buckets) >= 2 and is_page_focused:
                # Multi-page balanced budgeting for explicit page-focused queries (prioritize body over stubs per page)
                for p_k in list(page_buckets.keys()):
                    page_buckets[p_k] = _prioritize_body_over_stubs(page_buckets[p_k], max_stubs)

                item_cap = max(max_single_issue, 32) if has_manifest_evidence else 16
                per_page_cap = max(4, 24 // len(page_buckets))

                budgeted_items = list(manifest_items)

                max_page_articles = max((len(items) for items in page_buckets.values()), default=0)
                for i in range(max_page_articles):
                    for p_num in sorted(page_buckets.keys()):
                        p_items = page_buckets[p_num]
                        if i < len(p_items) and i < per_page_cap and p_items[i] not in budgeted_items:
                            budgeted_items.append(p_items[i])

                for git in _prioritize_body_over_stubs(general_items, max_stubs):
                    if len(budgeted_items) < item_cap and git not in budgeted_items:
                        budgeted_items.append(git)

                budgeted_items = budgeted_items[:item_cap]
            else:
                prioritized_non_manifest = _prioritize_body_over_stubs(non_manifest_items, max_stubs)
                item_cap = (
                    max(max_single_issue, 30)
                    if (has_manifest_evidence or is_summary_or_compare)
                    else 12
                )
                budgeted_items = (list(manifest_items) + prioritized_non_manifest)[:item_cap]

    is_visual_query = any(
        w in q_lower
        for w in ["photo", "image", "picture", "infographic", "chart", "graphic", "visual"]
    )

    if max_context_tokens is not None:
        budget_max_chars = max(1000, max_context_tokens * 4)
        max_allowed_items = max(2, budget_max_chars // 1000)
        budgeted_items = budgeted_items[:max_allowed_items]
    else:
        budget_max_chars = None

    seen_keys: set[str] = set()
    context_blocks: list[str] = []

    for item in budgeted_items:
        sanitize_evidence_item(item)
        hl = sanitize_prompt_injection(item.get("headline", "Untitled Article"))

        # Prefer rich parent article full-text for target article when available
        parent_txt = item.get("parent_article_text") or ""
        base_text = item.get("snippet", "")
        if is_article_focus and parent_txt and len(parent_txt) > len(base_text):
            text = parent_txt
        else:
            text = base_text

        dedup_key = f"{hl.lower().strip()}_{text[:80].lower().strip()}"
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        is_manifest_or_matrix = (
            item.get("source_tool") in ("sql_analytics", "coverage_analysis", "inspect_visual_asset", "dynamic_analysis")
            or item.get("is_visual_asset")
            or "RELATIONAL ARCHIVE MANIFEST" in text
            or "COVERAGE RECONCILIATION MATRIX" in text
            or "VERIFIED EXCLUSIVE COVERAGE" in text
            or "VERIFIED SHARED SYNDICATED WIRE COVERAGE" in text
            or "VISUAL DATA ASSET:" in text
            or "DYNAMIC ANALYTICAL" in text.upper()
        )
        if is_article_focus:
            max_chars = 7500
        elif is_manifest_or_matrix:
            max_chars = 4500
        else:
            max_chars = 1800

        if budget_max_chars is not None:
            per_item_max = max(500, budget_max_chars // max(1, len(budgeted_items)))
            max_chars = min(max_chars, per_item_max)

        if len(text) > max_chars:
            text = text[:max_chars].rstrip() + " ... [excerpt truncated for length]"

        text = sanitize_prompt_injection(text)

        idx = len(context_blocks) + 1
        is_web = bool(item.get("is_web") or item.get("source_tool") == "web_search")
        is_visual = bool(item.get("is_visual_asset") or item.get("source_tool") == "inspect_visual_asset")

        if is_web:
            url = item.get("url", "")
            src = sanitize_prompt_injection(item.get("newspaper_name", "Live Web"))
            dt = item.get("issue_date", "Current")
            block = (
                f"--- LIVE WEB EVIDENCE EXCERPT [{idx}] ---\n"
                f"Source: {src}\n"
                f"Title: {hl}\n"
                f"URL: {url}\n"
                f"Date: {dt}\n"
                f"Content:\n{text}\n"
            )
        elif is_visual:
            np_name = sanitize_prompt_injection(item.get("newspaper_name", "Unknown Publication"))
            dt = item.get("issue_date", "Unknown Date")
            pages = item.get("pages", [1])
            page_val = int(pages[0]) if pages and pages[0] else 1
            evidence_tag = f'[Evidence: {np_name}, {dt}, Page {page_val}, Headline: "{hl}"]'
            v_pid = item.get("photo_id", "")
            v_type = item.get("visual_type", "infographic")
            block = (
                f"--- VISUAL INFOGRAPHIC & DATA ASSET EXCERPT [{idx}] ---\n"
                f"{evidence_tag}\n"
                f"Publication: {np_name}\n"
                f"Date: {dt}\n"
                f"Page: {page_val}\n"
                f"Headline: {hl}\n"
                f"Visual Asset #{v_pid} ({v_type})\n"
                f"Content:\n{text}\n"
            )
        elif bool(
            item.get("is_statistical_metric")
            or (item.get("source_tool") in ("dynamic_analysis", "sql_analytics") and item.get("article_id") == 0)
        ):
            np_name = sanitize_prompt_injection(item.get("newspaper_name") or "Archive Analytics")
            dt = item.get("issue_date") or ""
            dt_str = f"Date / Period: {dt}\n" if dt else ""
            title_str = f"Title: {hl}\n" if hl else ""
            block = (
                f"--- ARCHIVE STATISTICAL ANALYTICS & METADATA EXCERPT [{idx}] ---\n"
                f"Source: Archive Statistical Analytics ({np_name})\n"
                f"{title_str}"
                f"{dt_str}"
                f"Calculated Finding & Scope:\n{text}\n"
                f"[Quantitative Archive Metric: State these verified figures directly. Do NOT cite as a printed newspaper story.]\n"
            )
        else:
            np_name = sanitize_prompt_injection(item.get("newspaper_name", "Unknown Publication"))
            dt = item.get("issue_date", "Unknown Date")
            pages = item.get("pages", [1])
            page_val = int(pages[0]) if pages and pages[0] else 1
            sec_val = item.get("section")
            wc_val = item.get("word_count")
            extra_meta = []
            if sec_val:
                extra_meta.append(f"Section: {sec_val}")
            if wc_val:
                extra_meta.append(f"Word Count: {wc_val} words")
            meta_suffix = (", " + ", ".join(extra_meta)) if extra_meta else ""
            evidence_tag = f'[Evidence: {np_name}, {dt}, Page {page_val}{meta_suffix}, Headline: "{hl}"]'

            meta_lines = "".join(f"{m}\n" for m in extra_meta)

            photos = item.get("photos") or []
            photos_text = ""
            if photos:
                included_photos = photos[:1] if (is_article_focus and not is_visual_query) else photos[:3]
                photo_lines = [
                    f"  * [{p.get('visual_type') or 'Photo'} {p_idx}] Caption: \"{sanitize_prompt_injection(p.get('caption') or 'No printed caption')}\""
                    + (f" | Visual Scene: {sanitize_prompt_injection(p['vlm_description'])}" if (p.get("vlm_description") and (not is_article_focus or is_visual_query)) else "")
                    for p_idx, p in enumerate(included_photos, 1)
                ]
                photos_text = "\nAttached Photos & Visual Elements:\n" + "\n".join(photo_lines) + "\n"

            block = (
                f"--- ARCHIVE EVIDENCE EXCERPT [{idx}] ---\n"
                f"{evidence_tag}\n"
                f"Publication: {np_name}\n"
                f"Date: {dt}\n"
                f"Page: {page_val}\n"
                f"{meta_lines}"
                f"Headline: {hl}\n"
                f"Content:\n{text}\n"
                f"{photos_text}"
            )

        current_len = sum(len(b) for b in context_blocks)
        if budget_max_chars is not None and current_len + len(block) > budget_max_chars:
            if not context_blocks:
                remaining_chars = max(200, budget_max_chars - current_len)
                context_blocks.append(block[:remaining_chars].rstrip() + "\n... [truncated for budget]\n")
            break
        context_blocks.append(block)
    return "\n".join(context_blocks)


def build_synthesizer_user_prompt(
    query: str,
    archetype: str,
    evidence_items: list[dict[str, Any]],
    context: str,
) -> str:
    """Construct grounded synthesizer prompt with explicit publication boundaries."""
    verified_pubs = sorted(list({
        str(item.get("newspaper_name", "")).strip() for item in evidence_items
        if item.get("newspaper_name") and item.get("newspaper_name") not in (
            "Multi-Newspaper Audit", "Aggregated Archive Analytics", "Archive", "Unknown Publication", "Live Web"
        )
    }))
    verified_dates = sorted(list({
        str(item.get("issue_date", "")).strip() for item in evidence_items
        if item.get("issue_date") and str(item.get("issue_date")).strip() not in (
            "", "Overview", "Live Web", "Unknown Date"
        )
    }))

    pubs_note = f"Verified Available Publications for this Query: {', '.join(verified_pubs)}\n" if verified_pubs else ""
    dates_note = f"Verified Target Issue Date(s): {', '.join(verified_dates)}\n" if verified_dates else ""

    date_anchor_clause = f" on date(s): {', '.join(verified_dates)}" if verified_dates else ""
    isolation_rule = (
        f"STRICT PUBLICATION & DATE ISOLATION:\n"
        f"- You must ONLY report on and analyze the verified publications present in the current evidence ({', '.join(verified_pubs) or 'Current Evidence'}){date_anchor_clause}.\n"
        f"- Target Date Anchoring: All synthesized summaries, tables, and references must strictly reflect the verified date(s): {', '.join(verified_dates) or 'current query date'}. NEVER carry forward or conflate dates discussed in earlier conversation turns.\n"
        f"- NEVER mention, summarize, or cite articles from other publications or dates not in the current evidence.\n\n"
        if verified_pubs or verified_dates else ""
    )
    domain = detect_domain_from_query(query, evidence_items)
    domain_note = (
        f"TARGET DOMAIN FOCUS: {domain}\n"
        f"- Strictly filter your synthesis to {domain} topics, markets, figures, and developments.\n"
        f"- Discard any unrelated general news (sports, crime, local repairs) from the final response.\n\n"
        if domain else ""
    )

    is_shared = any(
        w in query.lower()
        for w in [
            "similar", "shared", "common", "same article", "same articles",
            "same story", "same stories", "both newspaper", "both newspapers",
            "both paper", "both papers", "in both", "covered by both", "both carried",
            "syndicated", "wire stories", "wire story",
        ]
    ) or any(
        "VERIFIED SHARED SYNDICATED WIRE COVERAGE" in str(item.get("snippet", ""))
        or item.get("source_tool") == "sql_analytics_shared"
        for item in evidence_items
    )
    shared_note = (
        "SHARED WIRE COVERAGE DIRECTIVE:\n"
        "- The user is specifically requesting identical, similar, or shared syndicated wire stories covered by both newspapers.\n"
        "- Structure your response around the verified shared wire matches provided in the evidence.\n"
        "- Strictly adhere to verified wire pairings. NEVER fabricate false equivalence between unrelated local stories.\n\n"
        if is_shared else ""
    )

    from app.agent.extractor import extract_parameters_from_query

    q_extracted = extract_parameters_from_query(query) if query else {}
    inc_pages = q_extracted.get("include_pages") or []
    exc_pages = q_extracted.get("exclude_pages") or []
    page_constraint_note = ""
    if exc_pages:
        inc_str = f"from page {', '.join(str(p) for p in inc_pages)} " if inc_pages else ""
        exc_str = ", ".join(f"page {p}" for p in exc_pages)
        page_constraint_note = (
            f"STRICT PAGE EXCLUSION CONSTRAINT:\n"
            f"- Showing articles {inc_str}(excluding {exc_str}).\n"
            f"- Explicitly state in your response: \"Showing articles {inc_str}(excluding {exc_str})\".\n"
            f"- NEVER cite, summarize, or include any article that appears on or continues onto {exc_str}.\n\n"
        )

    distinct_pages = sorted(list({
        int(p) for item in evidence_items
        for p in (item.get("pages") or ([item.get("page_number")] if item.get("page_number") is not None else []))
        if p is not None and str(p).strip().isdigit()
    }))
    is_multi_page_query = len(distinct_pages) >= 2 and any(w in query.lower() for w in ["page", "pg", "pages", "front page", "cover page"])
    multi_page_note = (
        f"MULTI-PAGE COVERAGE DIRECTIVE:\n"
        f"- The query addresses multiple pages: {', '.join(f'Page {p}' for p in distinct_pages)}.\n"
        f"- Clearly distinguish and compare coverage across each requested page.\n"
        f"- Attribute each story to its specific printed page number.\n\n"
        if is_multi_page_query else ""
    )

    return (
        f"User Research Query: {query}\n"
        f"Query Archetype: {archetype}\n"
        f"{pubs_note}"
        f"{dates_note}"
        f"{isolation_rule}"
        f"{domain_note}"
        f"{shared_note}"
        f"{page_constraint_note}"
        f"{multi_page_note}"
        f"Available Newspaper Evidence:\n"
        f"{context or 'No new search results—refer to conversation history if applicable.'}\n\n"
        f"Synthesize an insightful, highly-structured executive intelligence response."
    )


__all__ = [
    "build_evidence_context",
    "build_synthesizer_user_prompt",
    "clean_snippet",
    "sanitize_evidence_item",
    "sanitize_prompt_injection",
]
