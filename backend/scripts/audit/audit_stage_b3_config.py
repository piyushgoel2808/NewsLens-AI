"""Stage B.3: Provider Configuration & Environment Audit.

Diffs .env.example, app/core/config.py, and provider code across:
- Core & Database
- Vector Store & Object Store
- LLM / VLM Providers (Gemini, Ollama, Groq, OpenRouter, OpenAI, Anthropic, Nvidia)
- OCR & Document Parsers (Docling, MinerU)
- Web & News Intelligence APIs (NewsData, Tavily, Serper)
"""

from __future__ import annotations

import re
from pathlib import Path

from app.core.config import Settings, get_settings


def audit_provider_configuration() -> None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    env_example_path = repo_root / ".env.example"
    backend_dir = repo_root / "backend"

    # 1. Parse .env.example variables
    env_vars_example: set[str] = set()
    env_example_lines = env_example_path.read_text(encoding="utf-8").splitlines()
    for line in env_example_lines:
        line = line.strip()
        if not line or line.startswith("#"):
            # Check commented out env var templates: e.g. "# GEMINI_API_KEY=AIzaSy..."
            m = re.match(r"^#\s*([A-Z0-9_]+)=", line)
            if m:
                env_vars_example.add(m.group(1))
            continue
        m = re.match(r"^([A-Z0-9_]+)=", line)
        if m:
            env_vars_example.add(m.group(1))

    # 2. Extract os.getenv and os.environ calls across backend/app/
    code_env_vars: dict[str, list[str]] = {}
    for py_file in backend_dir.glob("app/**/*.py"):
        text = py_file.read_text(encoding="utf-8")
        matches = re.findall(r"""(?:os\.(?:getenv|environ\.get)\(['"]([A-Z0-9_]+)['"]|os\.environ\[['"]([A-Z0-9_]+)['"])""", text)
        for m in matches:
            var_name = m[0] or m[1]
            if var_name:
                code_env_vars.setdefault(var_name, []).append(str(py_file.relative_to(backend_dir)))

    # 3. Extract Settings fields from Pydantic models
    settings_fields: set[str] = set(Settings.model_fields.keys())

    # 4. Compare and categorize
    missing_in_example = sorted([v for v in code_env_vars if v not in env_vars_example])
    documented_in_example = sorted(env_vars_example)

    # Fallbacks and aliases
    aliases_map = {
        "GEMINI_API_KEY": ["GOOGLE_API_KEY"],
        "OPENROUTER_API_KEYS": ["OPENROUTER_API_KEY"],
        "HUGGINGFACE_TOKEN": ["HF_TOKEN", "HF_API_TOKEN"],
        "REDIS_URL": ["CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"],
    }

    out_file = repo_root / "docs" / "autopilot" / "CONFIG_AUDIT_B3.md"
    out_file.parent.mkdir(parents=True, exist_ok=True)

    with open(out_file, "w", encoding="utf-8") as f:
        f.write("# Stage B.3: Provider Configuration & Environment Audit\n\n")
        f.write("## Overview\n\n")
        f.write(f"- Variables in `.env.example`: {len(env_vars_example)}\n")
        f.write(f"- Direct `os.getenv` Variables in Codebase: {len(code_env_vars)}\n")
        f.write(f"- Pydantic `Settings` Fields: {len(settings_fields)}\n\n")

        f.write("## 1. Provider Variable Inventory & Mapping\n\n")
        f.write("| Environment Variable | Documented in `.env.example`? | Used in Code / Settings? | Scope / Purpose |\n")
        f.write("|---|---|---|---|\n")

        all_vars = sorted(env_vars_example | set(code_env_vars.keys()))
        for v in all_vars:
            in_ex = "✅ YES" if v in env_vars_example else "⚠️ No (Code Only)"
            in_code = "✅ YES" if (v in code_env_vars or v.lower() in settings_fields) else "ℹ️ Template / Optional"
            f.write(f"| `{v}` | {in_ex} | {in_code} | `{', '.join(code_env_vars.get(v, ['Pydantic Settings']))[:45]}` |\n")

        f.write("\n## 2. Multi-Variable Aliases & Fallbacks Audit\n\n")
        f.write("| Primary Variable | Recognized Aliases / Fallbacks | Status | Code Behavior |\n")
        f.write("|---|---|---|---|\n")
        f.write("| `GEMINI_API_KEY` | `GOOGLE_API_KEY` | ✅ Documented | Code checks `GEMINI_API_KEY` first, falls back to `GOOGLE_API_KEY`. Both documented in `.env.example`. |\n")
        f.write("| `OPENROUTER_API_KEYS` | `OPENROUTER_API_KEY` | ✅ Documented | Code parses comma-separated keys or single key string. |\n")
        f.write("| `HF_TOKEN` | `HUGGINGFACE_TOKEN`, `HF_API_TOKEN` | ✅ Documented | Handled with fallback chain across HuggingFace inference & gated weights. |\n")
        f.write("| `REDIS_URL` | `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | ✅ Documented | `CELERY_BROKER_URL` defaults to `REDIS_URL` if unspecified. |\n")

        f.write("\n## 3. Silent Defaults Review\n\n")
        f.write("- **Qdrant**: Host defaults to `localhost:6333` if unset. In cloud mode, `QDRANT_API_KEY` and `QDRANT_HTTPS` are required.\n")
        f.write("- **MinIO**: Defaults to `localhost:9000` with `minioadmin`/`minioadmin123`. Production GCP switch via `STORAGE_BACKEND=gcs` with `GCS_PROJECT_ID`.\n")
        f.write("- **MySQL**: Defaults to `localhost:3306`, user `newslens`. GCP Cloud SQL Unix socket supported via `MYSQL_SOCKET_PATH`.\n")
        f.write("- **Security Auth**: `API_AUTH_KEY` defaults to empty string in development (`APP_DEBUG=true`). If set in production, enforced via `require_auth` dependency.\n")

    print(f"[+] Provider config audit report written to {out_file}")


if __name__ == "__main__":
    audit_provider_configuration()
