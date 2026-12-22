"""Comprehensive tests for Phase 3: Context Engineering & Prompt Cache."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.agent import Agent
from harness.config import AgentConfig, SandboxConfig, SandboxMode
from harness.context import (
    CompactionStrategyType,
    ContextBudget,
    HarnessContextManager,
    HistoryArchive,
    PromptCacheAnalyzer,
    PromptCacheOptimizer,
    StructuredTaskState,
    TokenEstimator,
    analyze_dynamic_tool_tradeoff,
    canonicalize_tools,
    detect_volatile_prefix_patterns,
    extract_constraints,
    group_into_atomic_blocks,
    mark_non_compressible,
    measure_budget,
)
from experiments.runners.context_compaction import run_compaction_comparison
from harness.interfaces import ContextManager
from harness.messages import FinishReason, Message, ModelResponse, Role, ToolCall
from harness.models.base import BaseModelAdapter
from harness.tools import create_builtin_registry
from harness.tracing import EventType, JSONLTraceRecorder, load_trace, render_terminal


class _ScriptedModel(BaseModelAdapter):
    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = list(responses)
        self.received_messages: list[list[Message]] = []

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        self.received_messages.append(list(messages))
        return self._responses.pop(0)


def test_token_estimator_and_partitioned_budget() -> None:
    estimator = TokenEstimator()
    assert estimator.count_text("hello world") > 0
    assert estimator.count_text("绝对不能覆盖原始文件") > 0

    default_budget = ContextBudget()
    assert default_budget.total_window == 32_000
    assert default_budget.max_input_tokens == 27_000

    scaled = ContextBudget.for_window(8_000)
    assert scaled.total_window == 8_000
    assert scaled.output_reserve_tokens > 0

    msgs = [
        Message.system("System prompt."),
        Message.user("Early task."),
        Message.assistant(content="A" * 6000),
        Message.user("Latest question."),
    ]
    tight = ContextBudget.for_window(1_000)
    report = measure_budget(msgs, tools=[], budget=tight, estimator=estimator)
    assert report.over_budget is True
    assert report.should_compact is True


def test_atomic_tool_block_grouping_prevents_orphaned_tool_messages() -> None:
    msgs = [
        Message.user("Start"),
        Message.assistant(
            tool_calls=[
                ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"}),
                ToolCall(id="c2", name="read_file", arguments={"path": "b.txt"}),
            ]
        ),
        Message.tool("c1", "content a", name="read_file"),
        Message.tool("c2", "content b", name="read_file"),
        Message.assistant(content="Done"),
    ]
    blocks = group_into_atomic_blocks(msgs)
    assert len(blocks) == 3
    assert len(blocks[1]) == 3
    assert blocks[1][0].role == Role.ASSISTANT
    assert blocks[1][1].role == Role.TOOL
    assert blocks[1][2].role == Role.TOOL


async def test_truncate_tool_result_archives_raw_and_retrieve_tool_restores_it() -> None:
    budget = ContextBudget.for_window(4_000, max_tool_result_tokens=80)
    mgr = HarnessContextManager(budget=budget, strategy=CompactionStrategyType.STRUCTURED)
    assert isinstance(mgr, ContextManager)

    huge = "HEADER_LINE\n" + ("row_data_0123456789\n" * 120) + "TRAILER_MARKER_999"
    truncated = mgr.truncate_tool_result("read_file", huge)
    assert "truncated" in truncated
    assert "evidence_id=tool_result_001" in truncated
    assert "HEADER_LINE" in truncated
    assert "TRAILER_MARKER_999" in truncated

    # Full raw content stays intact in HistoryArchive
    rec = mgr.archive.get("tool_result_001")
    assert rec is not None
    assert rec.content == huge

    # RetrieveHistoryTool restores raw content by ID or keyword search
    retrieve_tool = mgr.make_retrieve_tool()
    validated_by_id = retrieve_tool.validate_args({"evidence_id": "tool_result_001"})
    fetched = await retrieve_tool.execute(validated_by_id)
    assert "HEADER_LINE" in fetched and "TRAILER_MARKER_999" in fetched

    validated_by_query = retrieve_tool.validate_args({"query": "TRAILER_MARKER_999", "top_k": 2})
    searched = await retrieve_tool.execute(validated_by_query)
    assert "tool_result_001" in searched


async def test_all_four_compaction_strategies_and_constraint_retention_experiment() -> None:
    rows = await run_compaction_comparison(context_window=1200, tool_rounds=8)
    by_key = {(r.strategy, r.preserve_constraints): r for r in rows}

    # Every strategy triggered compaction and left raw history untouched
    for row in rows:
        assert row.compacted is True
        assert row.raw_messages_intact is True
        assert row.tokens_after < row.tokens_before

    # Without constraint pinning, naive sliding window loses the early constraint!
    assert by_key[("sliding_window", False)].constraint_retained is False

    # With constraint pinning / structured compaction / selective retrieval, the constraint survives!
    assert by_key[("sliding_window", True)].constraint_retained is True
    assert by_key[("summarization", True)].constraint_retained is True
    assert by_key[("structured", True)].constraint_retained is True
    assert by_key[("selective_retrieval", True)].constraint_retained is True
    assert by_key[("structured", True)].evidence_refs_count > 0


async def test_llm_assisted_structured_compaction_never_drops_pinned_constraints() -> None:
    # Even if an LLM summarizer omits the constraint in its JSON output, StructuredCompactor restores it
    llm_json = StructuredTaskState(
        goal="Analyze data.csv",
        constraints=[],  # Deliberately omitted by LLM!
        completed_steps=["read_file(data.csv)"],
        artifacts=["data.csv"],
    ).model_dump_json()

    helper = _ScriptedModel([ModelResponse(content=llm_json, input_tokens=200, output_tokens=60)])
    budget = ContextBudget.for_window(900)
    mgr = HarnessContextManager(
        budget=budget,
        strategy=CompactionStrategyType.STRUCTURED,
        helper_model=helper,
        preserve_constraints=True,
        keep_recent_blocks=1,
    )

    u1 = Message.user("Analyze data.csv. NEVER modify data.csv.")
    mark_non_compressible(u1, constraints=["NEVER modify data.csv."])
    msgs = [
        Message.system("You are helpful."),
        u1,
        Message.assistant(tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "data.csv"})]),
        Message.tool("c1", "x,y\n" + ("1,2\n" * 200), name="read_file"),
        Message.assistant(tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "b.log"})]),
        Message.tool("c2", "log line\n" * 200, name="read_file"),
    ]

    compacted = await mgr.prepare_messages(msgs, tools=[])
    assert mgr.last_compaction is not None
    assert mgr.last_compaction.compacted is True
    assert mgr.last_compaction.summarizer_tokens_used == 260
    assert any("NEVER modify data.csv" in c for c in mgr.last_compaction.preserved_constraints)
    # Raw message list was NOT mutated
    assert len(msgs) == 6
    assert len(compacted) < len(msgs)


def test_prompt_cache_optimizer_analyzer_and_tradeoff() -> None:
    # Detect volatile timestamps in static system prompts
    warnings = detect_volatile_prefix_patterns("Current time: 2026-12-23T00:10:00Z. Be helpful.")
    assert "iso_timestamp" in warnings
    assert "current_time_phrase" in warnings

    # Canonical tool ordering produces identical hashes regardless of input order
    tools_a = [
        {"type": "function", "function": {"name": "write_file", "parameters": {"b": 2, "a": 1}}},
        {"type": "function", "function": {"name": "read_file", "parameters": {"z": 1}}},
    ]
    tools_b = [
        {"type": "function", "function": {"name": "read_file", "parameters": {"z": 1}}},
        {"type": "function", "function": {"name": "write_file", "parameters": {"a": 1, "b": 2}}},
    ]
    assert canonicalize_tools(tools_a) == canonicalize_tools(tools_b)

    opt = PromptCacheOptimizer()
    analyzer = PromptCacheAnalyzer()

    msgs1 = [Message.system("Static prefix."), Message.user("Step 1")]
    _, _, s1, t1, p1 = opt.prepare(msgs1, tools_a)
    analyzer.record_request(messages=msgs1, system_hash=s1, tools_hash=t1, prefix_hash=p1)
    analyzer.record_usage(input_tokens=1000, cached_tokens=0)

    # Turn 2: same prefix & tools -> stable!
    msgs2 = msgs1 + [Message.assistant(content="ok"), Message.user("Step 2")]
    _, _, s2, t2, p2 = opt.prepare(msgs2, tools_b)
    snap2 = analyzer.record_request(messages=msgs2, system_hash=s2, tools_hash=t2, prefix_hash=p2)
    analyzer.record_usage(input_tokens=1200, cached_tokens=900)
    assert snap2.prefix_stable is True
    assert snap2.shared_prefix_messages == 2

    # Turn 3: tool list mutated -> breaks prefix!
    _, _, s3, t3, p3 = opt.prepare(msgs2, tools_a[:1])
    snap3 = analyzer.record_request(messages=msgs2, system_hash=s3, tools_hash=t3, prefix_hash=p3)
    analyzer.record_usage(input_tokens=1100, cached_tokens=0)
    assert snap3.prefix_stable is False
    assert "tool_definitions_changed" in snap3.break_reasons

    report = analyzer.report()
    assert report.turns == 3
    assert report.stable_prefix_turns == 1
    assert report.prefix_break_count == 1
    assert report.observed_cache_hit_rate == pytest.approx(900 / 3300, rel=1e-3)

    # Dynamic vs static tool tradeoff analysis
    many_breaks = analyze_dynamic_tool_tradeoff(
        turns=10,
        static_tool_tokens=2000,
        dynamic_tool_tokens=1200,
        avg_history_prefix_tokens=8000,
        tool_change_frequency=8,
        cache_discount=0.8,
    )
    assert many_breaks["recommended"] == "static_tools"

    huge_static = analyze_dynamic_tool_tradeoff(
        turns=6,
        static_tool_tokens=20000,
        dynamic_tool_tokens=500,
        avg_history_prefix_tokens=1000,
        tool_change_frequency=1,
        cache_discount=0.75,
    )
    assert huge_static["recommended"] == "dynamic_tools"


async def test_agent_with_context_manager_emits_context_modify_trace_event(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "big1.txt").write_text("alpha " * 300, encoding="utf-8")
    (ws / "big2.txt").write_text("beta " * 300, encoding="utf-8")

    recorder = JSONLTraceRecorder(output_dir=tmp_path / "traces")
    budget = ContextBudget.for_window(2000, max_tool_result_tokens=250)
    ctx_mgr = HarnessContextManager(
        budget=budget,
        strategy=CompactionStrategyType.STRUCTURED,
        preserve_constraints=True,
        keep_recent_blocks=1,
    )

    model = _ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "big1.txt"})],
                input_tokens=200,
                output_tokens=20,
                cached_tokens=0,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "big2.txt"})],
                input_tokens=500,
                output_tokens=20,
                cached_tokens=150,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                content="Completed without modifying big1.txt.",
                input_tokens=450,
                output_tokens=25,
                cached_tokens=150,
                finish_reason=FinishReason.STOP,
            ),
        ]
    )

    registry = create_builtin_registry(ws, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    registry.register(ctx_mgr.make_retrieve_tool())

    agent = Agent(
        model=model,
        registry=registry,
        config=AgentConfig(workspace=ws, max_steps=6),
        trace_sink=recorder,
        context_manager=ctx_mgr,
    )

    result = await agent.run("Inspect big1.txt and big2.txt. MUST NOT modify big1.txt.", run_id="ctx_run_01")
    assert result.status.value == "completed"

    # Raw Agent.messages remained completely intact (system + user + 2*(asst+tool) + final asst = 7)
    assert len(agent.messages) == 7

    # Trace recorded context.modify event & viewer renders it
    events = load_trace(recorder.trace_path_for("ctx_run_01"))
    ctx_events = [e for e in events if e.event == EventType.CONTEXT_MODIFY]
    assert len(ctx_events) >= 1
    assert ctx_events[0].status == "structured"

    term = render_terminal(events)
    assert "Compacted (structured)" in term

    # Prompt Cache telemetry captured provider cached tokens
    cache_rep = ctx_mgr.cache_report()
    assert cache_rep.turns == 3
    assert cache_rep.total_cached_tokens == 300
    assert cache_rep.observed_cache_hit_rate is not None
