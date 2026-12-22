"""All 10 Phase 6 evaluation metrics and experiment budget calculator."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from experiments.benchmarks.models import BaselineReport, TrialResult


class TenMetricsSummary(BaseModel):
    """Exact 10 evaluation metrics specified in ``project.md`` Section 9.2."""

    task_success_rate: float = 0.0
    pass_all_rate: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    invalid_calls: int = 0
    wall_time_ms: float = 0.0
    recovery_rate: float | None = None
    constraint_retention: float | None = None
    cache_hit_rate: float | None = None

    # Supporting denominators for transparency
    trials_with_errors: int = 0
    recovered_trials: int = 0
    constraint_checks_total: int = 0
    constraint_checks_passed: int = 0


def compute_ten_metrics(
    trials: list[TrialResult],
    *,
    pass_all_rate: float,
) -> TenMetricsSummary:
    """Compute all 10 Phase 6 metrics from completed ``TrialResult`` records."""
    total_runs = len(trials)
    passed_runs = sum(1 for t in trials if t.passed)
    success_rate = round(passed_runs / total_runs, 4) if total_runs else 0.0

    input_tokens = sum(t.input_tokens for t in trials)
    output_tokens = sum(t.output_tokens for t in trials)
    cached_tokens = sum(t.cached_tokens for t in trials)
    tool_calls = sum(t.tool_calls for t in trials)
    invalid_calls = sum(t.invalid_tool_calls for t in trials)
    wall_time_ms = round(sum(t.wall_time_ms for t in trials), 2)

    # 8. Recovery Rate: fraction of trials that hit >= 1 error yet ultimately succeeded
    error_trials = [t for t in trials if t.had_error]
    recovered = [t for t in error_trials if t.passed]
    recovery_rate = round(len(recovered) / len(error_trials), 4) if error_trials else None

    # 9. Constraint Retention: pass rate across explicit constraint assertions
    c_total = sum(t.constraint_checks_total for t in trials)
    c_passed = sum(t.constraint_checks_passed for t in trials)
    constraint_retention = round(c_passed / c_total, 4) if c_total > 0 else None

    # 10. Cache Hit Rate: observable cached_tokens / input_tokens across provider-reported trials
    cache_reported_in = sum(t.input_tokens for t in trials if t.cached_tokens > 0 or t.cache_reported)
    cache_hit_rate = (
        round(cached_tokens / cache_reported_in, 4)
        if cache_reported_in > 0
        else (round(cached_tokens / input_tokens, 4) if cached_tokens > 0 and input_tokens > 0 else None)
    )

    return TenMetricsSummary(
        task_success_rate=success_rate,
        pass_all_rate=pass_all_rate,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        tool_calls=tool_calls,
        invalid_calls=invalid_calls,
        wall_time_ms=wall_time_ms,
        recovery_rate=recovery_rate,
        constraint_retention=constraint_retention,
        cache_hit_rate=cache_hit_rate,
        trials_with_errors=len(error_trials),
        recovered_trials=len(recovered),
        constraint_checks_total=c_total,
        constraint_checks_passed=c_passed,
    )


class BudgetEstimate(BaseModel):
    """Benchmark experiment cost & token calculator output (``project.md`` Section 9.3)."""

    num_tasks: int
    repeats: int
    num_versions: int
    total_runs: int
    avg_input_tokens: float
    avg_output_tokens: float
    compaction_overhead_ratio: float = 0.0
    estimated_total_input_tokens: int
    estimated_total_output_tokens: int
    input_price_per_million: float
    output_price_per_million: float
    currency: str = "¥"
    estimated_total_cost: float
    note: str = (
        "Estimate excludes optional external search or judge-model calls; "
        "actual spend depends on agent steps and compaction overhead."
    )


def estimate_experiment_budget(
    *,
    num_tasks: int = 20,
    repeats: int = 3,
    num_versions: int = 4,
    avg_input_tokens: float = 8_000.0,
    avg_output_tokens: float = 1_200.0,
    input_price_per_million: float = 4.0,
    output_price_per_million: float = 16.0,
    compaction_overhead_ratio: float = 0.0,
    currency: str = "¥",
) -> BudgetEstimate:
    """Estimate total runs, tokens, and model API cost before launching a full benchmark matrix."""
    total_runs = num_tasks * repeats * num_versions
    multiplier = 1.0 + max(0.0, compaction_overhead_ratio)
    total_in = int(round(total_runs * avg_input_tokens * multiplier))
    total_out = int(round(total_runs * avg_output_tokens * multiplier))
    cost = (
        (total_in / 1_000_000.0) * input_price_per_million
        + (total_out / 1_000_000.0) * output_price_per_million
    )
    return BudgetEstimate(
        num_tasks=num_tasks,
        repeats=repeats,
        num_versions=num_versions,
        total_runs=total_runs,
        avg_input_tokens=round(avg_input_tokens, 1),
        avg_output_tokens=round(avg_output_tokens, 1),
        compaction_overhead_ratio=compaction_overhead_ratio,
        estimated_total_input_tokens=total_in,
        estimated_total_output_tokens=total_out,
        input_price_per_million=input_price_per_million,
        output_price_per_million=output_price_per_million,
        currency=currency,
        estimated_total_cost=round(cost, 4),
    )


def estimate_budget_from_pilot(
    pilot_summary_path: Path | str,
    *,
    num_tasks: int = 20,
    repeats: int = 3,
    num_versions: int = 4,
    input_price_per_million: float = 4.0,
    output_price_per_million: float = 16.0,
    compaction_overhead_ratio: float = 0.05,
    currency: str = "¥",
) -> BudgetEstimate:
    """Calibrate full benchmark cost from an initial 5-task pilot ``summary.json``."""
    raw = json.loads(Path(pilot_summary_path).read_text(encoding="utf-8"))
    report = BaselineReport.model_validate(raw)
    n_runs = max(1, report.total_runs)
    avg_in = report.total_input_tokens / n_runs
    avg_out = report.total_output_tokens / n_runs
    return estimate_experiment_budget(
        num_tasks=num_tasks,
        repeats=repeats,
        num_versions=num_versions,
        avg_input_tokens=avg_in,
        avg_output_tokens=avg_out,
        input_price_per_million=input_price_per_million,
        output_price_per_million=output_price_per_million,
        compaction_overhead_ratio=compaction_overhead_ratio,
        currency=currency,
    )
