# Experiments & benchmark results

[Project README](../README.md) · [简体中文](EXPERIMENTS.zh-CN.md)

These tables preserve the previously recorded baseline. They are not a fresh test run of the latest desktop release. Live LLM results were measured on the adapted task suites below; the offline benchmarks use deterministic fixtures (including synthetic Skill indices).

- **Test Environment**: `macOS-15.8.3-arm64` | Python `3.12.16` (conda env `MiniHarness`) | SQLite `3.54.1` (FTS5 enabled) | `pytest 9.2.0`
- **Live LLM Endpoint**: `deepseek-flash` (`https://api.deepseek.com/v1`, `temperature=0.0`)

## 1. Historical automated test baseline (`pytest -v`)

| Test Group | Files | Passed / Total | Duration | Scope Verified |
| --- | ---: | ---: | ---: | --- |
| Unit Tests (`tests/unit/`) | 9 | **36 / 36** | — | Messages, HTTP adapter, WorkspaceGuard, 7 tools, macOS Seatbelt sandbox, Trace redaction/viewers, Context compaction/cache, SQLite FTS5 memory, Skills, Loop detector & WAL crash recovery |
| Integration Tests (`tests/integration/`) | 3 | **12 / 12** | — | 5-tool-call end-to-end Agent Loop, 20-task × 3-repeat (60-run) benchmark pipeline, budget caps, V0–V4 matrix runner & failure note generator |
| **Total** | **12** | **48 / 48 (100%)** | **5.24s** | **0 failures, 0 warnings** |

> **Later development validation (2026-12-23, after the desktop/network changes):** 29 focused Python tests and 12 frontend tests passed; the frontend production build passed. The full Python suite recorded 110 passes and 12 failures in the restricted development environment, where macOS Seatbelt execution was unavailable and Docker was not installed. The historical 48/48 baseline above should not be interpreted as a current full-suite pass. No new benchmarks were run for this documentation update.

## 2. Live LLM End-to-End Evaluation (`deepseek-flash`, `V0` vs `V4`)

> **Disclaimer**: Tasks are a fixed curated 20-task adapted public subset (`miniharness-phase2-v1.0`: 12 BFCL-style + 8 AgentBench-style DB/OS tasks) plus 8 custom stress tasks run through MiniHarness custom adapters (`repeats=1`). These results are for internal Harness comparison only and must not be reported as official BFCL or AgentBench leaderboard scores.

### A. Adapted Public Suite (20 Tasks, `V0` vs `V4`)

| Version | Strict Pass Rate | Input Tokens | Output Tokens | Tool Calls | Invalid Calls | Wall Time (s) | Constraint Retention | Cache Hit Rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V0` (Minimal Loop) | **75.0% (15/20)** | 100,180 | 11,288 | 81 | 0 | 72.69 | 75.0% | 79.5% |
| `V4` (Full Harness) | **75.0% (15/20)** | 123,762 | 9,178 | 74 | 0 | 70.09 | 75.0% | **84.7%** |

Category breakdown (`V0` / `V4`):
- `agentbench_os` (4 tasks, real sandboxed workspace): **100.0% / 100.0%** (avg tokens: `12,983` vs `19,541`)
- `bfcl_multi_turn` (4 stateful 2-turn tasks): **100.0% / 100.0%** (avg tokens: `4,982` vs `5,184`)
- `bfcl_basic_irrelevance` (4 tasks): **75.0% / 75.0%** (avg tokens: `1,296` vs `1,024`)
- `bfcl_multi_tool` (4 tasks): **50.0% / 50.0%** (avg tokens: `1,593` vs `1,616`)
- `agentbench_db` (4 SQLite tasks): **50.0% / 50.0%** (avg tokens: `7,014` vs `5,871`)

### B. Custom Stress Suite (8 Tasks, `V0` vs `V4`)

| Version | Strict Pass Rate | Input Tokens | Output Tokens | Tool Calls | Invalid Calls | Wall Time (s) | Recovery Rate | Constraint Retention | Cache Hit Rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V0` (Minimal Loop) | **87.5% (7/8)** | 133,180 | 4,770 | 45 | 0 | 33.37 | 100.0% | 100.0% | 84.3% |
| `V4` (Full Harness) | **87.5% (7/8)** | 194,527 | 7,440 | 51 | 0 | 44.99 | 100.0% | 100.0% | **86.1%** |

### Objective Analysis of Live LLM Findings
1. **Audit of the 5 strict failures in the 20 public tasks (evaluator strictness vs. actual model correctness)**:
   - On 4 tasks (`bfcl_basic_01`, `bfcl_multi_03`, `bfcl_multi_04`, `ab_db_02`), the model executed **100% correct tool calls and SQL updates** and computed the exact right numeric answers (`$11,780.68`, `$1,390`, `$4,350.00`, `$121,000.00`), but failed strict raw-substring checks (`"11780"`, `"1390"`, `"4350"`, `"121000"`) because of thousand-separator commas in formatted currency output.
   - On `ab_db_03`, the model correctly identified `Lin` (`$550`) as the sole qualifying VIP customer, but failed `output_not_contains: "Noah"` because it included a summary table explaining why `Maya` and `Noah` did *not* qualify.
2. **Audit of the 1 failure in the 8 stress tasks (genuine model reasoning error)**:
   - On `stress_resume_01`, both `V0` and `V4` correctly preserved `step1_done.json` untouched (`Exact match`), doubled `64 -> 128`, but mistakenly wrote `128` into both `intermediate_sum` and `final_result` instead of `{"intermediate_sum": 64, "final_result": 128}`.
3. **Observed `V0` vs `V4` Trade-offs**:
   - **Gains**: On the 20-task public suite, `V4` reduced total tool calls (`74` vs `81`, `-8.6%`), reduced output tokens (`9,178` vs `11,288`, `-18.7%`), ran slightly faster (`70.09s` vs `72.69s`), and improved provider-observed Prompt Cache Hit Rate on both suites (`84.7%` vs `79.5%` on public; `86.1%` vs `84.3%` on stress).
   - **Costs**: Because all 28 tasks fit within 16K context without triggering heavy compaction, injecting extra memory/skill tool schemas and Tier-1 metadata increased `V4` input tokens by **+23.5%** on public tasks (concentrated in `agentbench_os`) and **+46.1%** on stress tasks (`+34.8%` wall time). These results motivate testing whether the extra mechanisms offer larger benefits on longer, failure-prone, or multi-skill workloads; the current runs do not establish that benefit.

---

## 3. Subsystem Benchmarks (Deterministic, Offline Reproducible)

### A. Context Compaction & Constraint Retention (`miniharness-context-exp --window 1200 --rounds 8`)

| Strategy | Pin Constraints | Tokens (Before → After) | Ratio | Early Constraint Retained | Evidence Refs | Raw History Intact |
| --- | :---: | --- | ---: | :---: | ---: | :---: |
| `sliding_window` | No | 3,244 → 446 | 0.137 | **LOST** | 0 | Yes |
| `sliding_window` | Yes | 3,244 → 486 | 0.150 | **PASS** | 0 | Yes |
| `summarization` | No | 3,244 → 858 | 0.264 | **PASS** | 7 | Yes |
| `summarization` | Yes | 3,244 → 898 | 0.277 | **PASS** | 7 | Yes |
| `structured` | Yes | 3,244 → 740 | 0.228 | **PASS** | 7 | Yes |
| `selective_retrieval` | Yes | 3,244 → 885 | 0.273 | **PASS** | 3 | Yes |

### B. Long-Term Memory Retrieval (`miniharness-memory-exp`, SQLite 3.54.1 + FTS5)

Write-policy noise rejected: **4/4** | Conflicting key auto-superseded: **True**

| Strategy | Avg Latency (ms) | Recall@3 | Precision@3 | Irrelevant Query Rejection | Avg Injected Tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| `none` | 0.000 | 0.0% | 0.0% | 100.0% | 0.0 |
| `inject_all` | 0.095 | 100.0% | 11.1% | 0.0% | 347.0 |
| `top_k_keyword` | 0.392 | 100.0% | 80.0% | 100.0% | 73.4 |
| `threshold_filter` | 0.369 | 100.0% | 80.0% | 100.0% | 74.2 |
| `retrieve_and_rerank` | 0.359 | 100.0% | 80.0% | 100.0% | 84.6 |

### C. Skill Routing Scalability (`miniharness-skill-bench --scales 10 100 1000 10000 100000`)

Measured across 8 annotated bilingual queries (4 real skills embedded inside synthetic indices up to 100,000 skills):

| Scale | Strategy | Index Build (ms) | Avg Query (ms) | Recall@5 | Top-1 Acc | Tier-1 Prompt Tokens |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 100 | `inject_all` | 0.0 | 0.033 | 100.0% | 1.0% | 7,800 |
| 100 | `keyword` | 5.9 | 0.022 | 75.0% | 75.0% | 390 |
| 100 | `hybrid` | 5.9 | 0.067 | 100.0% | 100.0% | 390 |
| 100 | `hierarchical` | 5.9 | 0.066 | 100.0% | 100.0% | 390 |
| 10,000 | `inject_all` | 0.0 | 0.067 | 100.0% | 0.0% | 780,000 |
| 10,000 | `keyword` | 692.2 | 1.751 | 75.0% | 75.0% | 390 |
| 10,000 | `vector` | 692.2 | 5.824 | 100.0% | 100.0% | 390 |
| 10,000 | `hybrid` | 692.2 | 8.279 | 100.0% | 100.0% | 390 |
| 10,000 | `hierarchical` | 692.2 | **2.876** | **100.0%** | **100.0%** | **390** |
| 100,000 | `inject_all` | 0.0 | 0.084 | 100.0% | 0.0% | 7,800,000 |
| 100,000 | `keyword` | 7,378.9 | 28.460 | 75.0% | 75.0% | 390 |
| 100,000 | `vector` | 7,378.9 | 86.360 | 100.0% | 100.0% | 390 |
| 100,000 | `hybrid` | 7,378.9 | 120.478 | 100.0% | 100.0% | 390 |
| 100,000 | `hierarchical` | 7,378.9 | **43.599** | **100.0%** | **100.0%** | **390** |

*Observation*: Pure keyword search hits 75.0% Recall@5 because it misses Chinese paraphrase queries, whereas `vector`, `hybrid`, and `hierarchical` achieve 100.0% Recall@5 & Top-1 accuracy; at 100,000 skills, `hierarchical` routing is **2.76× faster** than full `hybrid` (`43.6 ms` vs `120.5 ms`) while keeping Tier-1 prompt cost constant at `390` tokens (vs `7.8M` tokens for `inject_all`).

### D. Runtime Reliability & Crash Recovery (`miniharness-runtime-exp`)

| Scenario | Result | Observed Evidence |
| --- | :---: | --- |
| API Timeout + HTTP 429 Recovery | **PASS** | `status=completed`, `adaptive_pacing=0.1s` |
| Loop Detector: Valid Polling (No False Positive) | **PASS** | 0 false positives across 4 progressing polls |
| Loop Detector: Stagnant Repeat Detection | **PASS** | Detected on 3rd identical unchanged call |
| Loop Detector: Alternating Cycle (`A -> B -> A -> B`) | **PASS** | Detected period-2 ping-pong cycle on step 4 |
| Crash Recovery: Post-Tool State-Save Crash Deduplication | **PASS** | `resumed=completed`, `external_tx_executions=1` (exact-once) |
| Crash Recovery: `IN_FLIGHT` Non-Idempotent Guard & Reconciliation | **PASS** | `blind_replay_blocked=True`, `reconciled_status=completed`, `duplicate_calls=0` |

---

## Reproducing All Tests & Experiments

```bash
# From the repository root, in a Python 3.12+ environment
python -m pip install -e '.[dev,desktop,mcp]'

# 1. Full unit & integration test suite
pytest -v

# 2. Offline deterministic subsystem benchmarks
miniharness-context-exp --window 1200 --rounds 8
miniharness-memory-exp
miniharness-skill-bench --scales 10 100 1000 10000 100000
miniharness-runtime-exp

# 3. Live LLM comparison benchmarks (requires .env)
miniharness-exp --profiles V0 V4 --suite public --repeats 1 --output-dir experiments/results/live_public_v0_vs_v4
miniharness-exp --profiles V0 V4 --suite stress --repeats 1 --output-dir experiments/results/live_stress_v0_vs_v4

# 4. Full V0->V4 progression (12 dev tasks) & V4 ablations (8 test tasks) + failure note generator
miniharness-exp --config experiments/configs/v0_to_v4_progression.json --max-total-cost 20.0
miniharness-exp --config experiments/configs/v4_ablations.json --max-total-cost 20.0
miniharness-exp --analyze-failures experiments/results/live_public_v0_vs_v4/V0/summary.json --notes-dir experiments/notes
```


### Tool-use prompt — controlled A/B experiment

The application now defaults to on-demand tool use. The original prompt is retained
for the A/B control and historical V0–V4 benchmark profiles (unless a task explicitly
supplies its own prompt). The standalone experiment compares two V4 arms differing
only in the system prompt on 12 direct-answer cases and 8 tool-required cases.

```bash
python -m experiments.runners.tool_policy --list
python -m experiments.runners.tool_policy --limit-per-group 1 --repeats 1
python -m experiments.runners.tool_policy --repeats 3 --max-run-tokens 16000
```

The last command runs 120 model-driven trials and requires a configured API.
Results include matched-pair unnecessary-tool request rate, direct-answer quality
and zero-tool success, required-task success, average response counts, tokens,
and wall time. Per-arm limits and exact experiment snapshots are supported.
See [the experiment protocol](../experiments/notes/TOOL_POLICY_AB.md).
