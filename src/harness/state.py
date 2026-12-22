"""Runtime state, checkpointable AgentState, and execution result models (Phases 1 & 5)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from harness.messages import FinishReason, Message, TokenUsage


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class RunStatus(StrEnum):
    """Lifecycle status of an Agent run."""

    RUNNING = "running"
    COMPLETED = "completed"
    INCOMPLETE_LENGTH = "incomplete_length"
    CONTENT_FILTERED = "content_filtered"
    ABNORMAL_FINISH = "abnormal_finish"
    MAX_STEPS_EXCEEDED = "max_steps_exceeded"
    BUDGET_EXCEEDED = "budget_exceeded"
    CONTEXT_OVERFLOW = "context_overflow"
    ABORTED_LOOP = "aborted_loop"
    PAUSED_RECONCILIATION = "paused_reconciliation"
    FAILED = "failed"


class AgentState(BaseModel):
    """Persistable step-level runtime state for checkpointing and crash recovery (Phase 5).

    Matches the schema in ``project.md`` Section 8.3 with additional token usage
    breakdown and timestamp metadata.
    """

    run_id: str
    task: str
    step: int = 0
    messages: list[Message] = Field(default_factory=list)
    completed_actions: list[str] = Field(default_factory=list)
    pending_actions: list[str] = Field(default_factory=list)
    total_tokens: int = 0
    status: str = RunStatus.RUNNING.value

    # Extended tracking fields for accurate resume accounting
    usage: TokenUsage = Field(default_factory=TokenUsage)
    tool_calls_count: int = 0
    output: str | None = None
    finish_reason: FinishReason | None = None
    updated_at: str = Field(default_factory=_utc_now_iso)
    # H-05: Complete runtime component snapshots for lossless checkpoint recovery
    raw_tool_results: dict[str, dict[str, Any]] = Field(default_factory=dict)
    context_state: dict[str, Any] | None = None
    loop_detector_state: dict[str, Any] | None = None
    recovery_state: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RunResult(BaseModel):
    """Structured outcome of a single Agent execution."""

    run_id: str
    task: str
    status: RunStatus
    output: str | None = None
    finish_reason: FinishReason | None = None
    steps: int = 0
    tool_calls_count: int = 0
    usage: TokenUsage = Field(default_factory=TokenUsage)
    messages: list[Message] = Field(default_factory=list)
