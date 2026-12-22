"""Structured Trace event models for MiniHarness (Phase 2).

All observable Agent lifecycle events (run start/end, step start, model
generation, tool call/execution, reserved context modification events, and
errors) are represented as Pydantic models and persisted as JSON Lines.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp with millisecond precision."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class EventType(StrEnum):
    """Canonical structured event names recorded in JSONL traces."""

    RUN_START = "run.start"
    STEP_START = "step.start"
    MODEL_GENERATE = "model.generate"
    TOOL_CALL = "tool.call"
    TOOL_EXECUTE = "tool.execute"
    # Reserved event type for Phase 3 (Context Engineering); no compaction in Phase 2.
    CONTEXT_MODIFY = "context.modify"
    RECOVERY = "recovery"
    ERROR = "error"
    RUN_END = "run.end"


class TraceEvent(BaseModel):
    """Single structured trace record serialized as one JSONL line."""

    run_id: str
    step: int = 0
    event: EventType
    timestamp: str = Field(default_factory=utc_now_iso)

    # Common status & latency fields
    status: str | None = None
    duration_ms: float | None = None

    # Token usage fields (present on model.generate and run.end)
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    total_tokens: int | None = None

    # Model event fields
    model: str | None = None
    finish_reason: str | None = None
    messages: list[dict[str, Any]] | None = None
    tools: list[dict[str, Any]] | None = None
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None

    # Tool event fields
    call_id: str | None = None
    tool: str | None = None
    arguments: dict[str, Any] | None = None
    result: str | None = None

    # Error fields
    error_type: str | None = None
    error: str | None = None

    # Run-level & extensible metadata
    task: str | None = None
    output: str | None = None
    total_steps: int | None = None
    tool_calls_count: int | None = None
    metadata: dict[str, Any] | None = None

    def to_jsonl(self) -> str:
        """Serialize as compact JSON omitting unset None fields."""
        return self.model_dump_json(exclude_none=True)


class TraceSummary(BaseModel):
    """Aggregated summary computed from a sequence of ``TraceEvent`` records."""

    run_id: str
    task: str = ""
    status: str = "unknown"
    steps: int = 0
    model_calls: int = 0
    tool_calls: int = 0
    failed_tool_calls: int = 0
    invalid_tool_calls: int = 0
    errors: int = 0
    recovery_attempts: int = 0
    recoveries_succeeded: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    wall_time_ms: float = 0.0
    started_at: str | None = None
    ended_at: str | None = None
    final_output: str | None = None
