"""Protects: REQ-G1, REQ-G4, REQ-G5, REQ-J6.

Task bindings unification (answerer/synthesizer/query_condenser) and model_config.prod.yaml deduplication.
Ensures answerer and synthesizer task bindings interoperate interchangeably across
ModelConfig, ModelRegistry, and AnswerVerifier, and ensures production config paths
remain deduplicated and discoverable across container and local runtimes.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from app.agent.answer_verifier import AnswerVerifier
from app.core.config import (
    DEFAULT_TASK_BINDINGS,
    ModelConfig,
    ProviderConfig,
    Settings,
    find_project_root,
)
from app.providers.base import ChatModelProvider, ModelResponse, ProviderCapability
from app.providers.registry import ModelRegistry


class DummyChatProvider(ChatModelProvider):
    """Minimal ChatModelProvider for registry testing."""

    def __init__(self, name: str = "dummy") -> None:
        self._name = name
        self._model = "dummy-model"

    @property
    def provider_name(self) -> str:
        return self._name

    @property
    def capability(self) -> ProviderCapability:
        return ProviderCapability()

    async def complete(self, messages: list[dict], **kwargs) -> ModelResponse:
        return ModelResponse(text="dummy response", provider=self._name, model="dummy-model")

    async def complete_stream(self, messages: list[dict], **kwargs):
        yield "dummy chunk"


class TestTaskBindingsDefaultsAndAliasing:
    """Verifies DEFAULT_TASK_BINDINGS and ModelConfig aliasing for answerer/synthesizer/query_condenser."""

    def test_default_task_bindings_contain_answerer_synthesizer_and_query_condenser(self) -> None:
        assert "answerer" in DEFAULT_TASK_BINDINGS
        assert "synthesizer" in DEFAULT_TASK_BINDINGS
        assert "query_condenser" in DEFAULT_TASK_BINDINGS
        assert DEFAULT_TASK_BINDINGS["answerer"] == DEFAULT_TASK_BINDINGS["synthesizer"]

    def test_model_config_task_binding_aliasing_answerer_and_synthesizer(self) -> None:
        provider_cfg = ProviderConfig(provider="gemini", model="gemini-2.5-flash")

        # Case 1: Only 'answerer' is bound
        cfg_answerer = ModelConfig(
            providers={"p1": provider_cfg},
            task_bindings={"answerer": "p1"},
        )
        assert cfg_answerer.get_binding_for_task("synthesizer") == "p1"
        assert cfg_answerer.get_provider_for_task("synthesizer") == provider_cfg

        # Case 2: Only 'synthesizer' is bound
        cfg_synth = ModelConfig(
            providers={"p2": provider_cfg},
            task_bindings={"synthesizer": "p2"},
        )
        assert cfg_synth.get_binding_for_task("answerer") == "p2"
        assert cfg_synth.get_provider_for_task("answerer") == provider_cfg

    def test_model_config_query_condenser_fallback(self) -> None:
        provider_cfg = ProviderConfig(provider="gemini", model="gemini-2.5-flash")

        # Query condenser falls back to query_planner if not explicitly bound
        cfg = ModelConfig(
            providers={"p_planner": provider_cfg},
            task_bindings={"query_planner": "p_planner"},
        )
        assert cfg.get_binding_for_task("query_condenser") == "p_planner"
        assert cfg.get_provider_for_task("query_condenser") == provider_cfg


class TestModelRegistryBindingUnification:
    """Verifies ModelRegistry resolves answerer and synthesizer interchangeably."""

    def test_registry_get_provider_resolves_synthesizer_when_only_answerer_bound(self) -> None:
        provider_cfg = ProviderConfig(provider="gemini", model="gemini-2.5-flash")
        model_cfg = ModelConfig(
            providers={"test_provider": provider_cfg},
            task_bindings={"answerer": "test_provider"},
        )
        dummy_instance = DummyChatProvider("test_provider")
        settings = Settings()
        reg = ModelRegistry(settings=settings, model_config=model_cfg)
        reg._instances["test_provider"] = dummy_instance

        # Must resolve synthesizer via answerer alias
        resolved = reg.get_provider("synthesizer")
        assert resolved == dummy_instance

    def test_registry_get_chat_provider_resolves_when_only_synthesizer_bound(self) -> None:
        provider_cfg = ProviderConfig(provider="gemini", model="gemini-2.5-flash")
        model_cfg = ModelConfig(
            providers={"test_provider": provider_cfg},
            task_bindings={"synthesizer": "test_provider"},
        )
        dummy_instance = DummyChatProvider("test_provider")
        settings = Settings()
        reg = ModelRegistry(settings=settings, model_config=model_cfg)
        reg._instances["test_provider"] = dummy_instance

        # get_chat_provider(None) defaults to answering task, which should resolve synthesizer
        resolved = reg.get_chat_provider(None)
        assert resolved == dummy_instance

    def test_scoped_task_bindings_support_synthesizer_and_answerer_aliases(self) -> None:
        provider_cfg = ProviderConfig(provider="gemini", model="gemini-2.5-flash")
        model_cfg = ModelConfig(
            providers={
                "base_prov": provider_cfg,
                "scoped_prov": provider_cfg,
            },
            task_bindings={"answerer": "base_prov"},
        )
        base_inst = DummyChatProvider("base")
        scoped_inst = DummyChatProvider("scoped")
        settings = Settings()
        reg = ModelRegistry(settings=settings, model_config=model_cfg)
        reg._instances["base_prov"] = base_inst
        reg._instances["scoped_prov"] = scoped_inst

        # Overriding synthesizer should be respected when getting answerer or synthesizer
        with reg.scoped_task_bindings({"synthesizer": "scoped_prov"}):
            assert reg.get_provider("synthesizer") == scoped_inst
            assert reg.get_provider("answerer") == scoped_inst


class TestAnswerVerifierCandidateResolution:
    """Verifies AnswerVerifier resolves candidates with either answerer or synthesizer binding."""

    def test_answer_verifier_resolves_when_only_answerer_bound(self) -> None:
        provider_cfg = ProviderConfig(provider="gemini", model="gemini-2.5-flash")
        model_cfg = ModelConfig(
            providers={"ans_prov": provider_cfg},
            task_bindings={"answerer": "ans_prov"},
        )
        dummy_inst = DummyChatProvider("ans_prov")
        settings = Settings()
        reg = ModelRegistry(settings=settings, model_config=model_cfg)
        reg._instances["ans_prov"] = dummy_inst

        verifier = AnswerVerifier()
        with patch("app.agent.llm_helpers.get_registry", return_value=reg):
            candidates = verifier._resolve_providers()
            assert len(candidates) >= 1
            assert candidates[0] == dummy_inst


class TestProdModelConfigDuplicationAndResolution:
    """Verifies that model_config.prod.yaml paths remain deduplicated and consistent."""

    def test_root_and_backend_model_config_prod_yaml_identical(self) -> None:
        root = find_project_root()
        root_prod = root / "model_config.prod.yaml"
        backend_prod = root / "backend" / "model_config.prod.yaml"

        assert root_prod.exists(), f"Missing {root_prod}"
        assert backend_prod.exists(), f"Missing {backend_prod}"

        with root_prod.open("r", encoding="utf-8") as f1, backend_prod.open("r", encoding="utf-8") as f2:
            data1 = yaml.safe_load(f1)
            data2 = yaml.safe_load(f2)

        assert data1 == data2, "Root model_config.prod.yaml and backend/model_config.prod.yaml have drifted!"

    def test_settings_load_model_config_discovers_prod_yaml_in_gcs_mode(self) -> None:
        settings = Settings(storage_backend="gcs")
        loaded_cfg = settings.load_model_config()
        assert loaded_cfg is not None
        assert "gemini_flash" in loaded_cfg.providers
        assert loaded_cfg.task_bindings.get("synthesizer") == "gemini_flash"
        assert loaded_cfg.task_bindings.get("answerer") == "gemini_flash"
