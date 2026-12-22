"""Model registry: resolves task→provider bindings and manages provider instances.

The ModelRegistry is a singleton that reads model_config.yaml via Settings
and lazily instantiates concrete provider classes on first access. This is
the single place where provider selection happens — all other code calls
registry.get_provider(task_name) and gets back a properly-typed instance.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from collections.abc import Iterator
from typing import Any

import httpx

from app.core.config import ModelConfig, ProviderConfig, Settings, get_settings
from app.core.cost_tracker import instrument_provider
from app.core.logging import get_logger
from app.providers.base import (
    ChatModelProvider,
    DocumentLayoutProvider,
    EmbeddingProvider,
    OCREngine,
    ProviderCapability,
    ProviderError,
    VisionModelProvider,
)

logger = get_logger(__name__)

_EMBEDDING_PROVIDER_TYPES: frozenset[str] = frozenset({
    "embedding_gemma2",
    "gemma_embedding",
    "gemini_embedding",
    "google_embedding",
    "gemini_embed",
    "local_sentence_transformers",
})


def _is_embedding_provider_config(provider_id: str, cfg: ProviderConfig) -> bool:
    """Return True if a ProviderConfig represents an embedding-only model, not chat."""
    if cfg.embedding_dim is not None:
        return True
    if cfg.provider in _EMBEDDING_PROVIDER_TYPES:
        return True
    pid_l = provider_id.lower()
    model_l = (cfg.model or "").lower()
    return "embed" in pid_l or "embed" in model_l or "bge-" in model_l


def _is_ollama_model_installed(model_name: str | None, installed_tags: set[str]) -> bool:
    """Return True when the configured Ollama tag matches an installed local model."""
    if not model_name:
        return True
    m = model_name.strip().lower()
    if m in installed_tags:
        return True
    if ":" not in m and f"{m}:latest" in installed_tags:
        return True
    return m.endswith(":latest") and m[:-7] in installed_tags

AnyProvider = (
    ChatModelProvider | EmbeddingProvider | VisionModelProvider | OCREngine | DocumentLayoutProvider
)

_scoped_task_bindings: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "_scoped_task_bindings",
    default=None,
)


class ModelRegistry:
    """Singleton registry for model providers.

    Resolves task names to provider instances via model_config.yaml bindings.
    Providers are instantiated lazily and cached.
    """

    def __init__(self, settings: Settings, model_config: ModelConfig | None = None) -> None:
        self._settings = settings
        self._model_config = model_config or settings.load_model_config()
        self._instances: dict[str, AnyProvider] = {}
        self._lock = asyncio.Lock()
        self._ollama_tags_cache: dict[str, tuple[float, set[str] | None]] = {}

    def _instantiate(self, provider_id: str) -> AnyProvider:
        """Instantiate and instrument a concrete provider from its ProviderConfig."""
        return instrument_provider(self._build_provider(provider_id))

    def _build_provider(self, provider_id: str) -> AnyProvider:
        """Build a concrete provider from its ProviderConfig."""
        from app.providers.anthropic_provider import AnthropicProvider
        from app.providers.gemini_provider import GeminiProvider
        from app.providers.groq_provider import GroqProvider
        from app.providers.local_embedding_provider import LocalEmbeddingProvider
        from app.providers.ollama_provider import OllamaProvider
        from app.providers.openai_provider import OpenAIProvider

        cfg = self._model_config.providers.get(provider_id)
        if not cfg:
            raise ProviderError(f"Provider {provider_id!r} is not defined in model_config.yaml")

        provider_type = cfg.provider
        model = cfg.model or ""

        if provider_type == "ollama":
            is_laptop = provider_id == "sovereign_laptop_node" or "laptop" in provider_id
            return OllamaProvider(
                model=model,
                base_url=cfg.base_url or self._settings.ollama_base_url,
                supports_vision=cfg.supports_vision,
                max_output_tokens=cfg.max_output_tokens,
                is_reasoning_model=cfg.is_reasoning_model,
                reasoning_headroom=cfg.reasoning_headroom,
                is_laptop_node=is_laptop,
            )
        elif provider_type == "groq":
            return GroqProvider(
                model=model or "llama-3.3-70b-versatile",
                api_key=self._settings.groq_api_key,
                max_output_tokens=cfg.max_output_tokens,
                is_reasoning_model=cfg.is_reasoning_model,
                reasoning_headroom=cfg.reasoning_headroom,
            )
        elif provider_type in (
            "gemini",
            "gemini_ocr",
            "gemini_vlm",
            "gemini_vision",
            "gemini_layout",
        ):
            return GeminiProvider(
                model=model or "gemini-3.8-flash",
                api_key=self._settings.gemini_api_key or self._settings.google_api_key,
                service_account_info=self._settings.gcp_service_account_json or self._settings.gcp_service_account_key,
                base_url=cfg.base_url,
                max_output_tokens=cfg.max_output_tokens,
                is_reasoning_model=cfg.is_reasoning_model,
                reasoning_headroom=cfg.reasoning_headroom,
            )
        elif provider_type == "anthropic":
            return AnthropicProvider(
                model=model,
                api_key=self._settings.anthropic_api_key,
            )
        elif provider_type == "openai":
            return OpenAIProvider(
                model=model,
                api_key=self._settings.openai_api_key,
                max_output_tokens=cfg.max_output_tokens,
                is_reasoning_model=cfg.is_reasoning_model,
                reasoning_headroom=cfg.reasoning_headroom,
            )
        elif provider_type == "openrouter":
            from app.providers.openrouter_provider import OpenRouterProvider

            keys = self._settings.get_openrouter_keys()
            if not keys:
                raise ProviderError(
                    "OpenRouter API keys not configured. Set OPENROUTER_API_KEYS in .env"
                )
            return OpenRouterProvider(
                model=model,
                api_keys=keys,
                base_url=cfg.base_url or self._settings.openrouter_base_url,
                supports_vision=cfg.supports_vision,
                context_window=cfg.context_window or 128000,
                max_output_tokens=cfg.max_output_tokens,
                is_reasoning_model=cfg.is_reasoning_model,
                reasoning_headroom=cfg.reasoning_headroom,
            )
        elif provider_type in ("nvidia", "nvidia_nim"):
            from app.providers.nvidia_provider import NvidiaProvider

            return NvidiaProvider(
                model=model,
                api_key=self._settings.nvidia_api_key,
                base_url=cfg.base_url or self._settings.nvidia_base_url,
                supports_vision=cfg.supports_vision,
                context_window=cfg.context_window or 128000,
                max_output_tokens=cfg.max_output_tokens,
                is_reasoning_model=cfg.is_reasoning_model,
                reasoning_headroom=cfg.reasoning_headroom,
            )
        elif provider_type in ("google_cloud_vision", "gcp_vision", "google_vision"):
            from app.providers.google_vision_provider import GoogleCloudVisionOCR

            return GoogleCloudVisionOCR(
                service_account_info=self._settings.gcp_service_account_json or self._settings.gcp_service_account_key,
                api_key=self._settings.google_api_key or self._settings.gemini_api_key,
            )
        elif provider_type == "local_sentence_transformers":
            if getattr(self._settings, "render_free_tier", False):
                # On Render Free Tier (512MB RAM), local PyTorch SentenceTransformer cannot be loaded.
                # Auto-fallback to EmbeddingGemma2 (remote Ollama / HF Cloud API) or GeminiEmbeddingProvider.
                if self._settings.laptop_node_enabled or self._settings.hf_api_token:
                    from app.providers.embedding_gemma_provider import EmbeddingGemma2Provider
                    logger.info("Render Free Tier: Rerouting local_sentence_transformers to EmbeddingGemma2 remote/cloud provider")
                    return EmbeddingGemma2Provider(
                        model_name="google/embeddinggemma-2",
                        ollama_model="embeddinggemma-2",
                        base_url=self._settings.laptop_tunnel_url or self._settings.ollama_base_url,
                        dimensions=768,
                    )
                if self._settings.gemini_api_key:
                    from app.providers.gemini_embedding_provider import GeminiEmbeddingProvider
                    logger.info("Render Free Tier: Rerouting local_sentence_transformers to GeminiEmbeddingProvider")
                    return GeminiEmbeddingProvider(
                        model="gemini-embedding-001",
                        embedding_dim=768,
                        api_key=self._settings.gemini_api_key or self._settings.google_api_key,
                    )
            return LocalEmbeddingProvider(model=model or "BAAI/bge-m3")
        elif provider_type in ("embedding_gemma2", "gemma_embedding"):
            from app.providers.embedding_gemma_provider import EmbeddingGemma2Provider

            return EmbeddingGemma2Provider(
                model_name=model or "google/embeddinggemma-2",
                ollama_model=getattr(cfg, "ollama_model", "embeddinggemma-2") or "embeddinggemma-2",
                base_url=cfg.base_url or self._settings.ollama_base_url,
                dimensions=cfg.embedding_dim or 768,
            )
        elif provider_type in ("gemini_embedding", "google_embedding", "gemini_embed"):
            from app.providers.gemini_embedding_provider import GeminiEmbeddingProvider

            return GeminiEmbeddingProvider(
                model=model or "gemini-embedding-001",
                embedding_dim=cfg.embedding_dim or 768,
                api_key=self._settings.gemini_api_key or self._settings.google_api_key,
                service_account_info=self._settings.gcp_service_account_json or self._settings.gcp_service_account_key,
                project_id=self._settings.gcp_project_id,
                base_url=cfg.base_url,
            )
        elif provider_type in ("docling_cloud", "docling_cloud_parser"):
            from app.ingestion.parsers.docling import DoclingLayoutParser

            return DoclingLayoutParser(
                is_cloud=True,
                service_url=self._settings.docling_service_url,
                api_key=self._settings.docling_api_key,
            )
        elif provider_type in ("docling", "docling_parser"):
            from app.ingestion.parsers.docling import DoclingLayoutParser

            return DoclingLayoutParser(is_cloud=False)
        else:
            raise ProviderError(
                f"Unknown provider type {provider_type!r} for {provider_id!r}. "
                "Supported: gemini, gemini_embedding, google_cloud_vision, ollama, groq, anthropic, openai, openrouter, nvidia, "
                "local_sentence_transformers, docling, docling_cloud"
            )

    @contextlib.contextmanager
    def scoped_task_bindings(self, overrides: dict[str, str]) -> Iterator[None]:
        """ContextVar-isolated task_bindings override safe across concurrent async requests."""
        current = _scoped_task_bindings.get() or {}
        merged = {**current, **overrides}
        token = _scoped_task_bindings.set(merged)
        try:
            yield
        finally:
            _scoped_task_bindings.reset(token)

    def get_provider(self, task: str) -> AnyProvider:
        """Return the provider bound to the given task.

        Instantiates and caches the provider on first call.

        Args:
            task: Task name (e.g. 'query_planner', 'embedding', 'ocr').

        Raises:
            ProviderError: If no binding exists or provider cannot be created.
        """
        scoped = _scoped_task_bindings.get()
        binding_id = None
        if scoped:
            if task in scoped and scoped[task] in self._model_config.providers:
                binding_id = scoped[task]
            elif task == "synthesizer" and "answerer" in scoped and scoped["answerer"] in self._model_config.providers:
                binding_id = scoped["answerer"]
            elif task == "answerer" and "synthesizer" in scoped and scoped["synthesizer"] in self._model_config.providers:
                binding_id = scoped["synthesizer"]
            elif task == "query_condenser" and "query_condenser" in scoped and scoped["query_condenser"] in self._model_config.providers:
                binding_id = scoped["query_condenser"]

        if binding_id:
            provider_id = binding_id
            provider_config = self._model_config.providers[provider_id]
        else:
            provider_config = self._model_config.get_provider_for_task(task)
            provider_id = self._model_config.get_binding_for_task(task) or self._model_config.task_bindings.get(task, "")

        if provider_id in self._instances:
            return self._instances[provider_id]

        # Synchronous instantiation (safe — only happens once per provider_id)
        instance = self._instantiate(provider_id)
        self._instances[provider_id] = instance
        logger.info(
            "Provider instantiated",
            extra={
                "task": task,
                "provider_id": provider_id,
                "provider_type": provider_config.provider,
                "model": provider_config.model,
            },
        )
        return instance

    def get_provider_by_id(self, provider_id: str) -> AnyProvider:
        """Return a provider directly by its configured provider ID."""
        if provider_id in self._instances:
            return self._instances[provider_id]
        instance = self._instantiate(provider_id)
        self._instances[provider_id] = instance
        return instance

    def get_chat_provider(self, model_name_or_id: str | None = None) -> ChatModelProvider:
        """Return a ChatModelProvider instance by name, ID, alias, or bound default."""
        if not model_name_or_id:
            try:
                provider = self.get_provider("answerer")
            except Exception:
                provider = self.get_provider("synthesizer")
            if isinstance(provider, ChatModelProvider):
                return provider
            raise ProviderError("Bound 'answerer'/'synthesizer' provider does not implement ChatModelProvider")

        target_id = model_name_or_id.strip()

        # Handle Sovereign Laptop Node dynamic sub-model overrides (e.g. laptop:deepseek-r1:14b)
        if target_id.startswith("laptop:") or target_id == "sovereign_laptop_node":
            from app.api.routers.settings import get_laptop_node_runtime_state
            from app.providers.ollama_provider import OllamaProvider

            state = get_laptop_node_runtime_state()
            if not state.get("enabled"):
                raise ProviderError("Host Laptop Local LLM is currently turned OFF by the administrator.")

            if target_id.startswith("laptop:"):
                sub_model = target_id.split("laptop:", 1)[1].strip() or state.get("default_model", "llama3.1:8b")
            else:
                sub_model = state.get("default_model") or "llama3.1:8b"

            tunnel_url = state.get("tunnel_url") or self._settings.laptop_tunnel_url or self._settings.ollama_base_url
            return instrument_provider(
                OllamaProvider(
                    model=sub_model,
                    base_url=tunnel_url,
                    supports_vision=True,
                    is_laptop_node=True,
                )
            )

        # 1. Exact match in configured providers
        if target_id in self._model_config.providers:
            cfg = self._model_config.providers[target_id]
            if _is_embedding_provider_config(target_id, cfg):
                raise ProviderError(
                    f"Provider {target_id!r} ({cfg.model}) is an embedding model and cannot be used for chat"
                )
            provider = self.get_provider_by_id(target_id)
            if isinstance(provider, ChatModelProvider):
                return provider

        # 2. Alias resolution
        alias_map = {
            "gemini": "gemini_flash",
            "gemini_flash": "gemini_flash",
            "gemini_pro": "gemini_pro",
            "groq": "groq_compound",
            "groq_compound": "groq_compound",
            "groq_qwen": "groq_qwen",
            "groq_llama": "groq_compound",
            "groq_gpt_oss": "groq_gpt_oss",
            "ollama": "ollama_llama3",
            "ollama_chat": "ollama_llama3",
            "ollama_llama": "ollama_llama3",
            "ollama_llama3": "ollama_llama3",
            "llama": "ollama_llama3",
            "llama3": "ollama_llama3",
            "llama3.1": "ollama_llama3",
            "ollama_qwen3vl": "ollama_qwen3vl",
            "qwen3vl": "ollama_qwen3vl",
            "qwen3-vl": "ollama_qwen3vl",
            "ollama_vlm": "ollama_vlm",
            "qwen": "ollama_vlm",
            "qwen2.5vl": "ollama_vlm",
            "ollama_nemotron": "ollama_nemotron",
            "nemotron": "ollama_nemotron",
            "nvidia": "ollama_nemotron",
            "ollama_deepseek": "ollama_deepseek",
            "deepseek": "ollama_deepseek",
            "openai": "openai_gpt4o",
            "openai_gpt4o": "openai_gpt4o",
            "openai_gpt4o_mini": "openai_gpt4o_mini",
            "gpt4o": "openai_gpt4o",
            "gpt4o_mini": "openai_gpt4o_mini",
            "anthropic": "anthropic_sonnet",
            "gemma": "openrouter_gemma4_26b",
            "gemma4": "openrouter_gemma4_26b",
            "gemma4:12b": "openrouter_gemma4_26b",
            "gemma4:26b": "openrouter_gemma4_26b",
            "ollama_gemma4_12b": "openrouter_gemma4_26b",
            "ollama_gemma4_26b": "openrouter_gemma4_26b",
            "openrouter": "openrouter_gemma4_26b",
            "openrouter_gemma": "openrouter_gemma4_26b",
            "openrouter_gemma4_26b": "openrouter_gemma4_26b",
            "openrouter_nemotron": "openrouter_nemotron",
        }
        if target_id.lower() in alias_map:
            resolved_id = alias_map[target_id.lower()]
            if resolved_id in self._model_config.providers:
                provider = self.get_provider_by_id(resolved_id)
                if isinstance(provider, ChatModelProvider):
                    return provider

        # 3. Dynamic provider instantiation based on prefix/content
        if "openrouter" in target_id.lower() or ("/" in target_id and not target_id.startswith("http")):
            from app.providers.openrouter_provider import OpenRouterProvider

            keys = self._settings.get_openrouter_keys()
            if not keys:
                raise ProviderError(
                    "OpenRouter API keys not configured. Set OPENROUTER_API_KEYS in .env"
                )
            m_name = "google/gemma-4-26b-a4b-it:free"
            if "nemotron" in target_id.lower():
                m_name = "nvidia/nemotron-3.5-lightning:free"
            elif "/" in target_id:
                m_name = target_id
            return OpenRouterProvider(
                model=m_name,
                api_keys=keys,
                base_url=self._settings.openrouter_base_url,
            )
        elif "gemma" in target_id.lower():
            from app.providers.ollama_provider import OllamaProvider

            m_name = "gemma4:26b" if "26b" in target_id.lower() else "gemma4:12b"
            return OllamaProvider(
                model=m_name,
                base_url=self._settings.ollama_base_url,
                supports_vision="26b" in target_id.lower(),
            )
        elif "gemini" in target_id.lower():
            from app.providers.gemini_provider import GeminiProvider

            return GeminiProvider(
                model=target_id if target_id.startswith("gemini-") else "gemini-3.7-flash",
                api_key=self._settings.gemini_api_key or self._settings.google_api_key,
            )
        elif (
            "groq" in target_id.lower()
            or "qwen" in target_id.lower()
            or "llama" in target_id.lower()
        ):
            from app.providers.groq_provider import GroqProvider

            is_full_model_name = "/" in target_id or "-" in target_id
            m_name = target_id if is_full_model_name else "groq/compound"
            return GroqProvider(
                model=m_name,
                api_key=self._settings.groq_api_key,
            )
        elif "nemotron" in target_id.lower():
            from app.providers.ollama_provider import OllamaProvider

            return OllamaProvider(
                model="nemotron-3.5-lightning:latest",
                base_url=self._settings.ollama_base_url,
            )
        elif "deepseek" in target_id.lower():
            from app.providers.ollama_provider import OllamaProvider

            return OllamaProvider(
                model="deepseek-r1:14b",
                base_url=self._settings.ollama_base_url,
            )
        elif "openai" in target_id.lower() or "gpt" in target_id.lower():
            from app.providers.openai_provider import OpenAIProvider

            m_name = "gpt-4o-mini" if "mini" in target_id.lower() else "gpt-4o"
            return OpenAIProvider(
                model=m_name,
                api_key=self._settings.openai_api_key,
            )
        elif "openrouter" in target_id.lower() or "/" in target_id:
            from app.providers.openrouter_provider import OpenRouterProvider

            keys = self._settings.get_openrouter_keys()
            if not keys:
                raise ProviderError(
                    "OpenRouter API keys not configured. Set OPENROUTER_API_KEYS in .env"
                )
            m_name = "google/gemma-4-26b-a4b-it:free"
            if "nemotron" in target_id.lower():
                m_name = "nvidia/nemotron-3.5-lightning:free"
            elif "/" in target_id:
                m_name = target_id
            return OpenRouterProvider(
                model=m_name,
                api_keys=keys,
                base_url=self._settings.openrouter_base_url,
            )
        elif "ollama" in target_id.lower():
            from app.providers.ollama_provider import OllamaProvider

            return OllamaProvider(
                model=target_id,
                base_url=self._settings.ollama_base_url,
            )

        # Fallback to bound answerer
        fallback = self.get_provider("answerer")
        if isinstance(fallback, ChatModelProvider):
            return fallback
        raise ProviderError(f"Could not resolve chat provider for {model_name_or_id!r}")

    def _get_installed_ollama_tags(self, base_url: str) -> set[str] | None:
        """Query local Ollama /api/tags synchronously with a short TTL cache.

        Returns None when Ollama is unreachable or errors so offline callers can handle gracefully.
        """
        key = base_url.rstrip("/")
        now = time.monotonic()
        cached = self._ollama_tags_cache.get(key)
        if cached is not None and (now - cached[0]) < 30.0:
            return cached[1]

        tags: set[str] | None = None
        try:
            resp = httpx.get(f"{key}/api/tags", timeout=0.5)
            if resp.status_code == 200:
                data = resp.json()
                tags = {
                    str(m.get("name", "")).strip().lower()
                    for m in (data.get("models") or [])
                    if isinstance(m, dict) and m.get("name")
                }
        except Exception:
            tags = None

        self._ollama_tags_cache[key] = (now, tags)
        return tags

    def get_chat_failover_candidates(self, prefer_local: bool = False) -> list[str]:
        """Return an ordered list of configured chat provider IDs suitable for failover.

        Filters out embedding models and unpulled local Ollama tags (when Ollama /api/tags
        responds), ordered by local-first or cloud-first preference.
        """
        cloud_priority = [
            "gemini_flash",
            "nvidia_nemotron",
            "groq_compound",
            "groq_qwen",
            "openai_gpt4o_mini",
            "gemini_vision",
            "gemini_pro",
            "openai_gpt4o",
        ]
        local_priority = [
            "ollama_llama3",
            "ollama_chat",
            "ollama_deepseek",
            "ollama_gemma4_e4b",
            "ollama_gemma4_12b",
            "ollama_nemotron",
            "ollama_vlm",
        ]

        ordered_keys = (local_priority + cloud_priority) if prefer_local else (cloud_priority + local_priority)

        raw_candidates: list[str] = [k for k in ordered_keys if k in self._model_config.providers]

        # Append any other configured chat-capable providers not in standard list (excluding openrouter)
        chat_types = {"ollama", "groq", "gemini", "nvidia", "openai", "anthropic"}
        for pid, cfg in self._model_config.providers.items():
            if cfg.provider in chat_types and pid not in raw_candidates:
                raw_candidates.append(pid)

        filtered: list[str] = []
        for pid in raw_candidates:
            cfg = self._model_config.providers[pid]
            if _is_embedding_provider_config(pid, cfg):
                continue
            if cfg.provider == "ollama":
                installed = self._get_installed_ollama_tags(
                    cfg.base_url or self._settings.ollama_base_url
                )
                if installed is not None and not _is_ollama_model_installed(cfg.model, installed):
                    continue
            filtered.append(pid)

        return filtered

    def invalidate_task(self, task: str) -> None:
        """Reload configuration for the specified task."""
        self._instances.clear()
        object.__setattr__(self._settings, "_model_config_data", None)
        self._model_config = self._settings.load_model_config()

    def invalidate_all(self) -> None:
        """Clear cached provider instances and reload configuration from disk."""
        self._instances.clear()
        object.__setattr__(self._settings, "_model_config_data", None)
        self._model_config = self._settings.load_model_config()

    def validate_task_capability(self, task: str, required: str) -> None:
        """Validate that the provider bound to a task has a required capability.

        Args:
            task: Task name.
            required: Capability attribute name (e.g. 'supports_vision').

        Raises:
            ProviderError: If the provider lacks the required capability.
        """
        provider = self.get_provider(task)
        cap = getattr(provider, "capability", None)
        if (
            cap is not None
            and isinstance(cap, ProviderCapability)
            and not getattr(cap, required, False)
        ):
            raise ProviderError(
                f"Provider bound to task {task!r} does not support {required}. "
                f"Check the task_bindings in model_config.yaml and ensure "
                f"the selected provider has '{required}: true'."
            )

    async def get_available_providers(self) -> list[dict[str, Any]]:
        """Introspect all configured providers and check reachability.

        Returns rich provider metadata with specific names, descriptions, and reachability.
        """
        display_names = {
            "gemini_flash": "Google Gemini 2.5 Flash (AI Studio)",
            "gemini_pro": "Google Gemini 2.5 Pro (AI Studio)",
            "gemini_flash_lite": "Google Gemini 2.5 Flash-Lite (AI Studio)",
            "gemini_2_flash": "Google Gemini 2.0 Flash (AI Studio)",
            "gemini_vision": "Google Gemini 2.5 Flash Vision (VLM)",
            "openrouter_gemma4_26b": "Google Gemma 4 26B (OpenRouter)",
            "openrouter_nemotron": "NVIDIA Nemotron 3.5 Lightning (OpenRouter)",
            "google_cloud_vision": "Google Cloud Vision OCR",
            "ollama_qwen3vl": "Qwen 3 VL (Local Vision)",
            "groq_compound": "Groq Compound AI (Ultra-Fast)",
            "groq_qwen": "Groq Qwen 3.6 27B (Reasoning)",
            "groq_gpt_oss": "Groq OpenAI GPT-OSS 120B",
            "ollama_nemotron": "NVIDIA Nemotron 3.5 Lightning (Local 25GB)",
            "ollama_deepseek": "DeepSeek R1 14B (Local Reasoning)",
            "ollama_llama3": "Meta Llama 3.1 8B (Local)",
            "ollama_chat": "Meta Llama 3.1 8B (Local Chat)",
            "ollama_vlm": "Qwen 2.5 VL 7B (Local Vision)",
            "openai_gpt4o": "OpenAI GPT-4o (Omni)",
            "openai_gpt4o_mini": "OpenAI GPT-4o Mini",
            "nvidia_nemotron": "NVIDIA Nemotron 3.5 Lightning (Hosted NIM)",
            "nvidia_llama_vision": "NVIDIA Meta Llama 3.2 11B Vision (Hosted NIM)",
            "docling_parser": "Docling Document Layout Engine (Local)",
            "docling_cloud_parser": "IBM Docling Cloud (Hosted SaaS API)",
            "mineru_parser": "MinerU Magic-PDF Layout Engine",
            "local_embed_bge": "BAAI BGE-M3 Multilingual Embedding",
            "gemini_embedding": "Google Gemini Embedding 001 (Cloud MRL 768d → article_chunks_v2)",
        }

        local_providers = (
            "ollama",
            "local_sentence_transformers",
            "docling",
            "mineru",
            "tesseract",
        )

        results: list[dict[str, Any]] = []
        for provider_id, cfg in self._model_config.providers.items():
            is_reachable = await self._check_reachable(provider_id, cfg.provider)
            fallback_name = f"{cfg.provider.title()} ({cfg.model or provider_id})"
            name_label = display_names.get(provider_id, fallback_name)
            results.append(
                {
                    "id": provider_id,
                    "name": name_label,
                    "provider": cfg.provider,
                    "model": cfg.model,
                    "is_local": cfg.provider in local_providers,
                    "is_reachable": is_reachable,
                    "capabilities": {
                        "supports_vision": cfg.supports_vision,
                        "supports_tool_use": cfg.supports_tool_use,
                        "context_window": cfg.context_window,
                        "embedding_dim": cfg.embedding_dim,
                    },
                }
            )
        return results

    async def _check_reachable(self, provider_id: str, provider_type: str) -> bool | None:
        """Quick reachability check for a provider. Returns None on timeout."""
        try:
            if provider_type == "ollama":
                cfg = self._model_config.providers[provider_id]
                base_url = (cfg.base_url or self._settings.ollama_base_url).rstrip("/")
                async with httpx.AsyncClient(timeout=2.0) as client:
                    r = await client.get(f"{base_url}/api/tags")
                    if r.status_code != 200:
                        return False
                    models = {
                        str(m.get("name", "")).strip().lower()
                        for m in (r.json().get("models") or [])
                        if isinstance(m, dict) and m.get("name")
                    }
                    return _is_ollama_model_installed(cfg.model, models)
            elif provider_type == "gemini":
                return bool(self._settings.gemini_api_key or self._settings.google_api_key)
            elif provider_type in ("gemini_embedding", "google_embedding"):
                return bool(
                    self._settings.gemini_api_key
                    or self._settings.google_api_key
                    or self._settings.gcp_service_account_json
                    or self._settings.gcp_service_account_key
                )
            elif provider_type == "google_cloud_vision":
                return bool(self._settings.google_application_credentials or self._settings.google_api_key or self._settings.gemini_api_key)
            elif provider_type == "openrouter":
                return bool(self._settings.get_openrouter_keys())
            elif provider_type == "groq":
                return bool(self._settings.groq_api_key)
            elif provider_type == "anthropic":
                return bool(self._settings.anthropic_api_key)
            elif provider_type == "openai":
                return bool(self._settings.openai_api_key)
            elif provider_type in ("nvidia", "nvidia_nim"):
                return bool(self._settings.nvidia_api_key)
            elif provider_type in ("docling_cloud", "docling_cloud_parser"):
                return bool(self._settings.docling_api_key)
            elif provider_type in ("local_sentence_transformers", "tesseract", "docling", "docling_parser"):
                return True  # Always "reachable" (local, no network needed)
            else:
                return None
        except (httpx.ConnectError, httpx.TimeoutException):
            return False
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_registry: ModelRegistry | None = None


def get_registry() -> ModelRegistry:
    """Return the singleton ModelRegistry. Initialised on first call."""
    global _registry
    if _registry is None:
        _registry = ModelRegistry(get_settings())
    return _registry


def reset_registry() -> None:
    """Reset the singleton (used in tests)."""
    global _registry
    _registry = None
