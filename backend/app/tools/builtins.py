"""Safe, deterministic built-in tools (no shell, eval, or network I/O)."""

import ast
import math
import operator
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_BIN_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


class EchoArgs(BaseModel):
    """Arguments for the echo tool."""

    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=1000)


class UtcNowArgs(BaseModel):
    """Arguments for the utc_now tool (takes no parameters)."""

    model_config = ConfigDict(extra="forbid")


class TextStatsArgs(BaseModel):
    """Arguments for the text_stats tool."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=10000)


class SafeMathArgs(BaseModel):
    """Arguments for the safe_math tool."""

    model_config = ConfigDict(extra="forbid")
    expression: str = Field(min_length=1, max_length=100)


def run_echo(args: EchoArgs) -> dict[str, Any]:
    """Return the validated message."""
    return {"echo": args.message}


def run_utc_now(args: UtcNowArgs) -> dict[str, Any]:
    """Return the current UTC ISO-8601 timestamp."""
    return {"utc_now": datetime.now(UTC).isoformat()}


def run_text_stats(args: TextStatsArgs) -> dict[str, Any]:
    """Compute character, word, and line counts for input text."""
    return {
        "chars": len(args.text),
        "words": len(args.text.split()),
        "lines": len(args.text.splitlines()) if args.text else 0,
    }


def _eval_ast_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        if isinstance(node.value, bool):
            raise ValueError("Boolean constants are not permitted.")
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_ast_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_ast_node(node.left)
        right = _eval_ast_node(node.right)
        if isinstance(node.op, ast.Div) and right == 0.0:
            raise ValueError("Division by zero is not permitted.")
        return _BIN_OPS[type(node.op)](left, right)
    raise ValueError("Unsupported arithmetic expression.")


def run_safe_math(args: SafeMathArgs) -> dict[str, Any]:
    """Safely evaluate basic arithmetic (+, -, *, /) using a restricted AST."""
    try:
        parsed = ast.parse(args.expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError("Invalid arithmetic syntax.") from exc
    result = _eval_ast_node(parsed)
    if not math.isfinite(result):
        raise ValueError("Arithmetic result is not finite.")
    return {"expression": args.expression, "result": round(result, 6)}
