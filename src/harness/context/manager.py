"""HarnessContextManager implementing ``ContextManager`` Protocol (Phase 3)."""

from __future__ import annotations

import json
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from harness.context.budget import BudgetReport, ContextBudget, TokenEstimator, measure_budget
from harness.context.cache import PromptCacheAnalyzer, PromptCacheOptimizer, PromptCacheReport
from harness.context.compaction import (
    BaseCompactionStrategy,
    CompactionOutcome,
    CompactionStrategyType,
    HistoryArchive,
    create_compactor,
)
from harness.messages import Message
from harness.models.base import BaseModelAdapter
from harness.tools.base import BaseTool


class RetrieveHistoryArgs(BaseModel):
    evidence_id: str | None = Field(
        default=None,
        description="Exact archived evidence ID (e.g. 'tool_result_003') to inspect.",
    )
    query: str | None = Field(
        default=None,
        description="Keyword query to search archived execution history when evidence_id is unknown.",
    )
    top_k: int = Field(default=3, ge=1, le=10, description="Max archived records to return for query search.")


class RetrieveHistoryTool(BaseTool):
    """Optional tool letting the Agent retrieve archived raw history after compaction."""

    name: ClassVar[str] = "retrieve_history"
    description: ClassVar[str] = (
        "Retrieve raw archived tool results or earlier messages by evidence_id (e.g. 'tool_result_003') "
        "or keyword query when compacted summaries lack exact details."
    )
    args_schema: ClassVar[type[BaseModel]] = RetrieveHistoryArgs

    def __init__(self, archive: HistoryArchive, max_chars: int = 8_000) -> None:
        self.archive = archive
        self.max_chars = max_chars

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, RetrieveHistoryArgs)
        if args.evidence_id:
            rec = self.archive.get(args.evidence_id.strip())
            if rec is None:
                return f"Evidence ID '{args.evidence_id}' not found in history archive."
            text = rec.content
            if len(text) > self.max_chars:
                text = text[: self.max_chars] + f"\n... [truncated at {self.max_chars} chars]"
            return f"[{rec.evidence_id} | role={rec.role.value} | tool={rec.tool_name or '-'}]\n{text}"

        if args.query:
            matches = self.archive.search(args.query, top_k=args.top_k)
            if not matches:
                return f"No archived history matched query '{args.query}'."
            parts: list[str] = []
            for rec in matches:
                snippet = rec.content[:1500]
                parts.append(
                    f"[{rec.evidence_id} | role={rec.role.value} | tool={rec.tool_name or '-'}]\n{snippet}"
                )
            return "\n\n".join(parts)

        records = self.archive.all_records()
        if not records:
            return "(history archive is empty)"
        listing = [
            f"- {r.evidence_id}: role={r.role.value}, tool={r.tool_name or '-'}, chars={len(r.content)}"
            for r in records[-20:]
        ]
        return "Archived records:\n" + "\n".join(listing)


class HarnessContextManager:
    """Phase 3 ContextManager combining token budgeting, truncation, compaction, and Prompt Cache analysis.

    Satisfies the ``harness.interfaces.ContextManager`` Protocol reserved in Phase 1.
    Raw message history passed into ``prepare_messages`` is never mutated.
    """

    def __init__(
        self,
        *,
        budget: ContextBudget | None = None,
        strategy: CompactionStrategyType | str = CompactionStrategyType.STRUCTURED,
        compactor: BaseCompactionStrategy | None = None,
        helper_model: BaseModelAdapter | None = None,
        estimator: TokenEstimator | None = None,
        preserve_constraints: bool = True,
        keep_recent_blocks: int = 3,
        archive: HistoryArchive | None = None,
    ) -> None:
        self.budget = budget or ContextBudget()
        self.strategy = (
            CompactionStrategyType(strategy) if isinstance(strategy, str) else strategy
        )
        self.estimator = estimator or TokenEstimator()
        self.preserve_constraints = preserve_constraints
        self.keep_recent_blocks = keep_recent_blocks
        self.archive = archive or HistoryArchive()
        self._compactor = compactor or create_compactor(self.strategy, helper_model=helper_model)

        self.cache_optimizer = PromptCacheOptimizer()
        self.cache_analyzer = PromptCacheAnalyzer()

        self.last_budget_report: BudgetReport | None = None
        self.last_compaction: CompactionOutcome | None = None
        self.compaction_history: list[CompactionOutcome] = []

    def reset(self) -> None:
        """Reset archive, compaction history, and Prompt Cache telemetry for a new run."""
        self.archive.clear()
        self.cache_analyzer.reset()
        self.last_budget_report = None
        self.last_compaction = None
        self.compaction_history.clear()

    def make_retrieve_tool(self) -> RetrieveHistoryTool:
        """Create a ``retrieve_history`` tool bound to this manager's ``HistoryArchive``."""
        return RetrieveHistoryTool(self.archive)

    def truncate_tool_result(self, tool_name: str, output: str) -> str:
        """Archive the full raw tool output and bound oversized outputs to budget."""
        evidence_id = self.archive.add_tool_result(tool_name, output)
        estimated = self.estimator.count_text(output)
        if estimated <= self.budget.max_tool_result_tokens:
            return output

        # Keep head + tail so both schema/headers and trailing errors remain visible
        approx_chars = max(256, self.budget.max_tool_result_tokens * 3)
        head_chars = int(approx_chars * 0.7)
        tail_chars = max(64, approx_chars - head_chars)
        omitted_chars = max(0, len(output) - head_chars - tail_chars)
        return (
            f"{output[:head_chars]}\n\n"
            f"... [truncated {omitted_chars} chars (~{estimated} tokens > limit {self.budget.max_tool_result_tokens}); "
            f"full raw output archived as evidence_id={evidence_id}] ...\n\n"
            f"{output[-tail_chars:]}"
        )

    async def prepare_messages(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
    ) -> list[Message]:
        """Measure budget, compact if needed (non-destructively), and record Prompt Cache telemetry."""
        self.last_compaction = None
        ordered_msgs, canonical_tools, sys_hash, tools_hash, prefix_hash = (
            self.cache_optimizer.prepare(messages, tools)
        )

        budget_report = measure_budget(ordered_msgs, canonical_tools, self.budget, self.estimator)
        self.last_budget_report = budget_report

        working_messages = ordered_msgs
        compacted = False

        if budget_report.should_compact and self._compactor is not None:
            history_allowance = max(128, budget_report.available_history_tokens)
            working_messages, outcome = await self._compactor.compact(
                ordered_msgs,
                history_token_budget=history_allowance,
                estimator=self.estimator,
                archive=self.archive,
                preserve_constraints=self.preserve_constraints,
                keep_recent_blocks=self.keep_recent_blocks,
            )
            self.last_compaction = outcome
            if outcome.compacted:
                compacted = True
                self.compaction_history.append(outcome)

        self.cache_analyzer.record_request(
            messages=working_messages,
            system_hash=sys_hash,
            tools_hash=tools_hash,
            prefix_hash=prefix_hash,
            compacted=compacted,
        )
        return working_messages

    def observe_model_usage(self, *, input_tokens: int, cached_tokens: int | None) -> None:
        """Feed provider-reported token & cache-hit counts into PromptCacheAnalyzer."""
        self.cache_analyzer.record_usage(
            input_tokens=input_tokens,
            cached_tokens=cached_tokens,
        )

    def cache_report(self) -> PromptCacheReport:
        return self.cache_analyzer.report()

    def last_compaction_metadata(self) -> dict[str, Any] | None:
        """Build a trace-friendly summary dict if compaction occurred on the latest step."""
        outcome = self.last_compaction
        if outcome is None or not outcome.compacted:
            return None
        payload = outcome.model_dump(mode="json", exclude_none=True)
        payload["prefix_stable_rate"] = self.cache_analyzer.report().prefix_stability_rate
        return payload
