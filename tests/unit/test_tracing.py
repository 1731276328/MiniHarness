"""Tests for Phase 2 Trace system: events, redaction, JSONL recorder, and viewers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.agent import Agent
from harness.config import AgentConfig, SandboxConfig, SandboxMode
from harness.exceptions import ModelTimeoutError
from harness.interfaces import TraceSink
from harness.messages import FinishReason, Message, ModelResponse, ToolCall
from harness.models.base import BaseModelAdapter
from harness.tools import create_builtin_registry
from harness.tracing import (
    EventType,
    JSONLTraceRecorder,
    TraceRedactor,
    export_html,
    load_trace,
    render_html,
    render_terminal,
    summarize_trace,
)


class _ScriptedModel(BaseModelAdapter):
    def __init__(self, responses: list[ModelResponse | Exception]) -> None:
        self._responses = list(responses)

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def test_trace_redactor_masks_secrets_and_pii_but_keeps_token_metrics() -> None:
    redactor = TraceRedactor(extra_secret_values=["my-custom-secret-999"])

    payload = {
        "api_key": "should-be-hidden",
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "input_tokens": 3820,
        "output_tokens": 128,
        "message": (
            "Key sk-proj1234567890abcdef and my-custom-secret-999 "
            "for alice@example.com phone 13812345678 or 555-234-5678"
        ),
    }

    redacted = redactor.redact_value(payload)
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["input_tokens"] == 3820
    assert redacted["output_tokens"] == 128
    assert "sk-proj" not in redacted["message"]
    assert "my-custom-secret-999" not in redacted["message"]
    assert "alice@example.com" not in redacted["message"]
    assert "13812345678" not in redacted["message"]
    assert "555-234-5678" not in redacted["message"]
    assert "[REDACTED:API_KEY]" in redacted["message"]
    assert "[REDACTED:EMAIL]" in redacted["message"]
    assert "[REDACTED:PHONE]" in redacted["message"]


async def test_jsonl_recorder_captures_full_run_and_renders_viewers(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "data.csv").write_text("x,y\n1,2\n", encoding="utf-8")

    trace_dir = tmp_path / "traces"
    recorder = JSONLTraceRecorder(output_dir=trace_dir)
    assert isinstance(recorder, TraceSink)

    model = _ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "data.csv"})],
                input_tokens=300,
                output_tokens=25,
                cached_tokens=100,
                model="test-model",
                latency_ms=42.5,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # Deliberately invalid call to check invalid_tool_calls tracking
            ModelResponse(
                tool_calls=[ToolCall(id="c2", name="unknown_tool", arguments={})],
                input_tokens=350,
                output_tokens=15,
                model="test-model",
                latency_ms=30.0,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                content="Read data.csv with user contact bob@example.com and key sk-abcdef1234567890.",
                input_tokens=400,
                output_tokens=40,
                model="test-model",
                latency_ms=55.0,
                finish_reason=FinishReason.STOP,
            ),
        ]
    )

    registry = create_builtin_registry(ws, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    agent = Agent(
        model=model,
        registry=registry,
        config=AgentConfig(workspace=ws, max_steps=6),
        trace_sink=recorder,
    )

    result = await agent.run("Inspect data.csv", run_id="run_test_001")
    trace_path = recorder.trace_path_for(result.run_id)
    assert trace_path.is_file()

    events = load_trace(trace_path)
    event_types = [e.event for e in events]
    assert event_types[0] == EventType.RUN_START
    assert event_types[-1] == EventType.RUN_END
    assert EventType.MODEL_GENERATE in event_types
    assert EventType.TOOL_CALL in event_types
    assert EventType.TOOL_EXECUTE in event_types

    # Verify redaction applied to persisted file text
    raw_file = trace_path.read_text(encoding="utf-8")
    assert "bob@example.com" not in raw_file
    assert "sk-abcdef1234567890" not in raw_file
    assert "[REDACTED:EMAIL]" in raw_file
    assert "[REDACTED:API_KEY]" in raw_file

    # Verify summary metrics
    summary = summarize_trace(events)
    assert summary.run_id == "run_test_001"
    assert summary.status == "completed"
    assert summary.steps == 3
    assert summary.model_calls == 3
    assert summary.tool_calls == 2
    assert summary.failed_tool_calls == 1
    assert summary.invalid_tool_calls == 1
    assert summary.input_tokens == 1050
    assert summary.output_tokens == 80
    assert summary.cached_tokens == 100
    assert summary.total_tokens == 1130

    # Verify terminal & HTML viewers
    term_text = render_terminal(events, verbose=True)
    assert "Agent Execution Trace" in term_text
    assert "run_test_001" in term_text
    assert "LLM Generate" in term_text
    assert "read_file" in term_text

    html_out = tmp_path / "trace.html"
    export_html(trace_path, html_out)
    html_text = html_out.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in html_text
    assert "run_test_001" in html_text
    assert "read_file" in html_text
    assert render_html(events) == html_text


async def test_jsonl_recorder_records_failed_run_on_model_error(tmp_path: Path) -> None:
    recorder = JSONLTraceRecorder(output_dir=tmp_path / "traces")
    model = _ScriptedModel([ModelTimeoutError("timed out after 60s")])
    registry = create_builtin_registry(tmp_path, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    agent = Agent(
        model=model,
        registry=registry,
        config=AgentConfig(workspace=tmp_path),
        trace_sink=recorder,
    )

    with pytest.raises(ModelTimeoutError):
        await agent.run("Trigger timeout", run_id="run_fail_001")

    events = load_trace(recorder.trace_path_for("run_fail_001"))
    assert events[-2].event == EventType.ERROR
    assert events[-2].error_type == "ModelTimeoutError"
    assert events[-1].event == EventType.RUN_END
    assert events[-1].status == "failed"
    summary = summarize_trace(events)
    assert summary.status == "failed"
    assert summary.errors == 1
