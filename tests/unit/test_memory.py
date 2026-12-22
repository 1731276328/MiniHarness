"""Comprehensive tests for Phase 4 Long-Term Memory (SQLite + FTS5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.interfaces import MemoryStore
from harness.memory import (
    ConflictStrategy,
    MemoryEntry,
    MemoryRetrievalStrategy,
    MemoryRetriever,
    MemoryType,
    MemoryWritePolicy,
    SQLiteMemoryStore,
    SaveMemoryTool,
    SearchMemoryTool,
    check_fts5_available,
)


def test_sqlite_fts5_available_and_bilingual_search(tmp_path: Path) -> None:
    assert check_fts5_available() is True

    store = SQLiteMemoryStore(tmp_path / "memory.db")
    assert isinstance(store, MemoryStore)

    e1 = MemoryEntry(
        content="用户偏好使用摄氏度输出温度，并且实验报告统一采用 Markdown 表格格式。",
        memory_type=MemoryType.SEMANTIC,
        source="user",
        confidence=0.95,
        scope="user:default",
        key="user.report_style",
        mutable=True,
    )
    e2 = MemoryEntry(
        content="When analyzing battery CSV files, inspect delimiter first and never overwrite raw CSV.",
        memory_type=MemoryType.PROCEDURAL,
        source="verified_run_005",
        confidence=0.92,
        scope="global",
        key="proc.csv_analysis",
        mutable=True,
    )
    assert store.add_entry(e1).accepted
    assert store.add_entry(e2).accepted

    # Chinese FTS5 query
    zh_hits = store.search_fts5("实验报告 Markdown 表格")
    assert len(zh_hits) >= 1
    assert zh_hits[0][0].id == e1.id

    # English FTS5 query
    en_hits = store.search_fts5("battery CSV delimiter")
    assert len(en_hits) >= 1
    assert en_hits[0][0].id == e2.id
    store.close()


def test_write_policy_rejects_trivial_and_working_entries() -> None:
    store = SQLiteMemoryStore(":memory:", write_policy=MemoryWritePolicy(min_confidence=0.6))

    d_trivial = store.add_entry(MemoryEntry(content="ok", memory_type=MemoryType.SEMANTIC, confidence=0.9))
    assert not d_trivial.accepted

    d_zh_trivial = store.add_entry(MemoryEntry(content="好的谢谢！", memory_type=MemoryType.SEMANTIC, confidence=0.9))
    assert not d_zh_trivial.accepted

    d_working = store.add_entry(
        MemoryEntry(content="Temporary step 3 variable x=42", memory_type=MemoryType.WORKING, confidence=0.95)
    )
    assert not d_working.accepted

    d_low_conf = store.add_entry(
        MemoryEntry(content="Unverified rumor about server port 9999", memory_type=MemoryType.EPISODIC, confidence=0.3)
    )
    assert not d_low_conf.accepted
    store.close()


def test_conflict_resolution_strategies_and_immutability() -> None:
    # 1. NEWEST_WINS supersedes old mutable entry
    store = SQLiteMemoryStore(":memory:", conflict_strategy=ConflictStrategy.NEWEST_WINS)
    old = MemoryEntry(
        content="Retention threshold is 80%",
        memory_type=MemoryType.SEMANTIC,
        key="config.retention_threshold",
        confidence=0.8,
        mutable=True,
    )
    new = MemoryEntry(
        content="Retention threshold updated to 95%",
        memory_type=MemoryType.SEMANTIC,
        key="config.retention_threshold",
        confidence=0.85,
        mutable=True,
    )
    d1 = store.add_entry(old)
    d2 = store.add_entry(new)
    assert d1.accepted and d2.accepted
    assert old.id in d2.superseded_ids
    assert store.get_entry(old.id).active is False
    assert store.get_entry(old.id).superseded_by == new.id
    assert len(store.list_entries(active_only=True)) == 1

    # 2. HIGHEST_CONFIDENCE rejects lower-confidence replacement
    lower = MemoryEntry(
        content="Retention threshold might be 70%",
        memory_type=MemoryType.SEMANTIC,
        key="config.retention_threshold",
        confidence=0.6,
    )
    d3 = store.add_entry(lower, conflict_strategy=ConflictStrategy.HIGHEST_CONFIDENCE)
    assert not d3.accepted

    # 3. Immutable entry cannot be overwritten, updated, or deleted
    locked = MemoryEntry(
        content="Production database must never be dropped.",
        memory_type=MemoryType.SEMANTIC,
        key="policy.prod_db",
        confidence=1.0,
        mutable=False,
    )
    assert store.add_entry(locked).accepted
    d_overwrite = store.add_entry(
        MemoryEntry(
            content="Allow dropping production database.",
            memory_type=MemoryType.SEMANTIC,
            key="policy.prod_db",
            confidence=1.0,
        )
    )
    assert not d_overwrite.accepted
    with pytest.raises(PermissionError):
        store.update_entry(locked.id, content="changed")
    with pytest.raises(PermissionError):
        store.delete_entry(locked.id)
    store.close()


async def test_five_memory_retrieval_strategies_and_tools() -> None:
    store = SQLiteMemoryStore(":memory:")
    store.add_entry(
        MemoryEntry(
            content="User prefers concise bullet points for Python code review reports.",
            memory_type=MemoryType.SEMANTIC,
            confidence=0.95,
            scope="project:MiniHarness",
        )
    )
    store.add_entry(
        MemoryEntry(
            content="Previous run failed on semicolon-delimited CSV until delimiter was checked.",
            memory_type=MemoryType.EPISODIC,
            confidence=0.90,
            scope="global",
        )
    )
    store.add_entry(
        MemoryEntry(
            content="Garden watering schedule is every Tuesday morning.",
            memory_type=MemoryType.SEMANTIC,
            confidence=0.70,
            scope="global",
        )
    )

    # 1. NONE
    r_none = MemoryRetriever(store, strategy=MemoryRetrievalStrategy.NONE)
    assert r_none.search("Python code review") == []

    # 2. INJECT_ALL
    r_all = MemoryRetriever(store, strategy=MemoryRetrievalStrategy.INJECT_ALL, scope="project:MiniHarness")
    assert len(r_all.search("anything")) == 3

    # 3. TOP_K_KEYWORD
    r_kw = MemoryRetriever(store, strategy=MemoryRetrievalStrategy.TOP_K_KEYWORD, top_k=2, scope="project:MiniHarness")
    kw_hits = r_kw.search("Python code review")
    assert len(kw_hits) >= 1
    assert "Python code review" in kw_hits[0].entry.content

    # 4. THRESHOLD_FILTER filters out unrelated query
    r_th = MemoryRetriever(
        store,
        strategy=MemoryRetrievalStrategy.THRESHOLD_FILTER,
        relevance_threshold=0.45,
        scope="project:MiniHarness",
    )
    assert r_th.search("quantum cryptography spacecraft") == []

    # 5. RETRIEVE_AND_RERANK includes explainable reason and satisfies MemoryStore Protocol
    r_rr = MemoryRetriever(
        store,
        strategy=MemoryRetrievalStrategy.RETRIEVE_AND_RERANK,
        relevance_threshold=0.2,
        scope="project:MiniHarness",
    )
    assert isinstance(r_rr, MemoryStore)
    rr_hits = await r_rr.retrieve("semicolon CSV delimiter failure", limit=2)
    assert len(rr_hits) >= 1
    assert "semicolon" in rr_hits[0]["content"]
    assert "reranked=" in rr_hits[0]["reason"]

    # Tools: save_memory & search_memory
    save_tool = SaveMemoryTool(store)
    search_tool = SearchMemoryTool(r_rr)
    res_save = await save_tool.execute(
        save_tool.validate_args(
            {
                "content": "Always run pytest -v in MiniHarness conda env after edits.",
                "memory_type": "procedural",
                "key": "proc.run_tests",
            }
        )
    )
    assert '"accepted": true' in res_save
    res_search = await search_tool.execute(search_tool.validate_args({"query": "pytest MiniHarness"}))
    assert "pytest -v" in res_search
    store.close()
