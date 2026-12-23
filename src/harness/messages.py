"""Unified message, tool-call, token-usage, and model-response models."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Role(StrEnum):
    """Standard message roles in the Agent Loop."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class FinishReason(StrEnum):
    """Normalized model termination reasons across LLM providers."""

    STOP = "stop"
    TOOL_CALLS = "tool_calls"
    LENGTH = "length"
    CONTENT_FILTER = "content_filter"
    UNKNOWN = "unknown"


class ToolCall(BaseModel):
    """Structured tool invocation emitted by the LLM."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Populated if the provider returned unparseable JSON arguments so the
    # registry can report a structured validation error back to the model.
    parse_error: str | None = Field(default=None, exclude=True)


class TokenUsage(BaseModel):
    """Token consumption metrics for a model call or full run."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, other: TokenUsage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        if other.cached_tokens is not None:
            self.cached_tokens = (self.cached_tokens or 0) + other.cached_tokens


class Message(BaseModel):
    """Unified conversation message independent of any vendor SDK."""

    role: Role
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    # Passive extension metadata (e.g., for Phase 3 non-compressible tags);
    # not sent to LLM providers.
    metadata: dict[str, Any] = Field(default_factory=dict, exclude=True)

    @classmethod
    def system(cls, content: str) -> Message:
        return cls(role=Role.SYSTEM, content=content)

    @classmethod
    def user(cls, content: str) -> Message:
        return cls(role=Role.USER, content=content)

    @classmethod
    def assistant(
        cls,
        content: str | None = None,
        tool_calls: list[ToolCall] | None = None,
    ) -> Message:
        return cls(
            role=Role.ASSISTANT,
            content=content,
            tool_calls=list(tool_calls or []),
        )

    @classmethod
    def tool(
        cls,
        tool_call_id: str,
        content: str,
        name: str | None = None,
    ) -> Message:
        return cls(
            role=Role.TOOL,
            content=content,
            tool_call_id=tool_call_id,
            name=name,
        )


class ModelResponse(BaseModel):
    """Normalized LLM response returned by all model adapters."""

    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int | None = None
    usage_estimated: bool = False
    finish_reason: FinishReason = FinishReason.STOP
    raw_finish_reason: str | None = None
    model: str | None = None
    latency_ms: float | None = None

    @property
    def usage(self) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cached_tokens=self.cached_tokens,
        )

    def to_message(self) -> Message:
        """Convert this model response into an assistant Message."""
        return Message.assistant(content=self.content, tool_calls=self.tool_calls)
