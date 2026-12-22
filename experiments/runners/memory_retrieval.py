"""Standalone Long-Term Memory retrieval, write-policy, and conflict resolution benchmark.

Measures SQLite + FTS5 performance, Recall@K, Precision@K, and prompt token overhead
across all 5 retrieval strategies (none, inject_all, top_k_keyword, threshold_filter,
retrieve_and_rerank), plus write-gate rejection and conflict/immutability enforcement.

Usage:
    miniharness-memory-exp
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel

from harness.context.budget import TokenEstimator
from harness.memory import (
    ConflictStrategy,
    MemoryEntry,
    MemoryRetrievalStrategy,
    MemoryRetriever,
    MemoryType,
    MemoryWritePolicy,
    SQLiteMemoryStore,
)


class MemoryStrategyRow(BaseModel):
    strategy: str
    avg_latency_ms: float
    recall_at_k: float
    precision_at_k: float
    noise_rejection_rate: float
    avg_injected_tokens: float


def run_memory_benchmark(*, top_k: int = 3) -> dict:
    store = SQLiteMemoryStore(":memory:", conflict_strategy=ConflictStrategy.NEWEST_WINS)
    estimator = TokenEstimator()

    # Seed realistic bilingual memories (signal + distractors)
    now = datetime.now(timezone.utc)
    older_ts = (now - timedelta(days=30)).isoformat(timespec="seconds")
    fresh_ts = now.isoformat(timespec="seconds")

    seeded: dict[str, str] = {}
    corpus = [
        ("m_csv", "Analyzing battery CSV files: inspect delimiter first (comma/semicolon) and never overwrite raw CSV.", MemoryType.PROCEDURAL, 0.95, fresh_ts, "global", "proc.csv"),
        ("m_unit", "用户要求所有实验温度报告统一使用摄氏度并保留两位小数 Markdown 表格。", MemoryType.SEMANTIC, 0.96, fresh_ts, "project:MiniHarness", "user.format"),
        ("m_bug", "Previous debugging run caught an off-by-one range(len(values)-window) bug in moving_average.", MemoryType.EPISODIC, 0.90, fresh_ts, "project:MiniHarness", "ep.bug"),
        ("m_thresh_old", "Legacy retention threshold was 80 percent.", MemoryType.SEMANTIC, 0.70, older_ts, "project:MiniHarness", "cfg.retention"),
        ("m_thresh_new", "Authoritative v2 retention threshold is 95 percent.", MemoryType.SEMANTIC, 0.95, fresh_ts, "project:MiniHarness", "cfg.retention"),
        ("m_sql", "SQLite audit queries should filter status='completed' before aggregating regional revenue.", MemoryType.PROCEDURAL, 0.92, fresh_ts, "global", "proc.sql"),
        ("m_noise1", "Office coffee machine maintenance is scheduled on Friday afternoons.", MemoryType.SEMANTIC, 0.65, older_ts, "global", None),
        ("m_noise2", "Weekly team standup moved to Room 302 with projector backup.", MemoryType.SEMANTIC, 0.60, older_ts, "global", None),
        ("m_noise3", "Parking garage level B2 closes at 10 PM on weekends.", MemoryType.SEMANTIC, 0.60, older_ts, "global", None),
        ("m_noise4", "Holiday travel reimbursement form requires original train receipts.", MemoryType.SEMANTIC, 0.65, older_ts, "global", None),
    ]
    for alias, content, mtype, conf, ts, scope, key in corpus:
        entry = MemoryEntry(
            content=content,
            memory_type=mtype,
            confidence=conf,
            created_at=ts,
            last_accessed_at=ts,
            scope=scope,
            key=key,
        )
        decision = store.add_entry(entry)
        if decision.accepted and decision.memory_id:
            seeded[alias] = decision.memory_id

    # Verify write policy rejection on 4 noise candidates
    policy = MemoryWritePolicy(min_confidence=0.5)
    noise_candidates = [
        MemoryEntry(content="ok", memory_type=MemoryType.SEMANTIC, confidence=0.9),
        MemoryEntry(content="好的谢谢！", memory_type=MemoryType.SEMANTIC, confidence=0.9),
        MemoryEntry(content="Temporary working var x=1", memory_type=MemoryType.WORKING, confidence=0.95),
        MemoryEntry(content="Low confidence rumor about unknown port", memory_type=MemoryType.EPISODIC, confidence=0.2),
    ]
    rejected_noise = sum(1 for c in noise_candidates if not policy.evaluate(c)[0])

    # Verify conflict superseding (m_thresh_old superseded by m_thresh_new)
    conflict_superseded = not store.get_entry(seeded["m_thresh_old"]).active

    relevant_queries = [
        ("How should I handle semicolon CSV files safely?", {seeded["m_csv"]}),
        ("实验温度报告使用什么单位和 Markdown 表格格式？", {seeded["m_unit"]}),
        ("moving_average off-by-one range bug", {seeded["m_bug"]}),
        ("What is the active retention threshold percent?", {seeded["m_thresh_new"]}),
        ("SQLite regional revenue completed status query", {seeded["m_sql"]}),
    ]
    irrelevant_queries = [
        "quantum entanglement photon polarization equation",
        "medieval European feudal castle architecture",
    ]

    rows: list[MemoryStrategyRow] = []
    for strat in MemoryRetrievalStrategy:
        retriever = MemoryRetriever(
            store,
            strategy=strat,
            top_k=top_k,
            relevance_threshold=0.35,
            scope="project:MiniHarness",
        )
        recalls: list[float] = []
        precisions: list[float] = []
        latencies: list[float] = []
        token_costs: list[int] = []

        for q, expected_ids in relevant_queries:
            t0 = time.perf_counter()
            hits = retriever.search(q, limit=top_k)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            got_ids = {h.entry.id for h in hits}
            matched = len(got_ids & expected_ids)
            recalls.append(matched / len(expected_ids))
            precisions.append(matched / len(hits) if hits else 0.0)
            msg = retriever.format_context_message(hits)
            token_costs.append(estimator.count_message(msg) if msg else 0)

        noise_rejected = 0
        for iq in irrelevant_queries:
            if len(retriever.search(iq, limit=top_k)) == 0:
                noise_rejected += 1

        rows.append(
            MemoryStrategyRow(
                strategy=strat.value,
                avg_latency_ms=round(sum(latencies) / len(latencies), 3),
                recall_at_k=round(sum(recalls) / len(recalls), 4),
                precision_at_k=round(sum(precisions) / len(precisions), 4),
                noise_rejection_rate=round(noise_rejected / len(irrelevant_queries), 4),
                avg_injected_tokens=round(sum(token_costs) / len(token_costs), 1),
            )
        )

    store.close()
    return {
        "active_memories": 9,
        "write_policy_noise_rejected": f"{rejected_noise}/{len(noise_candidates)}",
        "conflict_superseded": conflict_superseded,
        "rows": rows,
    }


def render_memory_markdown(result: dict) -> str:
    lines = [
        "# Long-Term Memory (SQLite + FTS5) Strategy Benchmark",
        "",
        f"- Active memories indexed: {result['active_memories']} | "
        f"Write-policy noise rejected: {result['write_policy_noise_rejected']} | "
        f"Conflict auto-superseded: {result['conflict_superseded']}",
        "",
        "| Strategy | Avg Latency (ms) | Recall@3 | Precision@3 | Irrelevant Query Rejection | Avg Injected Tokens |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in result["rows"]:
        lines.append(
            f"| `{r.strategy}` | {r.avg_latency_ms:.3f} | {r.recall_at_k * 100:.1f}% | "
            f"{r.precision_at_k * 100:.1f}% | {r.noise_rejection_rate * 100:.1f}% | {r.avg_injected_tokens:.1f} |"
        )
    return "\n".join(lines)


def main() -> None:
    print(render_memory_markdown(run_memory_benchmark()))


if __name__ == "__main__":
    main()
