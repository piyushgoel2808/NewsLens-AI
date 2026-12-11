"""Token Cost Accountant & Budget Guardrails.

Provides pricing catalog across Anthropic, OpenAI, Groq, and zero-cost local providers.
Enforces per-query budget guardrails and exports real-time Prometheus cost counters.
"""

from __future__ import annotations

import contextlib
import functools
from dataclasses import dataclass
from typing import Any

from app.core.logging import get_logger
from app.core.metrics import record_llm_tokens_and_cost

logger = get_logger(__name__)


class BudgetExceededError(Exception):
    """Raised when an agent query exceeds the configured monetary or token limit."""


@dataclass(frozen=True)
class ModelPrice:
    input_usd_per_million: float
    output_usd_per_million: float


# Official pricing rates (USD per million tokens)
PRICING_CATALOG: dict[str, ModelPrice] = {
    # Anthropic
    "claude-3-5-sonnet": ModelPrice(3.00, 15.00),
    "claude-3-7-sonnet": ModelPrice(3.00, 15.00),
    "claude-3-5-haiku": ModelPrice(0.80, 4.00),
    "claude-3-opus": ModelPrice(15.00, 75.00),
    # OpenAI
    "gpt-4o": ModelPrice(2.50, 10.00),
    "gpt-4o-mini": ModelPrice(0.15, 0.60),
    "text-embedding-3-large": ModelPrice(0.13, 0.0),
    "text-embedding-3-small": ModelPrice(0.02, 0.0),
    # Groq
    "llama-3.3-70b-versatile": ModelPrice(0.59, 0.79),
    "llama-3.1-8b-instant": ModelPrice(0.05, 0.08),
    "mixtral-8x7b-32768": ModelPrice(0.24, 0.24),
    # Google Gemini (Official Google AI Studio Pricing Rates)
    "gemini-2.5-flash": ModelPrice(0.075, 0.30),
    "gemini-2.0-flash": ModelPrice(0.075, 0.30),
    "gemini-1.5-flash": ModelPrice(0.075, 0.30),
    "gemini-3.8-flash": ModelPrice(0.075, 0.30),
    "gemini-3.5-flash": ModelPrice(0.075, 0.30),
    "gemini-flash": ModelPrice(0.075, 0.30),
    "gemini-2.5-pro": ModelPrice(1.25, 5.00),
    "gemini-1.5-pro": ModelPrice(1.25, 5.00),
    "gemini-3.1-pro": ModelPrice(1.25, 5.00),
    "gemini-pro": ModelPrice(1.25, 5.00),
    "gemini-2.5-flash-lite": ModelPrice(0.0375, 0.15),
    "gemini-2.0-flash-lite": ModelPrice(0.0375, 0.15),
    "gemini-3.1-flash-lite": ModelPrice(0.0375, 0.15),
    "gemini-flash-lite": ModelPrice(0.0375, 0.15),
    "gemini-embedding-001": ModelPrice(0.025, 0.0),
    "text-embedding-004": ModelPrice(0.025, 0.0),
    "gemini-embedding": ModelPrice(0.025, 0.0),
}

# Maximum default budget per single query ($0.50)
DEFAULT_MAX_QUERY_BUDGET_USD = 0.50


def resolve_model_price(provider: str, model: str) -> ModelPrice:
    """Resolve the pricing tier for a given provider and model name."""
    p_lower = (provider or "").lower()
    m_lower = (model or "").lower()

    # Local providers are always zero-cost
    if p_lower in ("ollama", "local_sentence_transformers", "tesseract", "docling", "local"):
        return ModelPrice(0.0, 0.0)

    for pattern, price in PRICING_CATALOG.items():
        if pattern in m_lower:
            return price

    # Default fallback pricing for cloud models if unlisted
    if p_lower in ("anthropic", "openai"):
        return ModelPrice(1.00, 3.00)
    if p_lower in ("gemini", "google", "google_genai", "vertex_ai"):
        return ModelPrice(0.075, 0.30)
    if p_lower in ("groq",):
        return ModelPrice(0.59, 0.79)

    return ModelPrice(0.0, 0.0)



def calculate_cost_usd(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Calculate the exact USD expenditure for a completion."""
    price = resolve_model_price(provider, model)
    cost = (input_tokens / 1_000_000.0 * price.input_usd_per_million) + (
        output_tokens / 1_000_000.0 * price.output_usd_per_million
    )
    return round(cost, 6)


def record_usage_and_cost(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Compute cost, update Prometheus counters, and log metrics."""
    cost = calculate_cost_usd(provider, model, input_tokens, output_tokens)
    record_llm_tokens_and_cost(
        provider=provider,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost,
    )
    return cost


def _resolve_provider_identity(
    response: Any,
    provider_obj: Any = None,
    fallback_provider: str = "llm",
    fallback_model: str = "default",
) -> tuple[str, str]:
    resp_prov = getattr(response, "provider", None) if response is not None else None
    obj_prov = getattr(provider_obj, "provider_name", None) if provider_obj is not None else None
    p_name = resp_prov if isinstance(resp_prov, str) and resp_prov else (obj_prov if isinstance(obj_prov, str) and obj_prov else fallback_provider)

    resp_model = getattr(response, "model", None) if response is not None else None
    obj_model = getattr(provider_obj, "_model", getattr(provider_obj, "model_name", None)) if provider_obj is not None else None
    m_name = resp_model if isinstance(resp_model, str) and resp_model else (obj_model if isinstance(obj_model, str) and obj_model else fallback_model)
    return p_name, m_name


def record_model_response_usage(
    response: Any,
    provider_obj: Any = None,
    fallback_provider: str = "llm",
    fallback_model: str = "default",
) -> float:
    """Record ModelResponse token usage and cost once (idempotent via `_usage_recorded`)."""
    if response is None:
        return 0.0
    p_name, m_name = _resolve_provider_identity(
        response,
        provider_obj=provider_obj,
        fallback_provider=fallback_provider,
        fallback_model=fallback_model,
    )
    raw_in = getattr(response, "input_tokens", 0)
    raw_out = getattr(response, "output_tokens", 0)
    in_tok = int(raw_in) if isinstance(raw_in, (int, float)) and not isinstance(raw_in, bool) else 0
    out_tok = int(raw_out) if isinstance(raw_out, (int, float)) and not isinstance(raw_out, bool) else 0

    if getattr(response, "_usage_recorded", False) is True:
        return calculate_cost_usd(p_name, m_name, in_tok, out_tok)

    cost = record_usage_and_cost(
        provider=p_name,
        model=m_name,
        input_tokens=max(0, in_tok),
        output_tokens=max(0, out_tok),
    )
    with contextlib.suppress(Exception):
        response._usage_recorded = True
    return cost


class _MeteredStreamIterator:
    """AsyncIterator wrapper that meters tokens/cost once a stream finishes or closes."""

    def __init__(
        self,
        inner_iter: Any,
        provider_name: str,
        model_name: str,
        est_input_tokens: int,
    ) -> None:
        self._inner = inner_iter
        self._provider_name = provider_name
        self._model_name = model_name
        self._est_input_tokens = max(0, est_input_tokens)
        self._streamed_chars = 0
        self.usage_recorded = False
        self.cost_usd = 0.0

    def __aiter__(self) -> _MeteredStreamIterator:
        return self

    def _finalize_usage(self) -> None:
        if self.usage_recorded or self._streamed_chars <= 0:
            return
        est_out = max(1, self._streamed_chars // 4)
        self.cost_usd = record_usage_and_cost(
            provider=self._provider_name,
            model=self._model_name,
            input_tokens=self._est_input_tokens,
            output_tokens=est_out,
        )
        self.usage_recorded = True

    async def __anext__(self) -> str:
        try:
            chunk = await self._inner.__anext__()
            chunk_str = str(chunk or "")
            self._streamed_chars += len(chunk_str)
            return chunk_str
        except StopAsyncIteration:
            self._finalize_usage()
            raise

    async def aclose(self) -> None:
        self._finalize_usage()
        aclose_fn = getattr(self._inner, "aclose", None)
        if callable(aclose_fn):
            await aclose_fn()


def instrument_provider[T](provider: T) -> T:
    """Attach idempotent centralized LLM/VLM token and cost telemetry to a provider instance."""
    if provider is None or getattr(provider, "_cost_telemetry_attached", False) is True:
        return provider

    dyn_provider: Any = provider

    orig_complete = getattr(provider, "complete", None)
    if callable(orig_complete):
        @functools.wraps(orig_complete)
        async def _metered_complete(*args: Any, **kwargs: Any) -> Any:
            resp = await orig_complete(*args, **kwargs)
            record_model_response_usage(resp, provider_obj=provider)
            return resp

        dyn_provider.complete = _metered_complete

    orig_analyze = getattr(provider, "analyze_image", None)
    if callable(orig_analyze):
        @functools.wraps(orig_analyze)
        async def _metered_analyze(*args: Any, **kwargs: Any) -> Any:
            resp = await orig_analyze(*args, **kwargs)
            record_model_response_usage(resp, provider_obj=provider)
            return resp

        dyn_provider.analyze_image = _metered_analyze

    orig_stream = getattr(provider, "complete_stream", None)
    if callable(orig_stream):
        @functools.wraps(orig_stream)
        def _metered_stream(*args: Any, **kwargs: Any) -> _MeteredStreamIterator:
            msgs = kwargs.get("messages") if "messages" in kwargs else (args[0] if args else [])
            est_in = 1
            if isinstance(msgs, (list, tuple)):
                est_in = max(
                    1,
                    sum(len(str(getattr(m, "content", "") or "")) for m in msgs) // 4,
                )
            p_name, m_name = _resolve_provider_identity(None, provider_obj=provider)
            return _MeteredStreamIterator(
                inner_iter=orig_stream(*args, **kwargs),
                provider_name=p_name,
                model_name=m_name,
                est_input_tokens=est_in,
            )

        dyn_provider.complete_stream = _metered_stream

    with contextlib.suppress(Exception):
        dyn_provider._cost_telemetry_attached = True
    return provider


def validate_query_budget(
    estimated_cost_usd: float,
    max_budget_usd: float | None = None,
) -> None:
    """Validate that query cost does not breach the budget ceiling."""
    limit = max_budget_usd or DEFAULT_MAX_QUERY_BUDGET_USD
    if estimated_cost_usd > limit:
        raise BudgetExceededError(
            f"Query budget breached: estimated cost ${estimated_cost_usd:.4f} "
            f"exceeds max limit of ${limit:.2f}"
        )
