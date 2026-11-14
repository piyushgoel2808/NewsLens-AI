# Stage B.3: Provider Configuration & Environment Audit

## Overview

- Variables in `.env.example`: 67
- Direct `os.getenv` Variables in Codebase: 17
- Pydantic `Settings` Fields: 102

## 1. Provider Variable Inventory & Mapping

| Environment Variable | Documented in `.env.example`? | Used in Code / Settings? | Scope / Purpose |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `API_AUTH_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `APP_DEBUG` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `APP_LOG_LEVEL` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `APP_NAME` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `APP_SECRET_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `APP_WORKERS` | ✅ YES | ℹ️ Template / Optional | `Pydantic Settings` |
| `CELERY_BROKER_URL` | ✅ YES | ℹ️ Template / Optional | `Pydantic Settings` |
| `CELERY_CONCURRENCY` | ⚠️ No (Code Only) | ✅ YES | `app/run_worker.py` |
| `CELERY_RESULT_BACKEND` | ✅ YES | ℹ️ Template / Optional | `Pydantic Settings` |
| `CELERY_SOFT_TIME_LIMIT` | ⚠️ No (Code Only) | ✅ YES | `app/run_worker.py` |
| `CELERY_TIME_LIMIT` | ⚠️ No (Code Only) | ✅ YES | `app/run_worker.py` |
| `CLOUD_S3_ACCESS_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `CLOUD_S3_ENDPOINT` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `CLOUD_S3_SECRET_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `CLOUD_S3_SECURE` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `CORS_ALLOWED_ORIGINS` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `DOCLING_API_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `DOCLING_SERVICE_URL` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `ENABLE_MODEL_PREWARM` | ⚠️ No (Code Only) | ✅ YES | `app/api/main.py` |
| `FRONTEND_PORT` | ✅ YES | ℹ️ Template / Optional | `Pydantic Settings` |
| `GCS_BUCKET_ORIGINALS` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `GCS_BUCKET_PAGES` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `GCS_PROJECT_ID` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `GEMINI_API_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `GOOGLE_API_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `GOOGLE_APPLICATION_CREDENTIALS` | ⚠️ No (Code Only) | ✅ YES | `app/providers/google_vision_provider.py, app/` |
| `GROQ_API_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `HF_API_TOKEN` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `HF_TOKEN` | ✅ YES | ✅ YES | `app/core/config.py` |
| `HUGGINGFACE_HUB_TOKEN` | ⚠️ No (Code Only) | ✅ YES | `app/core/config.py` |
| `HUGGINGFACE_TOKEN` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `HUGGING_FACE_HUB_TOKEN` | ⚠️ No (Code Only) | ✅ YES | `app/core/config.py` |
| `K_SERVICE` | ⚠️ No (Code Only) | ✅ YES | `app/core/config.py, app/providers/gemini_prov` |
| `LAPTOP_ADMIN_PIN` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `LAPTOP_BRIDGE_SECRET` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `LAPTOP_DEFAULT_MODEL` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `LAPTOP_NODE_ENABLED` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `LAPTOP_TUNNEL_URL` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MINIO_ACCESS_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MINIO_BUCKET_ORIGINALS` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MINIO_BUCKET_PAGES` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MINIO_ENDPOINT` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MINIO_SECRET_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MINIO_SECURE` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MODEL_CONFIG_PATH` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MYSQL_DB` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MYSQL_HOST` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MYSQL_PASSWORD` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MYSQL_PORT` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MYSQL_ROOT_PASSWORD` | ✅ YES | ℹ️ Template / Optional | `Pydantic Settings` |
| `MYSQL_SOCKET_PATH` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `MYSQL_USER` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `NEWSDATA_API_KEY` | ✅ YES | ✅ YES | `app/retrieval/web_search.py` |
| `NVIDIA_API_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `NVIDIA_BASE_URL` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `OLLAMA_BASE_URL` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `OLLAMA_MODEL` | ✅ YES | ℹ️ Template / Optional | `Pydantic Settings` |
| `OPENAI_API_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `OPENROUTER_API_KEYS` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `OPENROUTER_BASE_URL` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `PATH` | ⚠️ No (Code Only) | ✅ YES | `app/agent/sandbox.py` |
| `PORT` | ⚠️ No (Code Only) | ✅ YES | `app/run_worker.py` |
| `PYTHONPATH` | ⚠️ No (Code Only) | ✅ YES | `app/agent/sandbox.py, app/agent/sandbox.py` |
| `QDRANT_API_KEY` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `QDRANT_COLLECTION_NAME` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `QDRANT_COLLECTION_NAME_V2` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `QDRANT_HOST` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `QDRANT_HTTPS` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `QDRANT_PORT` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `RATE_LIMIT_RPM` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `REDIS_URL` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `RENDER_FREE_TIER` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `SERPER_API_KEY` | ✅ YES | ✅ YES | `app/retrieval/web_search.py` |
| `STORAGE_BACKEND` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `TAVILY_API_KEY` | ✅ YES | ✅ YES | `app/retrieval/web_search.py` |
| `TESTING` | ✅ YES | ✅ YES | `app/providers/gemini_provider.py` |
| `TRUST_FORWARDED_FOR` | ✅ YES | ✅ YES | `Pydantic Settings` |
| `USE_VERTEX_AI` | ⚠️ No (Code Only) | ✅ YES | `app/providers/gemini_provider.py, app/provide` |

## 2. Multi-Variable Aliases & Fallbacks Audit

| Primary Variable | Recognized Aliases / Fallbacks | Status | Code Behavior |
|---|---|---|---|
| `GEMINI_API_KEY` | `GOOGLE_API_KEY` | ✅ Documented | Code checks `GEMINI_API_KEY` first, falls back to `GOOGLE_API_KEY`. Both documented in `.env.example`. |
| `OPENROUTER_API_KEYS` | `OPENROUTER_API_KEY` | ✅ Documented | Code parses comma-separated keys or single key string. |
| `HF_TOKEN` | `HUGGINGFACE_TOKEN`, `HF_API_TOKEN` | ✅ Documented | Handled with fallback chain across HuggingFace inference & gated weights. |
| `REDIS_URL` | `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | ✅ Documented | `CELERY_BROKER_URL` defaults to `REDIS_URL` if unspecified. |

## 3. Silent Defaults Review

- **Qdrant**: Host defaults to `localhost:6333` if unset. In cloud mode, `QDRANT_API_KEY` and `QDRANT_HTTPS` are required.
- **MinIO**: Defaults to `localhost:9000` with `minioadmin`/`minioadmin123`. Production GCP switch via `STORAGE_BACKEND=gcs` with `GCS_PROJECT_ID`.
- **MySQL**: Defaults to `localhost:3306`, user `newslens`. GCP Cloud SQL Unix socket supported via `MYSQL_SOCKET_PATH`.
- **Security Auth**: `API_AUTH_KEY` defaults to empty string in development (`APP_DEBUG=true`). If set in production, enforced via `require_auth` dependency.
