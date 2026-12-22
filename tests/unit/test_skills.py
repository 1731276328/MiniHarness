"""Comprehensive tests for Phase 4 Skill system, progressive loading, scalability, and Agent integration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harness.agent import Agent
from harness.config import AgentConfig, SandboxConfig, SandboxMode
from harness.interfaces import SkillProvider
from harness.memory import MemoryEntry, MemoryRetrievalStrategy, MemoryRetriever, MemoryType, SQLiteMemoryStore
from harness.messages import FinishReason, Message, ModelResponse, Role, ToolCall
from harness.models.base import BaseModelAdapter
from experiments.runners.skill_scalability import run_skill_scalability_benchmark
from harness.skills import (
    DiscoverSkillsTool,
    LoadSkillTool,
    SkillLoader,
    SkillRegistry,
    SkillRoutingStrategy,
)
from harness.tools import create_builtin_registry

SKILLS_ROOT = Path(__file__).resolve().parent.parent.parent / "skills"


class _ScriptedModel(BaseModelAdapter):
    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = list(responses)
        self.seen_messages: list[list[Message]] = []

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        self.seen_messages.append(list(messages))
        return self._responses.pop(0)


def test_progressive_skill_loader_scans_real_skills() -> None:
    loader = SkillLoader(SKILLS_ROOT)
    metas = loader.scan_metadata()
    names = {m.name for m in metas}
    assert names == {"csv-analysis", "code-review", "research-summary", "data-visualization"}

    csv_meta = next(m for m in metas if m.name == "csv-analysis")
    assert csv_meta.domain == "data-analysis"
    assert "scripts/summarize_csv.py" in csv_meta.scripts

    # Tier-2 on-demand load returns full Markdown workflow
    doc = loader.load_document(csv_meta)
    assert "CSV Analysis Skill" in doc.instructions
    assert len(doc.script_paths) == 1
    assert doc.script_paths[0].is_file()


async def test_skill_registry_all_five_strategies_and_tools() -> None:
    registry = SkillRegistry(skills_root=SKILLS_ROOT, strategy=SkillRoutingStrategy.HYBRID)
    assert isinstance(registry, SkillProvider)
    assert len(registry) == 4

    for strategy in SkillRoutingStrategy:
        matches = registry.search("绘制实验数据可视化图表 matplotlib", limit=4, strategy=strategy)
        assert len(matches) >= 1
        if strategy != SkillRoutingStrategy.INJECT_ALL:
            assert matches[0].metadata.name == "data-visualization"

    # Paraphrase / semantic query (Chinese) works via vector & hybrid
    sem_matches = registry.search("审查代码缺陷和边界问题", limit=2, strategy=SkillRoutingStrategy.VECTOR)
    assert sem_matches[0].metadata.name == "code-review"

    # Discover & Load tools
    disc_tool = DiscoverSkillsTool(registry)
    load_tool = LoadSkillTool(registry)
    disc_out = await disc_tool.execute(disc_tool.validate_args({"query": "tabular csv stats", "limit": 2}))
    assert "csv-analysis" in disc_out

    loaded_out = await load_tool.execute(load_tool.validate_args({"skill_name": "csv-analysis"}))
    assert "[Loaded Skill: csv-analysis" in loaded_out
    assert "Never overwrite or mutate the original raw CSV" in loaded_out


def test_skill_scalability_benchmark_up_to_10k() -> None:
    rows = run_skill_scalability_benchmark(
        scales=[10, 100, 1_000, 10_000],
        skills_root=SKILLS_ROOT,
        top_k=5,
    )
    # 4 scales * 5 strategies = 20 rows
    assert len(rows) == 20

    # At scale=10,000, hybrid & hierarchical retain high Recall@5 with tiny token footprint vs inject_all
    at_10k = {r.strategy: r for r in rows if r.scale == 10_000}
    assert at_10k["hybrid"].recall_at_k >= 0.875
    assert at_10k["hierarchical"].recall_at_k >= 0.875
    assert at_10k["hybrid"].estimated_prompt_tokens < at_10k["inject_all"].estimated_prompt_tokens / 100


async def test_agent_integrates_memory_and_progressive_skills_preserving_static_prefix(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    # Populate SQLite+FTS5 memory
    mem_store = SQLiteMemoryStore(":memory:")
    mem_store.add_entry(
        MemoryEntry(
            content="Always round CSV capacity means to 2 decimal places.",
            memory_type=MemoryType.SEMANTIC,
            confidence=0.95,
            scope="global",
        )
    )
    mem_retriever = MemoryRetriever(mem_store, strategy=MemoryRetrievalStrategy.RETRIEVE_AND_RERANK)

    # Load real SkillRegistry (Tier-1 only at startup)
    skill_reg = SkillRegistry(skills_root=SKILLS_ROOT, strategy=SkillRoutingStrategy.HYBRID)

    tool_reg = create_builtin_registry(ws, sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True))
    tool_reg.register(DiscoverSkillsTool(skill_reg))
    tool_reg.register(LoadSkillTool(skill_reg))

    model = _ScriptedModel(
        [
            # Model sees Tier-1 skill metadata and decides to progressively load csv-analysis
            ModelResponse(
                tool_calls=[ToolCall(id="s1", name="load_skill", arguments={"skill_name": "csv-analysis"})],
                input_tokens=180,
                output_tokens=20,
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                content="Loaded csv-analysis skill and noted the 2-decimal rounding preference.",
                input_tokens=320,
                output_tokens=25,
                finish_reason=FinishReason.STOP,
            ),
        ]
    )

    agent = Agent(
        model=model,
        registry=tool_reg,
        config=AgentConfig(workspace=ws, max_steps=5),
        memory_store=mem_retriever,
        skill_provider=skill_reg,
    )

    result = await agent.run("Help me run CSV capacity analysis on my samples.")
    assert result.status.value == "completed"
    assert result.tool_calls_count == 1

    # Verify static System Prompt remained untouched at index 0 (Prompt Cache friendly!)
    first_turn_msgs = model.seen_messages[0]
    assert first_turn_msgs[0].role == Role.SYSTEM
    assert "round CSV capacity" not in (first_turn_msgs[0].content or "")

    # Memory & Tier-1 skill context injected AFTER static System Prompt
    zones = [m.metadata.get("context_zone") for m in first_turn_msgs[1:]]
    assert "memory" in zones
    assert "skill" in zones
    # Full Tier-2 skill instructions were NOT injected until load_skill was called!
    first_turn_text = "\n".join(m.content or "" for m in first_turn_msgs)
    assert "Never overwrite or mutate the original raw CSV" not in first_turn_text

    # Second turn contains the progressively loaded Tier-2 instructions in the tool output
    second_turn_text = "\n".join(m.content or "" for m in model.seen_messages[1])
    assert "Never overwrite or mutate the original raw CSV" in second_turn_text
    mem_store.close()
