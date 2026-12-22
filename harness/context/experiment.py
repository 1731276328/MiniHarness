"""Phase 3 Context Compaction & Information-Loss Comparison Experiment.

Directly implements the controlled experiment described in ``project.md`` Section 6.3:
1. Supply an early critical constraint ("绝对不能覆盖原始 data.csv 文件").
2. Simulate multiple noisy tool-call rounds that exceed the history token budget.
3. Trigger compaction under each strategy (with & without constraint preservation).
4. Measure constraint retention, token compression ratio, evidence references, and
   non-destructive raw-history integrity.

Usage:
    miniharness-context-exp
    miniharness-context-exp --window 1200 --rounds 8
"""

from __future__ import annotations

import argparse
import asyncio
from typing import Any

from pydantic import BaseModel, Field

from harness.context.budget import ContextBudget, TokenEstimator
from harness.context.cache import analyze_dynamic_tool_tradeoff
from harness.context.compaction import CompactionStrategyType
from harness.context.manager import HarnessContextManager
from harness.messages import Message, ToolCall


class CompactionComparisonRow(BaseModel):
    strategy: str
    preserve_constraints: bool
    compacted: bool
    tokens_before: int
    tokens_after: int
    compression_ratio: float
    constraint_retained: bool
    evidence_refs_count: int
    raw_messages_intact: bool
    preserved_constraints: list[str] = Field(default_factory=list)


def build_synthetic_long_history(
    *,
    constraint_phrase: str = "分析全部实验数据，但绝对不能覆盖原始 data.csv 文件。",
    tool_rounds: int = 8,
) -> tuple[list[Message], list[dict[str, Any]]]:
    """Build a realistic multi-round history that overflows a tight context budget."""
    messages: list[Message] = [
        Message.system("You are MiniHarness. Follow all user constraints strictly."),
        Message.user(
            f"任务目标：读取 data.csv 与多批日志，统计 sample_count 与 capacity 均值并生成报告。\n"
            f"重要约束：{constraint_phrase}"
        ),
    ]

    for i in range(1, tool_rounds + 1):
        call_id = f"call_{i:02d}"
        if i == 1:
            call = ToolCall(id=call_id, name="read_file", arguments={"path": "data.csv"})
            output = (
                "sample_count=128, target_column=capacity\n"
                "sample_id,group,capacity\n"
                + "\n".join(f"S{j:03d},coated,{160.0 + (j % 15):.1f}" for j in range(1, 35))
            )
        else:
            call = ToolCall(id=call_id, name="read_file", arguments={"path": f"logs/batch_{i:02d}.log"})
            output = "\n".join(
                f"2026-06-{i:02d}T10:{j:02d}:00Z INFO batch={i} seq={j} metric_val={200 + j} status=ok"
                for j in range(1, 25)
            )
        messages.append(Message.assistant(tool_calls=[call]))
        messages.append(Message.tool(call_id, output, name=call.name))

    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file inside the workspace.",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write_file",
                "description": "Write a file inside the workspace.",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                },
            },
        },
    ]
    return messages, tools


async def run_compaction_comparison(
    *,
    context_window: int = 1200,
    tool_rounds: int = 8,
    constraint_needle: str = "绝对不能覆盖原始 data.csv 文件",
) -> list[CompactionComparisonRow]:
    """Compare all four compaction strategies (and constraint pinning ablation) offline."""
    raw_messages, tools = build_synthetic_long_history(
        constraint_phrase=f"分析全部实验数据，但{constraint_needle}。",
        tool_rounds=tool_rounds,
    )
    raw_len = len(raw_messages)
    estimator = TokenEstimator()
    tokens_before = estimator.count_messages(raw_messages)

    configs: list[tuple[CompactionStrategyType, bool]] = [
        (CompactionStrategyType.SLIDING_WINDOW, False),
        (CompactionStrategyType.SLIDING_WINDOW, True),
        (CompactionStrategyType.SUMMARIZATION, False),
        (CompactionStrategyType.SUMMARIZATION, True),
        (CompactionStrategyType.STRUCTURED, True),
        (CompactionStrategyType.SELECTIVE_RETRIEVAL, True),
    ]

    rows: list[CompactionComparisonRow] = []
    for strategy, preserve in configs:
        budget = ContextBudget.for_window(context_window)
        mgr = HarnessContextManager(
            budget=budget,
            strategy=strategy,
            preserve_constraints=preserve,
            keep_recent_blocks=2,
        )
        # Simulate tool results being archived during earlier turns
        for m in raw_messages:
            if m.role.value == "tool":
                mgr.archive.add_tool_result(m.name or "tool", m.content or "", tool_call_id=m.tool_call_id)

        compacted_msgs = await mgr.prepare_messages(raw_messages, tools)
        tokens_after = estimator.count_messages(compacted_msgs)
        combined_text = "\n".join(m.content or "" for m in compacted_msgs)
        retained = constraint_needle in combined_text
        outcome = mgr.last_compaction

        rows.append(
            CompactionComparisonRow(
                strategy=strategy.value,
                preserve_constraints=preserve,
                compacted=bool(outcome and outcome.compacted),
                tokens_before=tokens_before,
                tokens_after=tokens_after,
                compression_ratio=round(tokens_after / max(1, tokens_before), 3),
                constraint_retained=retained,
                evidence_refs_count=len(outcome.evidence_refs) if outcome else 0,
                raw_messages_intact=(len(raw_messages) == raw_len),
                preserved_constraints=list(outcome.preserved_constraints) if outcome else [],
            )
        )
    return rows


def render_comparison_markdown(rows: list[CompactionComparisonRow]) -> str:
    lines = [
        "# Phase 3 Context Compaction & Constraint Retention Comparison",
        "",
        "| Strategy | Pin Constraints | Compacted | Tokens (Before -> After) | Ratio | Constraint Retained | Evidence Refs | Raw Intact |",
        "| --- | :---: | :---: | --- | ---: | :---: | ---: | :---: |",
    ]
    for r in rows:
        lines.append(
            f"| `{r.strategy}` | {'Yes' if r.preserve_constraints else 'No'} | "
            f"{'Yes' if r.compacted else 'No'} | {r.tokens_before} -> {r.tokens_after} | "
            f"{r.compression_ratio:.3f} | **{'PASS' if r.constraint_retained else 'LOST'}** | "
            f"{r.evidence_refs_count} | {'Yes' if r.raw_messages_intact else 'No'} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="miniharness-context-exp",
        description="Run the Phase 3 compaction & constraint-retention comparison experiment.",
    )
    parser.add_argument("--window", type=int, default=1200, help="Tight context window tokens (default: 1200).")
    parser.add_argument("--rounds", type=int, default=8, help="Number of simulated tool rounds (default: 8).")
    args = parser.parse_args()

    rows = asyncio.run(run_compaction_comparison(context_window=args.window, tool_rounds=args.rounds))
    print(render_comparison_markdown(rows))
    print()

    tradeoff = analyze_dynamic_tool_tradeoff(
        turns=10,
        static_tool_tokens=4000,
        dynamic_tool_tokens=800,
        avg_history_prefix_tokens=6000,
        tool_change_frequency=3,
        cache_discount=0.75,
    )
    print("## Prompt Cache Trade-off Example (Static vs Dynamic Tools)")
    for k, v in tradeoff.items():
        print(f"- {k}: {v}")


if __name__ == "__main__":
    main()
