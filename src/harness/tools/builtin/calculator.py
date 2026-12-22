"""Built-in safe numerical calculator tool using Python AST evaluation (no eval())."""

from __future__ import annotations

import ast
import math
import operator
import statistics
from typing import Any, Callable, ClassVar

from pydantic import BaseModel, Field

from harness.exceptions import ToolExecutionError
from harness.tools.base import BaseTool, ToolIdempotency

_BINARY_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_SAFE_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
}

_SAFE_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "pow": pow,
    "sqrt": math.sqrt,
    "exp": math.exp,
    "log": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "ceil": math.ceil,
    "floor": math.floor,
    "factorial": math.factorial,
    "mean": statistics.mean,
    "median": statistics.median,
    "stdev": statistics.stdev,
    "pstdev": statistics.pstdev,
}

_MAX_EXPONENT = 1000


def _eval_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        raise ToolExecutionError(f"Unsupported constant type: {type(node.value).__name__}")

    if isinstance(node, ast.Name):
        if node.id in _SAFE_CONSTANTS:
            return _SAFE_CONSTANTS[node.id]
        raise ToolExecutionError(f"Unknown identifier: '{node.id}'")

    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_node(el) for el in node.elts]

    if isinstance(node, ast.UnaryOp):
        op_fn = _UNARY_OPS.get(type(node.op))
        if op_fn is None:
            raise ToolExecutionError(f"Unsupported unary operator: {type(node.op).__name__}")
        return op_fn(_eval_node(node.operand))

    if isinstance(node, ast.BinOp):
        op_fn = _BINARY_OPS.get(type(node.op))
        if op_fn is None:
            raise ToolExecutionError(f"Unsupported binary operator: {type(node.op).__name__}")
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and isinstance(right, (int, float)) and abs(right) > _MAX_EXPONENT:
            raise ToolExecutionError(f"Exponent {right} exceeds safety limit ({_MAX_EXPONENT}).")
        return op_fn(left, right)

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ToolExecutionError("Only direct calls to built-in math functions are allowed.")
        fn = _SAFE_FUNCTIONS.get(node.func.id)
        if fn is None:
            raise ToolExecutionError(f"Function '{node.func.id}' is not allowed.")
        if node.keywords:
            raise ToolExecutionError("Keyword arguments are not supported in calculate.")
        args = [_eval_node(arg) for arg in node.args]
        return fn(*args)

    raise ToolExecutionError(f"Disallowed expression construct: {type(node).__name__}")


def safe_calculate(expression: str) -> int | float:
    """Safely evaluate a mathematical expression via Python's AST."""
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise ToolExecutionError(f"Invalid expression syntax: {exc}") from exc

    try:
        result = _eval_node(tree)
    except ToolExecutionError:
        raise
    except Exception as exc:
        raise ToolExecutionError(f"Calculation error: {exc}") from exc

    if not isinstance(result, (int, float)) or isinstance(result, bool):
        raise ToolExecutionError(f"Expression must evaluate to a number, got {type(result).__name__}.")
    return result


class CalculateArgs(BaseModel):
    expression: str = Field(
        ...,
        min_length=1,
        description=(
            "Mathematical expression to evaluate, e.g. '(12.5 + 17.5) / 2', "
            "'sqrt(144) + log10(1000)', or 'mean([10, 20, 30])'."
        ),
    )


class CalculateTool(BaseTool):
    name: ClassVar[str] = "calculate"
    description: ClassVar[str] = (
        "Safely evaluate numerical and statistical expressions "
        "(supports arithmetic, math functions, pi/e, mean/median/stdev)."
    )
    args_schema: ClassVar[type[BaseModel]] = CalculateArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.READ_ONLY

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, CalculateArgs)
        value = safe_calculate(args.expression)
        return str(value)
