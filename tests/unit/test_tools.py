"""Tests for WorkspaceGuard, ToolRegistry, and built-in filesystem/calculator tools."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.config import SandboxConfig, SandboxMode
from harness.exceptions import WorkspaceSecurityError
from harness.messages import ToolCall
from harness.tools import WorkspaceGuard, create_builtin_registry


def test_workspace_guard_blocks_traversal_and_symlinks(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")

    escape_link = ws / "escape_link.txt"
    escape_link.symlink_to(outside)

    guard = WorkspaceGuard(ws)

    # Valid path inside workspace
    inside = guard.resolve_path("sub/file.txt")
    assert inside.is_relative_to(ws.resolve())

    # Traversal blocked
    with pytest.raises(WorkspaceSecurityError):
        guard.resolve_path("../secret.txt")

    # Absolute path outside workspace blocked
    with pytest.raises(WorkspaceSecurityError):
        guard.resolve_path(str(outside))

    # Symlink escaping workspace blocked
    with pytest.raises(WorkspaceSecurityError):
        guard.resolve_path("escape_link.txt")


async def test_registry_schemas_and_validation(tmp_path: Path) -> None:
    registry = create_builtin_registry(
        tmp_path,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )

    expected_tools = [
        "calculate",
        "list_files",
        "read_file",
        "run_python",
        "run_shell",
        "search_files",
        "write_file",
    ]
    assert registry.list_names() == expected_tools
    schemas = registry.schemas()
    assert [s["function"]["name"] for s in schemas] == expected_tools

    # Unknown tool returns structured error
    missing = await registry.execute(ToolCall(id="c1", name="nonexistent", arguments={}))
    assert not missing.ok
    assert "not found" in (missing.error or "")

    # Invalid Pydantic args caught before execution
    bad_args = await registry.execute(ToolCall(id="c2", name="read_file", arguments={"start_line": 0}))
    assert not bad_args.ok
    assert "Invalid arguments" in (bad_args.error or "")

    # Parse error propagated cleanly
    bad_json = await registry.execute(
        ToolCall(id="c3", name="read_file", arguments={}, parse_error="Invalid JSON")
    )
    assert not bad_json.ok
    assert "Invalid JSON" in (bad_json.error or "")


async def test_filesystem_tools_roundtrip(tmp_path: Path) -> None:
    registry = create_builtin_registry(
        tmp_path,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )

    # write_file creates nested directories
    res_write = await registry.execute(
        ToolCall(
            id="w1",
            name="write_file",
            arguments={"path": "notes/info.txt", "content": "alpha\nbeta\ngamma\n"},
        )
    )
    assert res_write.ok

    # append mode
    res_append = await registry.execute(
        ToolCall(
            id="w2",
            name="write_file",
            arguments={"path": "notes/info.txt", "content": "delta\n", "append": True},
        )
    )
    assert res_append.ok

    # list_files recursive
    res_list = await registry.execute(
        ToolCall(id="l1", name="list_files", arguments={"path": ".", "recursive": True})
    )
    assert res_list.ok
    assert "notes/" in res_list.output
    assert "notes/info.txt" in res_list.output

    # read_file with line range
    res_read = await registry.execute(
        ToolCall(id="r1", name="read_file", arguments={"path": "notes/info.txt", "start_line": 2, "end_line": 3})
    )
    assert res_read.ok
    assert "2: beta" in res_read.output
    assert "3: gamma" in res_read.output
    assert "alpha" not in res_read.output

    # search_files substring & regex
    res_search = await registry.execute(
        ToolCall(id="s1", name="search_files", arguments={"query": "^g.*a$", "is_regex": True})
    )
    assert res_search.ok
    assert "notes/info.txt:3: gamma" in res_search.output

    # Security block via tool call returns ok=False instead of raising
    res_escape = await registry.execute(
        ToolCall(id="r2", name="read_file", arguments={"path": "../etc/passwd"})
    )
    assert not res_escape.ok
    assert "outside workspace" in (res_escape.error or "")


async def test_calculate_tool_safe_and_accurate(tmp_path: Path) -> None:
    registry = create_builtin_registry(
        tmp_path,
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )

    res1 = await registry.execute(
        ToolCall(id="m1", name="calculate", arguments={"expression": "(10 + 20) * 3 / 2"})
    )
    assert res1.ok
    assert float(res1.output) == pytest.approx(45.0)

    res2 = await registry.execute(
        ToolCall(id="m2", name="calculate", arguments={"expression": "mean([10, 20, 30]) + sqrt(16)"})
    )
    assert res2.ok
    assert float(res2.output) == pytest.approx(24.0)

    # Disallow arbitrary code execution
    res_bad = await registry.execute(
        ToolCall(id="m3", name="calculate", arguments={"expression": "__import__('os').system('echo pwn')"})
    )
    assert not res_bad.ok

    # Disallow huge exponent DoS
    res_pow = await registry.execute(
        ToolCall(id="m4", name="calculate", arguments={"expression": "2 ** 1000000"})
    )
    assert not res_pow.ok
