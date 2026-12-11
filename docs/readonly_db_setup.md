# Read-Only MySQL User Setup (`MYSQL_READONLY_USER`)

Because `F-06` hardened [`Settings.mysql_readonly_url`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/config.py#L642-L662) and [`sandbox_runner.py`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/sandbox_runner.py), `dynamic_analysis` (**ToolMaker**) refuses to fall back to the read-write `MYSQL_USER` and fails closed whenever dedicated read-only database credentials are missing or cannot enforce `SET SESSION TRANSACTION READ ONLY`.

---

## 1. Required Environment Variables

Configure these in `.env` (or your container/secret manager) for each target database:

```env
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_DB=newslens
MYSQL_READONLY_USER=newslens_ro
MYSQL_READONLY_PASSWORD=<strong-unique-readonly-password>
```

Optional transport settings inherited from [`Settings`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/config.py#L480-L492):

- `MYSQL_SOCKET_PATH` — Unix socket path (if not connecting over TCP).
- `MYSQL_SSL` — set `true` to append `&ssl=true` to the generated `mysql+aiomysql://` DSN.

> **Invariant:** `MYSQL_READONLY_USER` **must be non-empty and must differ from `MYSQL_USER`**. If unset or equal to `MYSQL_USER`, `Settings.mysql_readonly_url` returns `""` and `SandboxedExecutor` / `dynamic_analysis` aborts with a clear configuration error rather than exposing read-write database credentials to LLM-generated Python code.

---

## 2. Least-Privilege SQL Grants (MySQL 8.0+)

Run as MySQL `root` (or an admin account with `GRANT OPTION`) against your instance:

```sql
-- 1. Create the dedicated read-only principal (restrict host as appropriate: '%' for Docker bridges, 'localhost' for local unix/TCP)
CREATE USER IF NOT EXISTS 'newslens_ro'@'%'
  IDENTIFIED BY '<strong-unique-readonly-password>';

-- Remove any inherited privileges before granting explicit read-only access
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'newslens_ro'@'%';

-- 2. Grant strictly SELECT and SHOW VIEW on the application database(s)
GRANT SELECT, SHOW VIEW ON `newslens`.* TO 'newslens_ro'@'%';

-- Optional: grant read-only access to the test database if running live dynamic_analysis integration checks
GRANT SELECT, SHOW VIEW ON `newslens_test`.* TO 'newslens_ro'@'%';

-- 3. Never grant SUPER, FILE, PROCESS, INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, or TRIGGER
FLUSH PRIVILEGES;
```

If connecting via `127.0.0.1` instead of Docker bridge host `%`, verify `'newslens_ro'@'%'` matches or also provision `'newslens_ro'@'127.0.0.1'` and `'newslens_ro'@'localhost'` with the same `GRANT SELECT, SHOW VIEW` privileges.

---

## 3. Defense-in-Depth Runtime Guarantees

When `MYSQL_READONLY_USER` is configured:

1. [`Settings.mysql_readonly_url`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/config.py#L642-L662) constructs `mysql+aiomysql://<ro_user>:<ro_pwd>@...`.
2. [`sandbox_runner.py`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/sandbox_runner.py) executes `SET SESSION TRANSACTION READ ONLY` on every non-SQLite connection and fails closed if that fails.
3. [`_ReadOnlySessionProxy`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/sandbox_runner.py) validates every statement via `_validate_readonly_sql`, stripping comments (`/*...*/`, `--`, `#`) and quoted literals, blocking multi-statement `;`, DDL/DML keywords (`INSERT`, `UPDATE`, `DELETE`, `CREATE`, `DROP`, `ALTER`, `REPLACE`, etc.), and allowing only single-statement `SELECT` / `WITH` queries.

---

## 4. Verification

Confirm the read-only account works and cannot write:

```bash
mysql -h 127.0.0.1 -P 3306 -u newslens_ro -p -D newslens -e "
  SET SESSION TRANSACTION READ ONLY;
  SELECT COUNT(*) AS article_count FROM articles;
"
```

Expected write-rejection check:

```bash
mysql -h 127.0.0.1 -P 3306 -u newslens_ro -p -D newslens -e "DELETE FROM articles WHERE id = -1;"
# Expected: ERROR 1142 (42000): DELETE command denied to user 'newslens_ro'@'...' for table 'articles'
```
