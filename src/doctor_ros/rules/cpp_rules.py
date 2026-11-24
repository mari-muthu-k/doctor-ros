"""Deterministic C++ ROS 1 to ROS 2 migration rules.

Only conversions that are correct in isolation are applied automatically:
header includes and ROS interface type names (``pkg::Msg`` ->
``pkg::msg::Msg``).  Everything that depends on the ROS 2 node structure --
``ros::NodeHandle``, publishers, subscriptions, services, parameters, logging,
``tf`` and ``actionlib`` -- is preserved byte-for-byte and reported as a TODO
whose reason names the ROS 2 construct to use.  A NodeHandle-based class must
become an ``rclcpp::Node`` (shared pointers, ``std::bind`` callbacks, a node
name in the constructor); a text rewrite of each call cannot do that safely.

All edits are made against node byte spans returned by ``tree-sitter-cpp``.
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
    "cpp.api.logging",
    "cpp.qos.queue-size",
    "cpp.api.tf2",
    "cpp.api.navigation",
    "cpp.api.custom-interface",
    "cpp.unsupported",
    "cpp.parser",
)

# Interface packages whose ``pkg::Name`` types are always messages/services.
_MESSAGE_PACKAGES = frozenset({
    "actionlib_msgs", "builtin_interfaces", "diagnostic_msgs", "geometry_msgs",
    "nav_msgs", "sensor_msgs", "shape_msgs", "std_msgs", "stereo_msgs",
    "trajectory_msgs", "visualization_msgs",
})
_SERVICE_PACKAGES = frozenset({"std_srvs"})

# Direct header replacements.  Interface headers are derived separately.
_HEADER_MAP = {
    "ros/ros.h": ("rclcpp/rclcpp.hpp", "cpp.include.roscpp"),
    "tf/transform_listener.h": ("tf2_ros/transform_listener.h", "cpp.include.tf"),
    "tf/transform_broadcaster.h": ("tf2_ros/transform_broadcaster.h", "cpp.include.tf"),
    "actionlib/client/simple_action_client.h": ("rclcpp_action/rclcpp_action.hpp", "cpp.api.navigation"),
    "move_base_msgs/MoveBaseAction.h": ("nav2_msgs/action/navigate_to_pose.hpp", "cpp.api.navigation"),
}
_ROS1_HEADER_PREFIXES = ("ros/", "tf/", "actionlib/", "move_base_msgs/", "dynamic_reconfigure/", "nodelet/", "pluginlib/")

_LOG_MACROS = {
    "ROS_DEBUG": "RCLCPP_DEBUG", "ROS_INFO": "RCLCPP_INFO", "ROS_WARN": "RCLCPP_WARN",
    "ROS_ERROR": "RCLCPP_ERROR", "ROS_FATAL": "RCLCPP_FATAL",
}

# ROS 1 handle types and the ROS 2 construct a human must choose instead.
_HANDLE_TYPES = {
    "ros::NodeHandle": ("cpp.api.node-handle", "ROS 2 has no NodeHandle; make the class inherit rclcpp::Node (or hold an rclcpp::Node::SharedPtr) and create entities from it"),
    "ros::Publisher": ("cpp.api.publisher", "use rclcpp::Publisher<MessageT>::SharedPtr"),
    "ros::Subscriber": ("cpp.api.subscriber", "use rclcpp::Subscription<MessageT>::SharedPtr"),
    "ros::ServiceServer": ("cpp.api.service", "use rclcpp::Service<ServiceT>::SharedPtr"),
    "ros::ServiceClient": ("cpp.api.service", "use rclcpp::Client<ServiceT>::SharedPtr"),
    "ros::Timer": ("cpp.api.roscpp", "use rclcpp::TimerBase::SharedPtr created with create_wall_timer"),
    "ros::Rate": ("cpp.api.roscpp", "use rclcpp::Rate"),
}


class ParserUnavailable(RuntimeError):
    """Raised only when callers explicitly require a parser tree."""


class CppParser(Protocol):
    available: bool

    def parse(self, source: str, *, path: str = "") -> Any: ...


class CppTreeSitterParser:
    """Small adapter around ``tree-sitter-cpp``.

    The adapter accepts both the current and older tree-sitter Python APIs.
    ``parse`` returns ``None`` when the dependency cannot be loaded so callers
    can produce a safe TODO without guessing a grammar.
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


@dataclass
class _Context:
    source: str
    encoded: bytes
    source_path: str
    robot_id: str | None
    interface_kinds: Mapping[str, str]
    parents: dict[int, Any]
    kinds: dict[str, str] = field(default_factory=dict)
    publisher_fields: set[str] = field(default_factory=set)
    edits: list[_Edit] = field(default_factory=list)
    todos: list[TodoMarker] = field(default_factory=list)
    preserved: list[tuple[int, int]] = field(default_factory=list)


# The order is part of the public deterministic behavior.
CPP_RULES: tuple[CppRule, ...] = tuple(CppRule(rule_id) for rule_id in CPP_RULE_IDS)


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


def _span(node: Any) -> tuple[int, int] | None:
    start = getattr(node, "start_byte", None)
    end = getattr(node, "end_byte", None)
    if isinstance(start, int) and isinstance(end, int) and 0 <= start <= end:
        return start, end
    return None


def _text(node: Any, context: _Context) -> str:
    span = _span(node)
    if span is not None:
        return context.encoded[span[0]:span[1]].decode("utf-8", errors="replace")
    value = getattr(node, "text", None)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def _line(node: Any, context: _Context) -> int:
    point = getattr(node, "start_point", None)
    if point is not None:
        return int(point[0]) + 1
    span = _span(node)
    return context.encoded[: span[0]].count(b"\n") + 1 if span else 1


def _walk(root: Any) -> tuple[list[Any], dict[int, Any]]:
    """Return nodes in source order plus a parent map keyed by ``id(node)``."""
    found: list[Any] = []
    parents: dict[int, Any] = {}

    def visit(node: Any) -> None:
        found.append(node)
        for child in _children(node):
            parents[id(child)] = node
            visit(child)

    visit(root)
    found.sort(key=lambda item: (_span(item) or (0, 0), getattr(item, "type", "")))
    return found, parents


def _ancestor(node: Any, context: _Context, types: set[str]) -> Any | None:
    current = context.parents.get(id(node))
    while current is not None and getattr(current, "type", "") not in types:
        current = context.parents.get(id(current))
    return current


def _snake_case(value: str) -> str:
    """rosidl's CamelCase -> snake_case conversion used for generated headers."""
    result: list[str] = []
    for index, char in enumerate(value):
        if char.isupper() and index:
            previous = value[index - 1]
            following = value[index + 1] if index + 1 < len(value) else ""
            if previous.islower() or previous.isdigit() or (previous.isupper() and following.islower()):
                result.append("_")
        result.append(char.lower())
    return "".join(result)


def _include_path(text: str) -> tuple[str, int, int] | None:
    """Return the include path and its offsets inside the directive text."""
    for opening, closing in (("<", ">"), ('"', '"')):
        start = text.find(opening)
        if start >= 0:
            end = text.find(closing, start + 1)
            if end > start:
                return text[start + 1 : end], start + 1, end
    return None


def _call_name(node: Any, context: _Context) -> tuple[str, str]:
    """Return (full function text, final identifier) for a call."""
    function = _field(node, "function")
    text = _text(function, context).strip() if function is not None else _text(node, context)
    base = text.split("<", 1)[0]
    tail = base
    for separator in ("->", ".", "::"):
        if separator in tail:
            tail = tail.rsplit(separator, 1)[1]
    return text, tail.strip()


def _call_object(function_text: str) -> str | None:
    base = function_text.split("<", 1)[0]
    for separator in ("->", "."):
        if separator in base:
            return base.rsplit(separator, 1)[0].strip()
    return None


def _template_argument(function_text: str) -> str | None:
    if "<" not in function_text or ">" not in function_text:
        return None
    return function_text.split("<", 1)[1].rsplit(">", 1)[0].strip()


def _arguments(node: Any, context: _Context) -> tuple[str, ...]:
    arguments = _field(node, "arguments")
    if arguments is None:
        return ()
    return tuple(_text(child, context).strip() for child in _children(arguments) if getattr(child, "type", "") not in {",", "(", ")", "comment"})


def _ros2_type(type_name: str, context: _Context) -> str:
    """``pkg::Name`` -> ``pkg::msg::Name`` when the kind is known."""
    pieces = type_name.split("::")
    if len(pieces) == 2:
        kind = context.kinds.get(type_name)
        if kind:
            return f"{pieces[0]}::{kind}::{pieces[1]}"
    return type_name


_ROS2_KIND_SEGMENTS = frozenset({"msg", "srv", "action"})


def _is_ros2_interface(pieces: Sequence[str]) -> bool:
    """``pkg::msg::Name`` is already the ROS 2 spelling."""
    return len(pieces) >= 3 and pieces[1] in _ROS2_KIND_SEGMENTS


def _record_kind(type_name: str, kind: str, context: _Context) -> None:
    type_name = type_name.strip().lstrip(":")
    if type_name.count("::") == 1 and not type_name.startswith(("ros::", "tf::", "std::", "actionlib::")):
        context.kinds.setdefault(type_name, kind)


def _collect_kinds(nodes: Sequence[Any], context: _Context) -> None:
    """Classify ``pkg::Name`` interface types from structured usage."""
    for key, kind in context.interface_kinds.items():
        if kind in {"msg", "srv", "action"}:
            _record_kind(key, kind, context)
    for node in nodes:
        node_type = getattr(node, "type", "")
        if node_type == "qualified_identifier" and getattr(context.parents.get(id(node)), "type", "") != "qualified_identifier":
            text = _text(node, context)
            pieces = text.split("::")
            if _is_ros2_interface(pieces):
                continue
            if len(pieces) >= 3 and pieces[2] in {"Request", "Response"}:
                _record_kind("::".join(pieces[:2]), "srv", context)
            elif len(pieces) >= 3 and pieces[2] in {"ConstPtr", "Ptr"}:
                _record_kind("::".join(pieces[:2]), "msg", context)
            elif len(pieces) >= 2 and pieces[0] in _MESSAGE_PACKAGES:
                _record_kind("::".join(pieces[:2]), "msg", context)
            elif len(pieces) >= 2 and pieces[0] in _SERVICE_PACKAGES:
                _record_kind("::".join(pieces[:2]), "srv", context)
        elif node_type == "call_expression":
            function_text, name = _call_name(node, context)
            template = _template_argument(function_text)
            if template and name in {"advertise", "subscribe"}:
                _record_kind(template, "msg", context)
            elif template and name in {"advertiseService", "serviceClient"}:
                _record_kind(template, "srv", context)


def _todo(context: _Context, node: Any, rule_id: str, reason: str, preserve: Any | None = None) -> None:
    marker = TodoMarker(rule_id, context.source_path, f"line {_line(node, context)}: {reason}", context.robot_id)
    if marker not in context.todos:
        context.todos.append(marker)
    span = _span(preserve if preserve is not None else node)
    if span is not None:
        context.preserved.append(span)


def _inside_preserved(span: tuple[int, int], context: _Context) -> bool:
    return any(start <= span[0] and span[1] <= end for start, end in context.preserved)


def _handle_include(node: Any, context: _Context) -> None:
    text = _text(node, context)
    parsed = _include_path(text)
    span = _span(node)
    if parsed is None or span is None:
        return
    include, path_start, path_end = parsed
    mapped = _HEADER_MAP.get(include)
    if mapped is None:
        pieces = include.split("/")
        if len(pieces) == 2 and pieces[1].endswith(".h"):
            key = f"{pieces[0]}::{pieces[1][:-2]}"
            kind = context.kinds.get(key)
            if kind:
                mapped = (f"{pieces[0]}/{kind}/{_snake_case(pieces[1][:-2])}.hpp", "cpp.include.custom-interface")
    if mapped is not None:
        replacement = text[:path_start] + mapped[0] + text[path_end:]
        if replacement != text:
            context.edits.append(_Edit(span[0], span[1], replacement, mapped[1]))
    elif include.startswith(_ROS1_HEADER_PREFIXES):
        _todo(context, node, "cpp.unsupported", f"ROS 1 header <{include}> has no registered ROS 2 replacement")


def _log_macro(name: str) -> str | None:
    """``ROS_INFO``/``ROS_WARN_STREAM``/... -> the base ROS 1 macro name."""
    return next((macro for macro in _LOG_MACROS if name == macro or name.startswith(macro + "_")), None)


def _suggest_qos(depth: str, latch: str | None) -> str:
    qos = f"rclcpp::QoS({depth})"
    if latch is not None and latch.strip() == "true":
        qos += ".transient_local()"
    return qos


def _handle_call(node: Any, context: _Context) -> None:
    function_text, name = _call_name(node, context)
    args = _arguments(node, context)
    obj = _call_object(function_text)
    template = _template_argument(function_text)
    statement = _ancestor(node, context, {"expression_statement", "declaration", "field_declaration", "return_statement"}) or node

    if function_text.split("<", 1)[0] in {"ros::init"}:
        node_name = args[2] if len(args) >= 3 else "<node name>"
        _todo(context, node, "cpp.api.roscpp", f"use rclcpp::init(argc, argv); the node name {node_name} moves to the rclcpp::Node constructor", statement)
    elif function_text in {"ros::spin", "ros::spinOnce"}:
        _todo(context, node, "cpp.api.roscpp", f"{function_text}() needs the node: rclcpp::spin(std::make_shared<YourNode>()) then rclcpp::shutdown()", statement)
    elif name == "advertise" and obj is not None and len(args) >= 2:
        message = _ros2_type(template, context) if template else "MessageT"
        qos = _suggest_qos(args[1], args[2] if len(args) >= 3 else None)
        _todo(context, node, "cpp.api.publisher", f"use create_publisher<{message}>({args[0]}, {qos}) on the rclcpp::Node", statement)
    elif name == "subscribe" and obj is not None and len(args) >= 3:
        callback = args[2]
        bound = f"std::bind({callback}, this, std::placeholders::_1)" if callback.startswith("&") else callback
        _todo(context, node, "cpp.api.subscriber", f"use create_subscription<MessageT>({args[0]}, rclcpp::QoS({args[1]}), {bound}) on the rclcpp::Node", statement)
    elif name == "advertiseService" and obj is not None and len(args) >= 2:
        callback = args[1]
        bound = f"std::bind({callback}, this, std::placeholders::_1, std::placeholders::_2)" if callback.startswith("&") else callback
        _todo(context, node, "cpp.api.service", f"use create_service<ServiceT>({args[0]}, {bound}) on the rclcpp::Node", statement)
    elif name in {"param", "getParam", "setParam", "hasParam", "deleteParam"} and obj is not None:
        if name == "param" and len(args) >= 3:
            value_type = template or "T"
            reason = f"use declare_parameter<{value_type}>({args[0]}, {args[2]}) then get_parameter({args[0]}, {args[1]}) on the rclcpp::Node"
        else:
            reason = f"NodeHandle::{name} has no direct equivalent; declare the parameter on the rclcpp::Node and use get_parameter/set_parameter"
        _todo(context, node, "cpp.api.parameter", reason, statement)
    elif _log_macro(name) is not None:
        macro = _log_macro(name) or ""
        replacement = _LOG_MACROS[macro] + name[len(macro):]
        _todo(context, node, "cpp.api.logging", f"use {replacement}(get_logger(), ...) with the node's logger", statement)
    elif name == "publish" and obj is not None and obj.split("->")[-1].split(".")[-1] in context.publisher_fields:
        _todo(context, node, "cpp.api.publisher", f"ROS 2 publishers are shared pointers: use {obj}->publish(...)", statement)
    elif function_text.startswith(("ros::", "tf::", "actionlib::")):
        _todo(context, node, "cpp.unsupported", f"`{function_text}` has no registered ROS 2 equivalent", statement)
    elif name in {"lookupTransform", "waitForTransform", "canTransform", "transformPose", "transformPoint", "sendTransform"}:
        _todo(context, node, "cpp.api.tf2", f"tf `{name}` changes in tf2_ros: use a tf2_ros::Buffer (e.g. buffer->lookupTransform(target, source, tf2::TimePointZero))", statement)
    elif name in {"sendGoal", "waitForResult", "getState", "waitForServer", "cancelGoal"}:
        _todo(context, node, "cpp.api.navigation", f"actionlib `{name}` becomes rclcpp_action::Client (async_send_goal / wait_for_action_server)", statement)


def _handle_type(node: Any, context: _Context) -> None:
    """ROS 1 handle/tf/actionlib types are preserved with a TODO."""
    text = _text(node, context)
    base = text.split("<", 1)[0]
    owner = _ancestor(node, context, {"field_declaration", "declaration", "parameter_declaration", "field_initializer", "catch_clause", "template_argument_list"}) or node
    if base in _HANDLE_TYPES:
        rule_id, reason = _HANDLE_TYPES[base]
        if base == "ros::Publisher" and getattr(owner, "type", "") == "field_declaration":
            for child in _children(owner):
                if getattr(child, "type", "") == "field_identifier":
                    context.publisher_fields.add(_text(child, context))
        _todo(context, node, rule_id, f"`{text}`: {reason}", owner)
    elif base == "tf::TransformException":
        _todo(context, node, "cpp.api.tf2", "catch tf2::TransformException (tf2/exceptions.h) instead", owner)
    elif base.startswith("tf::"):
        _todo(context, node, "cpp.api.tf2", f"`{text}` has no 1:1 tf2_ros type; use tf2_ros::Buffer + tf2_ros::TransformListener and geometry_msgs::msg::TransformStamped", owner)
    elif base.startswith("actionlib::"):
        _todo(context, node, "cpp.api.navigation", f"`{text}` becomes rclcpp_action::Client<ActionT>::SharedPtr", owner)
    elif base.startswith("ros::"):
        _todo(context, node, "cpp.unsupported", f"`{text}` has no registered ROS 2 equivalent", owner)


def _handle_service_callback(node: Any, context: _Context) -> None:
    """A ``bool cb(Srv::Request&, Srv::Response&)`` callback needs a new signature."""
    declarator = _field(node, "declarator")
    parameters = _field(declarator, "parameters") if declarator is not None else None
    if parameters is None:
        return
    text = _text(parameters, context)
    if "::Request" in text and "::Response" in text:
        name = _text(_field(declarator, "declarator"), context) if _field(declarator, "declarator") is not None else "callback"
        _todo(
            context, parameters, "cpp.api.service",
            f"service callback `{name}` must become void {name}(const std::shared_ptr<ServiceT::Request> request, std::shared_ptr<ServiceT::Response> response) and stop returning bool",
        )


def _handle_interface_type(node: Any, context: _Context) -> None:
    span = _span(node)
    if span is None or _inside_preserved(span, context):
        return
    text = _text(node, context)
    pieces = text.split("::")
    if len(pieces) < 2 or _is_ros2_interface(pieces):
        return
    key = "::".join(pieces[:2])
    kind = context.kinds.get(key)
    if not kind:
        return
    rest = pieces[2:]
    if rest and rest[0] == "ConstPtr":
        rest = ["ConstSharedPtr", *rest[1:]]
    elif rest and rest[0] == "Ptr":
        rest = ["SharedPtr", *rest[1:]]
    replacement = "::".join([pieces[0], kind, pieces[1], *rest])
    rule_id = "cpp.api.custom-interface"
    context.edits.append(_Edit(span[0], span[1], replacement, rule_id))


def _apply_edits(encoded: bytes, edits: Sequence[_Edit]) -> str:
    ordered = sorted(edits, key=lambda item: (item.start, item.end, item.rule_id))
    previous_end = -1
    for edit in ordered:
        if edit.start < previous_end:
            raise ValueError("overlapping C++ migration edits")
        previous_end = edit.end
    output = encoded
    for edit in reversed(ordered):
        output = output[: edit.start] + edit.replacement.encode("utf-8") + output[edit.end :]
    return output.decode("utf-8")


def _artifact_paths(policy: ArtifactPolicy, artifacts: Iterable[str | Path]) -> tuple[str, ...]:
    """Validate report paths without writing anything outside ``migration/``."""
    return tuple(sorted({policy.validate("migrate", artifact) for artifact in artifacts}))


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
        nodes, parents = _walk(root)
        context = _Context(source, source.encode("utf-8"), path, robot_id, self.interface_kinds, parents)
        _collect_kinds(nodes, context)

        # Pass 1: everything that must stay byte-for-byte becomes a TODO.
        # Handle types first so publisher fields are known for publish calls.
        for node in nodes:
            node_type = getattr(node, "type", "")
            parent_type = getattr(parents.get(id(node)), "type", "")
            if node_type in {"qualified_identifier", "template_type"} and parent_type not in {"qualified_identifier", "call_expression", "template_function"}:
                _handle_type(node, context)
            elif node_type == "function_definition":
                _handle_service_callback(node, context)
        for node in nodes:
            if getattr(node, "type", "") == "call_expression":
                _handle_call(node, context)

        # Pass 2: deterministic renames outside the preserved spans.
        for node in nodes:
            node_type = getattr(node, "type", "")
            if node_type == "preproc_include":
                _handle_include(node, context)
            elif node_type == "qualified_identifier" and getattr(parents.get(id(node)), "type", "") != "qualified_identifier":
                _handle_interface_type(node, context)

        try:
            migrated = _apply_edits(context.encoded, context.edits)
        except ValueError as exc:
            reason = f"overlapping parser edits require human review: {exc}"
            diagnostics.append(Diagnostic("cpp_edit_conflict", reason, path=path, stage="migrate"))
            context.todos.append(TodoMarker("cpp.parser", path, reason, robot_id))
            migrated = source
            context.edits.clear()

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
