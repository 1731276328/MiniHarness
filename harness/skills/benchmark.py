"""Scalable Skill Routing Benchmark (10 to 100,000 simulated skills + real subset, Phase 4).

Directly implements the scalability experiment in ``project.md`` Section 7.2:
- Benchmarks simulated skill index sizes: 10, 100, 1,000, 10,000, 100,000.
- Embeds the 4 real annotated skills from ``skills/`` inside the index.
- Compares: ``inject_all``, ``keyword``, ``vector``, ``hybrid``, ``hierarchical``.
- Measures: index time, avg query latency (ms), Recall@K, Top-1 accuracy, and token cost.

Usage:
    miniharness-skill-bench --scales 10 100 1000 10000
    miniharness-skill-bench --scales 10 100 1000 10000 100000
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from pydantic import BaseModel

from harness.context.budget import TokenEstimator
from harness.skills.loader import SkillLoader
from harness.skills.models import SkillMetadata, SkillRoutingStrategy
from harness.skills.registry import SkillRegistry

_SYNTHETIC_DOMAINS: list[tuple[str, tuple[str, ...]]] = [
    ("devops", ("kubernetes", "docker", "terraform", "pipeline", "container", "deployment")),
    ("security", ("vulnerability", "firewall", "certificate", "encryption", "iam", "compliance")),
    ("finance", ("invoice", "ledger", "taxation", "forecast", "billing", "reconciliation")),
    ("ml-ops", ("checkpoint", "quantization", "distillation", "tokenizer", "inference", "serving")),
    ("databases", ("postgres", "migration", "sharding", "replication", "vacuum", "indexing")),
    ("networking", ("dns", "bgp", "tls", "proxy", "loadbalancer", "latency")),
    ("frontend", ("accessibility", "css", "bundler", "hydration", "routing", "storybook")),
    ("mobile", ("swiftui", "gradle", "push", "offline", "gesture", "profiler")),
    ("hardware", ("firmware", "uart", "spi", "oscilloscope", "pcb", "thermal")),
    ("operations", ("incident", "oncall", "runbook", "sla", "postmortem", "alerting")),
    ("legal", ("contract", "license", "gdpr", "privacy", "patent", "clause")),
    ("marketing", ("campaign", "funnel", "retention", "cohort", "attribution", "seo")),
]

# Annotated evaluation queries testing both exact keyword AND paraphrase/semantic queries
ANNOTATED_SKILL_QUERIES: list[tuple[str, str]] = [
    ("Analyze tabular CSV experimental sample capacity by group", "csv-analysis"),
    ("对表格数据按列做统计聚合分析，不要修改原始 csv 文件", "csv-analysis"),
    ("Audit Python source code for off-by-one bugs and static AST issues", "code-review"),
    ("帮我做一次 Python 代码审查，排查潜在缺陷和边界 bug", "code-review"),
    ("Synthesize multiple technical papers and experiment notes into a literature summary", "research-summary"),
    ("整理多篇论文和实验记录，生成结构化研究综述报告", "research-summary"),
    ("Generate publication-ready matplotlib bar chart and scatter figure", "data-visualization"),
    ("根据实验数据绘制清晰的可视化对比图表", "data-visualization"),
]


class SkillScaleBenchmarkRow(BaseModel):
    scale: int
    strategy: str
    index_ms: float
    avg_latency_ms: float
    recall_at_k: float
    top1_accuracy: float
    estimated_prompt_tokens: int


def generate_synthetic_skills(
    total_count: int,
    *,
    real_skills: list[SkillMetadata],
) -> list[SkillMetadata]:
    """Generate ``total_count`` skills combining real annotated skills with synthetic distractors."""
    items = list(real_skills)
    needed = max(0, total_count - len(items))
    n_domains = len(_SYNTHETIC_DOMAINS)

    for i in range(needed):
        domain, vocab = _SYNTHETIC_DOMAINS[i % n_domains]
        kw1 = vocab[i % len(vocab)]
        kw2 = vocab[(i // n_domains + 1) % len(vocab)]
        items.append(
            SkillMetadata(
                name=f"synth-{domain}-{i:06d}",
                domain=domain,
                description=f"Automated {domain} workflow #{i} for {kw1} and {kw2} operations.",
                use_cases=[f"{kw1} automation", f"{kw2} diagnostics", f"{domain} ops {i % 50}"],
                required_tools=["run_shell"],
            )
        )
    return items[:total_count]


def run_skill_scalability_benchmark(
    *,
    scales: list[int] | None = None,
    skills_root: Path | str = Path("skills"),
    top_k: int = 5,
    queries: list[tuple[str, str]] | None = None,
) -> list[SkillScaleBenchmarkRow]:
    """Evaluate all 5 routing strategies across increasing skill index sizes."""
    target_scales = scales or [10, 100, 1_000, 10_000]
    eval_queries = queries or ANNOTATED_SKILL_QUERIES
    real_skills = SkillLoader(skills_root).scan_metadata()
    if not real_skills:
        raise ValueError(f"No real skills found in '{skills_root}'.")

    estimator = TokenEstimator()
    rows: list[SkillScaleBenchmarkRow] = []

    strategies = [
        SkillRoutingStrategy.INJECT_ALL,
        SkillRoutingStrategy.KEYWORD,
        SkillRoutingStrategy.VECTOR,
        SkillRoutingStrategy.HYBRID,
        SkillRoutingStrategy.HIERARCHICAL,
    ]

    # Precompute average token cost per skill Tier-1 metadata entry
    sample_tokens = estimator.count_text(real_skills[0].index_text()) + 12

    for scale in target_scales:
        skills = generate_synthetic_skills(scale, real_skills=real_skills)
        registry = SkillRegistry()

        t_idx0 = time.perf_counter()
        registry.register_many(skills)
        registry.rebuild_index()
        index_ms = round((time.perf_counter() - t_idx0) * 1000.0, 2)

        for strat in strategies:
            if strat == SkillRoutingStrategy.INJECT_ALL:
                # Full injection puts ALL N skills into the prompt; recall is 1.0 if N fits,
                # but top-1 routing selection is effectively 1/N and token cost explodes linearly.
                t0 = time.perf_counter()
                _ = registry.search(eval_queries[0][0], limit=min(scale, 50), strategy=strat)
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
                rows.append(
                    SkillScaleBenchmarkRow(
                        scale=scale,
                        strategy=strat.value,
                        index_ms=0.0,
                        avg_latency_ms=elapsed_ms,
                        recall_at_k=1.0,
                        top1_accuracy=round(1.0 / max(1, scale), 4),
                        estimated_prompt_tokens=scale * sample_tokens,
                    )
                )
                continue

            hits_at_k = 0
            top1_hits = 0
            total_ms = 0.0

            for q_text, expected_name in eval_queries:
                t0 = time.perf_counter()
                matches = registry.search(q_text, limit=top_k, strategy=strat)
                total_ms += (time.perf_counter() - t0) * 1000.0
                names = [m.metadata.name for m in matches]
                if expected_name in names:
                    hits_at_k += 1
                if names and names[0] == expected_name:
                    top1_hits += 1

            n_q = max(1, len(eval_queries))
            rows.append(
                SkillScaleBenchmarkRow(
                    scale=scale,
                    strategy=strat.value,
                    index_ms=index_ms,
                    avg_latency_ms=round(total_ms / n_q, 3),
                    recall_at_k=round(hits_at_k / n_q, 4),
                    top1_accuracy=round(top1_hits / n_q, 4),
                    estimated_prompt_tokens=min(top_k, scale) * sample_tokens,
                )
            )
    return rows


def render_skill_benchmark_markdown(rows: list[SkillScaleBenchmarkRow], *, top_k: int = 5) -> str:
    lines = [
        f"# Phase 4 Skill Routing Scalability Benchmark (Top-{top_k})",
        "",
        f"| Scale | Strategy | Index Build (ms) | Avg Query (ms) | Recall@{top_k} | Top-1 Acc | Prompt Tokens (Tier-1) |",
        "| ---: | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in rows:
        lines.append(
            f"| {r.scale:,} | `{r.strategy}` | {r.index_ms:.1f} | {r.avg_latency_ms:.3f} | "
            f"{r.recall_at_k * 100:.1f}% | {r.top1_accuracy * 100:.1f}% | {r.estimated_prompt_tokens:,} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="miniharness-skill-bench",
        description="Benchmark Skill routing strategies from 10 to 100,000 skills.",
    )
    parser.add_argument(
        "--scales",
        type=int,
        nargs="+",
        default=[10, 100, 1_000, 10_000],
        help="Skill index sizes to benchmark (e.g., 10 100 1000 10000 100000).",
    )
    parser.add_argument(
        "--skills-dir",
        type=Path,
        default=Path("skills"),
        help="Directory containing real SKILL.md definitions.",
    )
    parser.add_argument("--top-k", type=int, default=5, help="Top-K cutoff for Recall@K (default: 5).")
    args = parser.parse_args()

    rows = run_skill_scalability_benchmark(
        scales=args.scales,
        skills_root=args.skills_dir,
        top_k=args.top_k,
    )
    print(render_skill_benchmark_markdown(rows, top_k=args.top_k))


if __name__ == "__main__":
    main()
