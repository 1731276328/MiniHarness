"""Tests for sandbox isolation backends (macOS Seatbelt, subprocess, Docker argv)."""

from __future__ import annotations

import os
import platform
from pathlib import Path

import pytest

from harness.config import SandboxConfig, SandboxMode
from harness.tools.sandbox import (
    DockerSandbox,
    MacOSSandbox,
    RestrictedSubprocessSandbox,
)


async def test_restricted_subprocess_runs_python_and_strips_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-super-secret-value")
    monkeypatch.setenv("MINIHARNESS_API_KEY", "mh-secret-value")

    sb = RestrictedSubprocessSandbox()
    res = await sb.run_python(
        "import os; print(os.getenv('OPENAI_API_KEY'), os.getenv('MINIHARNESS_API_KEY'))",
        workspace=tmp_path,
        timeout_seconds=10,
    )
    assert res.exit_code == 0
    assert res.stdout.strip() == "None None"
    assert "sk-super-secret" not in res.stdout


async def test_sandbox_enforces_timeout(tmp_path: Path) -> None:
    sb = RestrictedSubprocessSandbox()
    res = await sb.run_python(
        "import time; time.sleep(5)",
        workspace=tmp_path,
        timeout_seconds=1,
    )
    assert res.timed_out is True
    assert res.exit_code == -1


@pytest.mark.skipif(
    platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="macOS Seatbelt sandbox-exec only available on Darwin",
)
async def test_macos_sandbox_allows_workspace_and_blocks_outside_writes(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_target = outside / "escape.txt"

    sb = MacOSSandbox()

    # Writing INSIDE workspace must succeed
    ok_res = await sb.run_python(
        "from pathlib import Path; Path('inside.txt').write_text('ok'); print('wrote')",
        workspace=ws,
        timeout_seconds=10,
    )
    assert ok_res.exit_code == 0, f"stderr={ok_res.stderr}"
    assert (ws / "inside.txt").read_text(encoding="utf-8") == "ok"

    # Writing OUTSIDE workspace must be blocked by Seatbelt
    blocked_res = await sb.run_python(
        f"from pathlib import Path; Path({str(outside_target)!r}).write_text('escape')",
        workspace=ws,
        timeout_seconds=10,
    )
    assert blocked_res.exit_code != 0
    assert not outside_target.exists()

    # Shell command inside workspace works
    shell_res = await sb.run_shell("cat inside.txt", workspace=ws, timeout_seconds=10)
    assert shell_res.exit_code == 0
    assert shell_res.stdout.strip() == "ok"


def test_docker_sandbox_builds_isolated_command(tmp_path: Path) -> None:
    cfg = SandboxConfig(mode=SandboxMode.DOCKER, docker_image="python:3.12-slim")
    sb = DockerSandbox(cfg)
    argv = sb._docker_argv(tmp_path, ["python3", "-I", "-c", "print(1)"])

    assert argv[:4] == ["docker", "run", "--rm", "--network"]
    assert "none" in argv
    assert f"{os.path.realpath(str(tmp_path))}:/workspace:rw" in argv
    assert "python:3.12-slim" in argv
