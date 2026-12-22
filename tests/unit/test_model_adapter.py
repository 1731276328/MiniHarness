"""Tests for OpenAICompatibleAdapter using httpx.MockTransport (offline)."""

from __future__ import annotations

import json

import httpx
import pytest

from harness.config import ModelConfig
from harness.exceptions import ModelAPIError, ModelRateLimitError, ModelTimeoutError
from harness.messages import FinishReason, Message, ToolCall
from harness.models.adapter import OpenAICompatibleAdapter


def _make_config() -> ModelConfig:
    return ModelConfig(
        api_key="test-key",
        base_url="https://mock.llm.local/v1",
        model="mock-gpt",
        temperature=0.0,
    )


async def test_adapter_parses_tool_calls_and_usage() -> None:
    captured_body: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        assert request.url == httpx.URL("https://mock.llm.local/v1/chat/completions")
        assert request.headers["authorization"] == "Bearer test-key"
        captured_body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "mock-gpt",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_abc",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": '{"path": "data.csv"}',
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 210,
                    "completion_tokens": 25,
                    "prompt_tokens_details": {"cached_tokens": 128},
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OpenAICompatibleAdapter(_make_config(), http_client=client)

    messages = [
        Message.system("You are helpful."),
        Message.user("Read data.csv"),
        Message.assistant(tool_calls=[ToolCall(id="call_0", name="list_files", arguments={})]),
        Message.tool("call_0", "data.csv", name="list_files"),
    ]
    tools = [
        {
            "type": "function",
            "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}},
        }
    ]

    resp = await adapter.generate(messages=messages, tools=tools)
    await client.aclose()

    assert captured_body["model"] == "mock-gpt"
    assert len(captured_body["messages"]) == 4
    assert captured_body["messages"][2]["tool_calls"][0]["function"]["name"] == "list_files"
    assert captured_body["messages"][3]["tool_call_id"] == "call_0"
    assert captured_body["tools"] == tools

    assert resp.finish_reason == FinishReason.TOOL_CALLS
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].id == "call_abc"
    assert resp.tool_calls[0].name == "read_file"
    assert resp.tool_calls[0].arguments == {"path": "data.csv"}
    assert resp.tool_calls[0].parse_error is None
    assert resp.input_tokens == 210
    assert resp.output_tokens == 25
    assert resp.cached_tokens == 128


async def test_adapter_handles_malformed_tool_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_bad",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": "{invalid json",
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "prompt_cache_hit_tokens": 4},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OpenAICompatibleAdapter(_make_config(), http_client=client)
    resp = await adapter.generate([Message.user("hi")])
    await client.aclose()

    assert resp.cached_tokens == 4
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].parse_error is not None
    assert "Invalid JSON" in resp.tool_calls[0].parse_error


async def test_adapter_maps_http_errors() -> None:
    def rate_limit_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="Too Many Requests")

    client = httpx.AsyncClient(transport=httpx.MockTransport(rate_limit_handler))
    adapter = OpenAICompatibleAdapter(_make_config(), http_client=client)
    with pytest.raises(ModelRateLimitError):
        await adapter.generate([Message.user("hi")])
    await client.aclose()

    def server_error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal Server Error")

    client2 = httpx.AsyncClient(transport=httpx.MockTransport(server_error_handler))
    adapter2 = OpenAICompatibleAdapter(_make_config(), http_client=client2)
    with pytest.raises(ModelAPIError) as exc_info:
        await adapter2.generate([Message.user("hi")])
    assert exc_info.value.status_code == 500
    await client2.aclose()

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    client3 = httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler))
    adapter3 = OpenAICompatibleAdapter(_make_config(), http_client=client3)
    with pytest.raises(ModelTimeoutError):
        await adapter3.generate([Message.user("hi")])
    await client3.aclose()
