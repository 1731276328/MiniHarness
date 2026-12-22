"""Tests for unified message, tool-call, token-usage, and response models."""

from harness.messages import FinishReason, Message, ModelResponse, Role, TokenUsage, ToolCall


def test_message_factories() -> None:
    sys_msg = Message.system("Be concise.")
    user_msg = Message.user("Hello")
    tc = ToolCall(id="call_1", name="list_files", arguments={"path": "."})
    asst_msg = Message.assistant(content=None, tool_calls=[tc])
    tool_msg = Message.tool(tool_call_id="call_1", content="data.csv", name="list_files")

    assert sys_msg.role == Role.SYSTEM
    assert user_msg.role == Role.USER
    assert asst_msg.role == Role.ASSISTANT
    assert len(asst_msg.tool_calls) == 1
    assert tool_msg.role == Role.TOOL
    assert tool_msg.tool_call_id == "call_1"
    assert tool_msg.name == "list_files"


def test_model_response_to_message_and_usage() -> None:
    tc = ToolCall(id="call_42", name="calculate", arguments={"expression": "1 + 2"})
    resp = ModelResponse(
        content="Let me compute that.",
        tool_calls=[tc],
        input_tokens=120,
        output_tokens=30,
        cached_tokens=80,
        finish_reason=FinishReason.TOOL_CALLS,
    )

    msg = resp.to_message()
    assert msg.role == Role.ASSISTANT
    assert msg.content == "Let me compute that."
    assert msg.tool_calls == [tc]
    assert resp.usage.total_tokens == 150
    assert resp.usage.cached_tokens == 80

    total = TokenUsage()
    total.add(resp.usage)
    total.add(TokenUsage(input_tokens=50, output_tokens=20, cached_tokens=10))
    assert total.input_tokens == 170
    assert total.output_tokens == 50
    assert total.total_tokens == 220
    assert total.cached_tokens == 90
