"""rospy call signatures and argument binding for the Python analysis."""

from __future__ import annotations

import ast
import re
import string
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


_PERCENT_SPEC = re.compile(r"%(?:%|\(\w+\)[#0\- +]*\d*(?:\.\d+)?[sdifr]|[#0\- +]*\d*(?:\.\d+)?[sdifr])")


def parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    """Child to parent links for ``tree``."""
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


def _target_names(target: ast.AST) -> set[str]:
    return {item.id for item in ast.walk(target) if isinstance(item, ast.Name)}


def scope_names(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> set[str]:
    """Loop variables and function parameters visible at ``node``."""
    names: set[str] = set()
    current: ast.AST | None = node
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            arguments = current.args
            for argument in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs):
                names.add(argument.arg)
            for argument in (arguments.vararg, arguments.kwarg):
                if argument is not None:
                    names.add(argument.arg)
        elif isinstance(current, (ast.For, ast.AsyncFor)):
            names |= _target_names(current.target)
        elif isinstance(current, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for generator in current.generators:
                names |= _target_names(generator.target)
        current = parents.get(current)
    return names


_DISCOVERY_CALLS = {"get_published_topics", "get_topic_names_and_types"}


def discovered_topic_template(node: ast.AST | None, call: ast.AST, parents: dict[ast.AST, ast.AST]) -> tuple[str, list[str]] | None:
    """Template for a topic name taken from a runtime topic-discovery loop.

    ``for topic, _ in rospy.get_published_topics(): ... Subscriber(topic, ...)``
    names every matching topic at run time, so the bare loop variable is a
    template (``{topic}``) rather than an unresolved name.
    """
    if not isinstance(node, ast.Name):
        return None
    current: ast.AST | None = call
    while current is not None:
        if isinstance(current, (ast.For, ast.AsyncFor)) and node.id in _target_names(current.target):
            iterator = current.iter
            if isinstance(iterator, ast.Call):
                function = iterator.func
                function_name = function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")
                if function_name in _DISCOVERY_CALLS:
                    return "{" + node.id + "}", [node.id]
            return None
        current = parents.get(current)
    return None


def _template_from_parts(parts: list[str | tuple[str]], scope: set[str]) -> tuple[str, list[str]] | None:
    text: list[str] = []
    variables: list[str] = []
    for part in parts:
        if isinstance(part, str):
            text.append(part)
            continue
        name = part[0]
        if name not in scope:
            return None
        text.append("{" + name + "}")
        if name not in variables:
            variables.append(name)
    if not variables:
        return None
    return "".join(text), variables


def topic_template(node: ast.AST | None, scope: set[str]) -> tuple[str, list[str]] | None:
    """Template and variable names for a ``%``, ``.format`` or f-string topic.

    Only loop variables and parameters in ``scope`` qualify. Any other
    expression returns ``None`` so the caller counts it as unresolved.
    """
    if isinstance(node, ast.JoinedStr):
        parts: list[str | tuple[str]] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name) and value.format_spec is None and value.conversion in (-1, 115, 114):
                parts.append((value.value.id,))
            else:
                return None
        return _template_from_parts(parts, scope)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        if not (isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)):
            return None
        right = node.right
        arguments = list(right.elts) if isinstance(right, ast.Tuple) else [right]
        if not all(isinstance(item, ast.Name) for item in arguments):
            return None
        pattern = node.left.value
        specs = list(_PERCENT_SPEC.finditer(pattern))
        real = [m for m in specs if m.group(0) != "%%"]
        if len(real) != len(arguments) or any("(" in m.group(0) for m in real):
            return None
        parts = []
        position = 0
        index = 0
        for match in specs:
            parts.append(pattern[position:match.start()])
            if match.group(0) == "%%":
                parts.append("%")
            else:
                parts.append((arguments[index].id,))  # type: ignore[union-attr]
                index += 1
            position = match.end()
        parts.append(pattern[position:])
        return _template_from_parts(parts, scope)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
    ):
        if not all(isinstance(a, ast.Name) for a in node.args) or not all(
            k.arg is not None and isinstance(k.value, ast.Name) for k in node.keywords
        ):
            return None
        keywords = {k.arg: k.value.id for k in node.keywords}  # type: ignore[union-attr]
        parts = []
        auto = 0
        try:
            parsed = list(string.Formatter().parse(node.func.value.value))
        except ValueError:
            return None
        for literal, field_name, spec, conversion in parsed:
            parts.append(literal)
            if field_name is None:
                continue
            if spec or conversion:
                return None
            if field_name == "":
                index = auto
                auto += 1
            elif field_name.isdigit():
                index = int(field_name)
            else:
                variable = keywords.get(field_name)
                if variable is None:
                    return None
                parts.append((variable,))
                continue
            if index >= len(node.args):
                return None
            parts.append((node.args[index].id,))  # type: ignore[union-attr]
        return _template_from_parts(parts, scope)
    return None
