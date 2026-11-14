"""Generate docs/autopilot/HUMAN_REVIEW_SAMPLE.md with side-by-side evidence, grading boxes, and 6 page overlays."""

import json
from pathlib import Path

queries = [
    {
        "id": "q1_page_excl",
        "title": "Query 1: Page Exclusion Routing (Negative Page Filter)",
        "query": "What news was reported on page 1 but not page 5 in Hindustan Times?",
        "focus": "Negative page filter (exclude page 5), single-newspaper scoping (Hindustan Times), zero cross-page leakage.",
    },
    {
        "id": "q2_summary",
        "title": "Query 2: Front Page & National News Synthesis",
        "query": "Summarize the front page and national news coverage of Hindustan Times on 2026-11-10.",
        "focus": "Broadsheet lead story synthesis, multi-story summarization, faithful citations.",
    },
    {
        "id": "q3_comparison",
        "title": "Query 3: Cross-Newspaper Comparative Coverage",
        "query": "Compare the coverage of the Delhi air quality crisis between Hindustan Times and The Pioneer on 2026-11-10.",
        "focus": "Side-by-side comparative analysis, framing differences, headline contrast, balanced citations.",
    },
    {
        "id": "q4_category",
        "title": "Query 4: Canonical Category Filtering (Business / Economy)",
        "query": "What business news was reported in Hindustan Times on 2026-11-10?",
        "focus": "Category filtering, market reports, company financial results.",
    },
    {
        "id": "q5_non_coverage",
        "title": "Query 5: Archival Silence & Non-Coverage (Negative Query)",
        "query": "What was reported about the Mars Rover landing on 2026-11-10 in both papers?",
        "focus": "Zero hallucination, graceful acknowledgment of non-coverage across broadsheets.",
    },
    {
        "id": "q6_prominence",
        "title": "Query 6: Topic Prominence & Lead Story Analysis",
        "query": "How prominent was the coverage of environmental issues and pollution across both newspapers on 2026-11-10?",
        "focus": "Placement analysis, front-page vs inner-page prominence, comparative ranking.",
    },
    {
        "id": "q7_titles",
        "title": "Query 7: Headline Manifest & Catalog Listing",
        "query": "List all article titles appearing on page 1 of Hindustan Times on 2026-11-10.",
        "focus": "Exhaustive front-page inventory, kicker-stripped clean headlines, 100% precision.",
    },
    {
        "id": "q8_events",
        "title": "Query 8: Graceful Archival Absence / Missing Sports Event",
        "query": "What major sports events were reported in The Pioneer on 2026-11-10?",
        "focus": "Archival absence handling when section is absent from sparse sample, zero distractor citations.",
    },
]

prod_dir = Path("backend/scripts/demo_runs/after_phase_5_prod_sample")

out = []
out.append("# NewsLens-AI: Human Review Verification Sample (Stage D)\n\n")
out.append("This document provides a comprehensive verification sample of **8 live agent answers** (executed against the production model configuration: Gemini 2.5 Flash + Gemini Embedding) alongside **exact retrieved evidence passages**, **page citations**, and **human review grading checklists**.\n\n")
out.append("Additionally, Section 2 includes **6 bounding box overlay broadsheet pages** (3 scanned Hindustan Times + 3 digital The Pioneer) with specific visual inspection criteria.\n\n---\n\n")

out.append("## Table of Contents\n\n")
out.append("1. [Sample 1: Negative Page Exclusion (q1)](#sample-1-query-1-page-exclusion-routing-negative-page-filter)\n")
out.append("2. [Sample 2: Front Page & National News Synthesis (q2)](#sample-2-query-2-front-page--national-news-synthesis)\n")
out.append("3. [Sample 3: Cross-Newspaper Comparative Coverage (q3)](#sample-3-query-3-cross-newspaper-comparative-coverage)\n")
out.append("4. [Sample 4: Canonical Category Filtering (q4)](#sample-4-query-4-canonical-category-filtering-business--economy)\n")
out.append("5. [Sample 5: Archival Silence & Non-Coverage (q5)](#sample-5-query-5-archival-silence--non-coverage-negative-query)\n")
out.append("6. [Sample 6: Topic Prominence Across Broadsheets (q6)](#sample-6-query-6-topic-prominence--lead-story-analysis)\n")
out.append("7. [Sample 7: Front-Page Headline Manifest (q7)](#sample-7-query-7-headline-manifest--catalog-listing)\n")
out.append("8. [Sample 8: Archival Absence Fallback (q8)](#sample-8-query-8-graceful-archival-absence--missing-sports-event)\n")
out.append("9. [Visual Broadsheet Verification (6 Overlay Pages)](#visual-broadsheet-verification-6-overlay-pages)\n\n---\n\n")

for idx, q_meta in enumerate(queries, 1):
    q_id = q_meta["id"]
    q_file = prod_dir / f"{q_id}.json"
    if not q_file.exists():
        continue
    data = json.loads(q_file.read_text())
    ans = data.get("synthesized_answer", "")
    citations = data.get("citations", [])

    out.append(f"## Sample {idx}: {q_meta['title']}\n\n")
    out.append(f"**Query**: `{q_meta['query']}`  \n")
    out.append(f"**Audit Focus**: {q_meta['focus']}  \n\n")

    out.append("### Live Synthesized Answer (Gemini 2.5 Flash)\n\n")
    out.append(f"{ans}\n\n")

    out.append("### Retrieved Evidence Passages\n\n")
    if citations:
        out.append("| # | Newspaper | Page | Headline | Key Evidence Text Excerpt |\n")
        out.append("|---|---|---|---|---|\n")
        for c_idx, c in enumerate(citations[:10], 1):
            paper = c.get("newspaper_name", "Unknown")
            page_no = c.get("page_number", "N/A")
            headline = (c.get("headline") or "Untitled").replace("|", "\\|")
            txt = (c.get("text") or "").replace("\n", " ").replace("|", "\\|").strip()
            if len(txt) > 200:
                txt = txt[:197] + "..."
            out.append(f"| {c_idx} | {paper} | Page {page_no} | {headline} | {txt} |\n")
        if len(citations) > 10:
            out.append(f"\n*(Showing top 10 of {len(citations)} citations. Full evidence set recorded in `{q_id}.json`)*\n\n")
    else:
        out.append("*No citations returned (clean non-coverage / archival absence fallback)*\n\n")

    out.append("### Reviewer Evaluation Checklist\n\n")
    out.append("```markdown\n")
    out.append("- [ ] All claims supported by cited evidence? (No fabricated facts or unsupported metrics)\n")
    out.append("- [ ] Citations on correct page? (Zero leaked excluded pages or false page numbers)\n")
    out.append("- [ ] Anything vague, truncated, or missing? (Prose is clear, actionable, and grounded)\n")
    out.append("Grade: [ ] PASS   [ ] MINOR GAPS   [ ] FAIL\n")
    out.append("Reviewer Notes:\n")
    out.append("```\n\n---\n\n")

out.append("## Visual Broadsheet Verification (6 Overlay Pages)\n\n")
out.append("The following 6 page overlays visualize the bounding boxes extracted during pipeline ingestion (articles, media photos, advertisements, and tables) across both scanned and digital broadsheets.\n\n")

visuals = [
    {
        "name": "Hindustan Times — Page 1 (Scanned)",
        "file": "review_visuals/ht_scanned_page_01_overlay.png",
        "checks": [
            "Masthead cleanly identified at top without contaminating lead article",
            "Front-page splash story separated from sidebar briefs",
            "Photo bounding boxes correctly bound to lead news stories",
            "No commercial advertisements indexed into vector space",
        ],
    },
    {
        "name": "Hindustan Times — Page 5 (Scanned)",
        "file": "review_visuals/ht_scanned_page_05_overlay.png",
        "checks": [
            "National news page with multi-column layout parsed correctly",
            "Punjab farm fire report bounding box isolated from surrounding articles",
            "Header and running folios stripped from headline text",
        ],
    },
    {
        "name": "Hindustan Times — Page 19 (Scanned)",
        "file": "review_visuals/ht_scanned_page_19_overlay.png",
        "checks": [
            "Inner broadsheet feature / regional news page",
            "Multi-column flow maintained across vertical story dividers",
            "Captions correctly grouped with adjacent photographs",
        ],
    },
    {
        "name": "The Pioneer — Page 1 (Digital)",
        "file": "review_visuals/pioneer_page_01_overlay.png",
        "checks": [
            "Lead SC emission story bounding box encompasses full headline and body",
            "Quick Reads / Shorts briefs debundled into distinct items",
            "Zero text overlapping or cross-column leakage",
        ],
    },
    {
        "name": "The Pioneer — Page 3 (Digital)",
        "file": "review_visuals/pioneer_page_03_overlay.png",
        "checks": [
            "Metro & city news multi-column grid verified",
            "High aspect-ratio banner elements classified or stripped",
            "Local civic report bounding boxes cleanly delineated",
        ],
    },
    {
        "name": "The Pioneer — Page 6 (Digital)",
        "file": "review_visuals/pioneer_page_06_overlay.png",
        "checks": [
            "Editorial / Op-Ed page columns separated from letters to editor",
            "Long analytical essays preserved as cohesive single articles",
            "Author bylines and sign-offs retained without fragmenting body text",
        ],
    },
]

for v in visuals:
    out.append(f"### {v['name']}\n\n")
    out.append(f"![{v['name']}]({v['file']})\n\n")
    out.append("**Key Visual Checkpoints to Inspect:**\n\n")
    for chk in v["checks"]:
        out.append(f"- [ ] {chk}\n")
    out.append("\n```markdown\nVisual Inspection Verdict: [ ] APPROVED   [ ] DEFECT OBSERVED\nInspector Notes:\n```\n\n---\n\n")

target_path = Path("docs/autopilot/HUMAN_REVIEW_SAMPLE.md")
target_path.write_text("".join(out))
print(f"Successfully generated {target_path} ({len(target_path.read_text())} bytes)")
