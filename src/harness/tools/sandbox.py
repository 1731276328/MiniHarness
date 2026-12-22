"""Execution isolation backends for ``run_python`` and ``run_shell``.

Security levels are explicitly classified and enforced (H-04):
1. ``STRONG_CONTAINER`` (``DockerSandbox``):
   Container rootfs isolation (``--read-only``, ``--cap-drop ALL``,
   ``--security-opt no-new-privileges``, ``--network none``, memory/CPU/PIDs caps,
   workspace-only bind mount).
2. ``OS_SANDBOX`` (``MacOSSandbox``):
   macOS Seatbelt (``/usr/bin/sandbox-exec``) denying all network access, denying
   all writes outside workspace + scratch tempdir, default-denying file-read-data
   across the user's home directory and temporary directories outside workspace +
   scratch tempdir, plus POSIX resource limits (CPU, file size, open files).
3. ``UNISOLATED_LOCAL`` (``RestrictedSubprocessSandbox``):
   NO filesystem or network isolation—only sanitized environment, workspace cwd,
   timeout process-group termination, and POSIX resource limits. NEVER selected
   automatically unless ``SandboxConfig.allow_unsafe_fallback=True``.
"""

from __future__ import annotations

import asyncio
import os
import platform
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import warnings
from abc import ABC, abstractmethod
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

from harness.config import SandboxConfig, SandboxMode
from harness.exceptions import SandboxUnavailableError
from harness.tools.base import ToolResult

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

_SANDBOX_DENIAL_MARKERS = (
    "operation not permitted",
    "sandbox-exec:",
    "permission denied",
    "permissionerror",
    "read-only file system",
    "network is unreachable",
    "network is down",
    "nodename nor servname provided",
    "temporary failure in name resolution",
)


class SandboxSecurityLevel(StrEnum):
    """Explicit security tier for each execution backend."""

    STRONG_CONTAINER = "strong_container"
    OS_SANDBOX = "os_sandbox"
    UNISOLATED_LOCAL = "unisolated_local"


class ExecutionResult(BaseModel):
    """Normalized output from sandboxed code or shell execution."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    sandbox_denied: bool = False
    backend: str = ""
    security_level: SandboxSecurityLevel = SandboxSecurityLevel.UNISOLATED_LOCAL

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.sandbox_denied

    @property
    def failure_kind(self) -> str | None:
        if self.timed_out:
            return "timeout"
        if self.sandbox_denied:
            return "sandbox_denied"
        if self.exit_code != 0:
            return "nonzero_exit"
        return None

    def format_output(self, max_chars: int = 16_000) -> str:
        header = (
            f"[backend={self.backend} security={self.security_level.value} "
            f"exit_code={self.exit_code}]"
        )
        parts = [header]
        if self.security_level == SandboxSecurityLevel.UNISOLATED_LOCAL:
            parts.append(
                "[WARNING] Running in UNISOLATED_LOCAL mode (no filesystem or network isolation)."
            )
        if self.timed_out:
            parts.append("[TIMEOUT] Execution exceeded time limit and was terminated.")
        if self.sandbox_denied:
            parts.append("[SANDBOX_DENIED] Operation blocked by sandbox security policy.")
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

    def to_tool_result(self, *, max_chars: int = 16_000) -> ToolResult:
        """Convert process execution status into an accurate structured ``ToolResult`` (H-01)."""
        formatted = self.format_output(max_chars=max_chars)
        meta = {
            "backend": self.backend,
            "security_level": self.security_level.value,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "sandbox_denied": self.sandbox_denied,
            "failure_kind": self.failure_kind,
        }
        if self.ok:
            return ToolResult(ok=True, output=formatted, metadata=meta)

        if self.timed_out:
            err = f"Execution timed out (backend={self.backend}, exit_code={self.exit_code})."
        elif self.sandbox_denied:
            err = (
                f"Sandbox denied operation (backend={self.backend}, "
                f"security={self.security_level.value}, exit_code={self.exit_code})."
            )
        else:
            err = f"Process exited with non-zero status {self.exit_code} (backend={self.backend})."

        return ToolResult(ok=False, output=formatted, error=err, metadata=meta)


def _detect_sandbox_denial(
    *,
    exit_code: int,
    stderr: str,
    security_level: SandboxSecurityLevel,
) -> bool:
    if exit_code == 0 or security_level == SandboxSecurityLevel.UNISOLATED_LOCAL:
        return False
    lower = stderr.lower()
    return any(marker in lower for marker in _SANDBOX_DENIAL_MARKERS)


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
    return {
        k: v
        for k, v in env.items()
        if not any(marker in k.upper() for marker in _SENSITIVE_ENV_MARKERS)
    }


def _escape_sbpl_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _build_macos_seatbelt_profile(
    workspace_real: str,
    tmpdir_real: str,
    python_executable: str | None = None,
) -> str:
    """Create a hardened macOS Seatbelt profile (default-deny home & temp reads, no network, workspace-only writes).

    Uses ``file-read-data`` default-deny across the user's entire home directory,
    ``/private/tmp``, and ``/private/var/folders`` while preserving ``file-read-metadata``
    for ancestor path resolution, then explicitly allowlisting only the assigned
    workspace, per-run scratch tmpdir, and Python runtime prefix if located under home.
    """
    ws = _escape_sbpl_string(workspace_real)
    tmp = _escape_sbpl_string(tmpdir_real)
    home_real = _escape_sbpl_string(os.path.realpath(os.path.expanduser("~")))

    extra_read_allows: list[str] = []
    for candidate in (sys.prefix, sys.base_prefix, python_executable):
        if not candidate:
            continue
        real_c = os.path.realpath(str(candidate))
        if real_c.startswith(os.path.realpath(os.path.expanduser("~"))):
            escaped = _escape_sbpl_string(real_c)
            if escaped not in extra_read_allows:
                extra_read_allows.append(escaped)

    extra_clauses = "\n".join(f'    (subpath "{p}")' for p in extra_read_allows)
    if extra_clauses:
        extra_clauses = "\n" + extra_clauses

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
(deny file-read-data
    (subpath "{home_real}")
    (subpath "/private/tmp")
    (subpath "/private/var/folders")
    (literal "/private/etc/master.passwd")
    (literal "/private/etc/sudoers"))
(allow file-read-data
    (subpath "{ws}")
    (subpath "{tmp}"){extra_clauses})
"""


def _make_rlimit_preexec(
    *,
    timeout_seconds: int,
    max_file_size_bytes: int,
    max_open_files: int,
):
    """Build a POSIX ``preexec_fn`` setting process-group isolation and resource limits."""

    def _apply() -> None:
        os.setsid()
        cpu_limit = max(2, int(timeout_seconds) + 2)
        try:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit + 2))
        except (OSError, ValueError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_FSIZE, (max_file_size_bytes, max_file_size_bytes))
        except (OSError, ValueError):
            pass
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            target = min(max_open_files, hard) if hard != resource.RLIM_INFINITY else max_open_files
            if target > 0:
                resource.setrlimit(resource.RLIMIT_NOFILE, (target, target))
        except (OSError, ValueError):
            pass

    return _apply


async def _run_process(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None,
    timeout_seconds: int,
    backend_name: str,
    security_level: SandboxSecurityLevel,
    apply_rlimits: bool = True,
    max_file_size_bytes: int = 64 * 1024 * 1024,
    max_open_files: int = 256,
) -> ExecutionResult:
    """Execute a subprocess asynchronously with process-group timeout kill and optional rlimits."""
    preexec = (
        _make_rlimit_preexec(
            timeout_seconds=timeout_seconds,
            max_file_size_bytes=max_file_size_bytes,
            max_open_files=max_open_files,
        )
        if apply_rlimits and os.name == "posix"
        else None
    )

    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=(preexec is None),
        preexec_fn=preexec,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(),
            timeout=float(timeout_seconds),
        )
        exit_code = proc.returncode if proc.returncode is not None else -1
        stderr_text = stderr_b.decode("utf-8", errors="replace")
        return ExecutionResult(
            exit_code=exit_code,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_text,
            timed_out=False,
            sandbox_denied=_detect_sandbox_denial(
                exit_code=exit_code,
                stderr=stderr_text,
                security_level=security_level,
            ),
            backend=backend_name,
            security_level=security_level,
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
            sandbox_denied=False,
            backend=backend_name,
            security_level=security_level,
        )


class IsolationBackend(ABC):
    """Abstract interface for sandboxed code & command execution."""

    name: str
    security_level: SandboxSecurityLevel

    @abstractmethod
    def capabilities_summary(self) -> str:
        """Human-readable, accurate description of the backend's actual isolation guarantees."""

    @abstractmethod
    async def run_python(self, code: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        """Execute a Python code snippet with workspace mounted/selected as cwd."""

    @abstractmethod
    async def run_shell(self, command: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        """Execute a shell command with workspace mounted/selected as cwd."""


class DockerSandbox(IsolationBackend):
    """Executes Python and shell commands inside a hardened ephemeral Docker container."""

    name = "docker"
    security_level = SandboxSecurityLevel.STRONG_CONTAINER

    def __init__(self, config: SandboxConfig) -> None:
        self.config = config

    def capabilities_summary(self) -> str:
        return (
            "Container isolation (Docker: read-only rootfs, no network, dropped capabilities, "
            "workspace-only bind mount, memory/CPU/PID limits)."
        )

    def _docker_argv(self, workspace: Path, inner_cmd: list[str]) -> list[str]:
        ws_real = os.path.realpath(str(workspace))
        return [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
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
            security_level=self.security_level,
            apply_rlimits=False,
        )

    async def run_shell(self, command: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        argv = self._docker_argv(workspace, ["/bin/sh", "-c", command])
        return await _run_process(
            argv,
            cwd=workspace,
            env=None,
            timeout_seconds=timeout_seconds,
            backend_name=self.name,
            security_level=self.security_level,
            apply_rlimits=False,
        )


class MacOSSandbox(IsolationBackend):
    """Executes Python and shell commands under hardened macOS Seatbelt (``sandbox-exec``)."""

    name = "macos_sandbox"
    security_level = SandboxSecurityLevel.OS_SANDBOX

    def __init__(
        self,
        python_executable: str | None = None,
        config: SandboxConfig | None = None,
    ) -> None:
        self.python_executable = python_executable or sys.executable
        self.config = config or SandboxConfig()

    def capabilities_summary(self) -> str:
        return (
            "OS-level sandbox (macOS Seatbelt: network denied, writes restricted to workspace & "
            "per-run tmpdir, home/tmp reads outside workspace denied, POSIX CPU/file/FD limits)."
        )

    async def _run_with_seatbelt(
        self,
        inner_argv: list[str],
        workspace: Path,
        timeout_seconds: int,
    ) -> ExecutionResult:
        ws_real = os.path.realpath(str(workspace))
        with tempfile.TemporaryDirectory(prefix="miniharness_sb_") as tmpdir:
            tmp_real = os.path.realpath(tmpdir)
            profile_text = _build_macos_seatbelt_profile(
                ws_real,
                tmp_real,
                python_executable=self.python_executable,
            )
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
                security_level=self.security_level,
                apply_rlimits=True,
                max_file_size_bytes=self.config.max_file_size_bytes,
                max_open_files=self.config.max_open_files,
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
    """Unisolated local subprocess backend (NO filesystem or network isolation).

    Only provides sanitized environment variables, workspace ``cwd``, timeout
    termination, and POSIX ``rlimit`` caps. Requires explicit authorization
    (``SandboxConfig.allow_unsafe_fallback=True``).
    """

    name = "subprocess"
    security_level = SandboxSecurityLevel.UNISOLATED_LOCAL

    def __init__(
        self,
        python_executable: str | None = None,
        config: SandboxConfig | None = None,
    ) -> None:
        self.python_executable = python_executable or sys.executable
        self.config = config or SandboxConfig()

    def capabilities_summary(self) -> str:
        return (
            "UNISOLATED local subprocess (sanitized env, timeout, and POSIX rlimits ONLY; "
            "NO filesystem or network isolation)."
        )

    async def run_python(self, code: str, workspace: Path, timeout_seconds: int) -> ExecutionResult:
        with tempfile.TemporaryDirectory(prefix="miniharness_sub_") as tmpdir:
            env = _build_sanitized_env(tmpdir)
            return await _run_process(
                [self.python_executable, "-c", code],
                cwd=workspace,
                env=env,
                timeout_seconds=timeout_seconds,
                backend_name=self.name,
                security_level=self.security_level,
                apply_rlimits=True,
                max_file_size_bytes=self.config.max_file_size_bytes,
                max_open_files=self.config.max_open_files,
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
                security_level=self.security_level,
                apply_rlimits=True,
                max_file_size_bytes=self.config.max_file_size_bytes,
                max_open_files=self.config.max_open_files,
            )


def probe_docker_sandbox(image: str = "python:3.12-slim") -> tuple[bool, str]:
    """Verify real Docker daemon reachability and container execution permission."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False, "docker binary not found in PATH."
    try:
        info = subprocess.run(
            [docker_bin, "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=3.0,
            check=False,
        )
        if info.returncode != 0:
            return False, f"docker daemon unreachable: {info.stderr.decode(errors='replace').strip()[:160]}"
        probe = subprocess.run(
            [docker_bin, "run", "--rm", "--network", "none", image, "/bin/sh", "-c", "echo ok"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10.0,
            check=False,
        )
        if probe.returncode == 0 and b"ok" in probe.stdout:
            return True, f"Docker container probe succeeded with image '{image}'."
        return (
            False,
            f"Docker container execution failed (code={probe.returncode}): "
            f"{probe.stderr.decode(errors='replace').strip()[:160]}",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Docker probe exception: {exc}"


def probe_macos_sandbox() -> tuple[bool, str]:
    """Verify real macOS Seatbelt execution permission via a live probe command."""
    if platform.system() != "Darwin":
        return False, f"Unsupported OS for macOS Seatbelt: {platform.system()}."
    if not Path("/usr/bin/sandbox-exec").is_file():
        return False, "/usr/bin/sandbox-exec not found."
    try:
        probe = subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                "(version 1)(allow default)(deny network*)",
                "/bin/sh",
                "-c",
                "echo ok",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=3.0,
            check=False,
        )
        if probe.returncode == 0 and b"ok" in probe.stdout:
            return True, "macOS Seatbelt live execution probe succeeded."
        return (
            False,
            f"sandbox-exec probe failed (code={probe.returncode}): "
            f"{probe.stderr.decode(errors='replace').strip()[:160]}",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"sandbox-exec probe exception: {exc}"


def _is_docker_available(image: str = "python:3.12-slim") -> bool:
    ok, _ = probe_docker_sandbox(image)
    return ok


def _is_macos_sandbox_available() -> bool:
    ok, _ = probe_macos_sandbox()
    return ok


def create_sandbox(config: SandboxConfig | None = None) -> IsolationBackend:
    """Create a verified isolation backend from ``SandboxConfig``.

    Never silently downgrades to the unisolated local subprocess backend unless
    ``config.allow_unsafe_fallback=True`` is explicitly authorized (H-04).
    """
    cfg = config or SandboxConfig()

    if cfg.mode == SandboxMode.DOCKER:
        ok, reason = probe_docker_sandbox(cfg.docker_image)
        if not ok:
            raise SandboxUnavailableError(f"Requested Docker sandbox is unavailable: {reason}")
        return DockerSandbox(cfg)

    if cfg.mode == SandboxMode.MACOS_SANDBOX:
        ok, reason = probe_macos_sandbox()
        if not ok:
            raise SandboxUnavailableError(f"Requested macOS Seatbelt sandbox is unavailable: {reason}")
        return MacOSSandbox(config=cfg)

    if cfg.mode == SandboxMode.SUBPROCESS:
        if not cfg.allow_unsafe_fallback:
            raise SandboxUnavailableError(
                "Refusing to start unisolated 'subprocess' backend without explicit authorization. "
                "Set SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True) or "
                "MINIHARNESS_ALLOW_UNSAFE_SANDBOX=true if you accept NO filesystem/network isolation."
            )
        warnings.warn(
            "MiniHarness is using UNISOLATED_LOCAL subprocess backend (NO filesystem or network isolation).",
            RuntimeWarning,
            stacklevel=2,
        )
        return RestrictedSubprocessSandbox(config=cfg)

    # AUTO selection: STRONG_CONTAINER (Docker) > OS_SANDBOX (macOS Seatbelt) > fail closed unless authorized
    docker_ok, docker_reason = probe_docker_sandbox(cfg.docker_image)
    if docker_ok:
        return DockerSandbox(cfg)

    macos_ok, macos_reason = probe_macos_sandbox()
    if macos_ok:
        return MacOSSandbox(config=cfg)

    if cfg.allow_unsafe_fallback:
        warnings.warn(
            f"No isolated sandbox available (docker: {docker_reason}; macos: {macos_reason}). "
            "Falling back to UNISOLATED_LOCAL subprocess backend because allow_unsafe_fallback=True.",
            RuntimeWarning,
            stacklevel=2,
        )
        return RestrictedSubprocessSandbox(config=cfg)

    raise SandboxUnavailableError(
        "No isolated sandbox backend is available and automatic downgrade to unisolated local "
        f"subprocess is disabled. (docker: {docker_reason}; macos_sandbox: {macos_reason}). "
        "Start Docker, run on a Seatbelt-enabled macOS host, or explicitly set allow_unsafe_fallback=True."
    )
