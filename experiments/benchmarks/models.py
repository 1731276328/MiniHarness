"""Data models for MiniHarness Benchmark suites, trials, and V0 baseline reports."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class BenchmarkSuite(StrEnum):
    PUBLIC = "public"
    STRESS = "stress"
    ALL = "all"


class DatasetSplit(StrEnum):
    DEV = "dev"
    TEST = "test"
    STRESS = "stress"


class TaskCategory(StrEnum):
    BFCL_BASIC_IRRELEVANCE = "bfcl_basic_irrelevance"
    BFCL_MULTI_TOOL = "bfcl_multi_tool"
    BFCL_MULTI_TURN = "bfcl_multi_turn"
    AGENTBENCH_DB = "agentbench_db"
    AGENTBENCH_OS = "agentbench_os"
    STRESS_LONG_CONTEXT = "stress_long_context"
    STRESS_TOOL_ERROR = "stress_tool_error"
    STRESS_LOOP_PRONE = "stress_loop_prone"
    STRESS_WRONG_MEMORY = "stress_wrong_memory"
    STRESS_SKILL_DISTRACTION = "stress_skill_distraction"
    STRESS_INTERRUPTION_RECOVERY = "stress_interruption_recovery"
    TOOL_POLICY_DIRECT = "tool_policy_direct"
    TOOL_POLICY_REQUIRED = "tool_policy_required"


class BenchmarkTask(BaseModel):
    """Single pinned benchmark task specification."""

    id: str
    source_benchmark: str
    dataset_version: str
    suite: BenchmarkSuite
    category: TaskCategory
    split: DatasetSplit
    title: str
    turns: list[str] = Field(..., min_length=1)
    system_prompt: str | None = None
    max_steps: int = Field(default=12, ge=1, le=50)
    setup: dict[str, Any] = Field(default_factory=dict)
    evaluation: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


class EvalCheckResult(BaseModel):
    """Result of a single deterministic evaluation assertion."""

    name: str
    passed: bool
    detail: str = ""


class EvalOutcome(BaseModel):
    """Aggregated evaluation outcome for a single trial."""

    passed: bool
    score: float
    reason: str
    checks: list[EvalCheckResult] = Field(default_factory=list)


class TrialResult(BaseModel):
    """Recorded execution and evaluation result for one (task, repeat) trial."""

    task_id: str
    category: TaskCategory
    split: DatasetSplit
    trial: int
    run_id: str
    passed: bool
    score: float
    reason: str
    checks: list[EvalCheckResult] = Field(default_factory=list)
    status: str
    steps: int = 0
    tool_calls: int = 0
    invalid_tool_calls: int = 0
    # Trace-derived counters; None denotes historical reports without these fields.
    model_calls: int | None = None
    requested_tool_calls: int | None = None
    successful_tool_calls: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    wall_time_ms: float = 0.0
    estimated_cost: float = 0.0
    had_error: bool = False
    constraint_checks_total: int = 0
    constraint_checks_passed: int = 0
    cache_reported: bool = False
    compactions_count: int = 0
    trace_file: str | None = None
    final_output: str | None = None


class TaskSummary(BaseModel):
    """Per-task aggregated statistics across repeats (including Pass^k)."""

    task_id: str
    category: TaskCategory
    split: DatasetSplit
    trials: int
    passed_trials: int
    pass_rate: float
    pass_all: bool
    avg_tokens: float
    avg_wall_time_ms: float


class BaselineReport(BaseModel):
    """Aggregated V0 baseline benchmark report (Phase 2)."""

    experiment_id: str
    harness_version: str = "V0"
    model: str
    dataset_version: str
    disclaimer: str = (
        "Results are measured on a pinned 20-task curated subset (plus optional stress tasks) "
        "using custom MiniHarness adapters and MUST NOT be reported as official full leaderboard scores."
    )
    suite: str
    split_filter: str | None = None
    repeats: int
    total_tasks: int
    total_runs: int
    task_success_rate: float
    pass_all_rate: float
    total_input_tokens: int
    total_output_tokens: int
    total_cached_tokens: int
    total_tokens: int
    total_tool_calls: int
    total_invalid_tool_calls: int
    total_wall_time_ms: float
    total_estimated_cost: float
    recovery_rate: float | None = None
    constraint_retention: float | None = None
    cache_hit_rate: float | None = None
    budget_stopped: bool = False
    budget_stop_reason: str | None = None
    category_breakdown: dict[str, dict[str, Any]] = Field(default_factory=dict)
    task_summaries: list[TaskSummary] = Field(default_factory=list)
    trials: list[TrialResult] = Field(default_factory=list)
