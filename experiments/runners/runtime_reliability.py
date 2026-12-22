"""Standalone Runtime Reliability benchmark (recovery, loop detection, crash idempotency).

Usage:
    miniharness-runtime-exp
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from harness.agent import Agent
from harness.config import AgentConfig
from harness.exceptions import ModelRateLimitError, ModelTimeoutError, RecoveryConflictError
from harness.messages import FinishReason, Message, ModelResponse, ToolCall
from harness.models.base import BaseModelAdapter
from harness.runtime import (
    DefaultErrorRecoveryPolicy,
    ExecutionLoopDetector,
    ReconcileDecision,
    SQLiteCheckpointStore,
)
from harness.state import AgentState, RunStatus
from harness.tools import BaseTool, ToolRegistry, ToolResult


class _NoopModel(BaseModelAdapter):
    def __init__(self, responses: list[ModelResponse | Exception]) -> None:
        self._responses = list(responses)

    async def generate(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> ModelResponse:
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class _SideEffectArgs(BaseModel):
    tx_id: str = Field(...)


class _SideEffectTool(BaseTool):
    name: ClassVar[str] = "commit_external_tx"
    description: ClassVar[str] = "Simulated non-idempotent external write."
    args_schema: ClassVar[type[BaseModel]] = _SideEffectArgs

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, _SideEffectArgs)
        self.calls += 1
        return f"committed:{args.tx_id}:n={self.calls}"


async def run_runtime_benchmark() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    # 1. Transient API timeout + 429 recovery
    async def _fast_sleep(_d: float) -> None:
        return None

    policy = DefaultErrorRecoveryPolicy(
        max_timeout_retries=2,
        max_rate_limit_retries=2,
        base_delay_seconds=0.1,
        rate_limit_base_delay_seconds=0.2,
        sleep_fn=_fast_sleep,
    )
    model_rec = _NoopModel(
        [
            ModelTimeoutError("timeout"),
            ModelRateLimitError("429"),
            ModelResponse(content="ok", input_tokens=50, output_tokens=10),
        ]
    )
    agent_rec = Agent(model=model_rec, registry=ToolRegistry(), recovery_policy=policy)
    r_rec = await agent_rec.run("transient test")
    results.append(
        {
            "scenario": "API Timeout + HTTP 429 Recovery",
            "passed": r_rec.status == RunStatus.COMPLETED and policy.min_request_interval_seconds > 0,
            "detail": f"status={r_rec.status.value}, adaptive_pacing={policy.min_request_interval_seconds}s",
        }
    )

    # 2. Loop Detector: 4-case matrix
    det = ExecutionLoopDetector(stagnant_repeat_threshold=3, failed_repeat_threshold=2)
    poll = ToolCall(id="p", name="poll_job", arguments={"id": "1"})
    poll_fp = any(
        det.observe(i, poll, ToolResult(ok=True, output=f"progress={i * 25}%")) is not None
        for i in range(1, 5)
    )
    results.append(
        {
            "scenario": "Loop Detector: Valid Polling (No False Positive)",
            "passed": not poll_fp,
            "detail": "0 false positives across 4 progressing polls",
        }
    )

    det.reset()
    stag_call = ToolCall(id="s", name="read_file", arguments={"path": "data.csv"})
    same = ToolResult(ok=True, output="unchanged")
    stag_hits = [det.observe(i, stag_call, same) for i in range(1, 4)]
    results.append(
        {
            "scenario": "Loop Detector: Stagnant Repeat Detection",
            "passed": stag_hits[0] is None and stag_hits[1] is None and stag_hits[2] is not None,
            "detail": "Detected on 3rd identical unchanged call",
        }
    )

    det.reset()
    a = ToolCall(id="a", name="list_files", arguments={})
    b = ToolCall(id="b", name="search_files", arguments={"query": "x"})
    cyc = [
        det.observe(1, a, ToolResult(ok=True, output="f1")),
        det.observe(2, b, ToolResult(ok=True, output="none")),
        det.observe(3, a, ToolResult(ok=True, output="f1")),
        det.observe(4, b, ToolResult(ok=True, output="none")),
    ]
    results.append(
        {
            "scenario": "Loop Detector: Alternating Cycle (A->B->A->B)",
            "passed": cyc[3] is not None and "Alternating Cycle" in cyc[3],
            "detail": "Detected period-2 ping-pong cycle on step 4",
        }
    )

    # 3. Crash after committed tool -> resume deduplicates (exact-once)
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        db = ws / "ckpt.db"
        ckpt = SQLiteCheckpointStore(db)
        se_tool = _SideEffectTool()
        reg = ToolRegistry()
        reg.register(se_tool)

        save_n = {"c": 0}
        orig_save = ckpt.save

        async def crash_on_3(run_id: str, state: dict[str, Any]) -> None:
            save_n["c"] += 1
            if save_n["c"] == 3:
                raise RuntimeError("simulated crash")
            await orig_save(run_id, state)

        ckpt.save = crash_on_3  # type: ignore[method-assign]
        a1 = Agent(
            model=_NoopModel(
                [
                    ModelResponse(
                        tool_calls=[ToolCall(id="tx1", name="commit_external_tx", arguments={"tx_id": "T-100"})],
                        finish_reason=FinishReason.TOOL_CALLS,
                    )
                ]
            ),
            registry=reg,
            config=AgentConfig(workspace=ws),
            checkpoint_store=ckpt,
        )
        try:
            await a1.run("Commit T-100", run_id="r_dedup")
        except RuntimeError:
            pass
        ckpt.close()

        ckpt2 = SQLiteCheckpointStore(db)
        a2 = Agent(
            model=_NoopModel([ModelResponse(content="Done")]),
            registry=reg,
            config=AgentConfig(workspace=ws),
            checkpoint_store=ckpt2,
        )
        resumed = await a2.resume("r_dedup")
        ckpt2.close()
        results.append(
            {
                "scenario": "Crash Recovery: Post-Tool State-Save Crash Deduplication",
                "passed": resumed.status == RunStatus.COMPLETED and se_tool.calls == 1,
                "detail": f"resumed={resumed.status.value}, external_tx_executions={se_tool.calls} (expected 1)",
            }
        )

        # 4. Crash leaving IN_FLIGHT non-idempotent WAL record -> blocks blind replay
        db2 = ws / "inflight.db"
        ckpt3 = SQLiteCheckpointStore(db2)
        se_tool2 = _SideEffectTool()
        reg2 = ToolRegistry()
        reg2.register(se_tool2)
        call = ToolCall(id="tx2", name="commit_external_tx", arguments={"tx_id": "T-200"})
        akey = ckpt3.make_action_key("r_ambig", 1, call)
        ckpt3.begin_action(akey, run_id="r_ambig", step=1, call=call)
        ckpt3.save_state(
            AgentState(
                run_id="r_ambig",
                task="Commit T-200",
                step=1,
                messages=[Message.user("Commit T-200"), Message.assistant(tool_calls=[call])],
                pending_actions=[akey],
            )
        )
        a3 = Agent(model=_NoopModel([]), registry=reg2, config=AgentConfig(workspace=ws), checkpoint_store=ckpt3)
        blocked = False
        try:
            await a3.resume("r_ambig")
        except RecoveryConflictError:
            blocked = True
        ckpt3.close()

        ckpt4 = SQLiteCheckpointStore(db2, reconcile_handler=lambda _rec: ReconcileDecision.SKIP_ALREADY_APPLIED)
        a4 = Agent(
            model=_NoopModel([ModelResponse(content="Reconciled")]),
            registry=reg2,
            config=AgentConfig(workspace=ws),
            checkpoint_store=ckpt4,
        )
        r4 = await a4.resume("r_ambig")
        ckpt4.close()
        results.append(
            {
                "scenario": "Crash Recovery: IN_FLIGHT Non-Idempotent Guard & Reconciliation",
                "passed": blocked and r4.status == RunStatus.COMPLETED and se_tool2.calls == 0,
                "detail": f"blind_replay_blocked={blocked}, reconciled_status={r4.status.value}, duplicate_calls={se_tool2.calls}",
            }
        )

    return results


def render_runtime_markdown(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# Runtime Reliability & Crash-Recovery Verification",
        "",
        "| Scenario | Result | Observed Evidence |",
        "| --- | :---: | --- |",
    ]
    for r in rows:
        lines.append(f"| {r['scenario']} | **{'PASS' if r['passed'] else 'FAIL'}** | {r['detail']} |")
    return "\n".join(lines)


def main() -> None:
    print(render_runtime_markdown(asyncio.run(run_runtime_benchmark())))


if __name__ == "__main__":
    main()
