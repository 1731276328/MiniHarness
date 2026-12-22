"""AgentBench-style DB (SQLite) and OS (workspace/sandbox) adapters (Phase 2)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, Field

from experiments.benchmarks.adapters.base import BaseBenchmarkAdapter, TaskEnvironment
from experiments.benchmarks.models import BenchmarkTask
from harness.config import SandboxConfig
from harness.exceptions import ToolExecutionError
from harness.tools.base import BaseTool
from harness.tools.registry import ToolRegistry, create_builtin_registry


class RunSQLArgs(BaseModel):
    query: str = Field(..., min_length=1, description="SQLite SQL statement to execute.")


class ListTablesArgs(BaseModel):
    pass


class RunSQLTool(BaseTool):
    name: ClassVar[str] = "run_sql"
    description: ClassVar[str] = (
        "Execute a SQL statement (SELECT, INSERT, UPDATE, DELETE) against the task SQLite database."
    )
    args_schema: ClassVar[type[BaseModel]] = RunSQLArgs

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, RunSQLArgs)
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                cur = conn.cursor()
                cur.execute(args.query)
                if cur.description is not None:
                    rows = [dict(row) for row in cur.fetchall()]
                    return json.dumps({"rows": rows, "row_count": len(rows)}, ensure_ascii=False)
                conn.commit()
                return json.dumps({"status": "ok", "rows_affected": cur.rowcount}, ensure_ascii=False)
        except sqlite3.Error as exc:
            raise ToolExecutionError(f"SQLite error: {exc}") from exc


class ListTablesTool(BaseTool):
    name: ClassVar[str] = "list_tables"
    description: ClassVar[str] = "List all tables and their CREATE TABLE schemas in the SQLite database."
    args_schema: ClassVar[type[BaseModel]] = ListTablesArgs

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    async def execute(self, args: BaseModel) -> str:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        payload = [{"table": r[0], "schema": r[1]} for r in rows]
        return json.dumps(payload, ensure_ascii=False, indent=2)


class AgentBenchDBAdapter(BaseBenchmarkAdapter):
    """Creates an isolated per-task SQLite database and exposes SQL inspection/execution tools."""

    def prepare(self, task: BenchmarkTask, workspace: Path) -> TaskEnvironment:
        db_path = workspace / "bench.db"
        init_sql = str(task.setup.get("init_sql") or "")
        with sqlite3.connect(db_path) as conn:
            if init_sql:
                conn.executescript(init_sql)
            conn.commit()

        registry = ToolRegistry()
        registry.register(ListTablesTool(db_path))
        registry.register(RunSQLTool(db_path))
        return TaskEnvironment(
            workspace=workspace,
            registry=registry,
            state={"db_path": db_path},
        )


class AgentBenchOSAdapter(BaseBenchmarkAdapter):
    """Materializes task files into an isolated workspace and binds Phase 1 built-in tools."""

    def __init__(self, sandbox_config: SandboxConfig | None = None) -> None:
        self.sandbox_config = sandbox_config or SandboxConfig()

    def prepare(self, task: BenchmarkTask, workspace: Path) -> TaskEnvironment:
        for rel_path, content in (task.setup.get("files") or {}).items():
            target = workspace / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")

        registry = create_builtin_registry(
            workspace=workspace,
            sandbox_config=self.sandbox_config,
        )
        return TaskEnvironment(
            workspace=workspace,
            registry=registry,
            state={"workspace": workspace},
        )
