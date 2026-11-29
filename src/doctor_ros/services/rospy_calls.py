"""rospy call signatures and argument binding for the Python analysis."""

from __future__ import annotations

import ast
from typing import Any

UNRESOLVED = "unresolved"

# kind -> (parameters in rospy order, name parameter, QoS keys)
ROSPY_SIGNATURES: dict[str, tuple[tuple[str, ...], str, tuple[str, ...]]] = {
    "Publisher": (
        ("name", "data_class", "subscriber_listener", "tcp_nodelay", "latch", "headers", "queue_size"),
        "name",
        ("latch", "queue_size"),
    ),
    "Subscriber": (
        ("name", "data_class", "callback", "callback_args", "queue_size", "buff_size", "tcp_nodelay"),
        "name",
        ("queue_size",),
    ),
    "Service": (("name", "service_class", "handler", "buff_size", "error_handler"), "name", ()),
    "SimpleActionClient": (("ns", "ActionSpec"), "ns", ()),
}


def bind_call(kind: str, call: ast.Call) -> dict[str, ast.AST]:
    """Map positional and keyword arguments to the parameter names of ``kind``.

    Extra positional arguments and unknown keywords are ignored.
    """
    parameters = ROSPY_SIGNATURES[kind][0]
    bound: dict[str, ast.AST] = {}
    for parameter, argument in zip(parameters, call.args):
        if isinstance(argument, ast.Starred):
            break
        bound[parameter] = argument
    for keyword in call.keywords:
        if keyword.arg in parameters:
            bound[keyword.arg] = keyword.value
    return bound


def name_parameter(kind: str) -> str:
    return ROSPY_SIGNATURES[kind][1]


def qos_keys(kind: str) -> tuple[str, ...]:
    return ROSPY_SIGNATURES[kind][2]


def literal_string(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value:
        return node.value
    return None


def literal_scalar(node: ast.AST | None) -> str:
    """Text of a literal constant, else ``unresolved``. Never an AST repr."""
    if isinstance(node, ast.Constant):
        value: Any = node.value
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return "null"
        return str(value)
    return UNRESOLVED
