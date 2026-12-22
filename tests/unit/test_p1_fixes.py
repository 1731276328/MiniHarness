"""P1 regression tests covering H-05 through H-10.

H-05: Full runtime state checkpoint & resume (HistoryArchive, LoopDetector,
      raw tool results, compaction state & evidence refs, recovery state).
H-06: Post-compaction context budget re-verification (system + tools + messages
      + output reserve), secondary compaction, and safe termination on overflow.
H-07: Multi-tool-call message protocol integrity under loop directives and aborts.
H-08: Explicit tool idempotency declarations & 3-state external reconciliation
      (ALLOW_REPLAY, ALREADY_APPLIED with recovered ToolResult, UNKNOWN).
H-09: Protocol-based decoupling of Agent from concrete runtime implementations.
H-10: Complete structured Trace recording of exception recovery processes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from harness.agent import Agent
from harness.config import AgentConfig, SandboxConfig, SandboxMode
from harness.context import (
    CompactionStrategyType,
    ContextBudget,
    HarnessContextManager,
)
from harness.exceptions import (
    ContextBudgetExceededError,
    LoopAbortError,
    ModelRateLimitError,
    ModelTimeoutError,
    RecoveryConflictError,
)
from harness.interfaces import (
    AbortableLoopDetector,
    ActionJournalStore,
    ModelCallRecoveryPolicy,
    StateCheckpointStore,
    StatefulComponent,
)
from harness.messages import FinishReason, Message, ModelResponse, Role, ToolCall
from harness.models.base import BaseModelAdapter
from harness.runtime.checkpoint import (
    ActionJournalRecord,
    ActionJournalStatus,
    ExternalExecutionState,
    ReconciliationOutcome,
    SQLiteCheckpointStore,
    classify_tool_idempotency,
)
from harness.runtime.recovery import DefaultErrorRecoveryPolicy, ExecutionLoopDetector
from harness.state import AgentState, RunStatus
from harness.tools.base import BaseTool, ToolIdempotency, ToolResult, WorkspaceGuard
from harness.tools.builtin import CalculateTool, ReadFileTool, RunPythonTool, WriteFileTool
from harness.tools.registry import ToolRegistry, create_builtin_registry
from harness.tracing import (
    EventType,
    JSONLTraceRecorder,
    load_trace,
    render_html,
    render_terminal,
    summarize_trace,
)


class _ScriptedModel(BaseModelAdapter):
    def __init__(self, script: list[ModelResponse | Exception]) -> None:
        self._script = list(script)
        self.calls = 0
        self.received_messages: list[list[Message]] = []

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> ModelResponse:
        self.calls += 1
        self.received_messages.append(list(messages))
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _PaymentArgs(BaseModel):
    order_id: str
    amount: float


class _PaymentTool(BaseTool):
    name = "charge_payment"
    description = "Non-idempotent payment charge tool."
    args_schema = _PaymentArgs
    idempotency = ToolIdempotency.NON_IDEMPOTENT

    def __init__(self) -> None:
        self.exec_count = 0

    async def execute(self, args: _PaymentArgs) -> ToolResult:
        self.exec_count += 1
        return ToolResult(
            ok=True,
            output=f"charged:{args.order_id}:{args.amount}:exec={self.exec_count}",
        )


class _CustomReadOnlyArgs(BaseModel):
    key: str


class _CustomReadOnlyTool(BaseTool):
    name = "fetch_remote_metric"
    description = "Custom read-only tool declaring explicit READ_ONLY idempotency."
    args_schema = _CustomReadOnlyArgs
    idempotency = ToolIdempotency.READ_ONLY

    async def execute(self, args: _CustomReadOnlyArgs) -> ToolResult:
        return ToolResult(ok=True, output=f"metric:{args.key}=42")


# ===========================================================================
# H-05: Full runtime state checkpoint & resume
# ===========================================================================


async def test_h05_checkpoint_persists_and_restores_full_runtime_state(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    big_content = "SECRET_EVIDENCE_LINE_999 " + ("payload_chunk " * 400)
    (ws / "evidence.txt").write_text(big_content, encoding="utf-8")

    db_path = tmp_path / "h05_ckpt.db"
    ckpt1 = SQLiteCheckpointStore(db_path)

    # Configure context manager that truncates large tool output into HistoryArchive
    ctx1 = HarnessContextManager(
        budget=ContextBudget.for_window(3200, max_tool_result_tokens=80),
        strategy=CompactionStrategyType.STRUCTURED,
        preserve_constraints=True,
        keep_recent_blocks=1,
    )
    loop1 = ExecutionLoopDetector(stagnant_repeat_threshold=2, max_interventions=3)
    recovery1 = DefaultErrorRecoveryPolicy(
        base_delay_seconds=0.002,
        rate_limit_base_delay_seconds=0.004,
        max_delay_seconds=0.01,
    )

    reg1 = create_builtin_registry(
        ws,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )
    reg1.register(ctx1.make_retrieve_tool())

    # Step 1 triggers a 429 rate-limit (sets pacing interval > 0), then calls read_file(evidence.txt)
    # Step 2 fails with a fatal crash right after step 1 checkpoint was persisted
    model1 = _ScriptedModel(
        [
            ModelRateLimitError("429 rate limited"),
            ModelResponse(
                tool_calls=[ToolCall(id="call_ev_1", name="read_file", arguments={"path": "evidence.txt"})],
                input_tokens=150,
                output_tokens=20,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            RuntimeError("Simulated process crash before step 2"),
        ]
    )

    agent1 = Agent(
        model=model1,
        registry=reg1,
        config=AgentConfig(workspace=ws, max_steps=6),
        context_manager=ctx1,
        loop_detector=loop1,
        recovery_policy=recovery1,
        checkpoint_store=ckpt1,
    )

    with pytest.raises(RuntimeError, match="Simulated process crash"):
        await agent1.run("Read evidence.txt and summarize", run_id="run_h05")

    # Verify HistoryArchive captured the truncated raw tool output before crash
    assert len(ctx1.archive) >= 1
    ev_id = ctx1.archive.list_ids()[0]
    paced_before_crash = recovery1.min_request_interval_seconds
    assert paced_before_crash > 0.0

    # Verify saved checkpoint contains all H-05 runtime component states
    saved = ckpt1.load_state("run_h05")
    assert saved is not None
    assert "call_ev_1" in saved.raw_tool_results
    assert "SECRET_EVIDENCE_LINE_999" in (saved.raw_tool_results["call_ev_1"]["output"] or "")
    assert saved.context_state is not None
    assert ev_id in saved.context_state["archive"]["order"]
    assert saved.loop_detector_state is not None
    assert len(saved.loop_detector_state["history"]) == 1
    assert saved.recovery_state is not None
    assert saved.recovery_state["min_request_interval_seconds"] == pytest.approx(paced_before_crash)
    ckpt1.close()

    # Now restart cleanly with brand-new instances and resume()!
    ckpt2 = SQLiteCheckpointStore(db_path)
    ctx2 = HarnessContextManager(
        budget=ContextBudget.for_window(3200, max_tool_result_tokens=80),
        strategy=CompactionStrategyType.STRUCTURED,
        preserve_constraints=True,
        keep_recent_blocks=1,
    )
    loop2 = ExecutionLoopDetector(stagnant_repeat_threshold=2, max_interventions=3)
    recovery2 = DefaultErrorRecoveryPolicy(
        base_delay_seconds=0.002,
        rate_limit_base_delay_seconds=0.004,
        max_delay_seconds=0.01,
    )
    reg2 = create_builtin_registry(
        ws,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )
    reg2.register(ctx2.make_retrieve_tool())

    # On resume:
    # 1. Repeat exact same read_file(evidence.txt) -> loop2 MUST detect stagnant repeat across crash!
    # 2. Call retrieve_history(evidence_id=ev_id) -> MUST recover original pre-crash archived evidence!
    # 3. Finish with STOP.
    model2 = _ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="call_ev_repeat", name="read_file", arguments={"path": "evidence.txt"})],
                input_tokens=160,
                output_tokens=20,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                tool_calls=[ToolCall(id="call_ret_1", name="retrieve_history", arguments={"evidence_id": ev_id})],
                input_tokens=180,
                output_tokens=20,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                content="Recovered archived evidence after crash.",
                input_tokens=200,
                output_tokens=25,
                finish_reason=FinishReason.STOP,
            ),
        ]
    )

    agent2 = Agent(
        model=model2,
        registry=reg2,
        config=AgentConfig(workspace=ws, max_steps=6),
        context_manager=ctx2,
        loop_detector=loop2,
        recovery_policy=recovery2,
        checkpoint_store=ckpt2,
    )
    resumed = await agent2.resume("run_h05")
    assert resumed.status == RunStatus.COMPLETED

    # 1. Recovery pacing state restored across crash
    assert recovery2.min_request_interval_seconds == pytest.approx(paced_before_crash)

    # 2. Loop detector history survived crash and injected replan directive on immediate repeat
    directive_msgs = [
        m for m in resumed.messages if m.metadata.get("context_zone") == "runtime_directive"
    ]
    assert len(directive_msgs) >= 1
    assert "Stagnant Repeat" in (directive_msgs[0].content or "")

    # 3. Archived evidence from BEFORE crash was retrieved via retrieve_history tool AFTER resume!
    ret_tool_msg = next(m for m in resumed.messages if m.tool_call_id == "call_ret_1")
    assert "SECRET_EVIDENCE_LINE_999" in (ret_tool_msg.content or "")

    # 4. Raw tool results contain both pre-crash and post-resume calls
    final_saved = ckpt2.load_state("run_h05")
    assert final_saved is not None
    assert "call_ev_1" in final_saved.raw_tool_results
    assert "call_ret_1" in final_saved.raw_tool_results
    ckpt2.close()


# ===========================================================================
# H-06: Post-compaction context budget re-verification
# ===========================================================================


async def test_h06_post_compaction_secondary_compaction_and_overflow_termination(tmp_path: Path) -> None:
    # Part A: Secondary compaction kicks in when pass 1 still exceeds max_input_tokens
    ctx = HarnessContextManager(
        budget=ContextBudget.for_window(600, max_tool_result_tokens=200),
        strategy=CompactionStrategyType.STRUCTURED,
        preserve_constraints=True,
        keep_recent_blocks=2,
        enforce_budget=True,
    )
    big_tool_1 = "chunkA " * 300
    big_tool_2 = "chunkB " * 450
    messages = [
        Message.system("You are a helpful assistant."),
        Message.user("Analyze these two large outputs."),
        Message.assistant(tool_calls=[ToolCall(id="t1", name="read_file", arguments={"path": "a.txt"})]),
        Message.tool("t1", big_tool_1, name="read_file"),
        Message.assistant(tool_calls=[ToolCall(id="t2", name="read_file", arguments={"path": "b.txt"})]),
        Message.tool("t2", big_tool_2, name="read_file"),
    ]
    prepared = await ctx.prepare_messages(messages, tools=[])
    assert ctx.last_compaction is not None
    assert ctx.last_compaction.secondary_compaction is True
    assert ctx.last_compaction.within_budget is True
    assert ctx.last_compaction.post_total_input_tokens <= ctx.budget.max_input_tokens
    assert len(ctx.archive) >= 1
    assert len(prepared) >= 2

    # Part B: Impossible budget (tools + system + output reserve > window) safely terminates BEFORE model call
    ws = tmp_path / "ws"
    ws.mkdir()
    reg = create_builtin_registry(
        ws,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )
    tiny_ctx = HarnessContextManager(
        budget=ContextBudget.for_window(600),  # 7 tool schemas alone are ~1100 tokens!
        strategy=CompactionStrategyType.STRUCTURED,
        enforce_budget=True,
    )
    ckpt = SQLiteCheckpointStore(tmp_path / "overflow.db")
    recorder = JSONLTraceRecorder(output_dir=tmp_path / "traces")
    model = _ScriptedModel([ModelResponse(content="Should never be called")])

    agent = Agent(
        model=model,
        registry=reg,
        config=AgentConfig(workspace=ws, max_steps=3),
        trace_sink=recorder,
        context_manager=tiny_ctx,
        checkpoint_store=ckpt,
    )

    with pytest.raises(ContextBudgetExceededError):
        await agent.run("Hello", run_id="run_overflow")

    assert model.calls == 0
    saved = ckpt.load_state("run_overflow")
    assert saved is not None
    assert saved.status == RunStatus.CONTEXT_OVERFLOW.value
    events = load_trace(recorder.trace_path_for("run_overflow"))
    assert any(e.event == EventType.ERROR for e in events)
    assert any(e.event == EventType.RUN_END and e.status == RunStatus.CONTEXT_OVERFLOW.value for e in events)
    ckpt.close()


# ===========================================================================
# H-07: Multi-tool-call message protocol integrity
# ===========================================================================


async def test_h07_multi_tool_batch_keeps_tool_responses_contiguous_before_directive(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    reg = create_builtin_registry(
        ws,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )

    # Step 1 runs calculate(1+1) once.
    # Step 2 emits THREE parallel tool calls [c1=calculate(1+1), c2=calculate(2+2), c3=calculate(3+3)].
    # c1 immediately triggers stagnant_repeat_threshold=2, BEFORE c2 and c3 execute!
    model = _ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="c0", name="calculate", arguments={"expression": "1+1"})],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                tool_calls=[
                    ToolCall(id="c1", name="calculate", arguments={"expression": "1+1"}),
                    ToolCall(id="c2", name="calculate", arguments={"expression": "2+2"}),
                    ToolCall(id="c3", name="calculate", arguments={"expression": "3+3"}),
                ],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(content="All done after replanning.", finish_reason=FinishReason.STOP),
        ]
    )

    agent = Agent(
        model=model,
        registry=reg,
        config=AgentConfig(workspace=ws, max_steps=5),
        loop_detector=ExecutionLoopDetector(stagnant_repeat_threshold=2, max_interventions=3),
    )

    res = await agent.run("Test parallel batch with loop directive")
    assert res.status == RunStatus.COMPLETED

    # Locate the assistant message with 3 tool calls [c1, c2, c3]
    batch_idx = next(
        i for i, m in enumerate(agent.messages) if m.role == Role.ASSISTANT and len(m.tool_calls) == 3
    )
    # The next 3 messages MUST be tool(c1), tool(c2), tool(c3) with ZERO interleaved user messages!
    assert [m.role for m in agent.messages[batch_idx + 1 : batch_idx + 4]] == [
        Role.TOOL,
        Role.TOOL,
        Role.TOOL,
    ]
    assert [m.tool_call_id for m in agent.messages[batch_idx + 1 : batch_idx + 4]] == ["c1", "c2", "c3"]
    # And the replanning directive MUST appear right AFTER all 3 tool responses!
    directive_msg = agent.messages[batch_idx + 4]
    assert directive_msg.role == Role.USER
    assert directive_msg.metadata.get("context_zone") == "runtime_directive"


async def test_h07_multi_tool_batch_abort_completes_remaining_tool_ids_with_skipped(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    reg = create_builtin_registry(
        ws,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )

    # max_interventions=1 -> 1st directive on step 2, 2nd directive on step 3's FIRST call aborts!
    model = _ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="s1", name="calculate", arguments={"expression": "1+1"})],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                tool_calls=[ToolCall(id="s2", name="calculate", arguments={"expression": "1+1"})],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                tool_calls=[
                    ToolCall(id="a1", name="calculate", arguments={"expression": "1+1"}),
                    ToolCall(id="a2", name="calculate", arguments={"expression": "2+2"}),
                    ToolCall(id="a3", name="calculate", arguments={"expression": "3+3"}),
                ],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
        ]
    )

    agent = Agent(
        model=model,
        registry=reg,
        config=AgentConfig(workspace=ws, max_steps=6),
        loop_detector=ExecutionLoopDetector(stagnant_repeat_threshold=2, max_interventions=1),
    )

    with pytest.raises(LoopAbortError):
        await agent.run("Test mid-batch loop abort")

    batch_idx = next(
        i for i, m in enumerate(agent.messages) if m.role == Role.ASSISTANT and len(m.tool_calls) == 3
    )
    tail = agent.messages[batch_idx + 1 :]
    assert [m.role for m in tail] == [Role.TOOL, Role.TOOL, Role.TOOL]
    assert [m.tool_call_id for m in tail] == ["a1", "a2", "a3"]
    assert "[Skipped]" in (tail[1].content or "")
    assert "[Skipped]" in (tail[2].content or "")


# ===========================================================================
# H-08: Explicit tool idempotency & 3-state external reconciliation
# ===========================================================================


async def test_h08_explicit_tool_idempotency_and_three_state_reconciliation(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    read_tool = ReadFileTool(guard)
    write_tool = WriteFileTool(guard)
    calc_tool = CalculateTool()
    custom_ro = _CustomReadOnlyTool()
    pay_tool = _PaymentTool()

    # 1. Explicit BaseTool.idempotency / get_idempotency declarations
    assert classify_tool_idempotency(ToolCall(id="1", name="read_file", arguments={}), tool=read_tool) == ToolIdempotency.READ_ONLY
    assert classify_tool_idempotency(ToolCall(id="2", name="calculate", arguments={}), tool=calc_tool) == ToolIdempotency.READ_ONLY
    assert classify_tool_idempotency(ToolCall(id="3", name="write_file", arguments={"path": "x", "content": "a"}), tool=write_tool) == ToolIdempotency.IDEMPOTENT_WRITE
    assert classify_tool_idempotency(ToolCall(id="4", name="write_file", arguments={"path": "x", "content": "a", "append": True}), tool=write_tool) == ToolIdempotency.NON_IDEMPOTENT
    assert classify_tool_idempotency(ToolCall(id="5", name="fetch_remote_metric", arguments={"key": "cpu"}), tool=custom_ro) == ToolIdempotency.READ_ONLY
    assert classify_tool_idempotency(ToolCall(id="6", name="charge_payment", arguments={"order_id": "o1", "amount": 10.0}), tool=pay_tool) == ToolIdempotency.NON_IDEMPOTENT

    # 2. Three-state reconciliation for IN_FLIGHT non-idempotent tool
    def _seed_inflight(db_file: Path, run_id: str) -> tuple[SQLiteCheckpointStore, str]:
        store = SQLiteCheckpointStore(db_file)
        call = ToolCall(id="pay_1", name="charge_payment", arguments={"order_id": "ORD-77", "amount": 49.5})
        akey = store.make_action_key(run_id, 1, call)
        store.begin_action(akey, run_id=run_id, step=1, call=call, idempotency_class=ToolIdempotency.NON_IDEMPOTENT)
        store.save_state(
            AgentState(
                run_id=run_id,
                task="Charge ORD-77",
                step=1,
                messages=[Message.system("Sys"), Message.user("Charge ORD-77"), Message.assistant(tool_calls=[call])],
                pending_actions=[akey],
                status=RunStatus.RUNNING.value,
            )
        )
        return store, akey

    reg = ToolRegistry()
    reg.register(pay_tool)

    # Case A: UNKNOWN -> fail closed with RecoveryConflictError, ZERO executions
    store_u, _ = _seed_inflight(tmp_path / "u.db", "run_u")
    store_u.reconcile_handler = lambda rec: ReconciliationOutcome(
        state=ExternalExecutionState.UNKNOWN,
        note="Payment gateway ledger unreachable",
    )
    agent_u = Agent(model=_ScriptedModel([]), registry=reg, config=AgentConfig(workspace=tmp_path), checkpoint_store=store_u)
    with pytest.raises(RecoveryConflictError, match="ledger unreachable"):
        await agent_u.resume("run_u")
    assert pay_tool.exec_count == 0
    assert store_u.load_state("run_u").status == RunStatus.PAUSED_RECONCILIATION.value
    store_u.close()

    # Case B: ALREADY_APPLIED with recovered business ToolResult -> ZERO executions, real receipt returned
    store_a, akey_a = _seed_inflight(tmp_path / "a.db", "run_a")
    store_a.reconcile_handler = lambda rec: ReconciliationOutcome(
        state=ExternalExecutionState.ALREADY_APPLIED,
        recovered_result=ToolResult(ok=True, output="receipt_id=TX-9988 amount=49.5"),
        note="Verified settlement TX-9988 in payment ledger",
    )
    agent_a = Agent(
        model=_ScriptedModel([ModelResponse(content="Confirmed receipt TX-9988.")]),
        registry=reg,
        config=AgentConfig(workspace=tmp_path),
        checkpoint_store=store_a,
    )
    res_a = await agent_a.resume("run_a")
    assert res_a.status == RunStatus.COMPLETED
    assert pay_tool.exec_count == 0
    tool_msg_a = next(m for m in res_a.messages if m.tool_call_id == "pay_1")
    assert "receipt_id=TX-9988" in (tool_msg_a.content or "")
    rec_a = store_a.get_action(akey_a)
    assert rec_a is not None
    assert rec_a.status == ActionJournalStatus.RECONCILED_SKIPPED
    assert rec_a.external_state == ExternalExecutionState.ALREADY_APPLIED
    store_a.close()

    # Case C: ALLOW_REPLAY -> executes ONCE and commits
    store_r, akey_r = _seed_inflight(tmp_path / "r.db", "run_r")
    store_r.reconcile_handler = lambda rec: ReconciliationOutcome(
        state=ExternalExecutionState.ALLOW_REPLAY,
        note="Verified ORD-77 not present in payment ledger",
    )
    agent_r = Agent(
        model=_ScriptedModel([ModelResponse(content="Charged ORD-77 after replay verification.")]),
        registry=reg,
        config=AgentConfig(workspace=tmp_path),
        checkpoint_store=store_r,
    )
    res_r = await agent_r.resume("run_r")
    assert res_r.status == RunStatus.COMPLETED
    assert pay_tool.exec_count == 1
    rec_r = store_r.get_action(akey_r)
    assert rec_r is not None
    assert rec_r.status == ActionJournalStatus.COMMITTED
    assert rec_r.replay_count == 1
    store_r.close()

    # 3. Built-in WriteFileTool.reconcile_inflight checks real filesystem state
    store_wf = SQLiteCheckpointStore(tmp_path / "wf.db")
    w_call = ToolCall(id="wf_1", name="write_file", arguments={"path": "out.txt", "content": "final_v1"})
    w_rec = store_wf.begin_action("run_wf:s1:wf_1", run_id="run_wf", step=1, call=w_call)
    # File does not exist yet -> ALLOW_REPLAY
    out_missing = await store_wf.resolve_inflight(w_rec, tool=write_tool)
    assert out_missing.state == ExternalExecutionState.ALLOW_REPLAY
    # File already written with exact expected content -> ALREADY_APPLIED with recovered ToolResult
    (tmp_path / "out.txt").write_text("final_v1", encoding="utf-8")
    out_applied = await store_wf.resolve_inflight(w_rec, tool=write_tool)
    assert out_applied.state == ExternalExecutionState.ALREADY_APPLIED
    assert out_applied.recovered_result is not None
    assert out_applied.recovered_result.ok is True
    store_wf.close()


# ===========================================================================
# H-09: Protocol-based decoupling of Agent from concrete implementations
# ===========================================================================


class _InMemoryActionCheckpointStore:
    """Custom checkpoint & action journal store NOT inheriting from SQLiteCheckpointStore."""

    def __init__(self) -> None:
        self.states: dict[str, dict[str, Any]] = {}
        self.actions: dict[str, ActionJournalRecord] = {}

    async def save(self, run_id: str, state: dict[str, Any]) -> None:
        self.states[run_id] = dict(state)

    async def load(self, run_id: str) -> dict[str, Any] | None:
        raw = self.states.get(run_id)
        return dict(raw) if raw is not None else None

    def make_action_key(self, run_id: str, step: int, call: ToolCall) -> str:
        return f"mem:{run_id}:s{step}:{call.id}"

    def get_action(self, action_key: str) -> ActionJournalRecord | None:
        return self.actions.get(action_key)

    def begin_action(
        self,
        action_key: str,
        *,
        run_id: str,
        step: int,
        call: ToolCall,
        idempotency_class: Any | None = None,
    ) -> ActionJournalRecord:
        rec = ActionJournalRecord(
            action_key=action_key,
            run_id=run_id,
            step=step,
            call_id=call.id,
            tool_name=call.name,
            arguments=dict(call.arguments),
            idempotency_class=idempotency_class or ToolIdempotency.NON_IDEMPOTENT,
            status=ActionJournalStatus.IN_FLIGHT,
        )
        self.actions[action_key] = rec
        return rec

    def commit_action(self, action_key: str, result: ToolResult) -> None:
        rec = self.actions[action_key]
        rec.status = ActionJournalStatus.COMMITTED
        rec.result = result

    def mark_reconciled(self, action_key: str, result: ToolResult, *, note: str) -> None:
        rec = self.actions[action_key]
        rec.status = ActionJournalStatus.RECONCILED_SKIPPED
        rec.result = result
        rec.note = note

    async def resolve_inflight(self, record: Any, *, tool: Any | None = None) -> ReconciliationOutcome:
        return ReconciliationOutcome(state=ExternalExecutionState.ALLOW_REPLAY)


class _CustomRecoveryPolicy:
    """Custom recovery policy NOT inheriting from DefaultErrorRecoveryPolicy."""

    def __init__(self) -> None:
        self.retries = 0
        self.feedback_calls = 0

    async def decide(self, step: int, error: Exception) -> dict[str, Any]:
        return {"action": "retry", "step": step, "error": type(error).__name__}

    async def execute_model_call(self, step: int, call_coro_factory, *, on_recovery_event=None):
        try:
            return await call_coro_factory()
        except ModelTimeoutError:
            self.retries += 1
            if on_recovery_event is not None:
                on_recovery_event({"category": "custom_timeout", "attempt": 1, "action": "custom_retry", "outcome": "retrying"})
            resp = await call_coro_factory()
            if on_recovery_event is not None:
                on_recovery_event({"category": "custom_timeout", "attempts": 2, "action": "recovered", "outcome": "recovered"})
            return resp

    def format_tool_error_feedback(self, call: ToolCall, result: ToolResult, available_tools: list[str]) -> str:
        self.feedback_calls += 1
        return f"[CustomFeedback] {call.name}: {result.error}"

    def export_state(self) -> dict[str, Any]:
        return {"retries": self.retries, "feedback_calls": self.feedback_calls}

    def restore_state(self, state: dict[str, Any]) -> None:
        self.retries = int(state.get("retries", 0))
        self.feedback_calls = int(state.get("feedback_calls", 0))


class _CustomLoopDetector:
    """Custom loop detector NOT inheriting from ExecutionLoopDetector."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self._abort = False

    def reset(self) -> None:
        self.seen.clear()
        self._abort = False

    @property
    def should_abort(self) -> bool:
        return self._abort

    def observe(self, step: int, call: ToolCall, result: ToolResult) -> str | None:
        self.seen.append(call.name)
        return None

    def export_state(self) -> dict[str, Any]:
        return {"seen": list(self.seen)}

    def restore_state(self, state: dict[str, Any]) -> None:
        self.seen = list(state.get("seen", []))


async def test_h09_agent_decoupled_from_concrete_runtime_implementations(tmp_path: Path) -> None:
    # 1. Static check: Agent source code MUST NOT reference concrete runtime implementation classes
    agent_src = Path("src/harness/agent.py").read_text(encoding="utf-8")
    assert "SQLiteCheckpointStore" not in agent_src
    assert "DefaultErrorRecoveryPolicy" not in agent_src
    assert "ExecutionLoopDetector" not in agent_src

    # 2. Custom Protocol implementations plug cleanly into Agent without subclassing concrete classes
    store = _InMemoryActionCheckpointStore()
    recovery = _CustomRecoveryPolicy()
    loop_det = _CustomLoopDetector()

    assert isinstance(store, StateCheckpointStore)
    assert isinstance(store, ActionJournalStore)
    assert isinstance(recovery, ModelCallRecoveryPolicy)
    assert isinstance(recovery, StatefulComponent)
    assert isinstance(loop_det, AbortableLoopDetector)
    assert isinstance(loop_det, StatefulComponent)

    reg = ToolRegistry()
    reg.register(CalculateTool())
    recorder = JSONLTraceRecorder(output_dir=tmp_path / "h09_traces")

    model = _ScriptedModel(
        [
            ModelTimeoutError("transient timeout"),
            ModelResponse(
                tool_calls=[
                    ToolCall(id="bad_1", name="nonexistent_tool", arguments={}),
                    ToolCall(id="ok_1", name="calculate", arguments={"expression": "6*7"}),
                ],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(content="42", finish_reason=FinishReason.STOP),
        ]
    )

    agent = Agent(
        model=model,
        registry=reg,
        config=AgentConfig(workspace=tmp_path, max_steps=5),
        trace_sink=recorder,
        checkpoint_store=store,
        recovery_policy=recovery,
        loop_detector=loop_det,
    )
    res = await agent.run("Compute 6*7", run_id="run_h09")
    assert res.status == RunStatus.COMPLETED
    assert res.output == "42"
    assert recovery.retries == 1
    assert recovery.feedback_calls == 1
    assert loop_det.seen == ["nonexistent_tool", "calculate"]
    assert "mem:run_h09:s1:ok_1" in store.actions
    assert store.actions["mem:run_h09:s1:ok_1"].status == ActionJournalStatus.COMMITTED
    assert store.states["run_h09"]["recovery_state"]["retries"] == 1
    assert store.states["run_h09"]["loop_detector_state"]["seen"] == ["nonexistent_tool", "calculate"]


# ===========================================================================
# H-10: Complete structured Trace recording of exception recovery
# ===========================================================================


async def test_h10_recovery_trace_reconstructs_full_exception_recovery_process(tmp_path: Path) -> None:
    recorder = JSONLTraceRecorder(output_dir=tmp_path / "h10_traces")
    recovery = DefaultErrorRecoveryPolicy(
        max_timeout_retries=3,
        max_rate_limit_retries=3,
        base_delay_seconds=0.002,
        rate_limit_base_delay_seconds=0.004,
        max_delay_seconds=0.01,
    )
    reg = ToolRegistry()
    reg.register(CalculateTool())

    model = _ScriptedModel(
        [
            ModelTimeoutError("gateway timeout"),
            ModelRateLimitError("429 too many requests"),
            ModelResponse(content="Recovered after two transient failures.", input_tokens=50, output_tokens=15),
        ]
    )

    agent = Agent(
        model=model,
        registry=reg,
        config=AgentConfig(workspace=tmp_path, max_steps=4),
        trace_sink=recorder,
        recovery_policy=recovery,
    )

    res = await agent.run("Test recovery tracing", run_id="run_h10")
    assert res.status == RunStatus.COMPLETED

    # Reconstruct the ENTIRE exception recovery sequence purely from the JSONL Trace file
    events = load_trace(recorder.trace_path_for("run_h10"))
    rec_events = [e for e in events if e.event == EventType.RECOVERY]
    assert len(rec_events) == 3

    # Event 1: ModelTimeoutError -> retry_backoff
    e1 = rec_events[0]
    assert e1.status == "retrying"
    assert e1.metadata is not None
    assert e1.metadata["category"] == "api_timeout"
    assert e1.metadata["error_type"] == "ModelTimeoutError"
    assert e1.metadata["attempt"] == 1
    assert e1.metadata["action"] == "retry_backoff"
    assert e1.metadata["delay_seconds"] > 0

    # Event 2: ModelRateLimitError -> retry_backoff + adaptive pacing
    e2 = rec_events[1]
    assert e2.status == "retrying"
    assert e2.metadata is not None
    assert e2.metadata["category"] == "api_rate_limit"
    assert e2.metadata["error_type"] == "ModelRateLimitError"
    assert e2.metadata["attempt"] == 1
    assert e2.metadata["action"] == "retry_backoff"
    assert e2.metadata["delay_seconds"] >= 0.004
    assert e2.metadata["pacing_interval_seconds"] > 0

    # Event 3: Final recovery success summary
    e3 = rec_events[2]
    assert e3.status == "recovered"
    assert e3.metadata is not None
    assert e3.metadata["attempts"] == 3
    assert e3.metadata["total_retries"] == 2
    assert e3.metadata["total_backoff_seconds"] > 0
    assert e3.metadata["category"] == "api_rate_limit"

    # Summary and Terminal/HTML viewers reflect recovery metrics cleanly
    summary = summarize_trace(events)
    assert summary.recovery_attempts == 2
    assert summary.recoveries_succeeded == 1

    term = render_terminal(events)
    assert "category=api_timeout, decision=retry_backoff" in term
    assert "category=api_rate_limit, decision=retry_backoff" in term
    assert "outcome=recovered" in term
    html = render_html(events)
    assert "recovery" in html
