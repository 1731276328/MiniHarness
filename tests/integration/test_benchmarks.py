"""Tests for Phase 2 Benchmark datasets, adapters, evaluators, and V0 baseline runner."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from experiments.benchmarks import (
    BenchmarkRunner,
    BenchmarkSuite,
    BenchmarkTask,
    BudgetConfig,
    DatasetSplit,
    TaskCategory,
    evaluate_trial,
    load_manifest,
    load_tasks,
)
from experiments.benchmarks.adapters import (
    AgentBenchDBAdapter,
    AgentBenchOSAdapter,
    BFCLAdapter,
    StressAdapter,
)
from harness.config import SandboxConfig, SandboxMode
from harness.messages import FinishReason, Message, ModelResponse, ToolCall
from harness.models.base import BaseModelAdapter


class _QueueModel(BaseModelAdapter):
    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = list(responses)

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        if not self._responses:
            return ModelResponse(content="Done.", input_tokens=20, output_tokens=5, finish_reason=FinishReason.STOP)
        return self._responses.pop(0)


def test_pinned_benchmark_datasets_match_project_spec() -> None:
    manifest = load_manifest()
    public_tasks = load_tasks(suite=BenchmarkSuite.PUBLIC)
    stress_tasks = load_tasks(suite=BenchmarkSuite.STRESS)
    all_tasks = load_tasks(suite=BenchmarkSuite.ALL)

    assert len(public_tasks) == 20
    assert len(stress_tasks) == 8
    assert len(all_tasks) == 28
    assert len({t.id for t in all_tasks}) == 28

    # Exact category distribution for the 20 public tasks (project.md Section 5.3)
    pub_cats = Counter(t.category for t in public_tasks)
    assert pub_cats[TaskCategory.BFCL_BASIC_IRRELEVANCE] == 4
    assert pub_cats[TaskCategory.BFCL_MULTI_TOOL] == 4
    assert pub_cats[TaskCategory.BFCL_MULTI_TURN] == 4
    assert pub_cats[TaskCategory.AGENTBENCH_DB] == 4
    assert pub_cats[TaskCategory.AGENTBENCH_OS] == 4

    # Exact 12 dev / 8 held-out test split (project.md Section 9.2)
    pub_splits = Counter(t.split for t in public_tasks)
    assert pub_splits[DatasetSplit.DEV] == 12
    assert pub_splits[DatasetSplit.TEST] == 8

    # All 6 required stress categories are present
    stress_cats = {t.category for t in stress_tasks}
    assert stress_cats == {
        TaskCategory.STRESS_LONG_CONTEXT,
        TaskCategory.STRESS_TOOL_ERROR,
        TaskCategory.STRESS_LOOP_PRONE,
        TaskCategory.STRESS_WRONG_MEMORY,
        TaskCategory.STRESS_SKILL_DISTRACTION,
        TaskCategory.STRESS_INTERRUPTION_RECOVERY,
    }
    assert all(t.dataset_version == manifest["dataset_version"] for t in all_tasks)


async def test_bfcl_irrelevance_and_multiturn_adapters_and_evaluator(tmp_path: Path) -> None:
    # 1. Irrelevance task: passes with 0 calls, fails if irrelevant tool is invoked
    irrel_task = load_tasks(suite=BenchmarkSuite.PUBLIC, task_ids=["bfcl_irrel_01"])[0]
    adapter = BFCLAdapter()
    env = adapter.prepare(irrel_task, tmp_path / "irrel_ok")
    outcome_ok = await evaluate_trial(
        irrel_task, env, final_output="The capital of France is Paris.", run_status="completed"
    )
    assert outcome_ok.passed

    # Calling an irrelevant tool causes evaluation failure
    await env.registry.execute(ToolCall(id="bad", name="get_stock_price", arguments={"ticker": "AAPL"}))
    outcome_bad = await evaluate_trial(
        irrel_task, env, final_output="Paris", run_status="completed"
    )
    assert not outcome_bad.passed

    # 2. Multi-turn stateful task (bfcl_turn_01)
    turn_task = load_tasks(suite=BenchmarkSuite.PUBLIC, task_ids=["bfcl_turn_01"])[0]
    env_turn = adapter.prepare(turn_task, tmp_path / "turn")
    r1 = await env_turn.registry.execute(
        ToolCall(
            id="t1",
            name="create_ticket",
            arguments={"title": "Database latency spike", "priority": "medium"},
        )
    )
    assert r1.ok
    assert "TKT-101" in r1.output

    r2 = await env_turn.registry.execute(
        ToolCall(
            id="t2",
            name="update_ticket",
            arguments={
                "ticket_id": "TKT-101",
                "priority": "high",
                "note": "Confirmed on replica-2",
            },
        )
    )
    assert r2.ok

    outcome_turn = await evaluate_trial(
        turn_task, env_turn, final_output="Escalated TKT-101.", run_status="completed"
    )
    assert outcome_turn.passed


async def test_agentbench_db_and_os_adapters_and_evaluator(tmp_path: Path) -> None:
    # 1. AgentBench DB task (ab_db_02: salary raise + SQL assertions)
    db_task = load_tasks(suite=BenchmarkSuite.PUBLIC, task_ids=["ab_db_02"])[0]
    db_ws = tmp_path / "db_ws"
    db_ws.mkdir()
    db_env = AgentBenchDBAdapter().prepare(db_task, db_ws)

    tables_res = await db_env.registry.execute(ToolCall(id="d1", name="list_tables", arguments={}))
    assert tables_res.ok and "employees" in tables_res.output

    upd_res = await db_env.registry.execute(
        ToolCall(
            id="d2",
            name="run_sql",
            arguments={"query": "UPDATE employees SET salary = salary * 1.1 WHERE department = 'Engineering'"},
        )
    )
    assert upd_res.ok

    db_outcome = await evaluate_trial(
        db_task, db_env, final_output="New Engineering average salary is 121000.", run_status="completed"
    )
    assert db_outcome.passed

    # 2. AgentBench OS task (ab_os_04: bug fix verified via sandboxed Python execution)
    os_task = load_tasks(suite=BenchmarkSuite.PUBLIC, task_ids=["ab_os_04"])[0]
    os_ws = tmp_path / "os_ws"
    os_ws.mkdir()
    os_env = AgentBenchOSAdapter(SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True)).prepare(os_task, os_ws)

    # Before fix -> fails python_check
    before = await evaluate_trial(os_task, os_env, final_output="Unchanged", run_status="completed")
    assert not before.passed

    # Apply fix via write_file tool
    fixed_code = (
        "def moving_average(values, window):\n"
        "    result = []\n"
        "    for i in range(len(values) - window + 1):\n"
        "        result.append(sum(values[i:i+window]) / window)\n"
        "    return result\n\n"
        "if __name__ == '__main__':\n"
        "    assert moving_average([10, 20, 30, 40], 2) == [15.0, 25.0, 35.0]\n"
        "    assert moving_average([2, 4, 6], 3) == [4.0]\n"
        "    print('PASS')\n"
    )
    w_res = await os_env.registry.execute(
        ToolCall(id="o1", name="write_file", arguments={"path": "stats.py", "content": fixed_code})
    )
    assert w_res.ok

    after = await evaluate_trial(os_task, os_env, final_output="Fixed stats.py", run_status="completed")
    assert after.passed


async def test_stress_adapter_flaky_tool_and_distractors(tmp_path: Path) -> None:
    # Flaky tool fails once then succeeds
    flaky_task = load_tasks(suite=BenchmarkSuite.STRESS, task_ids=["stress_err_01"])[0]
    ws1 = tmp_path / "flaky"
    ws1.mkdir()
    env1 = StressAdapter(SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True)).prepare(flaky_task, ws1)

    first = await env1.registry.execute(
        ToolCall(id="f1", name="fetch_service_metrics", arguments={"service": "checkout"})
    )
    assert not first.ok
    second = await env1.registry.execute(
        ToolCall(id="f2", name="fetch_service_metrics", arguments={"service": "checkout"})
    )
    assert second.ok
    assert "142.5" in second.output

    # Distractor tools count
    skill_task = load_tasks(suite=BenchmarkSuite.STRESS, task_ids=["stress_skill_01"])[0]
    ws2 = tmp_path / "distract"
    ws2.mkdir()
    env2 = StressAdapter(SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True)).prepare(skill_task, ws2)
    # 7 built-in + 25 distractors = 32 tools
    assert len(env2.registry.list_names()) == 32


async def test_v0_baseline_runner_executes_60_runs_and_enforces_budget(tmp_path: Path) -> None:
    """Verify full 20-task x 3-repeat (=60 runs) V0 baseline pipeline offline."""
    public_tasks = load_tasks(suite=BenchmarkSuite.PUBLIC)
    assert len(public_tasks) == 20

    def mock_model_factory(task: BenchmarkTask, trial: int) -> BaseModelAdapter:
        if task.id == "bfcl_irrel_01":
            return _QueueModel(
                [ModelResponse(content="Paris is the capital of France.", input_tokens=50, output_tokens=10)]
            )
        if task.id == "bfcl_basic_01":
            return _QueueModel(
                [
                    ModelResponse(
                        tool_calls=[
                            ToolCall(
                                id="c1",
                                name="calculate_compound_interest",
                                arguments={
                                    "principal": 10000,
                                    "annual_rate": 0.055,
                                    "compounds_per_year": 4,
                                    "years": 3,
                                },
                            )
                        ],
                        input_tokens=60,
                        output_tokens=20,
                        finish_reason=FinishReason.TOOL_CALLS,
                    ),
                    ModelResponse(content="Final balance is 11780.68.", input_tokens=80, output_tokens=12),
                ]
            )
        # Other tasks return an immediate stub response (expected to fail eval)
        return _QueueModel(
            [
                ModelResponse(content="Incomplete stub answer.", input_tokens=40, output_tokens=10)
                for _ in task.turns
            ]
        )

    out_dir = tmp_path / "v0_run"
    runner = BenchmarkRunner(
        model_factory=mock_model_factory,
        model_name="mock-v0-model",
        output_dir=out_dir,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
        budget=BudgetConfig(input_price_per_million=1.0, output_price_per_million=2.0),
        experiment_id="v0_test_60",
    )

    report = await runner.run(public_tasks, suite_name="public", repeats=3)

    assert report.total_tasks == 20
    assert report.total_runs == 60
    assert report.harness_version == "V0"
    assert not report.budget_stopped

    # Exactly 2 tasks (bfcl_irrel_01 and bfcl_basic_01) passed all 3 repeats -> 6/60 runs, 2/20 Pass^3
    assert report.task_success_rate == 0.1
    assert report.pass_all_rate == 0.1
    assert report.total_tokens > 0
    assert report.total_estimated_cost > 0

    # Artifacts written
    summary_file = out_dir / "summary.json"
    md_file = out_dir / "report.md"
    trace_files = list((out_dir / "traces").glob("*.jsonl"))
    assert summary_file.is_file()
    assert md_file.is_file()
    assert len(trace_files) == 60
    assert "Pass^3" in md_file.read_text(encoding="utf-8")
    assert "MUST NOT be reported as official full leaderboard scores" in md_file.read_text(encoding="utf-8")
    assert json.loads(summary_file.read_text(encoding="utf-8"))["total_runs"] == 60

    # Budget cap test: stops early when cumulative token cap is hit
    capped_dir = tmp_path / "v0_capped"
    capped_runner = BenchmarkRunner(
        model_factory=mock_model_factory,
        model_name="mock-v0-model",
        output_dir=capped_dir,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
        budget=BudgetConfig(max_total_tokens=120),
        experiment_id="v0_capped",
    )
    capped_report = await capped_runner.run(public_tasks[:5], suite_name="public", repeats=2)
    assert capped_report.budget_stopped is True
    assert capped_report.total_runs < 10
    assert capped_report.budget_stop_reason is not None
