"""End-to-end Phase 1 Agent Loop tests (including 5-tool-call acceptance scenario)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.agent import Agent
from harness.config import AgentConfig, SandboxConfig, SandboxMode
from harness.exceptions import MaxStepsExceeded
from harness.interfaces import ContextManager, TraceSink
from harness.messages import FinishReason, Message, ModelResponse, ToolCall
from harness.models.base import BaseModelAdapter
from harness.state import RunStatus
from harness.tools import create_builtin_registry


class ScriptedModelAdapter(BaseModelAdapter):
    """Deterministic mock model returning pre-scripted responses for testing."""

    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[list[Message], list[dict[str, Any]] | None]] = []

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        self.calls.append((list(messages), tools))
        if not self._responses:
            raise AssertionError("ScriptedModelAdapter ran out of scripted responses.")
        return self._responses.pop(0)


async def test_agent_completes_five_tool_call_csv_workflow(tmp_path: Path) -> None:
    """Phase 1 acceptance test: 5 real tool calls without any Agent framework."""
    csv_file = tmp_path / "data.csv"
    csv_file.write_text(
        "sample_id,group,capacity\n"
        "S1,baseline,150.0\n"
        "S2,baseline,152.0\n"
        "S3,coated,170.0\n"
        "S4,coated,174.0\n",
        encoding="utf-8",
    )

    scripted = ScriptedModelAdapter(
        [
            # Step 1: list_files
            ModelResponse(
                tool_calls=[ToolCall(id="c1", name="list_files", arguments={"path": "."})],
                input_tokens=100,
                output_tokens=20,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # Step 2: read_file
            ModelResponse(
                tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "data.csv"})],
                input_tokens=140,
                output_tokens=20,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # Step 3: run_python to aggregate by group
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="run_python",
                        arguments={
                            "code": (
                                "import csv, collections, statistics\n"
                                "groups = collections.defaultdict(list)\n"
                                "with open('data.csv') as f:\n"
                                "    for row in csv.DictReader(f):\n"
                                "        groups[row['group']].append(float(row['capacity']))\n"
                                "for g, vals in sorted(groups.items()):\n"
                                "    print(f'{g}: {statistics.mean(vals):.1f}')\n"
                            )
                        },
                    )
                ],
                input_tokens=200,
                output_tokens=60,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # Step 4: calculate gain percentage
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        id="c4",
                        name="calculate",
                        arguments={"expression": "round((172.0 - 151.0) / 151.0 * 100, 2)"},
                    )
                ],
                input_tokens=260,
                output_tokens=25,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # Step 5: write_file report
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        id="c5",
                        name="write_file",
                        arguments={
                            "path": "report.md",
                            "content": "# Summary\n- baseline: 151.0\n- coated: 172.0 (+13.91%)\n",
                        },
                    )
                ],
                input_tokens=300,
                output_tokens=45,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # Step 6: Final answer
            ModelResponse(
                content="Analysis complete. Coated samples averaged 172.0 vs baseline 151.0 (+13.91%). Saved to report.md.",
                input_tokens=340,
                output_tokens=30,
                finish_reason=FinishReason.STOP,
            ),
        ]
    )

    registry = create_builtin_registry(
        tmp_path,
        sandbox_config=SandboxConfig(mode=SandboxMode.AUTO),
    )
    agent = Agent(
        model=scripted,
        registry=registry,
        config=AgentConfig(workspace=tmp_path, max_steps=10),
    )

    result = await agent.run("Analyze data.csv and write report.md")

    assert result.status == RunStatus.COMPLETED
    assert result.steps == 6
    assert result.tool_calls_count == 5
    assert result.usage.input_tokens == 1340
    assert result.usage.output_tokens == 200
    assert "13.91%" in (result.output or "")
    assert (tmp_path / "report.md").exists()

    # Verify tool outputs actually flowed into subsequent model calls
    tool_messages = [m for m in result.messages if m.role == "tool"]
    assert len(tool_messages) == 5
    assert "data.csv" in (tool_messages[0].content or "")
    assert "150.0" in (tool_messages[1].content or "")
    assert "baseline: 151.0" in (tool_messages[2].content or "")
    assert "coated: 172.0" in (tool_messages[2].content or "")
    assert "13.91" in (tool_messages[3].content or "")
    assert "Wrote" in (tool_messages[4].content or "")


async def test_agent_feeds_validation_errors_back_to_model(tmp_path: Path) -> None:
    scripted = ScriptedModelAdapter(
        [
            # Model passes invalid arguments
            ModelResponse(
                tool_calls=[ToolCall(id="bad_1", name="calculate", arguments={"expression": ""})],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # Model corrects itself on step 2
            ModelResponse(
                tool_calls=[ToolCall(id="ok_2", name="calculate", arguments={"expression": "6 * 7"})],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(content="The answer is 42.", finish_reason=FinishReason.STOP),
        ]
    )

    registry = create_builtin_registry(tmp_path, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    agent = Agent(model=scripted, registry=registry, config=AgentConfig(workspace=tmp_path, max_steps=5))

    result = await agent.run("Compute 6 * 7")
    assert result.status == RunStatus.COMPLETED
    assert result.output == "The answer is 42."

    tool_msgs = [m for m in result.messages if m.role == "tool"]
    assert "[Error]" in (tool_msgs[0].content or "")
    assert tool_msgs[1].content == "42"


async def test_agent_raises_max_steps_exceeded(tmp_path: Path) -> None:
    loop_resp = ModelResponse(
        tool_calls=[ToolCall(id="c_loop", name="list_files", arguments={})],
        finish_reason=FinishReason.TOOL_CALLS,
    )
    scripted = ScriptedModelAdapter([loop_resp, loop_resp])

    registry = create_builtin_registry(tmp_path, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    agent = Agent(model=scripted, registry=registry, config=AgentConfig(workspace=tmp_path, max_steps=2))

    with pytest.raises(MaxStepsExceeded) as exc_info:
        await agent.run("Infinite loop test")
    assert exc_info.value.max_steps == 2


async def test_reserved_extension_hooks_protocol_compatibility(tmp_path: Path) -> None:
    """Verify Phase 2/3 Protocol seams work cleanly without implementing Phases 2/3."""
    events: list[str] = []

    class DummyTraceSink:
        def on_run_start(self, run_id: str, task: str, metadata: dict[str, Any] | None = None) -> None:
            events.append("run_start")

        def on_step_start(self, run_id: str, step: int) -> None:
            events.append(f"step_{step}")

        def on_model_response(
            self, run_id: str, step: int, messages: list[Message], tools: list[dict[str, Any]], response: ModelResponse
        ) -> None:
            events.append("model_response")

        def on_tool_call(self, run_id: str, step: int, call: ToolCall) -> None:
            events.append(f"tool_call:{call.name}")

        def on_tool_result(self, run_id: str, step: int, call: ToolCall, result: Any) -> None:
            events.append(f"tool_result:{call.name}")

        def on_error(self, run_id: str, step: int, error: Exception) -> None:
            events.append("error")

        def on_run_end(self, run_id: str, result: Any) -> None:
            events.append("run_end")

    class DummyContextManager:
        async def prepare_messages(self, messages: list[Message], tools: list[dict[str, Any]]) -> list[Message]:
            events.append("prepare_messages")
            return list(messages)

        def truncate_tool_result(self, tool_name: str, output: str) -> str:
            events.append(f"truncate:{tool_name}")
            return output

    sink = DummyTraceSink()
    ctx = DummyContextManager()
    assert isinstance(sink, TraceSink)
    assert isinstance(ctx, ContextManager)

    scripted = ScriptedModelAdapter(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="t1", name="calculate", arguments={"expression": "2+2"})],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(content="4", finish_reason=FinishReason.STOP),
        ]
    )

    registry = create_builtin_registry(tmp_path, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    agent = Agent(
        model=scripted,
        registry=registry,
        config=AgentConfig(workspace=tmp_path),
        trace_sink=sink,
        context_manager=ctx,
    )

    result = await agent.run("2+2?")
    assert result.output == "4"
    assert events == [
        "run_start",
        "step_1",
        "prepare_messages",
        "model_response",
        "tool_call:calculate",
        "truncate:calculate",
        "tool_result:calculate",
        "step_2",
        "prepare_messages",
        "model_response",
        "run_end",
    ]
