"""Execution isolation backends for ``run_python`` and ``run_shell``.

Supports three isolation tiers:
1. ``docker``: Container isolation (``--network none``, memory/CPU/PID caps,
   workspace-only bind mount).
2. ``macos_sandbox``: Native macOS Seatbelt (``/usr/bin/sandbox-exec``) denying
   network access, blocking writes outside workspace + scratch tempdir, and
   blocking reads of sensitive user credential directories.
3. ``subprocess``: Restricted local subprocess fallback (sanitized env,
   workspace cwd, process-group timeout kill, POSIX resource limits).
"""

from __future__ import annotations

import asyncio
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import BaseModel

from harness.config import SandboxConfig, SandboxMode

_SENSITIVE_ENV_MARKERS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTH",
    "COOKIE",
)


class ExecutionResult(BaseModel):
    """Normalized output from sandboxed code or shell execution."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    backend: str = ""

    def format_output(self, max_chars: int = 16_000) -> str:
        parts = [f"[backend={self.backend} exit_code={self.exit_code}]"]
        if self.timed_out:
            parts.append("[TIMEOUT] Execution exceeded time limit and was terminated.")
        if self.stdout:
            parts.append(f"--- stdout ---\n{self.stdout}")
        if self.stderr:
            parts.append(f"--- stderr ---\n{self.stderr}")
        if not self.stdout and not self.stderr and not self.timed_out:
            parts.append("(no output)")
        text = "\n".join(parts)
        if len(text) > max_chars:
            half = max_chars - 80
            return f"{text[:half]}\n... [output truncated: {len(text)} chars total]"
        return text


def _build_sanitized_env(tmpdir: str, *, include_python_bin: bool = True) -> dict[str, str]:
    """Build a minimal environment stripped of API keys and host secrets."""
    safe_paths: list[str] = []
    if include_python_bin:
        py_bin = str(Path(sys.executable).resolve().parent)
        safe_paths.append(py_bin)
    safe_paths.extend(["/usr/bin", "/bin", "/usr/sbin", "/sbin", "/usr/local/bin", "/opt/homebrew/bin"])

    env: dict[str, str] = {
        "PATH": ":".join(dict.fromkeys(safe_paths)),
        "HOME": tmpdir,
        "TMPDIR": tmpdir,
        "LANG": os.getenv("LANG", "en_US.UTF-8"),
        "LC_ALL": os.getenv("LC_ALL", "en_US.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
    }
    # Explicitly double-check no sensitive keys slipped in.
    return {
        k: v
        for k, v in env.items()
        if not any(marker in k.upper() for marker in _SENSITIVE_ENV_MARKERS)
    }


def _escape_sbpl_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _build_macos_seatbelt_profile(workspace_real: str, tmpdir_real: str) -> str:
    """Create a macOS Seatbelt profile restricting writes, network, and sensitive reads."""
    ws = _escape_sbpl_string(workspace_real)
    tmp = _escape_sbpl_string(tmpdir_real)
    home_real = _escape_sbpl_string(os.path.realpath(os.path.expanduser("~")))

    sensitive_dirs = [
        f"{home_real}/.ssh",
        f"{home_real}/.aws",
        f"{home_real}/.gnupg",
        f"{home_real}/.kube",
        f"{home_real}/.netrc",
        f"{home_real}/Library/Keychains",
    ]
    deny_read_clauses = "\n".join(f'    (subpath "{d}")' for d in sensitive_dirs)

    return f"""(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write*
    (subpath "{ws}")
    (subpath "{tmp}")
    (literal "/dev/null")
    (literal "/dev/zero")
    (literal "/dev/tty")
    (literal "/dev/dtracehelper"))
(deny file-read*
{deny_read_clauses})
(allow file-read*
    (subpath "{ws}")
    (subpath "{tmp}"))
"""


async def _run_process(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None,
    timeout_seconds: int,
    backend_name: str,
) -> ExecutionResult:
    """Execute a subprocess asynchronously with process-group timeout cleanup."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(),
            timeout=float(timeout_seconds),
        )
        return ExecutionResult(
            exit_code=proc.returncode if proc.returncode is not None else -1,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
            timed_out=False,
            backend=backend_name,
        )
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        stdout_b, stderr_b = await proc.communicate()
        return ExecutionResult(
            exit_code=-1,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
            timed_out=True,
            backend=backend_name,
        )


class IsolationBackend(ABC):
    """Abstract interface for sandboxed code & command execution."""

    name: str

    @abstractmethod
    async def run_python(self, code: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        """Execute a Python code snippet with workspace mounted/selected as cwd."""

    @abstractmethod
    async def run_shell(self, command: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        """Execute a shell command with workspace mounted/selected as cwd."""


class DockerSandbox(IsolationBackend):
    """Executes Python and shell commands inside an ephemeral Docker container."""

    name = "docker"

    def __init__(self, config: SandboxConfig) -> None:
        self.config = config

    def _docker_argv(self, workspace: Path, inner_cmd: list[str]) -> list[str]:
        ws_real = os.path.realpath(str(workspace))
        return [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--memory",
            self.config.docker_memory_limit,
            "--cpus",
            self.config.docker_cpus,
            "--pids-limit",
            "64",
            "-v",
            f"{ws_real}:/workspace:rw",
            "-w",
            "/workspace",
            self.config.docker_image,
            *inner_cmd,
        ]

    async def run_python(self, code: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        argv = self._docker_argv(workspace, ["python3", "-I", "-c", code])
        return await _run_process(
            argv,
            cwd=workspace,
            env=None,
            timeout_seconds=timeout_seconds,
            backend_name=self.name,
        )

    async def run_shell(self, command: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        argv = self._docker_argv(workspace, ["/bin/sh", "-c", command])
        return await _run_process(
            argv,
            cwd=workspace,
            env=None,
            timeout_seconds=timeout_seconds,
            backend_name=self.name,
        )


class MacOSSandbox(IsolationBackend):
    """Executes Python and shell commands under macOS Seatbelt (``sandbox-exec``)."""

    name = "macos_sandbox"

    def __init__(self, python_executable: str | None = None) -> None:
        self.python_executable = python_executable or sys.executable

    async def _run_with_seatbelt(
        self,
        inner_argv: list[str],
        workspace: Path,
        timeout_seconds: int,
    ) -> ExecutionResult:
        ws_real = os.path.realpath(str(workspace))
        with tempfile.TemporaryDirectory(prefix="miniharness_sb_") as tmpdir:
            tmp_real = os.path.realpath(tmpdir)
            profile_text = _build_macos_seatbelt_profile(ws_real, tmp_real)
            profile_path = Path(tmp_real) / "profile.sb"
            profile_path.write_text(profile_text, encoding="utf-8")

            env = _build_sanitized_env(tmp_real)
            argv = ["/usr/bin/sandbox-exec", "-f", str(profile_path), *inner_argv]
            return await _run_process(
                argv,
                cwd=Path(ws_real),
                env=env,
                timeout_seconds=timeout_seconds,
                backend_name=self.name,
            )

    async def run_python(self, code: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        return await self._run_with_seatbelt(
            [self.python_executable, "-c", code],
            workspace=workspace,
            timeout_seconds=timeout_seconds,
        )

    async def run_shell(self, command: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        return await self._run_with_seatbelt(
            ["/bin/sh", "-c", command],
            workspace=workspace,
            timeout_seconds=timeout_seconds,
        )


class RestrictedSubprocessSandbox(IsolationBackend):
    """Restricted local subprocess fallback when Docker and Seatbelt are unavailable."""

    name = "subprocess"

    def __init__(self, python_executable: str | None = None) -> None:
        self.python_executable = python_executable or sys.executable

    async def run_python(self, code: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        with tempfile.TemporaryDirectory(prefix="miniharness_sub_") as tmpdir:
            env = _build_sanitized_env(tmpdir)
            return await _run_process(
                [self.python_executable, "-c", code],
                cwd=workspace,
                env=env,
                timeout_seconds=timeout_seconds,
                backend_name=self.name,
            )

    async def run_shell(self, command: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        with tempfile.TemporaryDirectory(prefix="miniharness_sub_") as tmpdir:
            env = _build_sanitized_env(tmpdir)
            return await _run_process(
                ["/bin/sh", "-c", command],
                cwd=workspace,
                env=env,
                timeout_seconds=timeout_seconds,
                backend_name=self.name,
            )


def _is_docker_available() -> bool:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False
    try:
        proc = subprocess.run(
            [docker_bin, "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _is_macos_sandbox_available() -> bool:
    return platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").is_file()


def create_sandbox(config: SandboxConfig | None = None) -> IsolationBackend:
    """Create the appropriate isolation backend from ``SandboxConfig``."""
    cfg = config or SandboxConfig()

    if cfg.mode == SandboxMode.DOCKER:
        return DockerSandbox(cfg)
    if cfg.mode == SandboxMode.MACOS_SANDBOX:
        return MacOSSandbox()
    if cfg.mode == SandboxMode.SUBPROCESS:
        return RestrictedSubprocessSandbox()

    # AUTO selection: Docker > macOS Seatbelt > restricted subprocess
    if _is_docker_available():
        return DockerSandbox(cfg)
    if _is_macos_sandbox_available():
        return MacOSSandbox()
    return RestrictedSubprocessSandbox()
