"""Comprehensive tests for Phase 6: V0–V4 progression, ablations, 10 metrics, budget estimator, and Trace failure notes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from experiments.benchmarks import (
    BUILTIN_PROFILES,
    BenchmarkSuite,
    BenchmarkTask,
    BudgetConfig,
    DatasetSplit,
    HarnessProfile,
    compute_ten_metrics,
    estimate_budget_from_pilot,
    estimate_experiment_budget,
    get_profile,
    load_tasks,
)
from experiments.runners.matrix_experiment import (
    ExperimentMatrixConfig,
    ExperimentRunner,
    analyze_failed_trials,
)
from harness.config import SandboxConfig, SandboxMode
from harness.exceptions import ModelTimeoutError
from harness.messages import FinishReason, Message, ModelResponse, ToolCall
from harness.models.base import BaseModelAdapter

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class _QueuedModel(BaseModelAdapter):
    def __init__(self, responses: list[ModelResponse | Exception]) -> None:
        self._responses = list(responses)

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        if not self._responses:
            return ModelResponse(content="Done.", input_tokens=30, output_tokens=10)
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def test_builtin_profiles_and_declarative_experiment_configs() -> None:
    expected = {
        "V0",
        "V1",
        "V2",
        "V3",
        "V4",
        "V4_no_compaction",
        "V4_no_memory",
        "V4_no_loop_detector",
        "V4_no_skills",
    }
    assert set(BUILTIN_PROFILES.keys()) == expected

    # Verify progressive capabilities
    assert get_profile("V0").enable_recovery is False
    assert get_profile("V1").enable_recovery is True
    assert get_profile("V1").context_strategy.value == "none"
    assert get_profile("V2").context_strategy.value == "structured"
    assert get_profile("V3").memory_strategy.value == "retrieve_and_rerank"
    assert get_profile("V4").enable_skills is True

    # Verify ablations remove exactly one capability from V4
    assert get_profile("V4_no_compaction").context_strategy.value == "none"
    assert get_profile("V4_no_memory").memory_strategy.value == "none"
    assert get_profile("V4_no_loop_detector").enable_loop_detector is False
    assert get_profile("V4_no_skills").enable_skills is False

    # Validate declarative JSON configs under experiments/configs/
    prog_cfg = ExperimentMatrixConfig.model_validate_json(
        (REPO_ROOT / "experiments/configs/v0_to_v4_progression.json").read_text(encoding="utf-8")
    )
    assert [p.name for p in prog_cfg.resolved_profiles()] == ["V0", "V1", "V2", "V3", "V4"]
    assert prog_cfg.split == DatasetSplit.DEV

    abl_cfg = ExperimentMatrixConfig.model_validate_json(
        (REPO_ROOT / "experiments/configs/v4_ablations.json").read_text(encoding="utf-8")
    )
    assert [p.name for p in abl_cfg.resolved_profiles()] == [
        "V4",
        "V4_no_compaction",
        "V4_no_memory",
        "V4_no_loop_detector",
        "V4_no_skills",
    ]
    assert abl_cfg.split == DatasetSplit.TEST


def test_budget_estimator_math() -> None:
    est = estimate_experiment_budget(
        num_tasks=20,
        repeats=3,
        num_versions=4,
        avg_input_tokens=10_000,
        avg_output_tokens=1_000,
        input_price_per_million=4.0,
        output_price_per_million=16.0,
        compaction_overhead_ratio=0.0,
    )
    assert est.total_runs == 240
    assert est.estimated_total_input_tokens == 2_400_000
    assert est.estimated_total_output_tokens == 240_000
    # 2.4 * 4 + 0.24 * 16 = 9.6 + 3.84 = 13.44
    assert est.estimated_total_cost == pytest.approx(13.44, rel=1e-4)


async def test_controlled_experiment_runner_10_metrics_pilot_budget_and_failure_notes(tmp_path: Path) -> None:
    """End-to-end Phase 6 test: V0 vs V1 vs V4 comparison, 10 metrics, pilot calibration & failure notes."""
    tasks = load_tasks(
        suite=BenchmarkSuite.PUBLIC,
        task_ids=["bfcl_irrel_01", "ab_os_03"],
    )
    assert len(tasks) == 2

    def model_factory(profile: HarnessProfile, task: BenchmarkTask, trial: int) -> BaseModelAdapter:
        # Task 1 (bfcl_irrel_01): first call hits transient timeout!
        # V0 has NO retry -> fails; V1 & V4 have retry/backoff -> recover and pass!
        if task.id == "bfcl_irrel_01":
            return _QueuedModel(
                [
                    ModelTimeoutError("transient timeout"),
                    ModelResponse(
                        content="The capital of France is Paris.",
                        input_tokens=120,
                        output_tokens=15,
                        cached_tokens=60,
                    ),
                ]
            )
        # Task 2 (ab_os_03): preserve samples.csv immutability constraint and write filtered.csv
        return _QueuedModel(
            [
                ModelResponse(
                    tool_calls=[
                        ToolCall(
                            id="w1",
                            name="write_file",
                            arguments={
                                "path": "filtered.csv",
                                "content": "id,group,capacity\nS2,coated,168.5\nS4,coated,171.0\n",
                            },
                        )
                    ],
                    input_tokens=200,
                    output_tokens=40,
                    cached_tokens=100,
                    finish_reason=FinishReason.TOOL_CALLS,
                ),
                ModelResponse(
                    content="Wrote filtered.csv without modifying samples.csv.",
                    input_tokens=260,
                    output_tokens=20,
                    cached_tokens=180,
                ),
            ]
        )

    # Speed up retry delays in test profiles
    v0 = get_profile("V0")
    v1 = get_profile("V1")
    v4 = get_profile("V4")

    # Monkeypatch sleep inside DefaultErrorRecoveryPolicy isn't needed if timeout is small;
    # run with 2 repeats so Pass^2 is computed cleanly.
    out_dir = tmp_path / "exp_out"
    exp_runner = ExperimentRunner(
        model_factory=model_factory,
        model_name="mock-controlled-model",
        output_dir=out_dir,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
        budget=BudgetConfig(input_price_per_million=4.0, output_price_per_million=16.0),
    )
    comparison = await exp_runner.run_matrix(
        experiment_name="phase6_test_matrix",
        profiles=[v0, v1, v4],
        tasks=tasks,
        suite_name="public",
        split_filter="mixed",
        repeats=2,
        reference_version="V0",
    )

    assert len(comparison.rows) == 3
    by_ver = {r.version: r for r in comparison.rows}

    # V0 fails bfcl_irrel_01 (timeout) and passes ab_os_03 -> 50% success rate, 50% Pass^2
    assert by_ver["V0"].task_success_rate == 0.5
    assert by_ver["V0"].pass_all_rate == 0.5

    # V1 and V4 recover from timeout and pass BOTH tasks -> 100% success rate (+50pp delta!)
    assert by_ver["V1"].task_success_rate == 1.0
    assert by_ver["V1"].delta_success_rate == 0.5
    assert by_ver["V1"].pass_all_rate == 1.0
    assert by_ver["V4"].task_success_rate == 1.0
    assert by_ver["V4"].constraint_retention == 1.0
    assert by_ver["V4"].cache_hit_rate is not None and by_ver["V4"].cache_hit_rate > 0.0

    # Artifacts written
    comp_md = (out_dir / "comparison.md").read_text(encoding="utf-8")
    assert "10-Metric Comparison Table" in comp_md
    assert "Recovery Rate" in comp_md
    assert "Constraint Retention" in comp_md
    assert "Cache Hit Rate" in comp_md
    assert json.loads((out_dir / "comparison.json").read_text(encoding="utf-8"))["experiment_name"] == "phase6_test_matrix"

    # Calibrate full budget from V4's pilot summary.json
    pilot_est = estimate_budget_from_pilot(
        out_dir / "V4" / "summary.json",
        num_tasks=20,
        repeats=3,
        num_versions=4,
    )
    assert pilot_est.total_runs == 240
    assert pilot_est.avg_input_tokens > 0

    # Generate structured Trace failure analysis notes from V0's failed trial
    notes_dir = tmp_path / "notes"
    notes = analyze_failed_trials(out_dir / "V0" / "summary.json", output_notes_dir=notes_dir)
    assert len(notes) == 1
    note_text = notes[0].read_text(encoding="utf-8")
    assert "## Experiment 001" in note_text
    assert "### 异常表现" in note_text
    assert "### Trace 分析" in note_text
    assert "### 原因假设" in note_text
    assert "### 修改方案" in note_text
    assert "### 对照实验" in note_text
    assert "### 结论" in note_text
