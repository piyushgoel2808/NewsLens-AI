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


def test_f02_registry_excludes_embeddings_and_unpulled_ollama_from_chat_failover() -> None:
    """Protects F-02: get_chat_failover_candidates and get_chat_provider exclude embedding & unpulled models."""
    from unittest.mock import MagicMock, patch

    from app.core.config import ModelConfig, ProviderConfig, Settings
    from app.providers.base import ProviderError
    from app.providers.registry import ModelRegistry

    cfg = ModelConfig(
        providers={
            "ollama_llama3": ProviderConfig(provider="ollama", model="llama3.1:8b"),
            "ollama_nemotron": ProviderConfig(provider="ollama", model="nemotron-3.5-lightning:latest"),
            "ollama_vlm": ProviderConfig(provider="ollama", model="qwen2.5vl:7b", supports_vision=True),
            "ollama_embed": ProviderConfig(provider="ollama", model="nomic-embed-text", embedding_dim=768),
            "openai_embed": ProviderConfig(provider="openai", model="text-embedding-3-large", embedding_dim=3072),
            "openai_gpt4o_mini": ProviderConfig(provider="openai", model="gpt-4o-mini"),
        },
        task_bindings={"answerer": "ollama_llama3"},
    )
    reg = ModelRegistry(settings=Settings(), model_config=cfg)

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"models": [{"name": "llama3.1:8b"}, {"name": "nomic-embed-text:latest"}]}

    with patch("app.providers.registry.httpx.get", return_value=fake_resp):
        for prefer_local in (False, True):
            candidates = reg.get_chat_failover_candidates(prefer_local=prefer_local)
            assert "ollama_embed" not in candidates
            assert "openai_embed" not in candidates
            assert "ollama_nemotron" not in candidates
            assert "ollama_vlm" not in candidates
            assert "ollama_llama3" in candidates
            assert "openai_gpt4o_mini" in candidates

    with pytest.raises(ProviderError):
        reg.get_chat_provider("ollama_embed")
    with pytest.raises(ProviderError):
        reg.get_chat_provider("openai_embed")


@pytest.mark.asyncio
async def test_f08_providers_accept_thinking_budget_and_ollama_disables_thinking() -> None:
    """Protects F-08: Nvidia/OpenRouter/Groq accept thinking_budget=0; Ollama maps thinking_budget=0 to think=False."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from app.providers.groq_provider import GroqProvider
    from app.providers.nvidia_provider import NvidiaProvider
    from app.providers.ollama_provider import OllamaProvider
    from app.providers.openrouter_provider import OpenRouterProvider

    msg = [Message(role="user", content="Summarize")]

    async def _fake_oai_stream(*parts: str) -> AsyncIterator[Any]:
        for p in parts:
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=p, reasoning_content=None))])

    fake_oai_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="OK", tool_calls=None, reasoning_content=None))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2),
    )

    # 1. NvidiaProvider accepts thinking_budget=0 without TypeError on complete & complete_stream
    nv = NvidiaProvider(model="nvidia/nemotron-3.5-lightning-30b-a3b", api_key="test-key")
    nv._client = MagicMock()
    nv._client.chat.completions.create = AsyncMock(
        side_effect=[_fake_oai_stream("NV ", "OK"), fake_oai_resp]
    )
    nv_chunks = [c async for c in nv.complete_stream(msg, max_tokens=128, temperature=0.1, thinking_budget=0)]
    assert "".join(nv_chunks) == "NV OK"
    nv_res = await nv.complete(msg, max_tokens=128, temperature=0.1, thinking_budget=0)
    assert nv_res.text == "OK"

    # 2. OpenRouterProvider accepts thinking_budget=0 without TypeError
    or_prov = OpenRouterProvider(model="google/gemma-4-26b-a4b-it:free", api_keys=["or-key-1"])
    or_client = MagicMock()
    or_client.chat.completions.create = AsyncMock(
        side_effect=[_fake_oai_stream("OR ", "OK"), fake_oai_resp]
    )
    or_prov._get_client = MagicMock(return_value=or_client)  # type: ignore[method-assign]
    or_chunks = [c async for c in or_prov.complete_stream(msg, max_tokens=128, temperature=0.1, thinking_budget=0)]
    assert "".join(or_chunks) == "OR OK"
    or_res = await or_prov.complete(msg, max_tokens=128, temperature=0.1, thinking_budget=0)
    assert or_res.text == "OK"

    # 3. GroqProvider accepts thinking_budget=0 without TypeError
    gq = GroqProvider(model="llama-3.3-70b-versatile", api_key="gq-key")
    gq._client = MagicMock()
    gq._client.chat.completions.create = AsyncMock(
        side_effect=[_fake_oai_stream("GQ ", "OK"), fake_oai_resp]
    )
    gq_chunks = [c async for c in gq.complete_stream(msg, max_tokens=128, temperature=0.1, thinking_budget=0)]
    assert "".join(gq_chunks) == "GQ OK"
    gq_res = await gq.complete(msg, max_tokens=128, temperature=0.1, thinking_budget=0)
    assert gq_res.text == "OK"

    # 4. OllamaProvider translates thinking_budget=0 into Ollama think=False on complete & complete_stream
    ol = OllamaProvider(model="gemma4:12b", base_url="http://localhost:11434")
    ol_complete_resp = SimpleNamespace(
        message=SimpleNamespace(content="OK", thinking=None, tool_calls=None),
        prompt_eval_count=10,
        eval_count=2,
    )

    async def _fake_ollama_stream() -> AsyncIterator[Any]:
        yield SimpleNamespace(message=SimpleNamespace(content="OL "))
        yield SimpleNamespace(message=SimpleNamespace(content="OK"))

    mock_ol_client = MagicMock()
    mock_ol_client.chat = AsyncMock(side_effect=[ol_complete_resp, _fake_ollama_stream()])
    ol._client = mock_ol_client

    ol_res = await ol.complete(msg, max_tokens=128, temperature=0.0, thinking_budget=0)
    assert ol_res.text == "OK"
    assert mock_ol_client.chat.call_args_list[0].kwargs.get("think") is False

    ol_chunks = [c async for c in ol.complete_stream(msg, max_tokens=128, temperature=0.0, thinking_budget=0)]
    assert "".join(ol_chunks) == "OL OK"
    assert mock_ol_client.chat.call_args_list[1].kwargs.get("think") is False
