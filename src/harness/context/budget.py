"""Token estimation and partitioned Context Budget management (Phase 3)."""

from __future__ import annotations

import json
import math
from typing import Any, Callable

from pydantic import BaseModel, Field

from harness.messages import Message, Role


class TokenEstimator:
    """Lightweight deterministic token estimator supporting English, CJK, and JSON.

    Uses a calibrated heuristic (ASCII ~4 chars/token, CJK ~1.5 chars/token,
    plus message framing overhead) when no custom tokenizer is supplied, keeping
    Phase 3 dependency-free and reproducible offline.
    """

    def __init__(self, count_fn: Callable[[str], int] | None = None) -> None:
        self._count_fn = count_fn

    def count_text(self, text: str | None) -> int:
        if not text:
            return 0
        if self._count_fn is not None:
            return max(0, int(self._count_fn(text)))

        cjk_chars = 0
        other_chars = 0
        for ch in text:
            code = ord(ch)
            if (
                0x4E00 <= code <= 0x9FFF
                or 0x3400 <= code <= 0x4DBF
                or 0x3000 <= code <= 0x303F
                or 0xFF00 <= code <= 0xFFEF
            ):
                cjk_chars += 1
            else:
                other_chars += 1

        # Empirical approximation: ~1.5 CJK chars/token, ~4.0 ASCII chars/token
        tokens = math.ceil(cjk_chars / 1.5) + math.ceil(other_chars / 4.0)
        return max(1, tokens)

    def count_message(self, message: Message) -> int:
        # Per-message role & framing overhead
        total = 4
        if message.content:
            total += self.count_text(message.content)
        if message.name:
            total += self.count_text(message.name) + 1
        if message.tool_call_id:
            total += 2
        for tc in message.tool_calls:
            total += 6 + self.count_text(tc.name)
            args_json = json.dumps(tc.arguments, ensure_ascii=False, sort_keys=True)
            total += self.count_text(args_json)
        return total

    def count_messages(self, messages: list[Message]) -> int:
        return sum(self.count_message(m) for m in messages) + 2

    def count_tools(self, tools: list[dict[str, Any]] | None) -> int:
        if not tools:
            return 0
        serialized = json.dumps(tools, ensure_ascii=False, sort_keys=True)
        return self.count_text(serialized)


class ContextBudget(BaseModel):
    """Partitioned token budget across functional context regions.

    Default values follow the 32K example in ``project.md`` Section 6.1 and can
    be scaled dynamically via :meth:`for_window` for any model context size.
    """

    system_tokens: int = Field(default=2_000, ge=0)
    tools_tokens: int = Field(default=4_000, ge=0)
    memory_and_skills_tokens: int = Field(default=3_000, ge=0)
    history_tokens: int = Field(default=14_000, ge=1)
    current_input_tokens: int = Field(default=4_000, ge=1)
    output_reserve_tokens: int = Field(default=5_000, ge=0)

    # Trigger compaction once history or total input crosses this ratio
    compaction_trigger_ratio: float = Field(default=0.85, gt=0.1, le=1.0)
    # Hard token cap per individual tool result before truncation
    max_tool_result_tokens: int = Field(default=2_000, ge=64)

    @property
    def total_window(self) -> int:
        return (
            self.system_tokens
            + self.tools_tokens
            + self.memory_and_skills_tokens
            + self.history_tokens
            + self.current_input_tokens
            + self.output_reserve_tokens
        )

    @property
    def max_input_tokens(self) -> int:
        """Maximum tokens allowed for all prompt inputs (leaving room for model output)."""
        return self.total_window - self.output_reserve_tokens

    @classmethod
    def for_window(
        cls,
        total_window: int,
        *,
        compaction_trigger_ratio: float = 0.85,
        max_tool_result_tokens: int | None = None,
    ) -> ContextBudget:
        """Proportionally scale the 32K reference budget to any context window size."""
        if total_window < 512:
            raise ValueError("total_window must be at least 512 tokens.")
        scale = total_window / 32_000.0
        system = max(64, int(round(2_000 * scale)))
        tools = max(64, int(round(4_000 * scale)))
        memory_skills = max(0, int(round(3_000 * scale)))
        current_input = max(64, int(round(4_000 * scale)))
        output_reserve = max(64, int(round(5_000 * scale)))
        history = max(128, total_window - (system + tools + memory_skills + current_input + output_reserve))
        tool_cap = max_tool_result_tokens or max(128, min(2_000, history // 3))
        return cls(
            system_tokens=system,
            tools_tokens=tools,
            memory_and_skills_tokens=memory_skills,
            history_tokens=history,
            current_input_tokens=current_input,
            output_reserve_tokens=output_reserve,
            compaction_trigger_ratio=compaction_trigger_ratio,
            max_tool_result_tokens=tool_cap,
        )


class BudgetReport(BaseModel):
    """Measured token usage across context zones for a single model call."""

    system_tokens: int = 0
    tools_tokens: int = 0
    memory_and_skills_tokens: int = 0
    history_tokens: int = 0
    current_input_tokens: int = 0
    output_reserve_tokens: int = 0
    total_input_tokens: int = 0
    max_input_tokens: int = 0
    available_history_tokens: int = 0
    over_budget: bool = False
    should_compact: bool = False


def measure_budget(
    messages: list[Message],
    tools: list[dict[str, Any]] | None,
    budget: ContextBudget,
    estimator: TokenEstimator,
) -> BudgetReport:
    """Measure current token distribution against a ``ContextBudget``."""
    sys_tokens = 0
    mem_skill_tokens = 0
    current_input_tokens = 0
    history_tokens = 0

    # Identify the latest user message index as current_input (if any)
    last_user_idx = -1
    for idx in range(len(messages) - 1, -1, -1):
        if messages[idx].role == Role.USER:
            last_user_idx = idx
            break

    for idx, msg in enumerate(messages):
        cost = estimator.count_message(msg)
        zone = msg.metadata.get("context_zone")
        if msg.role == Role.SYSTEM and idx == 0:
            sys_tokens += cost
        elif zone in ("memory", "skill", "memory_and_skills"):
            mem_skill_tokens += cost
        elif idx == last_user_idx:
            current_input_tokens += cost
        else:
            history_tokens += cost

    tools_tokens = estimator.count_tools(tools)
    total_input = sys_tokens + tools_tokens + mem_skill_tokens + history_tokens + current_input_tokens

    # Dynamic history allowance: bounded by budget.history_tokens and remaining input window
    remaining_input = max(
        0,
        budget.max_input_tokens - (sys_tokens + tools_tokens + mem_skill_tokens + current_input_tokens),
    )
    available_history = min(budget.history_tokens, remaining_input)

    over_budget = total_input > budget.max_input_tokens or history_tokens > available_history
    trigger_limit = int(available_history * budget.compaction_trigger_ratio)
    should_compact = over_budget or (available_history > 0 and history_tokens > trigger_limit)

    return BudgetReport(
        system_tokens=sys_tokens,
        tools_tokens=tools_tokens,
        memory_and_skills_tokens=mem_skill_tokens,
        history_tokens=history_tokens,
        current_input_tokens=current_input_tokens,
        output_reserve_tokens=budget.output_reserve_tokens,
        total_input_tokens=total_input,
        max_input_tokens=budget.max_input_tokens,
        available_history_tokens=available_history,
        over_budget=over_budget,
        should_compact=should_compact,
    )
