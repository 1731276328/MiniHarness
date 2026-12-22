"""Comprehensive tests for Phase 5 Execution Reliability (recovery, loop detector, policies, checkpointing)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import BaseModel, Field

from harness.agent import Agent
from harness.config import AgentConfig, SandboxConfig, SandboxMode
from harness.exceptions import (
    BudgetExceededError,
    LoopAbortError,
    ModelAPIError,
    ModelRateLimitError,
    ModelTimeoutError,
    RecoveryConflictError,
)
from harness.interfaces import ErrorRecoveryPolicy, LoopDetector, StateCheckpointStore
from harness.messages import FinishReason, Message, ModelResponse, ToolCall
from harness.models.base import BaseModelAdapter
from harness.runtime import (
    ActionJournalRecord,
    DefaultErrorRecoveryPolicy,
    ErrorCategory,
    ExecutionLoopDetector,
    ReconcileDecision,
    RunBudgetGuard,
    SQLiteCheckpointStore,
    ToolIdempotency,
    ToolPermissionPolicy,
    classify_error,
    classify_tool_idempotency,
)
from harness.state import RunStatus
from harness.tools import BaseTool, ToolRegistry, ToolResult, create_builtin_registry


class _ScriptedModel(BaseModelAdapter):
    def __init__(self, responses: list[ModelResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls = 0
        self.seen_messages: list[list[Message]] = []

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        self.calls += 1
        self.seen_messages.append(list(messages))
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class _CounterToolArgs(BaseModel):
    payload: str = Field(default="ok")


class _CountingSideEffectTool(BaseTool):
    name: ClassVar[str] = "emit_side_effect"
    description: ClassVar[str] = "Non-idempotent external side-effect tool for crash-recovery testing."
    args_schema: ClassVar[type[BaseModel]] = _CounterToolArgs

    def __init__(self) -> None:
        self.exec_count = 0

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, _CounterToolArgs)
        self.exec_count += 1
        return f"applied:{args.payload}:count={self.exec_count}"


class _PollingArgs(BaseModel):
    job_id: str


class _PollingTool(BaseTool):
    name: ClassVar[str] = "poll_job_status"
    description: ClassVar[str] = "Poll an async job whose status progresses on each call."
    args_schema: ClassVar[type[BaseModel]] = _PollingArgs

    def __init__(self, states: list[str]) -> None:
        self._states = list(states)

    async def execute(self, args: BaseModel) -> str:
        return self._states.pop(0) if self._states else "done"


async def test_error_recovery_backoff_rate_limit_pacing_and_tool_hints(tmp_path: Path) -> None:
    assert classify_error(ModelTimeoutError("t")) == ErrorCategory.API_TIMEOUT
    assert classify_error(ModelRateLimitError("429")) == ErrorCategory.API_RATE_LIMIT
    assert classify_error(BudgetExceededError("cap")) == ErrorCategory.BUDGET_EXHAUSTED

    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    policy = DefaultErrorRecoveryPolicy(
        max_timeout_retries=2,
        max_rate_limit_retries=2,
        base_delay_seconds=0.2,
        rate_limit_base_delay_seconds=0.5,
        sleep_fn=fake_sleep,
    )
    assert isinstance(policy, ErrorRecoveryPolicy)

    model = _ScriptedModel(
        [
            ModelTimeoutError("timeout 1"),
            ModelRateLimitError("HTTP 429 rate limited"),
            # Model requests nonexistent tool -> gets refreshed tool list hint
            ModelResponse(
                tool_calls=[ToolCall(id="c_bad", name="no_such_tool", arguments={})],
                input_tokens=50,
                output_tokens=10,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(content="Recovered cleanly.", input_tokens=80, output_tokens=12),
        ]
    )

    registry = create_builtin_registry(tmp_path, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    agent = Agent(
        model=model,
        registry=registry,
        config=AgentConfig(workspace=tmp_path, max_steps=5),
        recovery_policy=policy,
    )

    result = await agent.run("Test recovery")
    assert result.status == RunStatus.COMPLETED
    assert result.output == "Recovered cleanly."
    # Backoff sleeps occurred for timeout + 429, and adaptive pacing slowed down requests
    assert len(sleeps) >= 2
    assert policy.min_request_interval_seconds > 0.0
    # Refreshed tool list was fed back to the model
    tool_msgs = [m for m in result.messages if m.role.value == "tool"]
    assert "Current available tools:" in (tool_msgs[0].content or "")
    assert "read_file" in (tool_msgs[0].content or "")


def test_loop_detector_distinguishes_all_four_cases() -> None:
    detector = ExecutionLoopDetector(
        stagnant_repeat_threshold=3,
        failed_repeat_threshold=2,
        consecutive_failure_threshold=3,
    )
    assert isinstance(detector, LoopDetector)

    # Case 1: Valid polling (same args, CHANGING output) -> MUST NOT trigger false positive!
    poll_call = ToolCall(id="p", name="poll_job_status", arguments={"job_id": "J1"})
    assert detector.observe(1, poll_call, ToolResult(ok=True, output="queued")) is None
    assert detector.observe(2, poll_call, ToolResult(ok=True, output="running 40%")) is None
    assert detector.observe(3, poll_call, ToolResult(ok=True, output="running 90%")) is None
    assert detector.observe(4, poll_call, ToolResult(ok=True, output="completed")) is None

    # Case 2: Stagnant repeat (same args, IDENTICAL output 3x) -> triggers Stagnant Repeat
    detector.reset()
    read_call = ToolCall(id="r", name="read_file", arguments={"path": "data.csv"})
    same_res = ToolResult(ok=True, output="a,b\n1,2\n")
    assert detector.observe(1, read_call, same_res) is None
    assert detector.observe(2, read_call, same_res) is None
    d_stag = detector.observe(3, read_call, same_res)
    assert d_stag is not None and "Stagnant Repeat" in d_stag

    # Case 3: Multi-tool alternating ping-pong cycle (A -> B -> A -> B with identical outputs)
    detector.reset()
    call_a = ToolCall(id="a", name="list_files", arguments={"path": "."})
    call_b = ToolCall(id="b", name="search_files", arguments={"query": "foo"})
    res_a = ToolResult(ok=True, output="data.csv")
    res_b = ToolResult(ok=True, output="No matches")
    assert detector.observe(1, call_a, res_a) is None
    assert detector.observe(2, call_b, res_b) is None
    assert detector.observe(3, call_a, res_a) is None
    d_cycle = detector.observe(4, call_b, res_b)
    assert d_cycle is not None and "Alternating Cycle" in d_cycle

    # Case 4: Repeated failed approach (same failing args twice)
    detector.reset()
    bad_call = ToolCall(id="f", name="run_python", arguments={"code": "1/0"})
    err_res = ToolResult(ok=False, error="ZeroDivisionError")
    assert detector.observe(1, bad_call, err_res) is None
    d_fail = detector.observe(2, bad_call, err_res)
    assert d_fail is not None and "Repeated Failed Plan" in d_fail


async def test_permission_policy_budget_guard_and_loop_abort(tmp_path: Path) -> None:
    # 1. Permission policy: deny run_shell, require approval for write_file
    approvals_requested: list[str] = []

    async def approve(call: ToolCall) -> bool:
        approvals_requested.append(call.name)
        return call.arguments.get("path") == "allowed.txt"

    perm = ToolPermissionPolicy(
        denied_tools={"run_shell"},
        approval_required_tools={"write_file"},
        approval_handler=approve,
    )

    model = _ScriptedModel(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(id="p1", name="run_shell", arguments={"command": "ls"}),
                    ToolCall(id="p2", name="write_file", arguments={"path": "blocked.txt", "content": "no"}),
                    ToolCall(id="p3", name="write_file", arguments={"path": "allowed.txt", "content": "yes"}),
                ],
                input_tokens=100,
                output_tokens=30,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(content="Done with permitted writes.", input_tokens=100, output_tokens=20),
        ]
    )
    registry = create_builtin_registry(tmp_path, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    agent = Agent(model=model, registry=registry, config=AgentConfig(workspace=tmp_path), permission_policy=perm)
    res = await agent.run("Test permissions")
    assert res.status == RunStatus.COMPLETED
    assert not (tmp_path / "blocked.txt").exists()
    assert (tmp_path / "allowed.txt").read_text(encoding="utf-8") == "yes"
    assert approvals_requested == ["write_file", "write_file"]

    # 2. Budget guard saves checkpoint and terminates cleanly
    ckpt = SQLiteCheckpointStore(tmp_path / "budget_ckpt.db")
    model_budget = _ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="b1", name="list_files", arguments={})],
                input_tokens=400,
                output_tokens=200,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(content="Should never run", input_tokens=100, output_tokens=10),
        ]
    )
    agent_budget = Agent(
        model=model_budget,
        registry=registry,
        config=AgentConfig(workspace=tmp_path),
        checkpoint_store=ckpt,
        budget_guard=RunBudgetGuard(max_tokens=500),
    )
    with pytest.raises(BudgetExceededError):
        await agent_budget.run("Over budget", run_id="run_budget_01")
    saved = ckpt.load_state("run_budget_01")
    assert saved is not None
    assert saved.status == RunStatus.BUDGET_EXCEEDED.value
    ckpt.close()

    # 3. Loop abort stops stubbornly looping model
    loop_call = ToolCall(id="l", name="list_files", arguments={"path": "."})
    stubborn = _ScriptedModel(
        [
            ModelResponse(tool_calls=[ToolCall(id=f"l{i}", name="list_files", arguments={"path": "."})], finish_reason=FinishReason.TOOL_CALLS)
            for i in range(6)
        ]
    )
    agent_loop = Agent(
        model=stubborn,
        registry=registry,
        config=AgentConfig(workspace=tmp_path, max_steps=10),
        loop_detector=ExecutionLoopDetector(stagnant_repeat_threshold=2, max_interventions=1),
    )
    with pytest.raises(LoopAbortError):
        await agent_loop.run("Stubborn loop")


async def test_checkpoint_resume_deduplicates_committed_tool_after_state_save_crash(tmp_path: Path) -> None:
    """Core Phase 5 test: tool succeeded & committed to journal, then state save crashed -> resume does NOT re-execute!"""
    db_path = tmp_path / "ckpt.db"
    ckpt = SQLiteCheckpointStore(db_path)
    assert isinstance(ckpt, StateCheckpointStore)
    assert classify_tool_idempotency(ToolCall(id="x", name="read_file", arguments={})) == ToolIdempotency.READ_ONLY
    assert classify_tool_idempotency(ToolCall(id="y", name="write_file", arguments={"append": True})) == ToolIdempotency.NON_IDEMPOTENT

    side_effect_tool = _CountingSideEffectTool()
    reg = ToolRegistry()
    reg.register(side_effect_tool)

    # Simulate crash on the post-tool checkpoint save (save #3: step0=1, pre-tool=2, post-tool=3 -> CRASH!)
    save_calls = {"count": 0}
    orig_save = ckpt.save

    async def flaky_save(run_id: str, state: dict[str, Any]) -> None:
        save_calls["count"] += 1
        if save_calls["count"] == 3:
            raise RuntimeError("Simulated disk crash right after tool execution!")
        await orig_save(run_id, state)

    ckpt.save = flaky_save  # type: ignore[method-assign]

    model_run1 = _ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="call_se_1", name="emit_side_effect", arguments={"payload": "order_42"})],
                input_tokens=100,
                output_tokens=20,
                finish_reason=FinishReason.TOOL_CALLS,
            )
        ]
    )
    agent1 = Agent(
        model=model_run1,
        registry=reg,
        config=AgentConfig(workspace=tmp_path, max_steps=5),
        checkpoint_store=ckpt,
    )

    with pytest.raises(RuntimeError, match="Simulated disk crash"):
        await agent1.run("Apply order_42", run_id="run_crash_dedup")

    # Side-effect tool executed ONCE before the crash!
    assert side_effect_tool.exec_count == 1
    ckpt.close()

    # Now restart cleanly with a fresh SQLiteCheckpointStore and fresh Agent -> resume()!
    ckpt2 = SQLiteCheckpointStore(db_path)
    model_run2 = _ScriptedModel(
        [
            ModelResponse(
                content="Resumed cleanly and confirmed order_42 applied once.",
                input_tokens=140,
                output_tokens=18,
                finish_reason=FinishReason.STOP,
            )
        ]
    )
    agent2 = Agent(
        model=model_run2,
        registry=reg,
        config=AgentConfig(workspace=tmp_path, max_steps=5),
        checkpoint_store=ckpt2,
    )

    resumed = await agent2.resume("run_crash_dedup")
    assert resumed.status == RunStatus.COMPLETED
    # CRITICAL INVARIANT: side-effect tool was NOT executed a second time!
    assert side_effect_tool.exec_count == 1
    assert "applied:order_42:count=1" in (
        next(m.content for m in resumed.messages if m.role.value == "tool") or ""
    )
    ckpt2.close()


async def test_inflight_non_idempotent_crash_requires_reconciliation(tmp_path: Path) -> None:
    """When crash leaves an IN_FLIGHT non-idempotent WAL record, resume MUST NOT blindly replay."""
    db_path = tmp_path / "inflight.db"
    ckpt = SQLiteCheckpointStore(db_path)
    side_effect_tool = _CountingSideEffectTool()
    reg = ToolRegistry()
    reg.register(side_effect_tool)

    # Manually plant a crashed mid-step state + IN_FLIGHT WAL record (simulating hard kill mid-tool)
    call = ToolCall(id="call_ambig", name="emit_side_effect", arguments={"payload": "charge_99"})
    action_key = ckpt.make_action_key("run_inflight", 1, call)
    ckpt.begin_action(action_key, run_id="run_inflight", step=1, call=call)
    from harness.state import AgentState

    ckpt.save_state(
        AgentState(
            run_id="run_inflight",
            task="Charge $99",
            step=1,
            messages=[
                Message.system("System"),
                Message.user("Charge $99"),
                Message.assistant(tool_calls=[call]),
            ],
            pending_actions=[action_key],
            status=RunStatus.RUNNING.value,
        )
    )

    # 1. Without reconcile_handler -> aborts with RecoveryConflictError (zero duplicate execution!)
    agent_no_rec = Agent(
        model=_ScriptedModel([]),
        registry=reg,
        config=AgentConfig(workspace=tmp_path),
        checkpoint_store=ckpt,
    )
    with pytest.raises(RecoveryConflictError):
        await agent_no_rec.resume("run_inflight")
    assert side_effect_tool.exec_count == 0
    assert ckpt.load_state("run_inflight").status == RunStatus.PAUSED_RECONCILIATION.value
    ckpt.close()

    # 2. With reconcile_handler confirming side effect already applied -> skips replay & completes!
    seen_records: list[ActionJournalRecord] = []

    def reconciler(rec: ActionJournalRecord) -> ReconcileDecision:
        seen_records.append(rec)
        return ReconcileDecision.SKIP_ALREADY_APPLIED

    ckpt_rec = SQLiteCheckpointStore(db_path, reconcile_handler=reconciler)
    agent_rec = Agent(
        model=_ScriptedModel([ModelResponse(content="Reconciled and finished without duplicate charge.")]),
        registry=reg,
        config=AgentConfig(workspace=tmp_path),
        checkpoint_store=ckpt_rec,
    )
    res = await agent_rec.resume("run_inflight")
    assert res.status == RunStatus.COMPLETED
    assert side_effect_tool.exec_count == 0
    assert len(seen_records) == 1
    assert seen_records[0].action_key == action_key
    ckpt_rec.close()
