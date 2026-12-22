"""Runtime policies: error classification, tool permissions, and run budget guard (Phase 5)."""

from __future__ import annotations

from enum import StrEnum
from typing import Awaitable, Callable

from pydantic import BaseModel, Field

from harness.exceptions import (
    BudgetExceededError,
    LoopAbortError,
    MaxStepsExceeded,
    ModelAPIError,
    ModelRateLimitError,
    ModelTimeoutError,
    PermissionDeniedError,
    ToolExecutionError,
    ToolNotFoundError,
    ToolValidationError,
    WorkspaceSecurityError,
)
from harness.messages import TokenUsage, ToolCall


class ErrorCategory(StrEnum):
    """Eight explicit error classes defined in ``project.md`` Section 8.1."""

    API_TIMEOUT = "api_timeout"
    API_RATE_LIMIT = "api_rate_limit"
    INVALID_JSON_ARGS = "invalid_json_args"
    TOOL_NOT_FOUND = "tool_not_found"
    TOOL_EXECUTION_FAILED = "tool_execution_failed"
    REPEATED_TOOL_LOOP = "repeated_tool_loop"
    BUDGET_EXHAUSTED = "budget_exhausted"
    PERMISSION_DENIED = "permission_denied"
    UNKNOWN = "unknown"


class RecoveryAction(StrEnum):
    """Action decided by ``ErrorRecoveryPolicy``."""

    RETRY_BACKOFF = "retry_backoff"
    FEEDBACK_TO_MODEL = "feedback_to_model"
    REFRESH_TOOLS_AND_FEEDBACK = "refresh_tools_and_feedback"
    REPLAN = "replan"
    SAVE_AND_TERMINATE = "save_and_terminate"
    DENY_OR_REQUEST_APPROVAL = "deny_or_request_approval"
    FAIL = "fail"


def classify_error(error: Exception) -> ErrorCategory:
    """Classify a raised exception into one of the canonical Phase 5 error categories."""
    if isinstance(error, ModelTimeoutError):
        return ErrorCategory.API_TIMEOUT
    if isinstance(error, ModelRateLimitError):
        return ErrorCategory.API_RATE_LIMIT
    if isinstance(error, ToolValidationError):
        return ErrorCategory.INVALID_JSON_ARGS
    if isinstance(error, ToolNotFoundError):
        return ErrorCategory.TOOL_NOT_FOUND
    if isinstance(error, ToolExecutionError):
        return ErrorCategory.TOOL_EXECUTION_FAILED
    if isinstance(error, LoopAbortError):
        return ErrorCategory.REPEATED_TOOL_LOOP
    if isinstance(error, (BudgetExceededError, MaxStepsExceeded)):
        return ErrorCategory.BUDGET_EXHAUSTED
    if isinstance(error, (WorkspaceSecurityError, PermissionDeniedError)):
        return ErrorCategory.PERMISSION_DENIED
    if isinstance(error, ModelAPIError) and error.status_code is not None:
        if error.status_code == 429:
            return ErrorCategory.API_RATE_LIMIT
        if error.status_code in (408, 502, 503, 504):
            return ErrorCategory.API_TIMEOUT
    return ErrorCategory.UNKNOWN


class PermissionDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class ToolPermissionPolicy:
    """Controls tool authorization (allow / deny / interactive or callback approval)."""

    def __init__(
        self,
        *,
        denied_tools: set[str] | None = None,
        approval_required_tools: set[str] | None = None,
        approval_handler: Callable[[ToolCall], Awaitable[bool] | bool] | None = None,
    ) -> None:
        self.denied_tools = set(denied_tools or set())
        self.approval_required_tools = set(approval_required_tools or set())
        self.approval_handler = approval_handler

    def check(self, call: ToolCall) -> PermissionDecision:
        if call.name in self.denied_tools:
            return PermissionDecision.DENY
        if call.name in self.approval_required_tools:
            return PermissionDecision.REQUIRE_APPROVAL
        return PermissionDecision.ALLOW

    async def authorize(self, call: ToolCall) -> tuple[bool, str]:
        """Authorize a tool call, invoking ``approval_handler`` if approval is required."""
        decision = self.check(call)
        if decision == PermissionDecision.ALLOW:
            return True, "Allowed by policy."
        if decision == PermissionDecision.DENY:
            return False, f"Permission denied: tool '{call.name}' is blocked by security policy."

        if self.approval_handler is None:
            return (
                False,
                f"Authorization required: tool '{call.name}' requires explicit approval, "
                "but no approval handler is configured.",
            )

        approved = self.approval_handler(call)
        if hasattr(approved, "__await__"):
            approved = await approved  # type: ignore[misc]
        if approved:
            return True, f"Approved by authorization handler for tool '{call.name}'."
        return False, f"Authorization denied by user/policy for tool '{call.name}'."


class RunBudgetGuard(BaseModel):
    """Per-run token and cost cap guard with pre-request planning and post-response enforcement (H-02)."""

    max_tokens: int | None = Field(default=None, gt=0)
    max_cost: float | None = Field(default=None, gt=0.0)
    input_price_per_million: float = Field(default=0.0, ge=0.0)
    output_price_per_million: float = Field(default=0.0, ge=0.0)
    min_output_tokens: int = Field(default=1, ge=1)

    def estimate_cost(self, usage: TokenUsage) -> float:
        return round(
            (usage.input_tokens / 1_000_000.0) * self.input_price_per_million
            + (usage.output_tokens / 1_000_000.0) * self.output_price_per_million,
            6,
        )

    def remaining_tokens(self, usage: TokenUsage) -> int | None:
        if self.max_tokens is None:
            return None
        return max(0, self.max_tokens - usage.total_tokens)

    def remaining_cost(self, usage: TokenUsage) -> float | None:
        if self.max_cost is None:
            return None
        return max(0.0, round(self.max_cost - self.estimate_cost(usage), 6))

    def check(self, usage: TokenUsage) -> None:
        """Pre-request check: raise ``BudgetExceededError`` if no budget remains for another call."""
        if self.max_tokens is not None and usage.total_tokens >= self.max_tokens:
            raise BudgetExceededError(
                f"Run token budget exhausted ({usage.total_tokens} >= {self.max_tokens})."
            )
        if self.max_cost is not None:
            cost = self.estimate_cost(usage)
            if cost >= self.max_cost:
                raise BudgetExceededError(
                    f"Run cost budget exhausted ({cost:.4f} >= {self.max_cost:.4f})."
                )

    def plan_request(
        self,
        usage: TokenUsage,
        *,
        estimated_input_tokens: int,
    ) -> int | None:
        """Pre-request estimation: validate projected input fits budget and compute max output token cap."""
        self.check(usage)
        caps: list[int] = []

        if self.max_tokens is not None:
            remaining_after_input = self.max_tokens - (usage.total_tokens + max(0, estimated_input_tokens))
            if remaining_after_input < self.min_output_tokens:
                raise BudgetExceededError(
                    f"Projected request exceeds token budget: used={usage.total_tokens}, "
                    f"estimated_input={estimated_input_tokens}, max_tokens={self.max_tokens}."
                )
            caps.append(remaining_after_input)

        if self.max_cost is not None:
            current_cost = self.estimate_cost(usage)
            est_in_cost = (max(0, estimated_input_tokens) / 1_000_000.0) * self.input_price_per_million
            remaining_cost_after_in = self.max_cost - (current_cost + est_in_cost)
            if remaining_cost_after_in <= 0.0:
                raise BudgetExceededError(
                    f"Projected request exceeds cost budget: used={current_cost:.4f}, "
                    f"estimated_input_cost={est_in_cost:.4f}, max_cost={self.max_cost:.4f}."
                )
            if self.output_price_per_million > 0.0:
                max_out_by_cost = int((remaining_cost_after_in / self.output_price_per_million) * 1_000_000.0)
                if max_out_by_cost < self.min_output_tokens:
                    raise BudgetExceededError(
                        f"Remaining cost budget ({remaining_cost_after_in:.6f}) cannot cover "
                        f"min_output_tokens={self.min_output_tokens}."
                    )
                caps.append(max_out_by_cost)

        return min(caps) if caps else None

    def check_post_response(self, usage: TokenUsage) -> None:
        """Post-response check: raise ``BudgetExceededError`` if actual cumulative spend exceeded limits."""
        if self.max_tokens is not None and usage.total_tokens > self.max_tokens:
            raise BudgetExceededError(
                f"Run token budget exceeded after model response ({usage.total_tokens} > {self.max_tokens})."
            )
        if self.max_cost is not None:
            cost = self.estimate_cost(usage)
            if cost > self.max_cost:
                raise BudgetExceededError(
                    f"Run cost budget exceeded after model response ({cost:.4f} > {self.max_cost:.4f})."
                )
