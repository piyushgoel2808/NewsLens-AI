"""Phase B Group 7 regression tests for remaining F821s and F-25, F-26, F-28, F-30."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
from typing import get_type_hints


def _load_script_module(rel_path: str, name: str) -> object:
    backend_root = Path(__file__).resolve().parents[2]
    script_path = backend_root / rel_path
    spec = importlib.util.spec_from_file_location(name, str(script_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_f821_audit_and_benchmark_scripts_have_no_undefined_names() -> None:
    """Reproduces remaining 5 F821 undefined-name errors in scripts/audit/*.py."""
    backend_root = Path(__file__).resolve().parents[2]

    # 1. audit_stage_a5_headlines.py had `audit_results: list[dict[str, Any]]` without importing Any
    a5_src = (backend_root / "scripts/audit/audit_stage_a5_headlines.py").read_text(encoding="utf-8")
    assert any("typing" in line and "Any" in line for line in a5_src.splitlines()[:25])

    # 2. benchmark_stage_b2_performance.py must resolve all type hints and avoid undefined settings_collection_name
    bench_mod = _load_script_module("scripts/audit/benchmark_stage_b2_performance.py", "bench_b2_mod")
    for fn_name in ("benchmark_innodb_ft_short_tokens", "benchmark_50k_article_regex", "benchmark_qdrant_10k_scaling"):
        hints = get_type_hints(getattr(bench_mod, fn_name))
        assert "return" in hints

    b2_src = (backend_root / "scripts/audit/benchmark_stage_b2_performance.py").read_text(encoding="utf-8")
    tree = ast.parse(b2_src)
    loaded_names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "settings_collection_name" not in loaded_names
