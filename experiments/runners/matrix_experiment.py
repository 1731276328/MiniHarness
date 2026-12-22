"""Controlled multi-version & ablation Experiment Runner and Trace Failure Analyzer (Phase 6).

Supports:
1. Running controlled V0–V4 progression or V4 ablation matrices under identical
   model, task split (dev / held-out test), sampling temperature, and budget caps.
2. Generating side-by-side 10-metric Markdown & JSON comparison reports with deltas.
3. Estimating experiment cost (from parameters or calibrated from a 5-task pilot run).
4. Auto-generating structured Trace failure analysis notes matching ``project.md`` Section 9.4.

Usage:
    miniharness-exp --estimate-budget --tasks 20 --repeats 3 --versions 4 --avg-in 8000 --avg-out 1200 --in-price 4 --out-price 16
    miniharness-exp --config experiments/configs/v0_to_v4_progression.json --split dev --repeats 3
    miniharness-exp --config experiments/configs/v4_ablations.json --split test --repeats 3
    miniharness-exp --analyze-failures experiments/results/v0_baseline/summary.json --notes-dir experiments/notes
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from experiments.benchmarks.metrics import (
    BudgetEstimate,
    estimate_budget_from_pilot,
    estimate_experiment_budget,
)
from experiments.benchmarks.models import BaselineReport, BenchmarkSuite, BenchmarkTask, DatasetSplit
from experiments.benchmarks.runner import BenchmarkRunner, BudgetConfig, load_tasks
from experiments.benchmarks.versions import HarnessProfile, get_profile
from harness.config import ModelConfig, SandboxConfig, SandboxMode
from harness.models import BaseModelAdapter, OpenAICompatibleAdapter
from harness.tracing import EventType, TraceEvent, load_trace


class ExperimentMatrixConfig(BaseModel):
    """Declarative multi-version or ablation experiment configuration."""

    name: str
    description: str = ""
    suite: BenchmarkSuite = BenchmarkSuite.PUBLIC
    split: DatasetSplit | None = None
    repeats: int = Field(default=3, ge=1, le=20)
    reference_version: str = "V0"
    profiles: list[str | HarnessProfile] = Field(..., min_length=1)

    def resolved_profiles(self) -> list[HarnessProfile]:
        result: list[HarnessProfile] = []
        for item in self.profiles:
            if isinstance(item, str):
                result.append(get_profile(item))
            else:
                result.append(item)
        return result


class ComparisonRow(BaseModel):
    """One version's 10-metric summary plus deltas relative to the reference version."""

    version: str
    description: str
    total_tasks: int
    total_runs: int
    task_success_rate: float
    delta_success_rate: float
    pass_all_rate: float
    delta_pass_all_rate: float
    input_tokens: int
    output_tokens: int
    tool_calls: int
    invalid_calls: int
    wall_time_ms: float
    recovery_rate: float | None = None
    constraint_retention: float | None = None
    cache_hit_rate: float | None = None
    estimated_cost: float = 0.0
    budget_stopped: bool = False


class ExperimentComparisonReport(BaseModel):
    """Cross-version controlled benchmark & ablation report."""

    experiment_name: str
    model: str
    suite: str
    split_filter: str | None = None
    repeats: int
    reference_version: str
    disclaimer: str = (
        "Controlled comparison on a pinned curated subset using custom MiniHarness adapters. "
        "Do NOT report these numbers as official full BFCL or AgentBench leaderboard scores."
    )
    rows: list[ComparisonRow] = Field(default_factory=list)
    total_estimated_cost: float = 0.0
    total_tokens: int = 0
    budget_stopped: bool = False


class ExperimentRunner:
    """Runs multiple Harness versions under strictly controlled conditions."""

    def __init__(
        self,
        model_factory: Callable[[HarnessProfile, BenchmarkTask, int], BaseModelAdapter],
        *,
        model_name: str,
        output_dir: Path | str,
        sandbox_config: SandboxConfig | None = None,
        budget: BudgetConfig | None = None,
        extra_secret_values: list[str] | None = None,
    ) -> None:
        self.model_factory = model_factory
        self.model_name = model_name
        self.output_dir = Path(output_dir)
        self.sandbox_config = sandbox_config or SandboxConfig()
        self.budget = budget or BudgetConfig()
        self.extra_secret_values = extra_secret_values or []

    async def run_matrix(
        self,
        *,
        experiment_name: str,
        profiles: list[HarnessProfile],
        tasks: list[BenchmarkTask],
        suite_name: str = "public",
        split_filter: str | None = None,
        repeats: int = 3,
        reference_version: str | None = None,
        verbose: bool = False,
    ) -> ExperimentComparisonReport:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        ref_name = reference_version or (profiles[0].name if profiles else "V0")

        reports: list[tuple[HarnessProfile, BaselineReport]] = []
        spent_tokens = 0
        spent_cost = 0.0
        global_budget_stopped = False

        for profile in profiles:
            remaining_tokens: int | None = None
            if self.budget.max_total_tokens is not None:
                remaining_tokens = max(1, self.budget.max_total_tokens - spent_tokens)
                if spent_tokens >= self.budget.max_total_tokens:
                    global_budget_stopped = True
                    break

            remaining_cost: float | None = None
            if self.budget.max_total_cost is not None:
                remaining_cost = max(0.0001, self.budget.max_total_cost - spent_cost)
                if spent_cost >= self.budget.max_total_cost:
                    global_budget_stopped = True
                    break

            version_budget = BudgetConfig(
                input_price_per_million=self.budget.input_price_per_million,
                output_price_per_million=self.budget.output_price_per_million,
                max_total_tokens=remaining_tokens,
                max_total_cost=remaining_cost,
            )

            version_dir = self.output_dir / profile.name
            if verbose:
                print(f"\n=== Running Harness Version: {profile.name} ({profile.description}) ===")

            runner = BenchmarkRunner(
                model_factory=lambda task, trial, p=profile: self.model_factory(p, task, trial),
                model_name=self.model_name,
                output_dir=version_dir,
                profile=profile,
                sandbox_config=self.sandbox_config,
                budget=version_budget,
                extra_secret_values=self.extra_secret_values,
                experiment_id=f"{experiment_name}_{profile.name}",
            )
            rep = await runner.run(
                tasks,
                suite_name=suite_name,
                split_filter=split_filter,
                repeats=repeats,
                verbose=verbose,
            )
            reports.append((profile, rep))
            spent_tokens += rep.total_tokens
            spent_cost += rep.total_estimated_cost
            if rep.budget_stopped:
                global_budget_stopped = True
                break

        ref_report = next((r for p, r in reports if p.name == ref_name), reports[0][1] if reports else None)
        ref_sr = ref_report.task_success_rate if ref_report else 0.0
        ref_pass = ref_report.pass_all_rate if ref_report else 0.0

        rows: list[ComparisonRow] = []
        for profile, rep in reports:
            rows.append(
                ComparisonRow(
                    version=profile.name,
                    description=profile.description,
                    total_tasks=rep.total_tasks,
                    total_runs=rep.total_runs,
                    task_success_rate=rep.task_success_rate,
                    delta_success_rate=round(rep.task_success_rate - ref_sr, 4),
                    pass_all_rate=rep.pass_all_rate,
                    delta_pass_all_rate=round(rep.pass_all_rate - ref_pass, 4),
                    input_tokens=rep.total_input_tokens,
                    output_tokens=rep.total_output_tokens,
                    tool_calls=rep.total_tool_calls,
                    invalid_calls=rep.total_invalid_tool_calls,
                    wall_time_ms=rep.total_wall_time_ms,
                    recovery_rate=rep.recovery_rate,
                    constraint_retention=rep.constraint_retention,
                    cache_hit_rate=rep.cache_hit_rate,
                    estimated_cost=rep.total_estimated_cost,
                    budget_stopped=rep.budget_stopped,
                )
            )

        comparison = ExperimentComparisonReport(
            experiment_name=experiment_name,
            model=self.model_name,
            suite=suite_name,
            split_filter=split_filter,
            repeats=repeats,
            reference_version=ref_name,
            rows=rows,
            total_estimated_cost=round(spent_cost, 6),
            total_tokens=spent_tokens,
            budget_stopped=global_budget_stopped,
        )

        (self.output_dir / "comparison.json").write_text(
            comparison.model_dump_json(indent=2),
            encoding="utf-8",
        )
        (self.output_dir / "comparison.md").write_text(
            render_comparison_markdown(comparison),
            encoding="utf-8",
        )
        return comparison


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100:.1f}%" if val is not None else "N/A"


def _fmt_delta(val: float) -> str:
    sign = "+" if val >= 0 else ""
    return f"{sign}{val * 100:.1f}pp"


def render_comparison_markdown(report: ExperimentComparisonReport) -> str:
    """Render a side-by-side 10-metric Markdown comparison table for V0–V4 / ablations."""
    pass_k = f"Pass^{report.repeats}"
    lines = [
        f"# MiniHarness Experiment Comparison: `{report.experiment_name}`",
        "",
        f"> **Disclaimer:** {report.disclaimer}",
        "",
        f"- **Model:** `{report.model}` | **Suite / Split:** `{report.suite}` / `{report.split_filter or 'all'}` | "
        f"**Repeats:** {report.repeats} | **Reference:** `{report.reference_version}`",
        f"- **Total Tokens:** {report.total_tokens:,} | **Total Estimated Cost:** {report.total_estimated_cost:.4f}",
        "",
        "## 10-Metric Comparison Table",
        "",
        f"| Version | Success Rate (Δ) | {pass_k} (Δ) | Input Tokens | Output Tokens | Tool Calls | Invalid Calls | Wall Time (s) | Recovery Rate | Constraint Retention | Cache Hit Rate |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for r in report.rows:
        lines.append(
            f"| `{r.version}` | {_fmt_pct(r.task_success_rate)} ({_fmt_delta(r.delta_success_rate)}) | "
            f"{_fmt_pct(r.pass_all_rate)} ({_fmt_delta(r.delta_pass_all_rate)}) | "
            f"{r.input_tokens:,} | {r.output_tokens:,} | {r.tool_calls} | {r.invalid_calls} | "
            f"{r.wall_time_ms / 1000.0:.2f} | {_fmt_pct(r.recovery_rate)} | "
            f"{_fmt_pct(r.constraint_retention)} | {_fmt_pct(r.cache_hit_rate)} |"
        )

    lines.extend(["", "## Version Descriptions", ""])
    for r in report.rows:
        lines.append(f"- **`{r.version}`**: {r.description}")

    return "\n".join(lines) + "\n"


def render_budget_estimate_markdown(est: BudgetEstimate) -> str:
    return "\n".join(
        [
            "# Benchmark Experiment Budget Estimate",
            "",
            "| Parameter | Value |",
            "| --- | ---: |",
            f"| Tasks | {est.num_tasks} |",
            f"| Repeats per Task | {est.repeats} |",
            f"| Harness Versions | {est.num_versions} |",
            f"| **Total Runs** | **{est.total_runs}** |",
            f"| Avg Input Tokens / Run | {est.avg_input_tokens:,.1f} |",
            f"| Avg Output Tokens / Run | {est.avg_output_tokens:,.1f} |",
            f"| Compaction Overhead Ratio | {est.compaction_overhead_ratio * 100:.1f}% |",
            f"| Estimated Total Input Tokens | {est.estimated_total_input_tokens:,} |",
            f"| Estimated Total Output Tokens | {est.estimated_total_output_tokens:,} |",
            f"| Input Price (per 1M) | {est.currency}{est.input_price_per_million:.2f} |",
            f"| Output Price (per 1M) | {est.currency}{est.output_price_per_million:.2f} |",
            f"| **Estimated Total Cost** | **{est.currency}{est.estimated_total_cost:.2f}** |",
            "",
            f"> {est.note}",
        ]
    )


# ---------------------------------------------------------------------------
# Trace Failure Diagnosis & Experiment Note Generator (project.md Section 9.4)
# ---------------------------------------------------------------------------


def _diagnose_trace_events(events: list[TraceEvent]) -> tuple[str, list[str], str, str]:
    """Extract observable anomaly, timeline findings, hypothesis, and proposed fix from a trace."""
    findings: list[str] = []
    tool_sigs: Counter[str] = Counter()
    compacted_steps: list[int] = []
    failed_tools: list[tuple[int, str, str]] = []
    errors: list[tuple[int, str, str]] = []

    for ev in events:
        if ev.event == EventType.CONTEXT_MODIFY:
            compacted_steps.append(ev.step)
            findings.append(f"第 {ev.step} 步触发上下文压缩（策略={ev.status}）。")
        elif ev.event == EventType.TOOL_EXECUTE:
            sig = f"{ev.tool}({json.dumps(ev.arguments or {}, ensure_ascii=False, sort_keys=True)})"
            tool_sigs[sig] += 1
            if ev.status != "success":
                failed_tools.append((ev.step, ev.tool or "?", ev.error or "error"))
                findings.append(f"第 {ev.step} 步工具 `{ev.tool}` 执行失败：{ev.error}")
        elif ev.event == EventType.ERROR:
            errors.append((ev.step, ev.error_type or "Error", ev.error or ""))
            findings.append(f"第 {ev.step} 步触发异常 `{ev.error_type}`：{ev.error}")

    repeated = [(sig, cnt) for sig, cnt in tool_sigs.most_common(3) if cnt >= 2]
    for sig, cnt in repeated:
        findings.append(f"重复调用 `{sig}` 共 {cnt} 次。")

    if repeated and compacted_steps:
        anomaly = f"上下文压缩后出现重复工具调用（如 `{repeated[0][0]}` 重复 {repeated[0][1]} 次）。"
        hypothesis = "历史工具返回的关键文件路径或中间事实在压缩过程中遗漏，导致模型重复探测。"
        proposal = "在 StructuredTaskState 中显式保留关键 artifacts/known_facts，并引导模型通过 retrieve_history 回查。"
    elif repeated:
        anomaly = f"Agent 对同一工具参数进行了 {repeated[0][1]} 次无进展重复调用（`{repeated[0][0]}`）。"
        hypothesis = "模型未能从前一次工具返回中提取有效状态，缺少进度感知循环干预或重规划指令。"
        proposal = "启用 ExecutionLoopDetector，在检测到无进展重复时注入明确重规划提示。"
    elif failed_tools:
        anomaly = f"工具调用出现 {len(failed_tools)} 次失败（首次失败于第 {failed_tools[0][0]} 步 `{failed_tools[0][1]}`）。"
        hypothesis = "工具参数格式不符合 Schema 或执行环境边界限制，且模型未根据错误提示有效修正。"
        proposal = "启用 V1 错误恢复提示（刷新工具列表 / 返回精确 Schema 校验详情）并检查工具描述清晰度。"
    elif errors:
        anomaly = f"运行因异常 `{errors[0][1]}` 中断（第 {errors[0][0]} 步）。"
        hypothesis = "模型 API 波动、步数预算不足或单次运行成本上限触发。"
        proposal = "启用退避重试策略（DefaultErrorRecoveryPolicy）与步级 SQLite 检查点实现断点续跑。"
    else:
        anomaly = "任务正常结束但未通过确定性评测断言。"
        hypothesis = "模型遗漏了约束条件、输出格式不匹配或工具选择不准确。"
        proposal = "检查失败断言详情，结合不可压缩约束固定、程序性记忆或对应 Skill 工作流进行对照实验。"

    if not findings:
        findings.append("Trace 中未见显式工具报错，需核对最终输出与评测断言差异。")

    return anomaly, findings, hypothesis, proposal


def analyze_failed_trials(
    summary_path: Path | str,
    *,
    output_notes_dir: Path | str,
    start_index: int = 1,
    max_notes: int = 20,
) -> list[Path]:
    """Generate structured Experiment XXX Markdown notes for failed trials in ``summary.json``."""
    raw = json.loads(Path(summary_path).read_text(encoding="utf-8"))
    report = BaselineReport.model_validate(raw)

    notes_dir = Path(output_notes_dir)
    notes_dir.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []
    seen_tasks: set[str] = set()
    exp_num = start_index

    for trial in report.trials:
        if trial.passed or trial.task_id in seen_tasks:
            continue
        if len(written) >= max_notes:
            break
        seen_tasks.add(trial.task_id)

        events: list[TraceEvent] = []
        if trial.trace_file and Path(trial.trace_file).is_file():
            events = load_trace(trial.trace_file)

        anomaly, findings, hypothesis, proposal = _diagnose_trace_events(events)
        failed_checks = [f"- `{c.name}`: {c.detail}" for c in trial.checks if not c.passed]
        failed_checks_md = "\n".join(failed_checks) if failed_checks else f"- `{trial.reason}`"
        findings_md = "\n".join(f"- {f}" for f in findings)

        content = f"""## Experiment {exp_num:03d} — `{trial.task_id}` (`{report.harness_version}`)

> Source summary: `{summary_path}` | Run ID: `{trial.run_id}` | Trace: `{trial.trace_file or 'N/A'}`

### 异常表现
{anomaly}

失败断言：
{failed_checks_md}

### Trace 分析
- 最终状态：`{trial.status}` | 步数：{trial.steps} | 工具调用：{trial.tool_calls}（无效：{trial.invalid_tool_calls}）| Token：{trial.total_tokens:,}
{findings_md}

### 原因假设
{hypothesis}

### 修改方案
{proposal}

### 对照实验
在相同模型（`{report.model}`）、相同任务（`{trial.task_id}`）及相同采样参数下，分别运行对照组版本（例如 `V0`、`V2`、`V4` 与对应消融版本），每组重复 3 次观察成功率与 Token 变化。

### 结论
（待运行对照实验后根据实测指标填写假设是否成立。）
"""
        out_path = notes_dir / f"exp_{exp_num:03d}_{trial.task_id}.md"
        out_path.write_text(content, encoding="utf-8")
        written.append(out_path)
        exp_num += 1

    return written


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="miniharness-exp",
        description="MiniHarness Phase 6 — Controlled V0–V4 / Ablation Runner, Budget Calculator & Trace Failure Analyzer",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to JSON experiment matrix config.")
    parser.add_argument(
        "--profiles",
        nargs="+",
        default=None,
        help="Explicit Harness profile names (e.g., V0 V1 V2 V3 V4 or V4 V4_no_compaction ...).",
    )
    parser.add_argument(
        "--suite",
        choices=[s.value for s in BenchmarkSuite],
        default=BenchmarkSuite.PUBLIC.value,
        help="Benchmark suite (default: public).",
    )
    parser.add_argument(
        "--split",
        choices=[s.value for s in DatasetSplit],
        default=None,
        help="Dataset split filter (dev, test, or stress).",
    )
    parser.add_argument("--limit", type=int, default=None, help="Limit number of tasks.")
    parser.add_argument("--repeats", type=int, default=None, help="Override repeats per task.")
    parser.add_argument("--output-dir", type=Path, default=None, help="Directory for comparison artifacts.")
    parser.add_argument("--model", type=str, default=None, help="Override LLM model name.")
    parser.add_argument("--sandbox", choices=[m.value for m in SandboxMode], default=None)
    parser.add_argument("--in-price", type=float, default=0.0, help="Input price per 1M tokens.")
    parser.add_argument("--out-price", type=float, default=0.0, help="Output price per 1M tokens.")
    parser.add_argument("--max-total-tokens", type=int, default=None, help="Cumulative token cap.")
    parser.add_argument("--max-total-cost", type=float, default=None, help="Cumulative cost cap.")

    # Mode 2: Budget estimator
    parser.add_argument("--estimate-budget", action="store_true", help="Estimate experiment cost and exit.")
    parser.add_argument("--from-pilot", type=Path, default=None, help="Calibrate budget estimate from pilot summary.json.")
    parser.add_argument("--tasks", type=int, default=20, help="Task count for budget calculator.")
    parser.add_argument("--versions", type=int, default=4, help="Version count for budget calculator.")
    parser.add_argument("--avg-in", type=float, default=8000.0, help="Avg input tokens/run for budget calculator.")
    parser.add_argument("--avg-out", type=float, default=1200.0, help="Avg output tokens/run for budget calculator.")
    parser.add_argument("--currency", type=str, default="¥", help="Currency symbol for budget calculator.")

    # Mode 3: Trace failure analyzer
    parser.add_argument(
        "--analyze-failures",
        type=Path,
        default=None,
        help="Generate structured Experiment XXX notes from a benchmark summary.json.",
    )
    parser.add_argument(
        "--notes-dir",
        type=Path,
        default=Path("experiments/notes"),
        help="Output directory for generated Trace failure notes.",
    )
    return parser


async def run_cli(args: argparse.Namespace) -> int:
    load_dotenv()

    if args.estimate_budget or args.from_pilot is not None:
        repeats = args.repeats or 3
        if args.from_pilot is not None:
            est = estimate_budget_from_pilot(
                args.from_pilot,
                num_tasks=args.tasks,
                repeats=repeats,
                num_versions=args.versions,
                input_price_per_million=args.in_price or 4.0,
                output_price_per_million=args.out_price or 16.0,
                currency=args.currency,
            )
        else:
            est = estimate_experiment_budget(
                num_tasks=args.tasks,
                repeats=repeats,
                num_versions=args.versions,
                avg_input_tokens=args.avg_in,
                avg_output_tokens=args.avg_out,
                input_price_per_million=args.in_price or 4.0,
                output_price_per_million=args.out_price or 16.0,
                currency=args.currency,
            )
        print(render_budget_estimate_markdown(est))
        return 0

    if args.analyze_failures is not None:
        written = analyze_failed_trials(args.analyze_failures, output_notes_dir=args.notes_dir)
        print(f"Generated {len(written)} Trace failure analysis note(s) in '{args.notes_dir}':")
        for p in written:
            print(f"- {p}")
        return 0

    if args.config is not None:
        cfg = ExperimentMatrixConfig.model_validate_json(args.config.read_text(encoding="utf-8"))
        exp_name = cfg.name
        profiles = cfg.resolved_profiles()
        suite = cfg.suite
        split = DatasetSplit(args.split) if args.split else cfg.split
        repeats = args.repeats or cfg.repeats
        ref_ver = cfg.reference_version
    else:
        profile_names = args.profiles or ["V0", "V1", "V2", "V3", "V4"]
        profiles = [get_profile(name) for name in profile_names]
        exp_name = "exp_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        suite = BenchmarkSuite(args.suite)
        split = DatasetSplit(args.split) if args.split else None
        repeats = args.repeats or 3
        ref_ver = profiles[0].name

    tasks = load_tasks(suite=suite, split=split, limit=args.limit)
    model_cfg = ModelConfig.from_env()
    if args.model:
        model_cfg.model = args.model
    sandbox_cfg = SandboxConfig.from_env()
    if args.sandbox:
        sandbox_cfg.mode = SandboxMode(args.sandbox)

    budget = BudgetConfig(
        input_price_per_million=args.in_price,
        output_price_per_million=args.out_price,
        max_total_tokens=args.max_total_tokens,
        max_total_cost=args.max_total_cost,
    )
    output_dir = args.output_dir or (Path("experiments/results") / exp_name)

    def _model_factory(profile: HarnessProfile, _task: BenchmarkTask, _trial: int) -> BaseModelAdapter:
        cfg_copy = model_cfg.model_copy(update={"temperature": profile.temperature})
        return OpenAICompatibleAdapter(cfg_copy)

    runner = ExperimentRunner(
        model_factory=_model_factory,
        model_name=model_cfg.model,
        output_dir=output_dir,
        sandbox_config=sandbox_cfg,
        budget=budget,
        extra_secret_values=[model_cfg.api_key] if model_cfg.api_key else [],
    )
    comparison = await runner.run_matrix(
        experiment_name=exp_name,
        profiles=profiles,
        tasks=tasks,
        suite_name=suite.value,
        split_filter=split.value if split else None,
        repeats=repeats,
        reference_version=ref_ver,
        verbose=True,
    )
    print("\n" + render_comparison_markdown(comparison))
    print(f"Saved comparison report to: {output_dir / 'comparison.md'}")
    return 0


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_cli(args)))


if __name__ == "__main__":
    main()
