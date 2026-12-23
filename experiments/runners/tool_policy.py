"""Isolated A/B experiment for the default tool-use prompt (real model, no new routing).

The existing Phase 2 datasets and V0–V4 profiles remain unchanged. Both arms use
V4, a fresh temporary workspace and memory/checkpoint store per single-turn trial.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

from experiments.benchmarks.models import BenchmarkTask, TaskCategory, TrialResult
from experiments.benchmarks.runner import BenchmarkRunner, BudgetConfig, DATASETS_DIR
from experiments.benchmarks.versions import get_profile
from harness.config import DEFAULT_SYSTEM_PROMPT, LEGACY_SYSTEM_PROMPT, ModelConfig, SandboxConfig, SandboxMode
from harness.models import BaseModelAdapter, OpenAICompatibleAdapter

DATASET = DATASETS_DIR / "tool_policy_tasks.json"
PROMPTS = {"legacy": LEGACY_SYSTEM_PROMPT, "on_demand": DEFAULT_SYSTEM_PROMPT}
DISCLAIMER = (
    "Custom single-turn diagnostic suite, not an official benchmark or held-out generalization test. "
    "Answer checks are deterministic proxies; inspect open-ended answers manually."
)


def load_policy_tasks(*, limit_per_group: int | None = None) -> list[BenchmarkTask]:
    if limit_per_group is not None and limit_per_group < 1:
        raise ValueError("limit_per_group must be positive")
    tasks = [BenchmarkTask.model_validate(row) for row in json.loads(DATASET.read_text(encoding="utf-8"))]
    direct = [t for t in tasks if t.category == TaskCategory.TOOL_POLICY_DIRECT]
    required = [t for t in tasks if t.category == TaskCategory.TOOL_POLICY_REQUIRED]
    if (len(direct) + len(required) != len(tasks) or not direct or not required
            or len({t.id for t in tasks}) != len(tasks)
            or any(len(t.turns) != 1 or t.system_prompt is not None for t in tasks)):
        raise ValueError("Invalid tool-policy dataset: expected unique, unprompted single-turn cases in both groups.")
    return direct[:limit_per_group] + required[:limit_per_group]


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _average(values: list[float | int]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def summarize_policy_trials(trials: list[TrialResult]) -> dict[str, Any]:
    """Evaluate unnecessary calls separately from task completion/answer quality.

    A failed answer with no calls is not a successful direct answer. Requests are
    counted from model traces (including invalid/skipped calls), not mock tool state.
    """
    for t in trials:
        if t.requested_tool_calls is None or t.model_calls is None or t.successful_tool_calls is None:
            raise ValueError("Policy metrics require the new trace-derived counters")
    direct = [t for t in trials if t.category == TaskCategory.TOOL_POLICY_DIRECT]
    required = [t for t in trials if t.category == TaskCategory.TOOL_POLICY_REQUIRED]
    quality_ok = lambda t: t.passed and t.status == "completed" and bool((t.final_output or "").strip())
    direct_used = sum(bool(t.requested_tool_calls) for t in direct)
    direct_ok = sum(quality_ok(t) and t.requested_tool_calls == 0 for t in direct)
    required_ok = sum(quality_ok(t) and bool(t.successful_tool_calls) for t in required)
    return {
        "trials": len(trials),
        "direct_trials": len(direct),
        "required_trials": len(required),
        "unnecessary_tool_rate": _rate(direct_used, len(direct)),
        "direct_answer_quality_rate": _rate(sum(quality_ok(t) for t in direct), len(direct)),
        "direct_success_without_tools": _rate(direct_ok, len(direct)),
        "required_task_success_rate": _rate(required_ok, len(required)),
        "overall_policy_success_rate": _rate(direct_ok + required_ok, len(trials)),
        "completion_rate": _rate(sum(t.status == "completed" for t in trials), len(trials)),
        "mean_direct_requested_tools": _average([t.requested_tool_calls or 0 for t in direct]),
        "mean_direct_model_responses": _average([t.model_calls or 0 for t in direct]),
        "mean_direct_tokens": _average([t.total_tokens for t in direct]),
        "mean_direct_wall_ms": _average([t.wall_time_ms for t in direct]),
        "mean_requested_tools": _average([t.requested_tool_calls or 0 for t in trials]),
        "mean_model_responses": _average([t.model_calls or 0 for t in trials]),
        "mean_tokens": _average([t.total_tokens for t in trials]),
        "mean_wall_ms": _average([t.wall_time_ms for t in trials]),
        "total_tokens": sum(t.total_tokens for t in trials),
        "total_estimated_cost": round(sum(t.estimated_cost for t in trials), 6),
    }


def render_comparison(report: dict[str, Any]) -> str:
    def fmt(v: Any, rate: bool = False) -> str:
        if v is None:
            return "N/A"
        return f"{v * 100:.1f}%" if rate else str(v)

    a, b = (report["paired_metrics"][arm] for arm in PROMPTS)
    lines = [
        "# MiniHarness — Tool-policy prompt A/B experiment", "",
        f"> {DISCLAIMER}", "",
        f"- Model: `{report['model']}` | Profile: V4 | Temperature: {report['temperature']}",
        f"- Paired trials: {report['paired_trials']} / {report['planned_trials_per_arm']} per arm",
        f"- Full coverage: {'yes' if report['complete'] else 'NO — partial comparison only'}",
        f"- Execution order: {' → '.join(report['arm_order'])}", "",
        "| Metric (matched task/repeat pairs) | Legacy | On-demand |",
        "| --- | ---: | ---: |",
    ]
    for field, label, rate in [
        ("direct_trials", "No-tool tasks, trials", False),
        ("required_trials", "Tool-required tasks, trials", False),
        ("unnecessary_tool_rate", "Direct tasks requesting any tool ↓", True),
        ("direct_answer_quality_rate", "Direct answer quality proxy ↑", True),
        ("direct_success_without_tools", "Direct success with zero requests ↑", True),
        ("required_task_success_rate", "Required tasks passed with a successful tool ↑", True),
        ("overall_policy_success_rate", "Overall policy success ↑", True),
        ("completion_rate", "Completion rate ↑", True),
        ("mean_direct_requested_tools", "Mean requested tools / direct trial ↓", False),
        ("mean_direct_model_responses", "Mean model responses / direct trial ↓", False),
        ("mean_direct_tokens", "Mean tokens / direct trial ↓", False),
        ("mean_direct_wall_ms", "Mean wall time / direct trial (ms) ↓", False),
        ("mean_requested_tools", "Mean requested tools / all trials ↓", False),
        ("mean_model_responses", "Mean model responses / all trials ↓", False),
        ("mean_tokens", "Mean tokens / all trials ↓", False),
        ("mean_wall_ms", "Mean wall time / all trials (ms) ↓", False),
    ]:
        lines.append(f"| {label} | {fmt(a[field], rate)} | {fmt(b[field], rate)} |")
    lines.extend([
        "", "## Interpretation", "",
        "- A lower unnecessary-tool rate alone is insufficient: direct answer quality "
        "and tool-required success must also be preserved.",
        "- Model responses count traced successful API responses, not network attempts or retries.",
        "- Reported tokens are API usage, not discounted billed tokens. Wall time includes local execution.",
        "- Open-ended greetings use completion/non-empty output as a proxy; manually review traces.",
        "- Groups run sequentially; network latency and provider-side caches can affect results. "
        "Counterbalance with a separate --reverse-order run if needed.",
        "- Per-arm summary.json/report.md/traces preserve individual runs. Unmatched partial-budget "
        "trials are excluded from paired metrics and disclosed in comparison.json.",
    ])
    return "\n".join(lines) + "\n"


async def run_policy_experiment(
    *,
    tasks: list[BenchmarkTask],
    model_factory: Callable[[str, BenchmarkTask, int], BaseModelAdapter],
    model_name: str,
    output_dir: Path,
    repeats: int = 3,
    sandbox_config: SandboxConfig | None = None,
    budget: BudgetConfig | None = None,
    max_run_tokens: int = 16000,
    temperature: float = 0.0,
    reverse_order: bool = False,
    extra_secret_values: list[str] | None = None,
) -> dict[str, Any]:
    if repeats < 1 or max_run_tokens < 1 or not tasks:
        raise ValueError("A positive repeat count, run token cap and nonempty task list are required.")
    output_dir = Path(output_dir)
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(f"Use an empty output directory to preserve previous results: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    profile = get_profile("V4")
    profile.max_run_tokens = max_run_tokens
    profile.temperature = temperature
    budget = budget or BudgetConfig()
    sandbox_config = sandbox_config or SandboxConfig()
    order = list(reversed(PROMPTS)) if reverse_order else list(PROMPTS)
    # Save exact task/prompt/profile snapshots before running, independent of later edits.
    (output_dir / "protocol.json").write_text(json.dumps({
        "dataset_version": tasks[0].dataset_version,
        "tasks": [t.model_dump(mode="json") for t in tasks],
        "prompts": PROMPTS,
        "prompt_sha256": {k: hashlib.sha256(v.encode()).hexdigest() for k, v in PROMPTS.items()},
        "model": model_name, "temperature": temperature, "profile": profile.model_dump(mode="json"),
        "sandbox": sandbox_config.model_dump(mode="json"), "budget_per_arm": budget.model_dump(mode="json"),
        "repeats": repeats, "arm_order": order, "disclaimer": DISCLAIMER,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    reports = {}
    for arm in order:
        arm_tasks = [t.model_copy(deep=True, update={"system_prompt": PROMPTS[arm]}) for t in tasks]
        runner = BenchmarkRunner(
            model_factory=lambda task, repeat, arm=arm: model_factory(arm, task, repeat),
            model_name=model_name,
            output_dir=output_dir / arm,
            profile=profile.model_copy(deep=True),
            sandbox_config=sandbox_config,
            budget=budget,
            extra_secret_values=extra_secret_values,
            experiment_id=f"tool_policy_{arm}",
            disclaimer=DISCLAIMER,
        )
        reports[arm] = await runner.run(arm_tasks, suite_name="tool_policy", repeats=repeats, verbose=True)

    indexed = {arm: {(t.task_id, t.trial): t for t in report.trials} for arm, report in reports.items()}
    paired = set.intersection(*(set(index) for index in indexed.values()))
    expected = len(tasks) * repeats
    result = {
        "model": model_name, "temperature": temperature, "profile": "V4",
        "planned_trials_per_arm": expected, "paired_trials": len(paired),
        "complete": len(paired) == expected,
        "arm_order": order, "disclaimer": DISCLAIMER,
        "arms": {
            arm: {
                "budget_stopped": report.budget_stopped,
                "budget_stop_reason": report.budget_stop_reason,
                "unmatched_trials": len(indexed[arm]) - len(paired),
                "metrics_all_attempted": summarize_policy_trials(report.trials),
            }
            for arm, report in reports.items()
        },
        "paired_metrics": {
            arm: summarize_policy_trials([indexed[arm][key] for key in sorted(paired)])
            for arm in PROMPTS
        },
    }
    (output_dir / "comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (output_dir / "comparison.md").write_text(render_comparison(result), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="List cases without contacting a model.")
    parser.add_argument("--limit-per-group", type=int, help="Pilot: select N cases from each category.")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--model")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-run-tokens", type=int, default=16000)
    parser.add_argument("--max-arm-tokens", type=int, help="Cumulative soft cap per arm, checked before each trial.")
    parser.add_argument("--max-arm-cost", type=float, help="Estimated cumulative cost cap per arm.")
    parser.add_argument("--input-price-per-m", type=float, default=0.0)
    parser.add_argument("--output-price-per-m", type=float, default=0.0)
    parser.add_argument("--sandbox", choices=[m.value for m in SandboxMode])
    parser.add_argument("--reverse-order", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    tasks = load_policy_tasks(limit_per_group=args.limit_per_group)
    if args.list:
        for t in tasks:
            print(f"{t.id:24} {t.category.value:23} {t.title}")
        print(f"{len(tasks)} tasks; no API requests.")
        return
    if args.max_arm_cost is not None and not (args.input_price_per_m or args.output_price_per_m):
        parser.error("--max-arm-cost requires configured token prices")
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    model_cfg = ModelConfig.from_env()
    if args.model:
        model_cfg.model = args.model
    model_cfg.temperature = args.temperature
    if not model_cfg.api_key:
        parser.error("Configure the model API key in .env or environment first.")
    sandbox_cfg = SandboxConfig.from_env()
    if args.sandbox:
        sandbox_cfg.mode = SandboxMode(args.sandbox)
    budget = BudgetConfig(
        max_total_tokens=args.max_arm_tokens, max_total_cost=args.max_arm_cost,
        input_price_per_million=args.input_price_per_m, output_price_per_million=args.output_price_per_m,
    )
    output = args.output_dir or Path("experiments/results") / (
        "tool_policy_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    )
    print(f"Model={model_cfg.model}; {len(tasks)} tasks × {args.repeats} repeats × 2 arms")
    result = asyncio.run(run_policy_experiment(
        tasks=tasks, model_factory=lambda _arm, _task, _repeat: OpenAICompatibleAdapter(model_cfg),
        model_name=model_cfg.model, output_dir=output, repeats=args.repeats,
        sandbox_config=sandbox_cfg, budget=budget, max_run_tokens=args.max_run_tokens,
        temperature=model_cfg.temperature, reverse_order=args.reverse_order,
        extra_secret_values=[model_cfg.api_key],
    ))
    print(render_comparison(result))
    print(f"Results saved to {output}")


if __name__ == "__main__":
    main()
