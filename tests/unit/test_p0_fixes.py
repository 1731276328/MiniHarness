"""Regression tests for P0 Harness bug fixes: H-01, H-02, H-03, H-04."""

from __future__ import annotations

import json
import platform
from pathlib import Path
from typing import Any

import httpx
import pytest

from harness.agent import Agent
from harness.config import AgentConfig, ModelConfig, SandboxConfig, SandboxMode
from harness.exceptions import BudgetExceededError, SandboxUnavailableError
from harness.messages import FinishReason, Message, ModelResponse, ToolCall
from harness.models.adapter import OpenAICompatibleAdapter
from harness.models.base import BaseModelAdapter
from harness.runtime import (
    DefaultErrorRecoveryPolicy,
    ExecutionLoopDetector,
    RunBudgetGuard,
    SQLiteCheckpointStore,
)
from harness.state import RunStatus
from harness.tools import (
    DockerSandbox,
    MacOSSandbox,
    RestrictedSubprocessSandbox,
    SandboxSecurityLevel,
    create_builtin_registry,
    create_sandbox,
    probe_macos_sandbox,
)
from harness.tracing import JSONLTraceRecorder, load_trace, summarize_trace


class _BudgetAwareMockModel(BaseModelAdapter):
    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = list(responses)
        self.recorded_max_tokens: list[int | None] = []
        self.call_count = 0

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> ModelResponse:
        self.call_count += 1
        self.recorded_max_tokens.append(max_tokens)
        return self._responses.pop(0)


# ---------------------------------------------------------------------------
# H-01: Tool execution failures MUST return ToolResult(ok=False)
# ---------------------------------------------------------------------------


async def test_h01_execution_tools_report_nonzero_timeout_and_sandbox_denial(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    # Use real macOS Seatbelt on Darwin, else authorized subprocess
    sb_cfg = (
        SandboxConfig(mode=SandboxMode.MACOS_SANDBOX)
        if platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").is_file()
        else SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True)
    )
    registry = create_builtin_registry(ws, sandbox_config=sb_cfg)

    # 1. Normal exit (exit_code == 0) -> ok=True
    ok_py = await registry.execute(ToolCall(id="py0", name="run_python", arguments={"code": "print(123)"}))
    assert ok_py.ok is True
    assert ok_py.metadata["exit_code"] == 0
    assert ok_py.metadata["failure_kind"] is None

    # 2. Non-zero exit in run_python -> ok=False, failure_kind='nonzero_exit'
    err_py = await registry.execute(
        ToolCall(id="py1", name="run_python", arguments={"code": "import sys; sys.exit(2)"})
    )
    assert err_py.ok is False
    assert err_py.error is not None
    assert err_py.metadata["exit_code"] == 2
    assert err_py.metadata["failure_kind"] == "nonzero_exit"

    # 3. Non-zero exit in run_shell -> ok=False, failure_kind='nonzero_exit'
    err_sh = await registry.execute(
        ToolCall(id="sh1", name="run_shell", arguments={"command": "exit 7"})
    )
    assert err_sh.ok is False
    assert err_sh.metadata["exit_code"] == 7
    assert err_sh.metadata["failure_kind"] == "nonzero_exit"

    # 4. Timeout -> ok=False, failure_kind='timeout'
    to_py = await registry.execute(
        ToolCall(id="py2", name="run_python", arguments={"code": "import time; time.sleep(5)", "timeout": 1})
    )
    assert to_py.ok is False
    assert to_py.metadata["timed_out"] is True
    assert to_py.metadata["failure_kind"] == "timeout"

    # 5. Sandbox denial under macOS Seatbelt -> ok=False, failure_kind='sandbox_denied'
    if sb_cfg.mode == SandboxMode.MACOS_SANDBOX:
        outside_path = tmp_path / "blocked_out.txt"
        denied = await registry.execute(
            ToolCall(
                id="py3",
                name="run_python",
                arguments={"code": f"open({str(outside_path)!r}, 'w').write('x')"},
            )
        )
        assert denied.ok is False
        assert denied.metadata["sandbox_denied"] is True
        assert denied.metadata["failure_kind"] == "sandbox_denied"
        assert not outside_path.exists()


async def test_h01_failures_propagate_to_trace_loop_detector_and_recovery(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    recorder = JSONLTraceRecorder(output_dir=tmp_path / "traces")
    detector = ExecutionLoopDetector(failed_repeat_threshold=2)
    policy = DefaultErrorRecoveryPolicy()

    registry = create_builtin_registry(
        ws,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )

    model = _BudgetAwareMockModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="f1", name="run_python", arguments={"code": "1/0"})],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                tool_calls=[ToolCall(id="f2", name="run_python", arguments={"code": "1/0"})],
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(content="Stopped after loop hint.", finish_reason=FinishReason.STOP),
        ]
    )
    agent = Agent(
        model=model,
        registry=registry,
        config=AgentConfig(workspace=ws, max_steps=6),
        trace_sink=recorder,
        loop_detector=detector,
        recovery_policy=policy,
    )

    res = await agent.run("Test failing python", run_id="h01_trace")
    assert res.status == RunStatus.COMPLETED

    # Trace accurately counted both tool calls as failed (NOT success!)
    summary = summarize_trace(load_trace(recorder.trace_path_for("h01_trace")))
    assert summary.tool_calls == 2
    assert summary.failed_tool_calls == 2

    # Loop detector intervened on repeated failing run_python!
    assert detector.intervention_count >= 1
    assert any("Repeated Failed Plan" in (m.content or "") for m in res.messages)


# ---------------------------------------------------------------------------
# H-02: Pre-request estimation, dynamic max_tokens cap, and post-response check
# ---------------------------------------------------------------------------


async def test_h02_post_response_budget_blocks_final_completion_and_saves_checkpoint(tmp_path: Path) -> None:
    """Even when the final model response has finish_reason=STOP and no tool calls,
    exceeding max_tokens MUST raise BudgetExceededError and persist BUDGET_EXCEEDED (NEVER COMPLETED)."""
    ckpt = SQLiteCheckpointStore(tmp_path / "ckpt.db")
    recorder = JSONLTraceRecorder(output_dir=tmp_path / "traces")

    model = _BudgetAwareMockModel(
        [
            # Pre-request estimate (~1120 tokens incl. 7 tool schemas) fits under max_tokens=1500,
            # but actual provider response consumes 1200 + 400 = 1600 > 1500!
            ModelResponse(
                content="Final answer that went over budget.",
                input_tokens=1200,
                output_tokens=400,
                finish_reason=FinishReason.STOP,
            )
        ]
    )
    registry = create_builtin_registry(
        tmp_path,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )
    guard = RunBudgetGuard(max_tokens=1500)
    agent = Agent(
        model=model,
        registry=registry,
        config=AgentConfig(workspace=tmp_path, system_prompt="Short."),
        trace_sink=recorder,
        checkpoint_store=ckpt,
        budget_guard=guard,
    )

    with pytest.raises(BudgetExceededError, match="after model response"):
        await agent.run("Say hi", run_id="h02_final_over")

    # Pre-request passed a positive dynamic max_tokens cap to the model
    assert model.call_count == 1
    assert model.recorded_max_tokens[0] is not None
    assert 0 < model.recorded_max_tokens[0] < 1500

    # Checkpoint and Trace MUST record BUDGET_EXCEEDED (never COMPLETED)
    state = ckpt.load_state("h02_final_over")
    assert state is not None
    assert state.status == RunStatus.BUDGET_EXCEEDED.value
    assert state.total_tokens == 1600

    trace_summary = summarize_trace(load_trace(recorder.trace_path_for("h02_final_over")))
    assert trace_summary.status == RunStatus.BUDGET_EXCEEDED.value
    ckpt.close()


async def test_h02_pre_request_blocks_when_estimated_input_exceeds_budget_and_caps_adapter_max_tokens(
    tmp_path: Path,
) -> None:
    # 1. Pre-request rejects call BEFORE invoking model when prompt alone exceeds max_tokens
    model = _BudgetAwareMockModel([ModelResponse(content="Never called")])
    registry = create_builtin_registry(
        tmp_path,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )
    agent = Agent(
        model=model,
        registry=registry,
        config=AgentConfig(workspace=tmp_path),
        budget_guard=RunBudgetGuard(max_tokens=20),
    )
    with pytest.raises(BudgetExceededError, match="Projected request exceeds token budget"):
        await agent.run("A" * 400)
    assert model.call_count == 0

    # 2. Adapter forwards dynamic max_tokens cap (respecting min(config.max_tokens, cap))
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OpenAICompatibleAdapter(
        ModelConfig(api_key="k", base_url="https://mock.local/v1", model="m", max_tokens=1000),
        http_client=client,
    )
    await adapter.generate([Message.user("hi")], max_tokens=128)
    await client.aclose()
    assert captured["max_tokens"] == 128


# ---------------------------------------------------------------------------
# H-03: Model finish_reason state handling (length, content_filter, unknown, tool_calls, stop)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("finish_reason", "tool_calls", "expected_status"),
    [
        (FinishReason.LENGTH, [], RunStatus.INCOMPLETE_LENGTH),
        # Truncated tool call MUST NOT execute and MUST NOT be COMPLETED
        (
            FinishReason.LENGTH,
            [ToolCall(id="trunc_1", name="write_file", arguments={"path": "bad.txt", "content": "x"})],
            RunStatus.INCOMPLETE_LENGTH,
        ),
        (FinishReason.CONTENT_FILTER, [], RunStatus.CONTENT_FILTERED),
        (FinishReason.UNKNOWN, [], RunStatus.ABNORMAL_FINISH),
        (FinishReason.TOOL_CALLS, [], RunStatus.ABNORMAL_FINISH),
        (FinishReason.STOP, [], RunStatus.COMPLETED),
    ],
)
async def test_h03_finish_reason_handling_never_falsely_completes(
    tmp_path: Path,
    finish_reason: FinishReason,
    tool_calls: list[ToolCall],
    expected_status: RunStatus,
) -> None:
    ckpt = SQLiteCheckpointStore(tmp_path / f"ckpt_{finish_reason.value}_{len(tool_calls)}.db")
    model = _BudgetAwareMockModel(
        [
            ModelResponse(
                content="Partial or final text",
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                input_tokens=40,
                output_tokens=20,
            )
        ]
    )
    registry = create_builtin_registry(
        tmp_path,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )
    agent = Agent(
        model=model,
        registry=registry,
        config=AgentConfig(workspace=tmp_path),
        checkpoint_store=ckpt,
    )

    res = await agent.run("Test finish reason", run_id="h03_run")
    assert res.status == expected_status
    assert res.finish_reason == finish_reason
    # Ensure truncated tool call was NOT executed
    assert not (tmp_path / "bad.txt").exists()

    saved = ckpt.load_state("h03_run")
    assert saved is not None
    assert saved.status == expected_status.value
    ckpt.close()


async def test_h03_adapter_preserves_length_and_raw_finish_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {
                            "role": "assistant",
                            "content": "cut off...",
                            "tool_calls": [
                                {"id": "tc1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":'}}
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 100},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OpenAICompatibleAdapter(
        ModelConfig(api_key="k", base_url="https://mock.local/v1", model="m"),
        http_client=client,
    )
    resp = await adapter.generate([Message.user("hi")])
    await client.aclose()

    assert resp.finish_reason == FinishReason.LENGTH
    assert resp.raw_finish_reason == "length"


# ---------------------------------------------------------------------------
# H-04: Sandbox security levels, real probing, no silent downgrade, hardened Seatbelt & Docker
# ---------------------------------------------------------------------------


def test_h04_security_levels_and_no_silent_downgrade(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert DockerSandbox(SandboxConfig()).security_level == SandboxSecurityLevel.STRONG_CONTAINER
    assert MacOSSandbox().security_level == SandboxSecurityLevel.OS_SANDBOX
    assert RestrictedSubprocessSandbox().security_level == SandboxSecurityLevel.UNISOLATED_LOCAL

    # Subprocess mode without explicit allow_unsafe_fallback=True MUST fail closed
    with pytest.raises(SandboxUnavailableError, match="allow_unsafe_fallback=True"):
        create_sandbox(SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=False))

    # AUTO mode when both Docker and macOS probes fail MUST NOT silently downgrade!
    monkeypatch.setattr("harness.tools.sandbox.probe_docker_sandbox", lambda _img="": (False, "no docker"))
    monkeypatch.setattr("harness.tools.sandbox.probe_macos_sandbox", lambda: (False, "no seatbelt"))

    with pytest.raises(SandboxUnavailableError, match="automatic downgrade"):
        create_sandbox(SandboxConfig(mode=SandboxMode.AUTO, allow_unsafe_fallback=False))

    # Only when explicitly authorized does AUTO fall back (with RuntimeWarning)
    with pytest.warns(RuntimeWarning, match="UNISOLATED_LOCAL"):
        sb = create_sandbox(SandboxConfig(mode=SandboxMode.AUTO, allow_unsafe_fallback=True))
    assert sb.security_level == SandboxSecurityLevel.UNISOLATED_LOCAL

    # Docker command hardening flags present
    docker_argv = DockerSandbox(SandboxConfig())._docker_argv(tmp_path, ["python3", "-I", "-c", "print(1)"])
    assert "--read-only" in docker_argv
    assert "--cap-drop" in docker_argv and "ALL" in docker_argv
    assert "--security-opt" in docker_argv and "no-new-privileges" in docker_argv
    assert "--network" in docker_argv and "none" in docker_argv


@pytest.mark.skipif(
    platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="macOS Seatbelt live test only runs on Darwin",
)
async def test_h04_macos_seatbelt_blocks_home_reads_outside_writes_and_network(tmp_path: Path) -> None:
    ok, reason = probe_macos_sandbox()
    assert ok is True, reason

    ws = tmp_path / "workspace"
    ws.mkdir()
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET_OUTSIDE_WORKSPACE", encoding="utf-8")

    sb = MacOSSandbox()

    # 1. Reading outside workspace (in sibling tmp folder) MUST be blocked!
    read_res = await sb.run_python(
        f"print(open({str(outside_secret)!r}).read())",
        workspace=ws,
        timeout_seconds=10,
    )
    assert read_res.ok is False
    assert read_res.sandbox_denied is True
    assert "TOP_SECRET_OUTSIDE_WORKSPACE" not in read_res.stdout

    # 2. Reading files under user home outside workspace MUST be blocked!
    home_probe_candidates = [Path.home() / ".zshrc", Path.home() / ".bash_profile", Path.home() / ".gitconfig"]
    existing_home_file = next((p for p in home_probe_candidates if p.is_file()), None)
    if existing_home_file is not None:
        home_res = await sb.run_python(
            f"print(open({str(existing_home_file)!r}).read(20))",
            workspace=ws,
            timeout_seconds=10,
        )
        assert home_res.ok is False
        assert home_res.sandbox_denied is True

    # 3. Network connection MUST be blocked!
    net_res = await sb.run_python(
        "import socket; s = socket.socket(); s.settimeout(2); s.connect(('1.1.1.1', 80))",
        workspace=ws,
        timeout_seconds=10,
    )
    assert net_res.ok is False
    assert net_res.sandbox_denied is True

    # 4. Reading & writing INSIDE workspace MUST still succeed!
    ws_res = await sb.run_python(
        "from pathlib import Path; Path('ok.txt').write_text('hello'); print(Path('ok.txt').read_text())",
        workspace=ws,
        timeout_seconds=10,
    )
    assert ws_res.ok is True, f"stderr={ws_res.stderr}"
    assert ws_res.stdout.strip() == "hello"
