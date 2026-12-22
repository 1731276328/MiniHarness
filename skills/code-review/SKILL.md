---
name: code-review
domain: software-engineering
description: Audit source code for logic bugs, boundary conditions, security issues, and test coverage.
use_cases: code review, bug hunting, static analysis, call-chain tracing, security audit, python refactoring
required_tools: list_files, search_files, read_file, run_python
---

# Code Review Skill

## Workflow
1. Map project layout with `list_files(recursive=true)` and locate entrypoints via `search_files`.
2. Read target modules thoroughly with `read_file` before proposing changes.
3. Check common defect classes: off-by-one loops, unhandled exceptions, path traversal, resource leaks, and missing validation.
4. Reproduce suspected bugs with targeted checks via `run_python`.
5. Report findings ordered by severity with exact file paths, line numbers, root cause, and minimal fix recommendations.

## Optional Script
- `scripts/check_py_ast.py`: Parses a Python file via AST to report functions, complexity indicators, and dangerous calls (`eval`/`exec`).
