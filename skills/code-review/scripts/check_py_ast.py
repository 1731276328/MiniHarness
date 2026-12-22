"""Lightweight Python AST static checker for the code-review skill."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path


def inspect_python_file(path: Path) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    functions: list[str] = []
    warnings: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(f"{node.name}@L{node.lineno}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in {"eval", "exec"}:
                warnings.append(f"Dangerous call '{node.func.id}' at line {node.lineno}")
    return {"file": str(path), "functions": functions, "warnings": warnings}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python check_py_ast.py <file.py>", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(inspect_python_file(Path(sys.argv[1])), ensure_ascii=False, indent=2))
