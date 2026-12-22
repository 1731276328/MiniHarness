"""Runtime state and execution result models (Phase 1).

This module defines the minimal run state returned by ``Agent.run``.
Phase 5 will extend state management with step-level checkpointing and
idempotent crash recovery via ``StateCheckpointStore``.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from harness.messages import Message, TokenUsage


class RunStatus(StrEnum):
    """Lifecycle status of an Agent run."""

    RUNNING = "running"
    COMPLETED = "completed"
    MAX_STEPS_EXCEEDED = "max_steps_exceeded"
    FAILED = "failed"


class RunResult(BaseModel):
    """Structured outcome of a single Agent execution."""

    run_id: str
    task: str
    status: RunStatus
    output: str | None = None
    steps: int = 0
    tool_calls_count: int = 0
    usage: TokenUsage = Field(default_factory=TokenUsage)
    messages: list[Message] = Field(default_factory=list)
