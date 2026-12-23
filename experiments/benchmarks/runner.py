"""V0 Baseline Benchmark Runner (Phase 2).

Runs MiniHarness V0 (Phase 1 minimal Agent Loop + Phase 2 JSONL Trace Recorder,
with NO context compaction, NO memory, NO skills, and NO error recovery) across
pinned public and/or stress benchmark suites, computes Pass^k and resource
metrics, enforces token/cost budget caps, and writes JSON + Markdown reports.

Usage:
    python -m benchmarks.runner --list
    python -m benchmarks.runner --suite public --limit 5 --repeats 1
    python -m benchmarks.runner --suite public --repeats 3 --output-dir experiments/results/v0_baseline
"""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from experiments.benchmarks.adapters import (
    AgentBenchDBAdapter,
    AgentBenchOSAdapter,
    BaseBenchmarkAdapter,
    BFCLAdapter,
    StressAdapter,
)
from experiments.benchmarks.evaluator import evaluate_trial
from experiments.benchmarks.metrics import compute_ten_metrics
from experiments.benchmarks.models import (
    BaselineReport,
    BenchmarkSuite,
    BenchmarkTask,
    DatasetSplit,
    TaskSummary,
    TrialResult,
)
from experiments.benchmarks.versions import HarnessProfile, build_agent_for_profile, get_profile
from harness.config import ModelConfig, SandboxConfig, SandboxMode
from harness.exceptions import (
    BudgetExceededError,
    LoopAbortError,
    MaxStepsExceeded,
    ModelError,
    RecoveryConflictError,
)
from harness.models import BaseModelAdapter, OpenAICompatibleAdapter
from harness.state import RunStatus
from harness.tracing import EventType, JSONLTraceRecorder, TraceRedactor, summarize_trace

DATASETS_DIR = Path(__file__).resolve().parent / "datasets"


class BudgetConfig(BaseModel):
    """Token and monetary cost tracking / budget caps for benchmark runs."""

    input_price_per_million: float = Field(default=0.0, ge=0.0)
    output_price_per_million: float = Field(default=0.0, ge=0.0)
    max_total_tokens: int | None = Field(default=None, gt=0)
    max_total_cost: float | None = Field(default=None, gt=0.0)

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        cost = (
            (input_tokens / 1_000_000.0) * self.input_price_per_million
            + (output_tokens / 1_000_000.0) * self.output_price_per_million
        )
        return round(cost, 6)


def load_manifest() -> dict:
    manifest_path = DATASETS_DIR / "manifest.json"
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def load_tasks(
    *,
    suite: BenchmarkSuite = BenchmarkSuite.PUBLIC,
    split: DatasetSplit | None = None,
    task_ids: list[str] | None = None,
    limit: int | None = None,
) -> list[BenchmarkTask]:
    """Load pinned benchmark tasks from ``benchmarks/datasets/``."""
    manifest = load_manifest()
    files_map: dict[str, list[str]] = manifest["files"]

    file_names: list[str] = []
    if suite in (BenchmarkSuite.PUBLIC, BenchmarkSuite.ALL):
        file_names.extend(files_map["public"])
    if suite in (BenchmarkSuite.STRESS, BenchmarkSuite.ALL):
        file_names.extend(files_map["stress"])

    tasks: list[BenchmarkTask] = []
    for fname in file_names:
        raw_list = json.loads((DATASETS_DIR / fname).read_text(encoding="utf-8"))
        for item in raw_list:
            tasks.append(BenchmarkTask.model_validate(item))

    if split is not None:
        tasks = [t for t in tasks if t.split == split]
    if task_ids:
        wanted = set(task_ids)
        tasks = [t for t in tasks if t.id in wanted]
    if limit is not None:
        tasks = tasks[:limit]
    return tasks


def _adapter_for_task(
    task: BenchmarkTask,
    sandbox_config: SandboxConfig,
) -> BaseBenchmarkAdapter:
    adapter_name = str(task.setup.get("adapter") or "")
    if adapter_name == "bfcl":
        return BFCLAdapter()
    if adapter_name == "agentbench_db":
        return AgentBenchDBAdapter()
    if adapter_name == "agentbench_os":
        return AgentBenchOSAdapter(sandbox_config=sandbox_config)
    if adapter_name == "stress":
        return StressAdapter(sandbox_config=sandbox_config)
    raise ValueError(f"Unsupported adapter '{adapter_name}' in task '{task.id}'.")


class BenchmarkRunner:
    """Executes MiniHarness benchmark suites for any ``HarnessProfile`` (V0–V4 / ablations)."""

    def __init__(
        self,
        model_factory: Callable[[BenchmarkTask, int], BaseModelAdapter],
        *,
        model_name: str,
        output_dir: Path | str,
        profile: HarnessProfile | None = None,
        sandbox_config: SandboxConfig | None = None,
        budget: BudgetConfig | None = None,
        extra_secret_values: list[str] | None = None,
        experiment_id: str | None = None,
        disclaimer: str | None = None,
    ) -> None:
        self.model_factory = model_factory
        self.model_name = model_name
        self.output_dir = Path(output_dir)
        self.profile = profile or get_profile("V0")
        self.sandbox_config = sandbox_config or SandboxConfig()
        self.budget = budget or BudgetConfig()
        self.extra_secret_values = extra_secret_values or []
        self.disclaimer = disclaimer
        self.experiment_id = experiment_id or (
            f"{self.profile.name.lower()}_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        )

    async def run(
        self,
        tasks: list[BenchmarkTask],
        *,
        suite_name: str = "public",
        split_filter: str | None = None,
        repeats: int = 3,
        verbose: bool = False,
    ) -> BaselineReport:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        traces_dir = self.output_dir / "traces"
        traces_dir.mkdir(parents=True, exist_ok=True)

        trials: list[TrialResult] = []
        cumulative_tokens = 0
        cumulative_cost = 0.0
        budget_stopped = False
        budget_stop_reason: str | None = None

        for task in tasks:
            if budget_stopped:
                break
            for trial_idx in range(1, repeats + 1):
                if (
                    self.budget.max_total_tokens is not None
                    and cumulative_tokens >= self.budget.max_total_tokens
                ):
                    budget_stopped = True
                    budget_stop_reason = (
                        f"Cumulative token cap reached ({cumulative_tokens} >= {self.budget.max_total_tokens})."
                    )
                    break
                if (
                    self.budget.max_total_cost is not None
                    and cumulative_cost >= self.budget.max_total_cost
                ):
                    budget_stopped = True
                    budget_stop_reason = (
                        f"Cumulative cost cap reached ({cumulative_cost:.4f} >= {self.budget.max_total_cost:.4f})."
                    )
                    break

                trial_res = await self._run_single_trial(task, trial_idx, traces_dir)
                trials.append(trial_res)
                cumulative_tokens += trial_res.total_tokens
                cumulative_cost += trial_res.estimated_cost

                if verbose:
                    tag = "PASS" if trial_res.passed else "FAIL"
                    print(
                        f"[{tag}] {task.id} (trial {trial_idx}/{repeats}) "
                        f"steps={trial_res.steps} tools={trial_res.tool_calls} "
                        f"tokens={trial_res.total_tokens} time={trial_res.wall_time_ms:.0f}ms | {trial_res.reason}"
                    )

        report = self._build_report(
            tasks=tasks,
            trials=trials,
            suite_name=suite_name,
            split_filter=split_filter,
            repeats=repeats,
            budget_stopped=budget_stopped,
            budget_stop_reason=budget_stop_reason,
        )
        self._write_reports(report)
        return report

    async def _run_single_trial(
        self,
        task: BenchmarkTask,
        trial_idx: int,
        traces_dir: Path,
    ) -> TrialResult:
        run_id = f"{task.id}__r{trial_idx}"
        trace_file = traces_dir / f"{run_id}.jsonl"
        if trace_file.exists():
            trace_file.unlink()

        adapter = _adapter_for_task(task, self.sandbox_config)
        recorder = JSONLTraceRecorder(
            file_path=trace_file,
            redactor=TraceRedactor(extra_secret_values=self.extra_secret_values),
        )

        with tempfile.TemporaryDirectory(prefix=f"mh_{task.id}_r{trial_idx}_") as tmp:
            workspace = Path(tmp)
            env = adapter.prepare(task, workspace)
            model = self.model_factory(task, trial_idx)

            agent, context_manager, cleanup = build_agent_for_profile(
                self.profile,
                task=task,
                model=model,
                env=env,
                workspace=workspace,
                trace_sink=recorder,
                input_price_per_million=self.budget.input_price_per_million,
                output_price_per_million=self.budget.output_price_per_million,
            )

            start = time.perf_counter()
            status = RunStatus.COMPLETED.value
            final_output: str | None = None
            total_steps = 0
            total_tool_calls = 0
            input_tokens = 0
            output_tokens = 0
            cached_tokens = 0
            cache_reported = False

            try:
                for turn_idx, prompt in enumerate(task.turns, start=1):
                    turn_run_id = run_id if len(task.turns) == 1 else f"{run_id}_t{turn_idx}"
                    res = await agent.run(prompt, run_id=turn_run_id)
                    final_output = res.output
                    status = res.status.value
                    total_steps += res.steps
                    total_tool_calls += res.tool_calls_count
                    input_tokens += res.usage.input_tokens
                    output_tokens += res.usage.output_tokens
                    if res.usage.cached_tokens is not None:
                        cache_reported = True
                        cached_tokens += res.usage.cached_tokens
            except MaxStepsExceeded:
                status = RunStatus.MAX_STEPS_EXCEEDED.value
            except BudgetExceededError as exc:
                status = RunStatus.BUDGET_EXCEEDED.value
                final_output = f"[BudgetExceeded] {exc}"
            except LoopAbortError as exc:
                status = RunStatus.ABORTED_LOOP.value
                final_output = f"[LoopAbort] {exc}"
            except RecoveryConflictError as exc:
                status = RunStatus.PAUSED_RECONCILIATION.value
                final_output = f"[RecoveryConflict] {exc}"
            except ModelError as exc:
                status = RunStatus.FAILED.value
                final_output = f"[ModelError] {exc}"
            except Exception as exc:  # pragma: no cover - defensive trial boundary
                status = RunStatus.FAILED.value
                final_output = f"[UnexpectedError] {type(exc).__name__}: {exc}"
            finally:
                cleanup()
                await model.aclose()

            wall_time_ms = round((time.perf_counter() - start) * 1000.0, 2)
            trace_summary = summarize_trace(recorder.events)
            compactions_count = sum(1 for ev in recorder.events if ev.event == EventType.CONTEXT_MODIFY)
            if not cache_reported:
                cache_reported = any(
                    ev.event == EventType.MODEL_GENERATE and ev.cached_tokens is not None
                    for ev in recorder.events
                )

            if status != RunStatus.COMPLETED.value:
                total_steps = max(total_steps, trace_summary.steps)
                total_tool_calls = max(total_tool_calls, trace_summary.tool_calls)
                input_tokens = max(input_tokens, trace_summary.input_tokens)
                output_tokens = max(output_tokens, trace_summary.output_tokens)
                cached_tokens = max(cached_tokens, trace_summary.cached_tokens)

            eval_outcome = await evaluate_trial(
                task,
                env,
                final_output=final_output,
                run_status=status,
            )

        constraint_checks = [
            c
            for c in eval_outcome.checks
            if c.name.startswith(("file_exact:", "output_not_contains:", "expect_no_tool_calls"))
        ]
        had_error = (
            trace_summary.failed_tool_calls > 0
            or trace_summary.errors > 0
            or status != RunStatus.COMPLETED.value
        )

        total_tokens = input_tokens + output_tokens
        estimated_cost = self.budget.estimate_cost(input_tokens, output_tokens)

        return TrialResult(
            task_id=task.id,
            category=task.category,
            split=task.split,
            trial=trial_idx,
            run_id=run_id,
            passed=eval_outcome.passed,
            score=eval_outcome.score,
            reason=eval_outcome.reason,
            checks=eval_outcome.checks,
            status=status,
            steps=total_steps,
            tool_calls=total_tool_calls,
            invalid_tool_calls=trace_summary.invalid_tool_calls,
            model_calls=trace_summary.model_calls,
            requested_tool_calls=sum(
                len(ev.tool_calls or []) for ev in recorder.events if ev.event == EventType.MODEL_GENERATE
            ),
            successful_tool_calls=sum(
                ev.event == EventType.TOOL_EXECUTE and ev.status == "success" for ev in recorder.events
            ),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            total_tokens=total_tokens,
            wall_time_ms=wall_time_ms,
            estimated_cost=estimated_cost,
            had_error=had_error,
            constraint_checks_total=len(constraint_checks),
            constraint_checks_passed=sum(1 for c in constraint_checks if c.passed),
            cache_reported=cache_reported,
            compactions_count=compactions_count,
            trace_file=str(trace_file),
            final_output=final_output,
        )

    def _build_report(
        self,
        *,
        tasks: list[BenchmarkTask],
        trials: list[TrialResult],
        suite_name: str,
        split_filter: str | None,
        repeats: int,
        budget_stopped: bool,
        budget_stop_reason: str | None,
    ) -> BaselineReport:
        dataset_version = tasks[0].dataset_version if tasks else load_manifest()["dataset_version"]

        by_task: dict[str, list[TrialResult]] = defaultdict(list)
        by_cat: dict[str, list[TrialResult]] = defaultdict(list)
        for tr in trials:
            by_task[tr.task_id].append(tr)
            by_cat[tr.category.value].append(tr)

        task_summaries: list[TaskSummary] = []
        for task in tasks:
            t_trials = by_task.get(task.id, [])
            if not t_trials:
                continue
            passed_n = sum(1 for t in t_trials if t.passed)
            task_summaries.append(
                TaskSummary(
                    task_id=task.id,
                    category=task.category,
                    split=task.split,
                    trials=len(t_trials),
                    passed_trials=passed_n,
                    pass_rate=round(passed_n / len(t_trials), 4),
                    pass_all=(len(t_trials) == repeats and passed_n == repeats),
                    avg_tokens=round(sum(t.total_tokens for t in t_trials) / len(t_trials), 1),
                    avg_wall_time_ms=round(sum(t.wall_time_ms for t in t_trials) / len(t_trials), 1),
                )
            )

        category_breakdown: dict[str, dict] = {}
        for cat, cat_trials in sorted(by_cat.items()):
            cat_tasks = [ts for ts in task_summaries if ts.category.value == cat]
            cat_passed = sum(1 for t in cat_trials if t.passed)
            category_breakdown[cat] = {
                "tasks": len(cat_tasks),
                "runs": len(cat_trials),
                "success_rate": round(cat_passed / len(cat_trials), 4) if cat_trials else 0.0,
                "pass_all_rate": (
                    round(sum(1 for ts in cat_tasks if ts.pass_all) / len(cat_tasks), 4)
                    if cat_tasks
                    else 0.0
                ),
                "avg_tokens": round(sum(t.total_tokens for t in cat_trials) / len(cat_trials), 1),
            }

        total_runs = len(trials)
        pass_all_rate = (
            round(sum(1 for ts in task_summaries if ts.pass_all) / len(task_summaries), 4)
            if task_summaries
            else 0.0
        )
        ten = compute_ten_metrics(trials, pass_all_rate=pass_all_rate)

        return BaselineReport(
            experiment_id=self.experiment_id,
            **({"disclaimer": self.disclaimer} if self.disclaimer is not None else {}),
            harness_version=self.profile.name,
            model=self.model_name,
            dataset_version=dataset_version,
            suite=suite_name,
            split_filter=split_filter,
            repeats=repeats,
            total_tasks=len(task_summaries),
            total_runs=total_runs,
            task_success_rate=ten.task_success_rate,
            pass_all_rate=ten.pass_all_rate,
            total_input_tokens=ten.input_tokens,
            total_output_tokens=ten.output_tokens,
            total_cached_tokens=sum(t.cached_tokens for t in trials),
            total_tokens=ten.input_tokens + ten.output_tokens,
            total_tool_calls=ten.tool_calls,
            total_invalid_tool_calls=ten.invalid_calls,
            total_wall_time_ms=ten.wall_time_ms,
            total_estimated_cost=round(sum(t.estimated_cost for t in trials), 6),
            recovery_rate=ten.recovery_rate,
            constraint_retention=ten.constraint_retention,
            cache_hit_rate=ten.cache_hit_rate,
            budget_stopped=budget_stopped,
            budget_stop_reason=budget_stop_reason,
            category_breakdown=category_breakdown,
            task_summaries=task_summaries,
            trials=trials,
        )

    def _write_reports(self, report: BaselineReport) -> None:
        summary_path = self.output_dir / "summary.json"
        summary_path.write_text(
            report.model_dump_json(indent=2),
            encoding="utf-8",
        )

        md_path = self.output_dir / "report.md"
        md_path.write_text(render_baseline_markdown(report), encoding="utf-8")


def render_baseline_markdown(report: BaselineReport) -> str:
    """Render a human-readable Markdown V0 baseline report."""
    pass_k_label = f"Pass^{report.repeats}"
    lines = [
        f"# MiniHarness {report.harness_version} Baseline Report (`{report.experiment_id}`)",
        "",
        f"> **Note:** {report.disclaimer}",
        "",
        "## Overview",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Harness Version | `{report.harness_version}` |",
        f"| Model | `{report.model}` |",
        f"| Dataset Version | `{report.dataset_version}` |",
        f"| Suite / Split | `{report.suite}` / `{report.split_filter or 'all'}` |",
        f"| Tasks × Repeats | {report.total_tasks} × {report.repeats} = {report.total_runs} runs |",
        f"| Task Success Rate | **{report.task_success_rate * 100:.1f}%** |",
        f"| {pass_k_label} | **{report.pass_all_rate * 100:.1f}%** |",
        f"| Total Tokens | {report.total_tokens:,} (in={report.total_input_tokens:,}, out={report.total_output_tokens:,}, cached={report.total_cached_tokens:,}) |",
        f"| Tool Calls (Invalid) | {report.total_tool_calls} ({report.total_invalid_tool_calls}) |",
        f"| Total Wall Time | {report.total_wall_time_ms / 1000.0:.2f}s |",
        f"| Recovery Rate | {f'{report.recovery_rate * 100:.1f}%' if report.recovery_rate is not None else 'N/A'} |",
        f"| Constraint Retention | {f'{report.constraint_retention * 100:.1f}%' if report.constraint_retention is not None else 'N/A'} |",
        f"| Cache Hit Rate | {f'{report.cache_hit_rate * 100:.1f}%' if report.cache_hit_rate is not None else 'N/A'} |",
        f"| Estimated Cost | {report.total_estimated_cost:.4f} |",
    ]

    if report.budget_stopped:
        lines.append(f"| Budget Cap Triggered | Yes — {report.budget_stop_reason} |")

    lines.extend(
        [
            "",
            "## Category Breakdown",
            "",
            f"| Category | Tasks | Runs | Success Rate | {pass_k_label} | Avg Tokens |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for cat, stats in report.category_breakdown.items():
        lines.append(
            f"| `{cat}` | {stats['tasks']} | {stats['runs']} | "
            f"{stats['success_rate'] * 100:.1f}% | {stats['pass_all_rate'] * 100:.1f}% | {stats['avg_tokens']:.1f} |"
        )

    lines.extend(
        [
            "",
            "## Per-Task Results",
            "",
            f"| Task ID | Category | Split | Passed / Trials | {pass_k_label} | Avg Tokens | Avg Time (ms) |",
            "| --- | --- | --- | ---: | :---: | ---: | ---: |",
        ]
    )
    for ts in report.task_summaries:
        flag = "PASS" if ts.pass_all else "FAIL"
        lines.append(
            f"| `{ts.task_id}` | `{ts.category.value}` | `{ts.split.value}` | "
            f"{ts.passed_trials}/{ts.trials} | {flag} | {ts.avg_tokens:.1f} | {ts.avg_wall_time_ms:.1f} |"
        )

    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="miniharness-bench",
        description="MiniHarness Phase 2 — V0 Baseline Benchmark Runner",
    )
    parser.add_argument(
        "--suite",
        choices=[s.value for s in BenchmarkSuite],
        default=BenchmarkSuite.PUBLIC.value,
        help="Benchmark suite to run (default: public = 20 tasks).",
    )
    parser.add_argument(
        "--split",
        choices=[s.value for s in DatasetSplit],
        default=None,
        help="Optional dataset split filter (dev, test, or stress).",
    )
    parser.add_argument(
        "--tasks",
        nargs="*",
        default=None,
        help="Optional list of specific task IDs to run.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Run only the first N tasks (e.g., --limit 5 for initial budget check).",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=3,
        help="Number of repeated runs per task (default: 3 -> 20x3=60 runs).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for traces, summary.json, and report.md.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override LLM model name.",
    )
    parser.add_argument(
        "--sandbox",
        choices=[m.value for m in SandboxMode],
        default=None,
        help="Sandbox isolation backend for OS/Stress tasks.",
    )
    parser.add_argument(
        "--input-price-per-m",
        type=float,
        default=0.0,
        help="Input token price per 1M tokens for cost estimation.",
    )
    parser.add_argument(
        "--output-price-per-m",
        type=float,
        default=0.0,
        help="Output token price per 1M tokens for cost estimation.",
    )
    parser.add_argument(
        "--max-total-tokens",
        type=int,
        default=None,
        help="Cumulative token budget cap across the benchmark run.",
    )
    parser.add_argument(
        "--max-total-cost",
        type=float,
        default=None,
        help="Cumulative cost cap across the benchmark run.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List matching pinned benchmark tasks and exit without calling an LLM.",
    )
    return parser


async def run_cli(args: argparse.Namespace) -> int:
    load_dotenv()

    suite = BenchmarkSuite(args.suite)
    split = DatasetSplit(args.split) if args.split else None
    tasks = load_tasks(suite=suite, split=split, task_ids=args.tasks, limit=args.limit)

    if args.list:
        manifest = load_manifest()
        print(f"Dataset version: {manifest['dataset_version']} | matched tasks: {len(tasks)}")
        print(f"{'Task ID':<18} | {'Split':<6} | {'Category':<28} | Title")
        print("-" * 100)
        for t in tasks:
            print(f"{t.id:<18} | {t.split.value:<6} | {t.category.value:<28} | {t.title}")
        return 0

    model_cfg = ModelConfig.from_env()
    if args.model:
        model_cfg.model = args.model

    sandbox_cfg = SandboxConfig.from_env()
    if args.sandbox:
        sandbox_cfg.mode = SandboxMode(args.sandbox)

    budget = BudgetConfig(
        input_price_per_million=args.input_price_per_m,
        output_price_per_million=args.output_price_per_m,
        max_total_tokens=args.max_total_tokens,
        max_total_cost=args.max_total_cost,
    )

    exp_id = "v0_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (Path("experiments/results") / exp_id)

    def _model_factory(_task: BenchmarkTask, _trial: int) -> BaseModelAdapter:
        return OpenAICompatibleAdapter(model_cfg)

    runner = BenchmarkRunner(
        model_factory=_model_factory,
        model_name=model_cfg.model,
        output_dir=output_dir,
        sandbox_config=sandbox_cfg,
        budget=budget,
        extra_secret_values=[model_cfg.api_key] if model_cfg.api_key else [],
        experiment_id=exp_id,
    )

    print(
        f"Starting MiniHarness V0 Baseline | model={model_cfg.model} | "
        f"tasks={len(tasks)} x repeats={args.repeats} ({len(tasks) * args.repeats} runs) | "
        f"output={output_dir}"
    )
    report = await runner.run(
        tasks,
        suite_name=suite.value,
        split_filter=args.split,
        repeats=args.repeats,
        verbose=True,
    )
    print("\n" + render_baseline_markdown(report))
    print(f"Saved baseline report to: {output_dir / 'report.md'}")
    print(f"Saved JSON summary to  : {output_dir / 'summary.json'}")
    print(f"Saved JSONL traces to  : {output_dir / 'traces'}")
    return 0


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_cli(args)))


if __name__ == "__main__":
    main()
