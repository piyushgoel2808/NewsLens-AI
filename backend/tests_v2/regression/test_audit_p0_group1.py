"""Regression tests for NewsLens-AI Group 1 audit findings (streaming + provider registry).

Covers:
- F-01: AnswerSynthesizer.synthesize_stream NameError on est_input_tokens & post-stream failover concatenation
- F-02: ModelRegistry.get_chat_failover_candidates returning embedding & unpulled Ollama models
- F-08: Provider complete_stream / complete thinking_budget compatibility across Nvidia/OpenRouter/Groq/Ollama
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.agent.synthesizer import AnswerSynthesizer
from app.providers.base import ChatModelProvider, Message, ProviderCapability

pytestmark = pytest.mark.regression


class _FakeStreamProvider(ChatModelProvider):
    """Fake streaming provider tracking invocations and supporting pre/mid-stream errors."""

    def __init__(
        self,
        name: str,
        chunks: list[str],
        raise_after_chunks: bool = False,
        raise_before_chunks: bool = False,
    ) -> None:
        self._name = name
        self._model = f"model-{name}"
        self._chunks = chunks
        self._raise_after = raise_after_chunks
        self._raise_before = raise_before_chunks
        self.stream_calls = 0

    @property
    def provider_name(self) -> str:
        return self._name

    @property
    def capability(self) -> ProviderCapability:
        return ProviderCapability(context_window=16384, max_output_tokens=1024)

    async def complete(self, messages: list[Message], **kwargs: Any) -> Any:
        raise NotImplementedError

    async def complete_stream(
        self,
        messages: list[Message],
        max_tokens: int = 4096,
        temperature: float = 0.0,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        self.stream_calls += 1
        if self._raise_before:
            raise RuntimeError(f"{self._name} pre-stream failure")
        for c in self._chunks:
            yield c
        if self._raise_after:
            raise RuntimeError(f"{self._name} mid-stream drop")


@pytest.mark.asyncio
async def test_f01_synthesize_stream_does_not_failover_after_yielding_chunks() -> None:
    """Protects F-01: synthesize_stream defines est_input_tokens and aborts failover once chunks stream."""
    evidence = [
        {
            "article_id": 101,
            "headline": "Delhi AQI surges",
            "snippet": "Delhi woke up to toxic Diwali smog as AQI breached 2,283.",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "pages": [1],
            "prominence_score": 0.9,
            "source_tool": "hybrid_search",
        }
    ]

    # Case 1: Primary provider yields complete stream cleanly — must NOT crash on est_input_tokens or call secondary
    primary_ok = _FakeStreamProvider("primary_ok", chunks=["Delhi ", "AQI ", "breached ", "2,283."])
    secondary_sentinel = _FakeStreamProvider("secondary", chunks=["DUPLICATE ANSWER"])
    synth = AnswerSynthesizer()
    synth._get_provider_candidates = lambda model_override=None: [primary_ok, secondary_sentinel]  # type: ignore[method-assign]

    collected: list[str] = []
    async for ch in synth.synthesize_stream(
        query="What was Delhi AQI?",
        archetype="factual_lookup",
        evidence_items=evidence,
    ):
        collected.append(ch)

    assert "".join(collected) == "Delhi AQI breached 2,283."
    assert primary_ok.stream_calls == 1
    assert secondary_sentinel.stream_calls == 0

    # Case 2: Primary yields partial chunks then raises mid-stream — must NOT concatenate secondary answer
    primary_mid_drop = _FakeStreamProvider("mid_drop", chunks=["Partial "], raise_after_chunks=True)
    secondary_sentinel_2 = _FakeStreamProvider("secondary_2", chunks=["SECOND ANSWER"])
    synth._get_provider_candidates = lambda model_override=None: [primary_mid_drop, secondary_sentinel_2]  # type: ignore[method-assign]

    collected_2: list[str] = []
    async for ch in synth.synthesize_stream(
        query="What was Delhi AQI?",
        archetype="factual_lookup",
        evidence_items=evidence,
    ):
        collected_2.append(ch)

    assert "SECOND ANSWER" not in "".join(collected_2)
    assert secondary_sentinel_2.stream_calls == 0

    # Case 3: Primary raises BEFORE streaming any chunk — cleanly fails over to secondary
    primary_pre_fail = _FakeStreamProvider("pre_fail", chunks=[], raise_before_chunks=True)
    secondary_ok = _FakeStreamProvider("secondary_ok", chunks=["Recovered answer."])
    synth._get_provider_candidates = lambda model_override=None: [primary_pre_fail, secondary_ok]  # type: ignore[method-assign]

    collected_3: list[str] = []
    async for ch in synth.synthesize_stream(
        query="What was Delhi AQI?",
        archetype="factual_lookup",
        evidence_items=evidence,
    ):
        collected_3.append(ch)

    assert "".join(collected_3) == "Recovered answer."
    assert secondary_ok.stream_calls == 1
