"""Offline SSE transport tests: actual incremental reads, not simulated typing."""

import asyncio
import json

import httpx
import pytest

from harness.agent import Agent
from harness.config import AgentConfig, ModelConfig
from harness.exceptions import ModelAPIError
from harness.messages import FinishReason, Message
from harness.models.adapter import OpenAICompatibleAdapter
from harness.runtime.recovery import DefaultErrorRecoveryPolicy
from harness.tools.registry import ToolRegistry


def frame(delta=None, *, finish=None, usage=None):
    return ("data: " + json.dumps({
        "choices": [] if usage is not None else [
            {"index": 0, "delta": delta or {}, "finish_reason": finish}
        ],
        **({"usage": usage} if usage is not None else {}),
    }, ensure_ascii=False) + "\r\n\r\n").encode()


DONE = b"data: [DONE]\r\n\r\n"


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks, *, gate=None, fail=False):
        self.chunks = chunks
        self.gate = gate
        self.fail = fail
        self.closed = False

    async def __aiter__(self):
        for i, chunk in enumerate(self.chunks):
            yield chunk
            if i == 0 and self.gate:
                await self.gate.wait()
        if self.fail:
            raise httpx.ReadTimeout("simulated interruption")

    async def aclose(self):
        self.closed = True


def make_adapter(client):
    return OpenAICompatibleAdapter(
        ModelConfig(api_key="mock-key", base_url="https://mock.invalid/v1", model="mock"),
        http_client=client,
    )


def sse(chunks):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=chunks)


async def test_text_is_delivered_before_completion_and_usage_trailer():
    gate = asyncio.Event()
    first = asyncio.Event()
    seen = []
    first_frame = frame({"content": "你好", "reasoning_content": "not displayed"})
    # First frame contains a split UTF-8 character and spans transport chunks.
    split = first_frame.index("你".encode()) + 1

    class GatedChunks(Chunks):
        async def __aiter__(self):
            yield first_frame[:split]
            yield first_frame[split:]
            await gate.wait()
            yield frame({"content": "，世界"}, finish="stop")
            yield frame(usage={"prompt_tokens": 20, "completion_tokens": 8,
                               "prompt_tokens_details": {"cached_tokens": 4}})
            yield DONE

    stream = GatedChunks([])

    def handler(req):
        body = json.loads(req.content)
        assert body["stream"] is True
        assert body["stream_options"] == {"include_usage": True}
        return sse(stream)

    def on_delta(text):
        seen.append(text)
        first.set()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = make_adapter(client)
        task = asyncio.create_task(adapter.generate_stream([Message.user("hi")], on_delta=on_delta))
        try:
            await asyncio.wait_for(first.wait(), 1)
            assert seen == ["你好"]
            assert not task.done()
            gate.set()
            result = await asyncio.wait_for(task, 1)
        finally:
            gate.set()
            if not task.done():
                task.cancel()
        assert result.content == "你好，世界"
        assert result.finish_reason == FinishReason.STOP
        assert (result.input_tokens, result.output_tokens, result.cached_tokens) == (20, 8, 4)
        assert not result.usage_estimated
        assert stream.closed


async def test_interleaved_tools_assembled_by_index_before_return():
    fragments = [
        frame({"tool_calls": [
            {"index": 0, "id": "call_", "function": {"name": "read_", "arguments": '{"path":"'}},
            {"index": 1, "id": "call_b", "function": {"name": "calculate", "arguments": '{"expression":"1'}},
        ]}),
        frame({"tool_calls": [
            {"index": 1, "function": {"arguments": '+2"}'}},
            {"index": 0, "id": "a", "function": {"name": "file", "arguments": '中文.txt"}'}},
        ]}),
        frame(finish="tool_calls"), DONE,
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse(Chunks(fragments)))) as client:
        seen = []
        result = await make_adapter(client).generate_stream([Message.user("hi")], on_delta=seen.append)
    assert seen == []
    assert result.finish_reason == FinishReason.TOOL_CALLS
    assert [(c.id, c.name, c.arguments) for c in result.tool_calls] == [
        ("call_a", "read_file", {"path": "中文.txt"}),
        ("call_b", "calculate", {"expression": "1+2"}),
    ]
    assert result.usage_estimated and result.input_tokens > 0 and result.output_tokens > 0


async def test_incomplete_stream_rejected_and_bad_tool_json_not_executable():
    incomplete = [frame({"content": "partial"})]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse(Chunks(incomplete)))) as client:
        with pytest.raises(ModelAPIError, match="finish_reason"):
            await make_adapter(client).generate_stream([Message.user("hi")], on_delta=lambda _: None)

    broken_tool = [
        frame({"tool_calls": [{"index": 0, "id": "x", "function":
                               {"name": "calculate", "arguments": '{"expression":'}}]}),
        frame(finish="tool_calls"), DONE,
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse(Chunks(broken_tool)))) as client:
        result = await make_adapter(client).generate_stream([Message.user("hi")], on_delta=lambda _: None)
    assert result.tool_calls[0].parse_error
    assert not (await ToolRegistry().execute(result.tool_calls[0])).ok


async def test_provider_rejects_optional_usage_flag_then_streams():
    requests = []

    def handler(req):
        body = json.loads(req.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(400, json={"error": "stream_options unsupported"})
        return sse(Chunks([frame({"content": "OK"}, finish="stop"), DONE]))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await make_adapter(client).generate_stream([Message.user("hi")], on_delta=lambda _: None)
    assert len(requests) == 2 and requests[1]["stream"] is True
    assert "stream_options" not in requests[1]
    assert result.content == "OK" and result.usage_estimated


async def test_cancel_closes_stream_and_resets_attempt():
    gate = asyncio.Event()
    partial = asyncio.Event()
    events = []
    stream = Chunks([frame({"content": "partial"}), frame(finish="stop")], gate=gate)

    def observer(rid, step, event, payload):
        events.append((event, payload))
        if event == "model.delta":
            partial.set()

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse(stream))) as client:
        agent = Agent(model=make_adapter(client), registry=ToolRegistry(),
                      config=AgentConfig(), model_stream_observer=observer)
        task = asyncio.create_task(agent.run("hello"))
        await asyncio.wait_for(partial.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.closed
        assert [event for event, _ in events] == ["model.start", "model.delta", "model.reset"]
        assert len({p["attempt_id"] for _, p in events}) == 1
        assert not any(m.content == "partial" for m in agent.messages)


async def test_timeout_retry_clears_previous_partial_and_commits_only_success():
    attempts = 0
    events = []

    def handler(_):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return sse(Chunks([frame({"content": "discard me"})], fail=True))
        return sse(Chunks([frame({"content": "final"}, finish="stop"), DONE]))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        agent = Agent(model=make_adapter(client), registry=ToolRegistry(),
                      config=AgentConfig(), recovery_policy=DefaultErrorRecoveryPolicy(base_delay_seconds=0),
                      model_stream_observer=lambda r, s, e, p: events.append((e, p)))
        result = await agent.run("hello")
    assert result.output == "final"
    assert [e for e, _ in events] == ["model.start", "model.delta", "model.reset", "model.start", "model.delta"]
    assert events[0][1]["attempt_id"] != events[3][1]["attempt_id"]
    assert not any(m.content == "discard me" for m in agent.messages)


async def test_fallback_to_json_when_endpoint_explicitly_rejects_streaming():
    requests = []

    def handler(req):
        body = json.loads(req.content)
        requests.append(body)
        if body.get("stream"):
            return httpx.Response(400, json={"error": "streaming not supported"})
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": "fallback"}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        seen = []
        result = await make_adapter(client).generate_stream([Message.user("hi")], on_delta=seen.append)
    assert result.content == "fallback" and result.usage_estimated
    assert seen == []  # no simulated typing
    assert requests[0]["stream"] is True and "stream" not in requests[1]


async def test_agent_waits_for_complete_tool_arguments_before_execution():
    from harness.tools.builtin.calculator import CalculateTool

    gate = asyncio.Event()
    first_chunk = asyncio.Event()
    requests = []
    registry = ToolRegistry()
    registry.register(CalculateTool())

    class GatedTool(Chunks):
        async def __aiter__(self):
            yield frame({"tool_calls": [{"index": 0, "id": "call_x",
                                         "function": {"name": "calculate", "arguments": '{"expression":"1'}}]})
            first_chunk.set()
            await gate.wait()
            yield frame({"tool_calls": [{"index": 0, "function": {"arguments": '+2"}'}}]})
            yield frame(finish="tool_calls")
            yield DONE

    def handler(req):
        requests.append(json.loads(req.content))
        if len(requests) == 1:
            return sse(GatedTool([]))
        return sse(Chunks([frame({"content": "3"}, finish="stop"), DONE]))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        agent = Agent(model=make_adapter(client), registry=registry, config=AgentConfig(),
                      model_stream_observer=lambda *_: None)
        task = asyncio.create_task(agent.run("1+2"))
        try:
            await asyncio.wait_for(first_chunk.wait(), 1)
            assert not task.done()
            assert len(requests) == 1
            assert not any(m.role.value == "tool" for m in agent.messages)
            gate.set()
            result = await asyncio.wait_for(task, 2)
        finally:
            gate.set()
            if not task.done():
                task.cancel()
    assert result.output == "3" and result.tool_calls_count == 1
    assert any(m["role"] == "tool" for m in requests[1]["messages"])


def test_live_redaction_masks_split_and_complete_known_secret():
    from harness.tracing.redactor import TraceRedactor
    redactor = TraceRedactor(extra_secret_values=["s-secret-ends"])
    assert "s-secret" not in redactor.redact_live_text("key: s-secret")
    assert "s-secret" not in redactor.redact_live_text("key: s-secret-ends")
