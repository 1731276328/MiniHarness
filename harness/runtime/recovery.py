"""Error recovery with backoff/pacing and progress-aware Loop Detector (Phase 5)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from harness.exceptions import ModelAPIError, ModelRateLimitError, ModelTimeoutError
from harness.messages import ToolCall
from harness.runtime.policy import ErrorCategory, RecoveryAction, classify_error
from harness.tools.base import ToolResult


class DefaultErrorRecoveryPolicy:
    """Implements ``harness.interfaces.ErrorRecoveryPolicy`` with backoff and rate pacing.

    Distinguishes transient API timeouts, rate limits (429 with adaptive pacing),
    tool validation / missing-tool / execution failures, permission denials, and
    budget exhaustion.
    """

    def __init__(
        self,
        *,
        max_timeout_retries: int = 3,
        max_rate_limit_retries: int = 4,
        base_delay_seconds: float = 0.5,
        rate_limit_base_delay_seconds: float = 1.5,
        max_delay_seconds: float = 20.0,
        sleep_fn: Any = None,
    ) -> None:
        self.max_timeout_retries = max_timeout_retries
        self.max_rate_limit_retries = max_rate_limit_retries
        self.base_delay_seconds = base_delay_seconds
        self.rate_limit_base_delay_seconds = rate_limit_base_delay_seconds
        self.max_delay_seconds = max_delay_seconds
        self._sleep = sleep_fn or asyncio.sleep

        # Adaptive request pacing adjusted automatically when HTTP 429 occurs
        self.min_request_interval_seconds: float = 0.0
        self._last_request_ts: float | None = None
        self._attempt_counts: dict[tuple[int, ErrorCategory], int] = {}
        self.recovery_events: list[dict[str, Any]] = []

    def reset_step_attempts(self, step: int) -> None:
        for key in list(self._attempt_counts.keys()):
            if key[0] == step:
                del self._attempt_counts[key]

    async def pace_before_request(self) -> None:
        """Enforce adaptive pacing interval if a prior rate limit slowed down requests."""
        if self.min_request_interval_seconds > 0.0 and self._last_request_ts is not None:
            elapsed = time.perf_counter() - self._last_request_ts
            remaining = self.min_request_interval_seconds - elapsed
            if remaining > 0.0:
                await self._sleep(remaining)
        self._last_request_ts = time.perf_counter()

    async def decide(self, step: int, error: Exception) -> dict[str, Any]:
        """Classify ``error`` and decide recovery action, backoff delay, and guidance."""
        category = classify_error(error)
        key = (step, category)
        attempt = self._attempt_counts.get(key, 0) + 1
        self._attempt_counts[key] = attempt

        decision: dict[str, Any]
        if category == ErrorCategory.API_TIMEOUT:
            if attempt <= self.max_timeout_retries:
                delay = min(self.max_delay_seconds, self.base_delay_seconds * (2 ** (attempt - 1)))
                decision = {
                    "category": category.value,
                    "action": RecoveryAction.RETRY_BACKOFF.value,
                    "retry": True,
                    "attempt": attempt,
                    "delay_seconds": round(delay, 3),
                    "message": f"Transient API timeout; retrying ({attempt}/{self.max_timeout_retries}) after {delay:.2f}s.",
                }
            else:
                decision = {
                    "category": category.value,
                    "action": RecoveryAction.SAVE_AND_TERMINATE.value,
                    "retry": False,
                    "attempt": attempt,
                    "delay_seconds": 0.0,
                    "message": f"API timeout retries exhausted ({self.max_timeout_retries}).",
                }

        elif category == ErrorCategory.API_RATE_LIMIT:
            if attempt <= self.max_rate_limit_retries:
                delay = min(
                    self.max_delay_seconds,
                    self.rate_limit_base_delay_seconds * (2 ** (attempt - 1)),
                )
                # Dynamically slow down subsequent request frequency
                self.min_request_interval_seconds = min(
                    self.max_delay_seconds,
                    max(self.min_request_interval_seconds * 1.5, self.rate_limit_base_delay_seconds * 0.5),
                )
                decision = {
                    "category": category.value,
                    "action": RecoveryAction.RETRY_BACKOFF.value,
                    "retry": True,
                    "attempt": attempt,
                    "delay_seconds": round(delay, 3),
                    "pacing_interval_seconds": round(self.min_request_interval_seconds, 3),
                    "message": (
                        f"API rate limited (429); backing off {delay:.2f}s and setting pacing "
                        f"interval to {self.min_request_interval_seconds:.2f}s "
                        f"({attempt}/{self.max_rate_limit_retries})."
                    ),
                }
            else:
                decision = {
                    "category": category.value,
                    "action": RecoveryAction.SAVE_AND_TERMINATE.value,
                    "retry": False,
                    "attempt": attempt,
                    "delay_seconds": 0.0,
                    "message": f"API rate-limit retries exhausted ({self.max_rate_limit_retries}).",
                }

        elif category == ErrorCategory.INVALID_JSON_ARGS:
            decision = {
                "category": category.value,
                "action": RecoveryAction.FEEDBACK_TO_MODEL.value,
                "retry": False,
                "message": "Return schema validation details so the model repairs JSON arguments.",
            }
        elif category == ErrorCategory.TOOL_NOT_FOUND:
            decision = {
                "category": category.value,
                "action": RecoveryAction.REFRESH_TOOLS_AND_FEEDBACK.value,
                "retry": False,
                "message": "Refresh available tool list and return it to the model.",
            }
        elif category == ErrorCategory.TOOL_EXECUTION_FAILED:
            decision = {
                "category": category.value,
                "action": RecoveryAction.FEEDBACK_TO_MODEL.value,
                "retry": False,
                "message": "Return tool execution error and instruct the model to adjust its approach.",
            }
        elif category == ErrorCategory.REPEATED_TOOL_LOOP:
            decision = {
                "category": category.value,
                "action": RecoveryAction.REPLAN.value,
                "retry": False,
                "message": "Detected non-progressive loop; trigger replanning.",
            }
        elif category == ErrorCategory.BUDGET_EXHAUSTED:
            decision = {
                "category": category.value,
                "action": RecoveryAction.SAVE_AND_TERMINATE.value,
                "retry": False,
                "message": "Task budget exhausted; persist checkpoint state and terminate.",
            }
        elif category == ErrorCategory.PERMISSION_DENIED:
            decision = {
                "category": category.value,
                "action": RecoveryAction.DENY_OR_REQUEST_APPROVAL.value,
                "retry": False,
                "message": "Permission denied or approval required.",
            }
        else:
            decision = {
                "category": category.value,
                "action": RecoveryAction.FAIL.value,
                "retry": False,
                "message": f"Unhandled error: {type(error).__name__}: {error}",
            }

        self.recovery_events.append({"step": step, **decision})
        return decision

    async def execute_model_call(self, step: int, call_coro_factory: Any) -> Any:
        """Execute a model call with classified retry/backoff and adaptive pacing."""
        self.reset_step_attempts(step)
        while True:
            await self.pace_before_request()
            try:
                return await call_coro_factory()
            except (ModelTimeoutError, ModelRateLimitError, ModelAPIError) as exc:
                decision = await self.decide(step, exc)
                if decision.get("retry"):
                    delay = float(decision.get("delay_seconds") or 0.0)
                    if delay > 0.0:
                        await self._sleep(delay)
                    continue
                raise

    @staticmethod
    def format_tool_error_feedback(
        call: ToolCall,
        result: ToolResult,
        available_tools: list[str],
    ) -> str:
        """Enrich tool errors with actionable recovery instructions for the model."""
        err = result.error or "Tool execution failed."
        lower = err.lower()
        if "not found" in lower:
            return (
                f"[Error: Tool Not Found] {err}\n"
                f"[Recovery Hint] Current available tools: {', '.join(available_tools)}. "
                "Select one of these registered tools."
            )
        if "invalid arguments" in lower or "invalid json" in lower:
            return (
                f"[Error: Invalid Arguments] {err}\n"
                f"[Recovery Hint] Fix the JSON arguments for '{call.name}' to match its parameter schema."
            )
        if "access denied" in lower or "permission denied" in lower or "authorization" in lower:
            return (
                f"[Error: Permission Denied] {err}\n"
                "[Recovery Hint] Stay strictly inside the allowed workspace and permitted tools."
            )
        return (
            f"{result.to_message_content()}\n"
            "[Recovery Hint] Inspect the error above and adjust your parameters or strategy "
            "instead of repeating the same failing call."
        )


@dataclass(frozen=True)
class _ObservedAction:
    step: int
    tool_name: str
    call_sig: str
    result_hash: str
    ok: bool


class ExecutionLoopDetector:
    """Progress-aware Loop Detector implementing ``harness.interfaces.LoopDetector``.

    Accurately distinguishes the four cases in ``project.md`` Section 8.2:
    1. Repeated identical calls WITH changing results (valid polling) -> ALLOWED.
    2. Repeated identical calls WITH identical results (stagnant repeat) -> REPLAN.
    3. Multi-tool alternating cycles (A -> B -> A -> B with no state change) -> REPLAN.
    4. Repeated failed attempts (same failing call or consecutive tool errors) -> REPLAN.
    """

    def __init__(
        self,
        *,
        stagnant_repeat_threshold: int = 3,
        failed_repeat_threshold: int = 2,
        consecutive_failure_threshold: int = 3,
        max_interventions: int = 3,
        history_size: int = 30,
    ) -> None:
        self.stagnant_repeat_threshold = stagnant_repeat_threshold
        self.failed_repeat_threshold = failed_repeat_threshold
        self.consecutive_failure_threshold = consecutive_failure_threshold
        self.max_interventions = max_interventions

        self._history: deque[_ObservedAction] = deque(maxlen=history_size)
        self._failed_sig_counts: dict[str, int] = {}
        self.intervention_count: int = 0

    def reset(self) -> None:
        self._history.clear()
        self._failed_sig_counts.clear()
        self.intervention_count = 0

    @staticmethod
    def _fingerprint_call(call: ToolCall) -> str:
        canonical = json.dumps(call.arguments, ensure_ascii=False, sort_keys=True)
        return f"{call.name}({canonical})"

    @staticmethod
    def _fingerprint_result(result: ToolResult) -> str:
        payload = f"{int(result.ok)}|{result.output}|{result.error or ''}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def observe(self, step: int, call: ToolCall, result: ToolResult) -> str | None:
        """Observe one tool execution and return a replanning directive if stuck."""
        call_sig = self._fingerprint_call(call)
        res_hash = self._fingerprint_result(result)
        obs = _ObservedAction(
            step=step,
            tool_name=call.name,
            call_sig=call_sig,
            result_hash=res_hash,
            ok=result.ok,
        )
        self._history.append(obs)

        directive: str | None = None

        # Case 1 vs Case 2: Stagnant identical calls (same call_sig AND same result_hash)
        # Note: If result_hash changes across calls (valid polling), stagnant_streak stays 1!
        stagnant_streak = 0
        for item in reversed(self._history):
            if item.call_sig == call_sig and item.result_hash == res_hash:
                stagnant_streak += 1
            else:
                break
        if stagnant_streak >= self.stagnant_repeat_threshold:
            directive = (
                f"[Loop Detector: Stagnant Repeat] You invoked `{call.name}` with identical "
                f"arguments {stagnant_streak} times in a row and received the exact same result "
                "with no progress. Stop repeating this call and choose a different step or conclude."
            )

        # Case 3: Multi-tool alternating cycle (period 2 or 3: A->B->A->B or A->B->C->A->B->C)
        if directive is None:
            hist_list = list(self._history)
            for period in (2, 3):
                if len(hist_list) >= period * 2:
                    recent = hist_list[-period:]
                    prev = hist_list[-2 * period : -period]
                    # Only treat as cycle if at least 2 distinct signatures alternate identically
                    distinct_sigs = {x.call_sig for x in recent}
                    if len(distinct_sigs) >= 2 and all(
                        a.call_sig == b.call_sig and a.result_hash == b.result_hash
                        for a, b in zip(recent, prev)
                    ):
                        cycle_tools = " -> ".join(x.tool_name for x in recent)
                        directive = (
                            f"[Loop Detector: Alternating Cycle] Detected a repeating period-{period} "
                            f"tool cycle ({cycle_tools}) with unchanged results. "
                            "Replan your approach instead of alternating between the same tool calls."
                        )
                        break

        # Case 4: Repeatedly trying already-failed approach
        if not result.ok:
            self._failed_sig_counts[call_sig] = self._failed_sig_counts.get(call_sig, 0) + 1
            if directive is None and self._failed_sig_counts[call_sig] >= self.failed_repeat_threshold:
                directive = (
                    f"[Loop Detector: Repeated Failed Plan] `{call.name}` with the exact same "
                    f"arguments has already failed {self._failed_sig_counts[call_sig]} times. "
                    "Do not retry the same failing call; inspect the error and change your plan."
                )

            if directive is None:
                consec_fail = 0
                for item in reversed(self._history):
                    if not item.ok and item.tool_name == call.name:
                        consec_fail += 1
                    else:
                        break
                if consec_fail >= self.consecutive_failure_threshold:
                    directive = (
                        f"[Loop Detector: Consecutive Tool Failures] `{call.name}` failed "
                        f"{consec_fail} consecutive times. Re-evaluate your assumptions or use "
                        "an alternative tool to diagnose the root cause."
                    )

        if directive is not None:
            self.intervention_count += 1
        return directive

    @property
    def should_abort(self) -> bool:
        return self.intervention_count > self.max_interventions
