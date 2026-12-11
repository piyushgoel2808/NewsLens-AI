# F-11 Design Proposal: Replacing Python `ToolMaker` with Validated SQL-Only Analytics

> **Status**: Design Proposal (Phase C interim mitigation keeps Python `ToolMaker` compiling for explicit local/dev benchmarks while disabling `dynamic_analysis` by default in `APP_ENV=production`).

## 1. Why Replace Arbitrary Python Code Generation

During the audit ([phase3b_results.json](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/audit_tests/phase3b_results.json)) and remediation, dynamic Python synthesis (`ToolMaker` -> `ASTSafetyScanner` -> subprocess `SandboxedExecutor`) demonstrated fundamental reliability and defense-in-depth weaknesses:
1. **High failure & latency cost**: Local 8B models frequently fail Python indentation, escaping (`\"\"\"`), pandas DataFrame column naming, and SQLAlchemy `Row` tuple vs. dict indexing (`row["col"]` vs `row[0]`), burning `55–68s` per query across retries.
2. **Broad attack surface**: Executing arbitrary LLM-generated Python inside a host subprocess requires maintaining an AST denylist (`sandbox.py`), restricted builtins (`__import__`, `getattr`), memory `rlimit` workarounds on macOS, AND separate SQL read-only regex/proxy checks (`sandbox_runner.py`). One missed Python gadget or SQL parser edge case threatens host or DB integrity.
3. **Limited genuine necessity**: Every valid analytical query in the benchmark suite (`DA01–DA05`: average word count, median prominence by category, ad-to-news ratio per paper, std dev across papers, max-prominence page) is expressible purely as a **read-only SQL query** (MySQL 8 supports `AVG`, `STDDEV_POP`, `ROW_NUMBER()`, CTEs, and `PERCENTILE`/window quantiles), with zero arbitrary Python `exec()`.

## 2. Recommended Target Architecture: `SQLQueryEngine`

Replace `ToolMaker` + Python `SandboxedExecutor` with a 4-stage SQL-only pipeline (`app/agent/sql_query_engine.py`):

### Stage 1: Compact NL -> SQL Prompt (`SQLGenerator`)
- LLM outputs a strict JSON schema: `{"sql": "...", "params": {...}, "explanation": "..."}` — NO Python code blocks.
- Context includes normalized table/column allowlist (`ARCHIVE_SCHEMA` synced with ORM models) and dialect hint (`mysql` vs `sqlite`).

### Stage 2: Deterministic AST Whitelist (`sqlglot` Validator)
- Parse `sql` using `sqlglot.parse_one(sql, read="mysql")` (reject multiple statements or parse errors cleanly).
- Enforce strict AST rules:
  1. Root expression MUST be `exp.Select` or `exp.Union` (with optional `exp.With` CTEs).
  2. Reject any DDL/DML/admin AST nodes (`Insert`, `Update`, `Delete`, `Drop`, `Create`, `Alter`, `Replace`, `Command`, `Set`, `Lock`, `Grant`).
  3. Reject disallowed system tables/schemas (`information_schema`, `mysql`, `performance_schema`, `sys`, `users`) and file functions (`LOAD_FILE`, `INTO OUTFILE`, `SLEEP`, `BENCHMARK`).
  4. Verify every referenced `exp.Table` and qualified `exp.Column` belongs to `ARCHIVE_SCHEMA` (catching hallucinated `articles.page_number` or `photos.issue_id` *before* DB execution).
  5. Automatically inject or cap `LIMIT <= 200` on non-aggregate outer queries.

### Stage 3: Least-Privilege Execution (`MYSQL_READONLY_USER`)
- Execute ONLY via dedicated `mysql_readonly_url` connection (`SELECT, SHOW VIEW` grant only, see [readonly_db_setup.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/readonly_db_setup.md)) wrapped in `SET SESSION TRANSACTION READ ONLY` and statement timeout (`MAX_EXECUTION_TIME=5000` in MySQL).
- Retry up to 1 time with deterministic schema-error feedback if MySQL or `sqlglot` rejects a column.

### Stage 4: Safe Server-Side Stats Summary
- Compute summary statistics (`count`, `min`, `max`, `mean`, `median`, `stdev` if numeric series returned) in trusted, static application code (`statistics` module) over bounded `<= 200` JSON-safe rows—zero `exec()` anywhere.

## 3. Rollout Plan, Risks & Effort Estimate

| Stage | Scope | Effort | Risk / Mitigation |
| :--- | :--- | :--- | :--- |
| 1. `sqlglot` validator + table/column check | `app/agent/sql_validator.py` + unit bypass tests | 2 days | Dialects differences (SQLite vs MySQL): validate with `read="mysql"` + unit tests against both. |
| 2. NL -> SQL generator & 1-retry loop | Replace `ToolMaker` prompt (`< 4KB`) + schema critic | 2 days | 8B models hallucinating `articles.page_number`: static `ARCHIVE_SCHEMA` check catches & guides retry cleanly. |
| 3. Execution + trusted formatter + feature flag cutover | Wire under `enable_dynamic_sql_only`, retire Python `sandbox_runner.py` | 1.5 days | Regression in complex correlations (`DA04`): either compute `corr()` cleanly via SQL covariance formula or dedicated trusted Python stats helper over bounded aggregated daily series. |

- **Total Effort**: **5.5 engineering days** (~1 week).
