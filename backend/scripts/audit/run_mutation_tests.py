"""AST-Based Real Mutation Testing Engine for NewsLens-AI.

Protects Stage A.3: Real mutation testing on 12 critical modules.
Systematically mutates comparison operators, boolean operations, constants,
and boundary conditions, executing targeted unit test suites to measure
kill rates and mutation scores.
"""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MODULE_CONFIGS: dict[str, dict[str, Any]] = {
    "extractor.py": {
        "path": "app/agent/extractor.py",
        "tests": [
            "tests_v2/unit/test_ingestion_components_unit.py",
            "tests_v2/unit/test_retrieval_and_cache_logic.py",
            "tests_v2/unit/test_intake_and_detection.py",
        ],
    },
    "plan_enforcer.py": {
        "path": "app/agent/plan_enforcer.py",
        "tests": [
            "tests_v2/unit/test_plan_enforcer_unit.py",
            "tests_v2/unit/test_agent_and_analytics_logic.py",
        ],
    },
    "prompt_context.py": {
        "path": "app/agent/prompt_context.py",
        "tests": [
            "tests_v2/unit/test_prompt_context_unit.py",
            "tests_v2/unit/test_stage2_failover_budgeting_and_prompt_injection.py",
        ],
    },
    "hybrid_search.py": {
        "path": "app/retrieval/hybrid_search.py",
        "tests": [
            "tests_v2/unit/test_retrieval_and_analytics_unit.py",
            "tests_v2/unit/test_retrieval_and_cache_logic.py",
            "tests_v2/unit/test_stage2_comparison_rewrite_and_rrf_chunks.py",
        ],
    },
    "sql_analytics.py": {
        "path": "app/retrieval/sql_analytics.py",
        "tests": [
            "tests_v2/unit/test_agent_and_analytics_logic.py",
            "tests_v2/unit/test_stage2_comparison_rewrite_and_rrf_chunks.py",
        ],
    },
    "media_extractor.py": {
        "path": "app/ingestion/media_extractor.py",
        "tests": [
            "tests_v2/unit/test_ingestion_components_unit.py",
            "tests_v2/unit/test_photo_binding_geometry.py",
            "tests_v2/unit/test_stage2_binding_details.py",
        ],
    },
    "classifier.py": {
        "path": "app/ingestion/classifier.py",
        "tests": [
            "tests_v2/unit/test_ingestion_components_unit.py",
            "tests_v2/unit/test_canonical_category_pipeline.py",
            "tests_v2/regression/test_verified_regressions.py",
        ],
    },
    "chunker.py": {
        "path": "app/ingestion/chunker.py",
        "tests": [
            "tests_v2/unit/test_chunker_unit.py",
            "tests_v2/unit/test_chunk_quality_gate.py",
            "tests_v2/unit/test_intake_and_detection.py",
        ],
    },
    "detector.py": {
        "path": "app/ingestion/detector.py",
        "tests": [
            "tests_v2/unit/test_ingestion_components_unit.py",
            "tests_v2/unit/test_intake_and_detection.py",
            "tests_v2/unit/test_photo_binding_geometry.py",
        ],
    },
    "folio_detector.py": {
        "path": "app/ingestion/folio_detector.py",
        "tests": [
            "tests_v2/unit/test_stage2_folio_and_schema_drift.py",
        ],
    },
    "sandbox.py": {
        "path": "app/agent/sandbox.py",
        "tests": [
            "tests_v2/security/test_security_boundaries.py",
        ],
    },
    "coverage_analyzer.py": {
        "path": "app/retrieval/coverage_analyzer.py",
        "tests": [
            "tests_v2/unit/test_retrieval_and_analytics_unit.py",
            "tests_v2/unit/test_stage2_coverage_scoping.py",
        ],
    },
    "event_clustering.py": {
        "path": "app/analytics/event_clustering.py",
        "tests": [
            "tests_v2/unit/test_retrieval_and_analytics_unit.py",
            "tests_v2/unit/test_events_clustering.py",
        ],
    },
}


@dataclass
class MutationPoint:
    lineno: int
    col_offset: int
    description: str
    original_node: Any
    mutated_node: Any


class MutationFinder(ast.NodeVisitor):
    def __init__(self) -> None:
        self.points: list[MutationPoint] = []

    def visit_Compare(self, node: ast.Compare) -> None:
        # Mutate first comparison operator
        if node.ops:
            op = node.ops[0]
            mut_op = None
            desc = ""
            if isinstance(op, ast.Eq):
                mut_op = ast.NotEq()
                desc = "Eq (==) -> NotEq (!=)"
            elif isinstance(op, ast.NotEq):
                mut_op = ast.Eq()
                desc = "NotEq (!=) -> Eq (==)"
            elif isinstance(op, ast.Lt):
                mut_op = ast.GtE()
                desc = "Lt (<) -> GtE (>=)"
            elif isinstance(op, ast.LtE):
                mut_op = ast.Gt()
                desc = "LtE (<=) -> Gt (>)"
            elif isinstance(op, ast.Gt):
                mut_op = ast.LtE()
                desc = "Gt (>) -> LtE (<=)"
            elif isinstance(op, ast.GtE):
                mut_op = ast.Lt()
                desc = "GtE (>=) -> Lt (<)"
            elif isinstance(op, ast.In):
                mut_op = ast.NotIn()
                desc = "In -> NotIn"
            elif isinstance(op, ast.NotIn):
                mut_op = ast.In()
                desc = "NotIn -> In"
            elif isinstance(op, ast.Is):
                mut_op = ast.IsNot()
                desc = "Is -> IsNot"
            elif isinstance(op, ast.IsNot):
                mut_op = ast.Is()
                desc = "IsNot -> Is"

            if mut_op:
                new_node = ast.Compare(
                    left=node.left,
                    ops=[mut_op] + list(node.ops[1:]),
                    comparators=node.comparators,
                )
                self.points.append(
                    MutationPoint(
                        lineno=node.lineno,
                        col_offset=node.col_offset,
                        description=desc,
                        original_node=node,
                        mutated_node=new_node,
                    )
                )
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        if isinstance(node.op, ast.And):
            new_node = ast.BoolOp(op=ast.Or(), values=node.values)
            self.points.append(
                MutationPoint(
                    lineno=node.lineno,
                    col_offset=node.col_offset,
                    description="BoolOp: And -> Or",
                    original_node=node,
                    mutated_node=new_node,
                )
            )
        elif isinstance(node.op, ast.Or):
            new_node = ast.BoolOp(op=ast.And(), values=node.values)
            self.points.append(
                MutationPoint(
                    lineno=node.lineno,
                    col_offset=node.col_offset,
                    description="BoolOp: Or -> And",
                    original_node=node,
                    mutated_node=new_node,
                )
            )
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, bool):
            new_node = ast.Constant(value=not node.value)
            self.points.append(
                MutationPoint(
                    lineno=node.lineno,
                    col_offset=node.col_offset,
                    description=f"Constant: {node.value} -> {not node.value}",
                    original_node=node,
                    mutated_node=new_node,
                )
            )
        self.generic_visit(node)


class TreeMutator(ast.NodeTransformer):
    def __init__(self, target_point: MutationPoint) -> None:
        self.target = target_point
        self.applied = False

    def visit_Compare(self, node: ast.Compare) -> Any:
        if (
            not self.applied
            and node.lineno == self.target.lineno
            and node.col_offset == self.target.col_offset
            and isinstance(self.target.original_node, ast.Compare)
        ):
            self.applied = True
            return ast.copy_location(self.target.mutated_node, node)
        return self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> Any:
        if (
            not self.applied
            and node.lineno == self.target.lineno
            and node.col_offset == self.target.col_offset
            and isinstance(self.target.original_node, ast.BoolOp)
        ):
            self.applied = True
            return ast.copy_location(self.target.mutated_node, node)
        return self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> Any:
        if (
            not self.applied
            and node.lineno == self.target.lineno
            and node.col_offset == self.target.col_offset
            and isinstance(self.target.original_node, ast.Constant)
        ):
            self.applied = True
            return ast.copy_location(self.target.mutated_node, node)
        return self.generic_visit(node)


def run_test_suite(test_files: list[str]) -> bool:
    """Run tests for module; return True if tests passed, False if failed (mutant killed)."""
    env = os.environ.copy()
    env["TESTING"] = "true"
    env["MYSQL_DB"] = "newslens_test"
    env["DATABASE_URL"] = ""
    env["QDRANT_COLLECTION_NAME"] = "article_chunks_test"
    env["QDRANT_COLLECTION_NAME_V2"] = "article_chunks_v2_test"
    env["MINIO_BUCKET_PAGES"] = "newslens-test-pages"
    env["MINIO_BUCKET_ORIGINALS"] = "newslens-test-originals"
    env["STORAGE_BACKEND"] = "minio"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(Path.cwd().resolve())

    cmd = [
        sys.executable,
        "-B",
        "-m",
        "pytest",
        "-x",
        "-q",
        "--tb=no",
    ] + test_files

    res = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        timeout=8,
    )
    return res.returncode == 0


def run_mutation_drill(sample_per_module: int = 15) -> dict[str, Any]:
    results = {}
    print(f"\n{'='*75}\nREAL MUTATION TESTING DRILL (Sample cap: {sample_per_module} mutants/module)\n{'='*75}")

    for mod_name, cfg in MODULE_CONFIGS.items():
        src_path = Path(cfg["path"])
        if not src_path.exists():
            print(f"[-] {mod_name}: File not found at {src_path}")
            continue

        raw_source = src_path.read_text(encoding="utf-8")
        tree = ast.parse(raw_source)

        finder = MutationFinder()
        finder.visit(tree)
        all_points = finder.points

        if not all_points:
            print(f"[-] {mod_name}: No mutation points discovered.")
            continue

        # Deterministic sampling across the file
        step = max(1, len(all_points) // sample_per_module)
        sampled_points = all_points[::step][:sample_per_module]

        killed = 0
        survived = 0
        survivor_details = []

        # Ensure original file is backed up
        backup_path = src_path.with_suffix(src_path.suffix + ".mutorig")
        shutil.copy2(src_path, backup_path)

        try:
            for idx, pt in enumerate(sampled_points, 1):
                mutator = TreeMutator(pt)
                mod_tree = ast.parse(raw_source)
                mutated_ast = mutator.visit(mod_tree)
                ast.fix_missing_locations(mutated_ast)
                mutated_code = ast.unparse(mutated_ast)

                # Write mutant to disk
                src_path.write_text(mutated_code, encoding="utf-8")

                # Clear bytecode cache for this file
                pycache_dir = src_path.parent / "__pycache__"
                if pycache_dir.exists():
                    for f in pycache_dir.glob(f"{src_path.stem}.*"):
                        try:
                            f.unlink(missing_ok=True)
                        except Exception:
                            pass

                # Test if mutant is killed
                try:
                    passed = run_test_suite(cfg["tests"])
                except subprocess.TimeoutExpired:
                    # Timeout counts as killed (infinite loop / hang introduced)
                    passed = False

                if passed:
                    survived += 1
                    survivor_details.append(f"Line {pt.lineno}: {pt.description}")
                else:
                    killed += 1
        finally:
            # Restore original file unconditionally
            shutil.copy2(backup_path, src_path)
            if backup_path.exists():
                backup_path.unlink()

        total = killed + survived
        score = (killed / total * 100.0) if total > 0 else 0.0
        results[mod_name] = {
            "total": total,
            "killed": killed,
            "survived": survived,
            "score": round(score, 1),
            "survivors": survivor_details,
        }

        status = "PASSED (>=70%)" if score >= 70.0 else "NEEDS KILLING (<70%)"
        print(f"[{status}] {mod_name:<20}: {killed}/{total} killed ({score:.1f}%)")

    return results


if __name__ == "__main__":
    results = run_mutation_drill(sample_per_module=15)
    import json
    Path("mutations_report.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
