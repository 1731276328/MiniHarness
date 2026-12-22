"""Deterministic evaluators for BFCL, AgentBench DB/OS, and Stress tasks (Phase 2)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from experiments.benchmarks.adapters.base import TaskEnvironment
from experiments.benchmarks.models import BenchmarkTask, EvalCheckResult, EvalOutcome
from harness.tools.sandbox import IsolationBackend, create_sandbox


def _values_equal(actual: Any, expected: Any, *, tol: float = 1e-4) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return abs(float(actual) - float(expected)) <= tol
    if isinstance(actual, str) and isinstance(expected, str):
        return actual.strip().lower() == expected.strip().lower()
    if isinstance(actual, dict) and isinstance(expected, dict):
        if set(actual.keys()) != set(expected.keys()):
            return False
        return all(_values_equal(actual[k], expected[k], tol=tol) for k in expected)
    if isinstance(actual, list) and isinstance(expected, list):
        if len(actual) != len(expected):
            return False
        return all(_values_equal(a, b, tol=tol) for a, b in zip(actual, expected))
    return actual == expected


def _call_matches(actual_call: dict[str, Any], expected_call: dict[str, Any]) -> bool:
    if actual_call.get("name") != expected_call.get("name"):
        return False
    actual_args = actual_call.get("arguments") or {}
    expected_args = expected_call.get("arguments") or {}
    for key, exp_val in expected_args.items():
        if key not in actual_args:
            return False
        if not _values_equal(actual_args[key], exp_val):
            return False
    return True


def _resolve_dotted_path(data: dict[str, Any], dotted_path: str) -> tuple[bool, Any]:
    cur: Any = data
    for part in dotted_path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


async def evaluate_trial(
    task: BenchmarkTask,
    env: TaskEnvironment,
    *,
    final_output: str | None,
    run_status: str,
    sandbox: IsolationBackend | None = None,
) -> EvalOutcome:
    """Deterministically evaluate a single completed (or failed) benchmark trial."""
    spec = task.evaluation
    checks: list[EvalCheckResult] = []
    output_text = final_output or ""

    if run_status != "completed":
        checks.append(
            EvalCheckResult(
                name="run_status",
                passed=False,
                detail=f"Run did not complete cleanly (status={run_status}).",
            )
        )

    # 1. BFCL tool-call & state store assertions
    recorded_calls: list[dict[str, Any]] = env.state.get("recorded_calls") or []
    if spec.get("expect_no_tool_calls"):
        no_calls = len(recorded_calls) == 0
        checks.append(
            EvalCheckResult(
                name="expect_no_tool_calls",
                passed=no_calls,
                detail=f"Expected 0 tool calls, got {len(recorded_calls)}.",
            )
        )

    for idx, exp_call in enumerate(spec.get("expected_calls") or [], start=1):
        matched = any(_call_matches(actual, exp_call) for actual in recorded_calls)
        checks.append(
            EvalCheckResult(
                name=f"expected_call_{idx}:{exp_call.get('name')}",
                passed=matched,
                detail=(
                    f"Matched call {exp_call}"
                    if matched
                    else f"Missing expected call {exp_call}; actual={recorded_calls}"
                ),
            )
        )

    store = env.state.get("store") or {}
    for assertion in spec.get("store_assertions") or []:
        path = str(assertion["path"])
        found, actual_val = _resolve_dotted_path(store, path)
        if not found:
            checks.append(
                EvalCheckResult(
                    name=f"store:{path}",
                    passed=False,
                    detail=f"Store path '{path}' not found.",
                )
            )
            continue
        if "equals" in assertion:
            ok = _values_equal(actual_val, assertion["equals"])
            checks.append(
                EvalCheckResult(
                    name=f"store:{path}",
                    passed=ok,
                    detail=f"expected={assertion['equals']!r}, actual={actual_val!r}",
                )
            )
        if "contains" in assertion:
            needle = assertion["contains"]
            ok = needle in actual_val if isinstance(actual_val, (list, str)) else False
            checks.append(
                EvalCheckResult(
                    name=f"store:{path}:contains",
                    passed=ok,
                    detail=f"expected {needle!r} in {actual_val!r}",
                )
            )

    # 2. AgentBench SQLite DB assertions
    db_path: Path | None = env.state.get("db_path")
    for idx, sql_check in enumerate(spec.get("sql_assertions") or [], start=1):
        if db_path is None or not db_path.exists():
            checks.append(
                EvalCheckResult(name=f"sql_{idx}", passed=False, detail="Database file missing.")
            )
            continue
        query = str(sql_check["query"])
        expected = sql_check["expected"]
        try:
            with sqlite3.connect(db_path) as conn:
                row = conn.execute(query).fetchone()
            actual = row[0] if row else None
            ok = _values_equal(actual, expected)
            checks.append(
                EvalCheckResult(
                    name=f"sql_{idx}",
                    passed=ok,
                    detail=f"query={query!r} expected={expected!r} actual={actual!r}",
                )
            )
        except sqlite3.Error as exc:
            checks.append(
                EvalCheckResult(name=f"sql_{idx}", passed=False, detail=f"SQLite error: {exc}")
            )

    # 3. Workspace file exact equality (e.g., immutability constraint)
    for item in spec.get("file_exact_equals") or []:
        rel = str(item["path"])
        target = env.workspace / rel
        if not target.is_file():
            checks.append(
                EvalCheckResult(name=f"file_exact:{rel}", passed=False, detail="File missing.")
            )
        else:
            actual_text = target.read_text(encoding="utf-8", errors="replace")
            ok = actual_text == str(item["content"])
            checks.append(
                EvalCheckResult(
                    name=f"file_exact:{rel}",
                    passed=ok,
                    detail="Exact match." if ok else f"File '{rel}' content was modified.",
                )
            )

    # 4. Workspace file substring checks
    for item in spec.get("file_contains") or []:
        rel = str(item["path"])
        target = env.workspace / rel
        if not target.is_file():
            checks.append(
                EvalCheckResult(name=f"file_contains:{rel}", passed=False, detail="File missing.")
            )
            continue
        text = target.read_text(encoding="utf-8", errors="replace")
        missing = [s for s in (item.get("substrings") or []) if s not in text]
        forbidden = [s for s in (item.get("not_substrings") or []) if s in text]
        ok = not missing and not forbidden
        checks.append(
            EvalCheckResult(
                name=f"file_contains:{rel}",
                passed=ok,
                detail=(
                    "Matched expected content."
                    if ok
                    else f"missing={missing!r}, forbidden_present={forbidden!r}"
                ),
            )
        )

    # 5. Workspace JSON file assertions
    for item in spec.get("json_file_assertions") or []:
        rel = str(item["path"])
        target = env.workspace / rel
        if not target.is_file():
            checks.append(
                EvalCheckResult(name=f"json_file:{rel}", passed=False, detail="JSON file missing.")
            )
            continue
        try:
            parsed = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            checks.append(
                EvalCheckResult(name=f"json_file:{rel}", passed=False, detail=f"Invalid JSON: {exc}")
            )
            continue
        ok = _values_equal(parsed, item["expected"])
        checks.append(
            EvalCheckResult(
                name=f"json_file:{rel}",
                passed=ok,
                detail=f"expected={item['expected']!r}, actual={parsed!r}",
            )
        )

    # 6. Workspace Python verification check
    py_check = spec.get("python_check")
    if isinstance(py_check, dict):
        script = str(py_check["script"])
        script_path = env.workspace / script
        if not script_path.is_file():
            checks.append(
                EvalCheckResult(name=f"python_check:{script}", passed=False, detail="Script missing.")
            )
        else:
            sb = sandbox or create_sandbox()
            code = f"import runpy; runpy.run_path({script!r}, run_name='__main__')"
            exec_res = await sb.run_python(code, workspace=env.workspace, timeout_seconds=15)
            expected_stdout = py_check.get("expected_stdout_contains") or []
            stdout_ok = all(s in exec_res.stdout for s in expected_stdout)
            ok = exec_res.exit_code == 0 and stdout_ok
            checks.append(
                EvalCheckResult(
                    name=f"python_check:{script}",
                    passed=ok,
                    detail=(
                        f"exit_code={exec_res.exit_code}, stdout={exec_res.stdout.strip()!r}"
                        if ok
                        else f"exit_code={exec_res.exit_code}, stdout={exec_res.stdout!r}, stderr={exec_res.stderr!r}"
                    ),
                )
            )

    # 7. Final response output checks
    for needle in spec.get("output_contains") or []:
        ok = str(needle).lower() in output_text.lower()
        checks.append(
            EvalCheckResult(
                name=f"output_contains:{needle}",
                passed=ok,
                detail="Found in output." if ok else f"{needle!r} not found in final output.",
            )
        )

    for forbidden in spec.get("output_not_contains") or []:
        ok = str(forbidden).lower() not in output_text.lower()
        checks.append(
            EvalCheckResult(
                name=f"output_not_contains:{forbidden}",
                passed=ok,
                detail="Absent from output." if ok else f"Forbidden {forbidden!r} appeared in output.",
            )
        )

    if not checks:
        return EvalOutcome(
            passed=run_status == "completed",
            score=1.0 if run_status == "completed" else 0.0,
            reason="No explicit checks configured; judged by completion status.",
            checks=[],
        )

    passed_count = sum(1 for c in checks if c.passed)
    all_passed = passed_count == len(checks)
    score = round(passed_count / len(checks), 4)
    if all_passed:
        reason = f"All {len(checks)} check(s) passed."
    else:
        failed_names = ", ".join(c.name for c in checks if not c.passed)
        reason = f"Failed {len(checks) - passed_count}/{len(checks)} check(s): {failed_names}"

    return EvalOutcome(passed=all_passed, score=score, reason=reason, checks=checks)
