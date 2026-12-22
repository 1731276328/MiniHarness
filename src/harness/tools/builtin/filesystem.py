"""Built-in workspace-jailed filesystem tools: list, read, write, search."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, Field

from harness.exceptions import ToolExecutionError
from harness.tools.base import BaseTool, ToolIdempotency, WorkspaceGuard

DEFAULT_IGNORED_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache"}


class ListFilesArgs(BaseModel):
    path: str = Field(default=".", description="Directory path relative to workspace root.")
    recursive: bool = Field(default=False, description="Whether to list subdirectories recursively.")
    max_depth: int = Field(default=3, ge=1, le=10, description="Maximum recursion depth when recursive=true.")


class ListFilesTool(BaseTool):
    name: ClassVar[str] = "list_files"
    description: ClassVar[str] = "List files and directories inside the workspace."
    args_schema: ClassVar[type[BaseModel]] = ListFilesArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.READ_ONLY

    def __init__(self, guard: WorkspaceGuard, max_entries: int = 200) -> None:
        self.guard = guard
        self.max_entries = max_entries

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, ListFilesArgs)
        target = self.guard.resolve_path(args.path, allow_root=True)
        if not target.exists():
            raise ToolExecutionError(f"Path does not exist: '{args.path}'")
        if not target.is_dir():
            raise ToolExecutionError(f"Path is not a directory: '{args.path}'")

        entries: list[str] = []

        def _walk(current: Path, depth: int) -> None:
            if len(entries) >= self.max_entries:
                return
            try:
                children = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except PermissionError:
                return

            for child in children:
                if len(entries) >= self.max_entries:
                    return
                if child.is_dir() and child.name in DEFAULT_IGNORED_DIRS:
                    continue
                # Ensure symlinks pointing outside workspace are never exposed.
                resolved_child = child.resolve(strict=False)
                if not resolved_child.is_relative_to(self.guard.root):
                    continue
                rel = self.guard.relative_posix(child)
                if child.is_dir():
                    entries.append(f"{rel}/")
                    if args.recursive and depth < args.max_depth:
                        _walk(child, depth + 1)
                else:
                    entries.append(rel)

        _walk(target, 1)
        if not entries:
            return "(empty directory)"
        result = "\n".join(entries)
        if len(entries) >= self.max_entries:
            result += f"\n... (truncated at {self.max_entries} entries)"
        return result


class ReadFileArgs(BaseModel):
    path: str = Field(..., description="File path relative to workspace root.")
    start_line: int = Field(default=1, ge=1, description="1-based start line number (inclusive).")
    end_line: int | None = Field(default=None, ge=1, description="1-based end line number (inclusive).")


class ReadFileTool(BaseTool):
    name: ClassVar[str] = "read_file"
    description: ClassVar[str] = "Read UTF-8 text content of a file inside the workspace with line numbers."
    args_schema: ClassVar[type[BaseModel]] = ReadFileArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.READ_ONLY

    def __init__(self, guard: WorkspaceGuard, max_output_chars: int = 24_000) -> None:
        self.guard = guard
        self.max_output_chars = max_output_chars

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, ReadFileArgs)
        if args.end_line is not None and args.end_line < args.start_line:
            raise ToolExecutionError("end_line must be greater than or equal to start_line.")

        target = self.guard.resolve_path(args.path, allow_root=False)
        if not target.exists():
            raise ToolExecutionError(f"File does not exist: '{args.path}'")
        if not target.is_file():
            raise ToolExecutionError(f"Path is not a regular file: '{args.path}'")

        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ToolExecutionError(f"Failed to read '{args.path}': {exc}") from exc

        lines = text.splitlines()
        total_lines = len(lines)
        if total_lines == 0:
            return f"[File: {self.guard.relative_posix(target)} | 0 lines]\n(empty file)"

        start_idx = args.start_line - 1
        end_idx = args.end_line if args.end_line is not None else total_lines
        if start_idx >= total_lines:
            return (
                f"[File: {self.guard.relative_posix(target)} | {total_lines} lines]\n"
                f"(start_line {args.start_line} exceeds file length)"
            )

        selected = lines[start_idx:end_idx]
        numbered = [f"{i}: {line}" for i, line in enumerate(selected, start=args.start_line)]
        actual_end = min(end_idx, total_lines)
        header = f"[File: {self.guard.relative_posix(target)} | lines {args.start_line}-{actual_end} of {total_lines}]"
        body = "\n".join(numbered)
        output = f"{header}\n{body}"

        if len(output) > self.max_output_chars:
            output = output[: self.max_output_chars] + f"\n... [truncated at {self.max_output_chars} chars]"
        return output


class WriteFileArgs(BaseModel):
    path: str = Field(..., description="Target file path relative to workspace root.")
    content: str = Field(..., description="UTF-8 text content to write.")
    append: bool = Field(default=False, description="Append to existing file instead of overwriting.")


class WriteFileTool(BaseTool):
    name: ClassVar[str] = "write_file"
    description: ClassVar[str] = "Write or append UTF-8 text content to a file inside the workspace."
    args_schema: ClassVar[type[BaseModel]] = WriteFileArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.IDEMPOTENT_WRITE

    def __init__(self, guard: WorkspaceGuard) -> None:
        self.guard = guard

    def get_idempotency(self, arguments: dict) -> ToolIdempotency:
        if bool(arguments.get("append", False)):
            return ToolIdempotency.NON_IDEMPOTENT
        return ToolIdempotency.IDEMPOTENT_WRITE

    async def reconcile_inflight(self, arguments: dict) -> dict[str, object]:
        """Verify on-disk file state when an IN_FLIGHT write_file crashed before commit (H-08)."""
        if bool(arguments.get("append", False)):
            return {
                "state": "unknown",
                "note": "write_file(append=True) is non-idempotent; cannot safely infer if append occurred.",
            }
        raw_path = str(arguments.get("path") or "")
        expected_content = str(arguments.get("content") or "")
        try:
            target = self.guard.resolve_path(raw_path, allow_root=False)
        except Exception as exc:
            return {"state": "unknown", "note": f"Cannot resolve path during reconciliation: {exc}"}
        if target.is_file():
            try:
                actual = target.read_text(encoding="utf-8", errors="replace")
                if actual == expected_content:
                    rel = self.guard.relative_posix(target)
                    return {
                        "state": "already_applied",
                        "output": f"Wrote {len(expected_content)} characters to '{rel}' (verified on disk during recovery).",
                        "note": f"On-disk content of '{rel}' already matches expected write.",
                    }
            except OSError:
                pass
        return {
            "state": "allow_replay",
            "note": f"Target '{raw_path}' does not yet have expected overwrite content; safe to replay.",
        }

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, WriteFileArgs)
        target = self.guard.resolve_path(args.path, allow_root=False)
        if target.exists() and target.is_dir():
            raise ToolExecutionError(f"Cannot write to directory: '{args.path}'")

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if args.append else "w"
            with target.open(mode, encoding="utf-8") as fh:
                written = fh.write(args.content)
        except OSError as exc:
            raise ToolExecutionError(f"Failed to write '{args.path}': {exc}") from exc

        rel = self.guard.relative_posix(target)
        action = "Appended" if args.append else "Wrote"
        return f"{action} {written} characters to '{rel}'."


class SearchFilesArgs(BaseModel):
    query: str = Field(..., min_length=1, description="Substring or regular expression to search for.")
    path: str = Field(default=".", description="File or directory path relative to workspace root.")
    is_regex: bool = Field(default=False, description="Treat query as a Python regular expression.")
    case_sensitive: bool = Field(default=False, description="Enable case-sensitive matching.")
    max_results: int = Field(default=50, ge=1, le=200, description="Maximum matching lines to return.")


class SearchFilesTool(BaseTool):
    name: ClassVar[str] = "search_files"
    description: ClassVar[str] = "Search for a string or regular expression across files in the workspace."
    args_schema: ClassVar[type[BaseModel]] = SearchFilesArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.READ_ONLY

    def __init__(self, guard: WorkspaceGuard, max_file_bytes: int = 1_000_000) -> None:
        self.guard = guard
        self.max_file_bytes = max_file_bytes

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, SearchFilesArgs)
        target = self.guard.resolve_path(args.path, allow_root=True)
        if not target.exists():
            raise ToolExecutionError(f"Search path does not exist: '{args.path}'")

        flags = 0 if args.case_sensitive else re.IGNORECASE
        try:
            pattern = re.compile(args.query if args.is_regex else re.escape(args.query), flags)
        except re.error as exc:
            raise ToolExecutionError(f"Invalid regular expression: {exc}") from exc

        files_to_search: list[Path] = []
        if target.is_file():
            files_to_search.append(target)
        else:
            for dirpath, dirnames, filenames in os.walk(target):
                dirnames[:] = sorted(d for d in dirnames if d not in DEFAULT_IGNORED_DIRS)
                for fname in sorted(filenames):
                    fpath = Path(dirpath) / fname
                    if fpath.resolve(strict=False).is_relative_to(self.guard.root):
                        files_to_search.append(fpath)

        matches: list[str] = []
        for fpath in files_to_search:
            if len(matches) >= args.max_results:
                break
            try:
                if fpath.stat().st_size > self.max_file_bytes:
                    continue
                raw = fpath.read_bytes()
                # Skip obvious binary files.
                if b"\x00" in raw[:4096]:
                    continue
                text = raw.decode("utf-8", errors="replace")
            except OSError:
                continue

            rel = self.guard.relative_posix(fpath)
            for line_no, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    matches.append(f"{rel}:{line_no}: {line.strip()[:240]}")
                    if len(matches) >= args.max_results:
                        break

        if not matches:
            return f"No matches found for '{args.query}' in '{args.path}'."
        result = "\n".join(matches)
        if len(matches) >= args.max_results:
            result += f"\n... (truncated at {args.max_results} matches)"
        return result
