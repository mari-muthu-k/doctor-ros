"""Deterministic C++ ROS 1 to ROS 2 migration rules.

The module deliberately treats ``tree-sitter-cpp`` as an optional parser, but
never treats its absence as permission to rewrite source text.  All automatic
edits are made against node byte spans returned by the parser.  The source is
otherwise copied byte-for-byte and every unresolved decision is represented by
an explicit TODO result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol, Sequence

from doctor_ros.domain.models import Diagnostic, MigrationChange, TodoMarker
from doctor_ros.domain.paths import ArtifactPolicy, ArtifactPolicyViolation


CPP_RULE_IDS = (
    "cpp.include.roscpp",
    "cpp.include.tf",
    "cpp.include.custom-interface",
    "cpp.api.roscpp",
    "cpp.api.node-handle",
    "cpp.api.publisher",
    "cpp.api.subscriber",
    "cpp.api.service",
    "cpp.api.parameter",
    "cpp.qos.queue-size",
    "cpp.api.tf2",
    "cpp.api.navigation",
    "cpp.api.custom-interface",
    "cpp.unsupported",
    "cpp.parser",
)


class ParserUnavailable(RuntimeError):
    """Raised only when callers explicitly require a parser tree."""


class CppParser(Protocol):
    available: bool

    def parse(self, source: str, *, path: str = "") -> Any: ...


class CppTreeSitterParser:
    """Small adapter around the optional ``tree-sitter-cpp`` package.

    The adapter accepts both the current and older tree-sitter Python APIs.
    ``parse`` returns ``None`` when the optional dependency is not installed so
    callers can produce a safe TODO without importing or guessing a grammar.
    """

    parser_name = "tree-sitter-cpp"

    def __init__(self) -> None:
        self.available = False
        self.error: str | None = None
        self._parser: Any = None
        try:
            from tree_sitter import Language, Parser  # type: ignore
            import tree_sitter_cpp  # type: ignore

            language = tree_sitter_cpp.language()
            try:
                language = Language(language)
            except TypeError:
                pass
            parser = Parser()
            try:
                parser.language = language
            except AttributeError:
                parser.set_language(language)
            self._parser = parser
            self.available = True
        except (ImportError, RuntimeError, TypeError, AttributeError) as exc:
            self.error = f"tree-sitter-cpp is unavailable: {exc}"

    def parse(self, source: str, *, path: str = "") -> Any:
        if self._parser is None:
            return None
        tree = self._parser.parse(source.encode("utf-8"))
        root = getattr(tree, "root_node", None)
        if root is not None and getattr(root, "has_error", False):
            raise SyntaxError(f"tree-sitter reported a syntax error in {path}")
        return tree


@dataclass(frozen=True)
class CppMigrationResult:
    """Pure result of one C++ source migration."""

    source: str
    source_path: str
    changes: tuple[MigrationChange, ...] = ()
    todos: tuple[TodoMarker, ...] = ()
    applied_rule_ids: tuple[str, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    parser_available: bool = True

    @property
    def changed(self) -> bool:
        return any(item.status == "changed" for item in self.changes)


@dataclass(frozen=True)
class CppRule:
    """Stable registry metadata for one C++ rule family."""

    rule_id: str
    parser: str = "tree-sitter-cpp"
    automatic: bool = True


@dataclass(frozen=True)
class _Edit:
    start: int
    end: int
    replacement: str
    rule_id: str
    reason: str | None = None


@dataclass
class _Context:
    source: str
    source_path: str
    robot_id: str | None
    interface_kinds: Mapping[str, str]
    message_types: set[str] = field(default_factory=set)
    service_types: set[str] = field(default_factory=set)
    edits: list[_Edit] = field(default_factory=list)
    todos: list[TodoMarker] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)


# The order is part of the public deterministic behavior.  Includes run before
# APIs so custom interface classification can use parsed declarations.
CPP_RULES: tuple[CppRule, ...] = tuple(
    CppRule(rule_id) for rule_id in CPP_RULE_IDS
)


def _children(node: Any) -> tuple[Any, ...]:
    named = getattr(node, "named_children", None)
    if named is not None:
        return tuple(named)
    return tuple(getattr(node, "children", ()) or ())


def _field(node: Any, name: str) -> Any | None:
    method = getattr(node, "child_by_field_name", None)
    if callable(method):
        return method(name)
    fields = getattr(node, "fields", None)
    if isinstance(fields, Mapping):
        return fields.get(name)
    return None


def _node_text(node: Any, source: str) -> str:
    value = getattr(node, "text", None)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    start = getattr(node, "start_byte", None)
    end = getattr(node, "end_byte", None)
    if isinstance(start, int) and isinstance(end, int):
        encoded = source.encode("utf-8")
        return encoded[start:end].decode("utf-8", errors="replace")
    return ""


def _span(node: Any) -> tuple[int, int] | None:
    start = getattr(node, "start_byte", None)
    end = getattr(node, "end_byte", None)
    if isinstance(start, int) and isinstance(end, int) and 0 <= start <= end:
        return start, end
    return None


def _walk(root: Any) -> tuple[Any, ...]:
    found: list[Any] = []

    def visit(node: Any) -> None:
        found.append(node)
        for child in _children(node):
            visit(child)

    visit(root)
    return tuple(sorted(found, key=lambda item: (_span(item) or (0, 0), getattr(item, "type", ""))))


def _identifier_tail(value: str) -> str:
    """Return the final C++ member/function identifier without pattern matching."""
    text = value.strip()
    if "(" in text:
        text = text[: text.find("(")]
    if "<" in text:
        text = text[: text.find("<")]
    for separator in ("->", ".", "::"):
        if separator in text:
            text = text.rsplit(separator, 1)[1]
    return text.strip(" \t*&")


def _qualified_name(node: Any, source: str) -> str:
    if node is None:
        return ""
    text = _node_text(node, source).strip()
    if text:
        return text
    parts: list[str] = []
    for child in _children(node):
        child_text = _node_text(child, source).strip()
        if child_text:
            parts.append(child_text)
    return "".join(parts)


def _call_name(node: Any, source: str) -> str:
    function = _field(node, "function")
    text = _qualified_name(function, source)
    if not text:
        text = _node_text(node, source)
    return _identifier_tail(text)


def _argument_nodes(node: Any) -> tuple[Any, ...]:
    arguments = _field(node, "arguments")
    if arguments is None:
        return ()
    return tuple(child for child in _children(arguments) if getattr(child, "type", "") not in {",", "(" , ")"})


def _argument_texts(node: Any, source: str) -> tuple[str, ...]:
    return tuple(_node_text(item, source).strip() for item in _argument_nodes(node))


def _template_type(node: Any, source: str) -> str | None:
    function = _field(node, "function")
    text = _qualified_name(function, source)
    if "<" not in text or ">" not in text:
        return None
    return text.split("<", 1)[1].rsplit(">", 1)[0].strip()


def _interface_key(type_name: str) -> str:
    return type_name.strip()


def _interface_package_and_name(include_path: str) -> tuple[str, str] | None:
    pieces = include_path.split("/")
    if len(pieces) != 2 or not pieces[0] or not pieces[1].endswith(".h"):
        return None
    return pieces[0], pieces[1][:-2]


def _snake_case(value: str) -> str:
    result: list[str] = []
    for index, char in enumerate(value):
        if char.isupper() and index and result and result[-1] != "_":
            result.append("_")
        result.append(char.lower())
    return "".join(result)


def _include_path(node: Any, source: str) -> tuple[str, str] | None:
    text = _node_text(node, source)
    start = text.find("<")
    end = text.find(">", start + 1)
    delimiter = ">"
    if start < 0:
        start = text.find('"')
        end = text.find('"', start + 1)
        delimiter = '"'
    if start < 0 or end <= start:
        return None
    return text[start + 1 : end], delimiter


def _replacement_include(node: Any, source: str, context: _Context) -> tuple[str, str] | None:
    parsed = _include_path(node, source)
    if parsed is None:
        return None
    include, delimiter = parsed
    target: str | None = None
    rule_id: str | None = None
    if include == "ros/ros.h":
        target, rule_id = "rclcpp/rclcpp.hpp", "cpp.include.roscpp"
    elif include == "tf/transform_listener.h":
        target, rule_id = "tf2_ros/transform_listener.h", "cpp.include.tf"
    elif include == "actionlib/client/simple_action_client.h":
        target, rule_id = "rclcpp_action/rclcpp_action.hpp", "cpp.api.navigation"
    elif include == "move_base_msgs/MoveBaseAction.h":
        target, rule_id = "nav2_msgs/action/navigate_to_pose.hpp", "cpp.api.navigation"
    else:
        interface = _interface_package_and_name(include)
        if interface is not None:
            package, name = interface
            key = f"{package}::{name}"
            kind = context.interface_kinds.get(key) or context.interface_kinds.get(name)
            if kind is None:
                if key in context.service_types or name in context.service_types:
                    kind = "srv"
                elif key in context.message_types or name in context.message_types:
                    kind = "msg"
            if kind in {"msg", "srv"}:
                target = f"{package}/{kind}/{_snake_case(name)}.hpp"
                rule_id = "cpp.include.custom-interface"
    if target is None or rule_id is None:
        return None
    prefix = source[source.find("#include") :]
    # The original node span includes only the include declaration. Keep its
    # whitespace and delimiter style while replacing the path deterministically.
    original = _node_text(node, source)
    path_start = original.find("<")
    path_end = original.find(">", path_start + 1)
    if path_start < 0:
        path_start = original.find('"')
        path_end = original.find('"', path_start + 1)
    if path_start < 0 or path_end <= path_start:
        return None
    return original[: path_start + 1] + target + original[path_end:], rule_id


def _split_arguments(text: str) -> tuple[str, ...] | None:
    """Split an already parsed call's outer arguments without interpreting C++."""
    left = text.find("(")
    right = text.rfind(")")
    if left < 0 or right <= left:
        return None
    body = text[left + 1 : right]
    if not body.strip():
        return ()
    result: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    escaped = False
    for index, char in enumerate(body):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
        elif char in "([{<":
            depth += 1
        elif char in ")]}>" and depth:
            depth -= 1
        elif char == "," and depth == 0:
            result.append(body[start:index].strip())
            start = index + 1
    result.append(body[start:].strip())
    return tuple(result)


def _replace_call(node: Any, source: str, context: _Context) -> _Edit | None:
    name = _call_name(node, source)
    if name not in {"init", "spin", "advertise", "subscribe", "advertiseService", "param", "getParam", "lookupTransform", "sendGoal"}:
        return None
    span = _span(node)
    if span is None:
        return None
    text = _node_text(node, source)
    args = _split_arguments(text)
    if args is None:
        return None
    function = _field(node, "function")
    function_text = _qualified_name(function, source)
    prefix = text[: text.find("(")]
    if name == "init" and function_text.startswith("ros::"):
        replacement = text.replace("ros::init", "rclcpp::init", 1)
        return _Edit(span[0], span[1], replacement, "cpp.api.roscpp")
    if name == "spin" and function_text.startswith("ros::"):
        replacement = text.replace("ros::spin", "rclcpp::spin", 1)
        return _Edit(span[0], span[1], replacement, "cpp.api.roscpp")
    if name == "advertise" and len(args) >= 2:
        qos = f"rclcpp::QoS({args[1]})"
        if len(args) >= 3 and args[2].strip() == "true":
            qos += ".transient_local()"
        elif len(args) > 3:
            return None
        replacement = prefix.replace("advertise", "create_publisher", 1)
        replacement += "(" + ", ".join((args[0], qos)) + ")"
        return _Edit(span[0], span[1], replacement, "cpp.api.publisher")
    if name == "subscribe" and len(args) >= 3:
        qos = f"rclcpp::QoS({args[1]})"
        replacement = prefix.replace("subscribe", "create_subscription", 1)
        replacement += "(" + ", ".join((args[0], qos, *args[2:])) + ")"
        return _Edit(span[0], span[1], replacement, "cpp.api.subscriber")
    if name == "advertiseService" and len(args) >= 2:
        replacement = prefix.replace("advertiseService", "create_service", 1)
        replacement += "(" + ", ".join(args) + ")"
        return _Edit(span[0], span[1], replacement, "cpp.api.service")
    if name == "param" and len(args) >= 3:
        # Node::declare_parameter is deterministic for the common ROS 1
        # NodeHandle::param(name, variable, default) form.  Keep the variable
        # assignment explicit instead of silently dropping it.
        receiver = prefix.rsplit(".", 1)[0] if "." in prefix else prefix.rsplit("->", 1)[0] if "->" in prefix else ""
        operator = "->" if "->" in prefix else "."
        if not receiver:
            return None
        replacement = f"{receiver}{operator}declare_parameter<{_template_type(node, source) or 'auto'}>({args[0]}, {args[2]}); {receiver}{operator}get_parameter({args[0]}, {args[1]})"
        return _Edit(span[0], span[1], replacement, "cpp.api.parameter")
    if name == "getParam" and len(args) >= 2:
        replacement = prefix.replace("getParam", "get_parameter", 1)
        replacement += "(" + ", ".join(args) + ")"
        return _Edit(span[0], span[1], replacement, "cpp.api.parameter")
    if name == "lookupTransform" and function_text.startswith("tf_listener"):
        replacement = text.replace("lookupTransform", "lookupTransform", 1)
        return _Edit(span[0], span[1], replacement, "cpp.api.tf2")
    if name == "sendGoal" and (
        "actionlib" in function_text or "actionlib" in context.source or "move_base" in context.source
    ):
        replacement = prefix.rsplit(".", 1)[0] + ".async_send_goal" if "." in prefix else prefix.replace("sendGoal", "async_send_goal", 1)
        replacement += "(" + ", ".join(args) + ")"
        return _Edit(span[0], span[1], replacement, "cpp.api.navigation")
    return None


def _has_ros_unsupported_call(node: Any, source: str) -> bool:
    if getattr(node, "type", "") != "call_expression":
        return False
    text = _node_text(node, source)
    function = _field(node, "function")
    function_text = _qualified_name(function, source)
    name = _call_name(node, source)
    if name in {"advertise", "subscribe", "advertiseService", "param", "getParam", "lookupTransform", "init", "spin"}:
        return False
    if function_text.startswith("ros::") or text.startswith("ros::"):
        return function_text not in {"ros::init", "ros::spin"}
    return text.startswith("actionlib::") or text.startswith("tf::")


def _collect_interface_types(nodes: Iterable[Any], context: _Context) -> None:
    for node in nodes:
        text = _node_text(node, context.source)
        if "::Request" in text or "::Response" in text:
            base = text.split("::Request", 1)[0].split("::Response", 1)[0].strip("*& ")
            if base:
                context.service_types.add(base)
        if "::ConstPtr" in text or "::UniquePtr" in text or "::SharedPtr" in text:
            base = text.split("::ConstPtr", 1)[0].split("::UniquePtr", 1)[0].split("::SharedPtr", 1)[0].strip("*& ")
            if "::" in base:
                context.message_types.add(base)
        if getattr(node, "type", "") == "call_expression":
            name = _call_name(node, context.source)
            type_name = _template_type(node, context.source)
            if type_name and name in {"advertise", "subscribe", "create_publisher", "create_subscription"}:
                context.message_types.add(_interface_key(type_name))


def _apply_edits(source: str, edits: Sequence[_Edit]) -> str:
    ordered = sorted(edits, key=lambda item: (item.start, item.end, item.rule_id))
    previous_end = -1
    encoded = source.encode("utf-8")
    for edit in ordered:
        if edit.start < previous_end:
            raise ValueError("overlapping C++ migration edits")
        previous_end = edit.end
    output = encoded
    for edit in reversed(ordered):
        output = output[: edit.start] + edit.replacement.encode("utf-8") + output[edit.end :]
    return output.decode("utf-8")


def _todo(context: _Context, rule_id: str, reason: str) -> None:
    marker = TodoMarker(rule_id, context.source_path, reason, context.robot_id)
    if marker not in context.todos:
        context.todos.append(marker)


def _artifact_paths(policy: ArtifactPolicy, artifacts: Iterable[str | Path]) -> tuple[str, ...]:
    """Validate report paths without writing anything outside ``migration/``."""
    normalized: list[str] = []
    for artifact in artifacts:
        normalized.append(policy.validate("migrate", artifact))
    return tuple(sorted(set(normalized)))


class CppRuleEngine:
    """Ordered tree-sitter-cpp migration engine for one source file."""

    parser_name = "tree-sitter-cpp"

    def __init__(
        self,
        parser: CppParser | None = None,
        *,
        interface_kinds: Mapping[str, str] | None = None,
    ) -> None:
        self.parser = parser or CppTreeSitterParser()
        self.interface_kinds = dict(interface_kinds or {})
        self.rules = CPP_RULES

    def migrate(
        self,
        source: str,
        *,
        source_path: str | Path,
        robot_id: str | None = None,
        artifact_paths: Iterable[str | Path] = (),
    ) -> CppMigrationResult:
        path = str(source_path).replace("\\", "/")
        diagnostics: list[Diagnostic] = []
        # Artifact validation is intentionally before parsing.  A caller can
        # therefore never obtain a successful source result with unsafe report
        # paths, even when the parser is unavailable.
        try:
            _artifact_paths(ArtifactPolicy(), artifact_paths)
        except (ArtifactPolicyViolation, ValueError) as exc:
            diagnostics.append(Diagnostic("artifact_policy_violation", str(exc), path=path, stage="migrate"))
            todo = TodoMarker("cpp.parser", path, f"migration artifact path rejected: {exc}", robot_id)
            change = MigrationChange("cpp.parser", path, path, "todo", todo.reason, robot_id)
            return CppMigrationResult(source, path, (change,), (todo,), ("cpp.parser",), tuple(diagnostics), False)

        try:
            tree = self.parser.parse(source, path=path)
        except Exception as exc:
            reason = f"tree-sitter-cpp parse failed: {exc}"
            diagnostics.append(Diagnostic("cpp_parse_failed", reason, path=path, stage="migrate", cause=str(exc)))
            todo = TodoMarker("cpp.parser", path, reason, robot_id)
            change = MigrationChange("cpp.parser", path, path, "todo", reason, robot_id)
            return CppMigrationResult(source, path, (change,), (todo,), ("cpp.parser",), tuple(diagnostics), True)
        if tree is None:
            reason = getattr(self.parser, "error", None) or "tree-sitter-cpp parser is unavailable"
            if "unavailable" not in reason.lower():
                reason = f"tree-sitter-cpp parser is unavailable: {reason}"
            diagnostics.append(Diagnostic("cpp_parser_unavailable", reason, path=path, stage="migrate"))
            todo = TodoMarker("cpp.parser", path, reason, robot_id)
            change = MigrationChange("cpp.parser", path, path, "todo", reason, robot_id)
            return CppMigrationResult(source, path, (change,), (todo,), ("cpp.parser",), tuple(diagnostics), False)

        root = getattr(tree, "root_node", tree)
        nodes = _walk(root)
        context = _Context(source, path, robot_id, self.interface_kinds)
        _collect_interface_types(nodes, context)
        for node in nodes:
            node_type = getattr(node, "type", "")
            if node_type == "preproc_include":
                replacement = _replacement_include(node, source, context)
                if replacement is not None:
                    replacement_text, rule_id = replacement
                    span = _span(node)
                    if span is not None and replacement_text != _node_text(node, source):
                        context.edits.append(_Edit(span[0], span[1], replacement_text, rule_id))
                else:
                    parsed_include = _include_path(node, source)
                    if parsed_include is not None and _interface_package_and_name(parsed_include[0]) is not None:
                        _todo(
                            context,
                            "cpp.include.custom-interface",
                            "custom message/service include kind is unresolved; provide an explicit interface classification",
                        )
            elif node_type in {"type_identifier", "qualified_identifier", "qualified_type_identifier", "template_type"}:
                text = _node_text(node, source)
                type_replacements = {
                    "ros::NodeHandle": ("rclcpp::Node", "cpp.api.node-handle"),
                    "tf::TransformListener": ("tf2_ros::TransformListener", "cpp.api.tf2"),
                    "tf::StampedTransform": ("geometry_msgs::msg::TransformStamped", "cpp.api.tf2"),
                    "actionlib::SimpleActionClient<move_base_msgs::MoveBaseAction>": (
                        "rclcpp_action::Client<nav2_msgs::action::NavigateToPose>",
                        "cpp.api.navigation",
                    ),
                }
                replacement = type_replacements.get(text)
                if replacement is not None:
                    span = _span(node)
                    if span is not None:
                        context.edits.append(_Edit(span[0], span[1], replacement[0], replacement[1]))
            elif node_type == "call_expression":
                edit = _replace_call(node, source, context)
                if edit is not None:
                    if edit.reason:
                        _todo(context, edit.rule_id, edit.reason)
                    else:
                        context.edits.append(edit)
                elif _has_ros_unsupported_call(node, source):
                    _todo(context, "cpp.unsupported", "ROS 1 C++ API has no registered deterministic ROS 2 equivalent")
                elif _call_name(node, source) in {
                    "advertise", "subscribe", "advertiseService", "param", "getParam", "sendGoal"
                }:
                    _todo(
                        context,
                        "cpp.unsupported",
                        "ROS 1 C++ call shape is outside the registered deterministic conversion forms",
                    )

        try:
            migrated = _apply_edits(source, context.edits)
        except ValueError as exc:
            reason = f"overlapping parser edits require human review: {exc}"
            diagnostics.append(Diagnostic("cpp_edit_conflict", reason, path=path, stage="migrate"))
            _todo(context, "cpp.parser", reason)
            migrated = source
            context.edits.clear()

        # Deduplicate rule IDs while retaining registry/source order.
        applied: list[str] = []
        for edit in sorted(context.edits, key=lambda item: (item.start, item.end, item.rule_id)):
            if edit.rule_id not in applied:
                applied.append(edit.rule_id)
        changes: list[MigrationChange] = [
            MigrationChange(rule_id, path, path, "changed", robot_id=robot_id)
            for rule_id in applied
        ]
        changes.extend(
            MigrationChange(todo.rule_id, path, path, "todo", todo.reason, robot_id)
            for todo in context.todos
        )
        if not changes:
            reason = "no registered deterministic C++ ROS 1 construct was found"
            changes.append(MigrationChange("cpp.unsupported", path, path, "unchanged", reason, robot_id))
        changes.sort(key=lambda item: (item.source_path, item.rule_id, item.status, item.reason or ""))
        return CppMigrationResult(
            migrated,
            path,
            tuple(changes),
            tuple(sorted(context.todos, key=lambda item: (item.source_path, item.rule_id, item.reason))),
            tuple(applied),
            tuple(diagnostics),
            bool(getattr(self.parser, "available", True)),
        )

    def migrate_file(self, path: Path, *, robot_id: str | None = None) -> CppMigrationResult:
        source = path.read_text(encoding="utf-8")
        return self.migrate(source, source_path=path, robot_id=robot_id)


def apply_cpp_rules(
    source: str,
    *,
    source_path: str | Path,
    parser: CppParser | None = None,
    robot_id: str | None = None,
    interface_kinds: Mapping[str, str] | None = None,
    artifact_paths: Iterable[str | Path] = (),
) -> CppMigrationResult:
    """Apply the ordered C++ rules through the migration orchestration seam."""
    return CppRuleEngine(parser, interface_kinds=interface_kinds).migrate(
        source,
        source_path=source_path,
        robot_id=robot_id,
        artifact_paths=artifact_paths,
    )


__all__ = [
    "CPP_RULE_IDS",
    "CPP_RULES",
    "CppMigrationResult",
    "CppRule",
    "CppRuleEngine",
    "CppTreeSitterParser",
    "ParserUnavailable",
    "apply_cpp_rules",
]
