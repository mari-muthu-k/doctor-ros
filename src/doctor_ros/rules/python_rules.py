"""Deterministic Python ``ast`` migration rules for ROS 1 source.

The rules intentionally use the AST only for locating constructs and reading
literal arguments.  Source is never regenerated with ``ast.unparse``.  Every
replacement is applied to the original text by byte offsets, which keeps
comments and unrelated formatting intact.
"""

from __future__ import annotations

import ast
import io
import tokenize
from dataclasses import dataclass
from typing import Iterable, Sequence

from doctor_ros.domain.models import MigrationChange, SourceLocation, TodoMarker


PYTHON_RULE_IDS = (
    "python.rospy.import",
    "python.rospy.parameter",
    "python.rospy.publisher",
    "python.rospy.subscriber",
    "python.rospy.service",
    "python.rospy.lifecycle",
    "python.actionlib.move_base",
    "python.tf.usage",
    "python.qos",
)


@dataclass(frozen=True)
class RuleApplication:
    """One deterministic rule observation, including its source location."""

    rule_id: str
    source_path: str
    output_path: str
    status: str
    source_location: SourceLocation
    reason: str | None = None
    robot_id: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {"changed", "unchanged", "todo"}:
            raise ValueError(f"unsupported rule status: {self.status}")
        if self.status == "changed" and self.reason is not None:
            raise ValueError("changed applications cannot have a reason")
        if self.status != "changed" and not self.reason:
            raise ValueError("unchanged and todo applications require a reason")

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "source_path": self.source_path,
            "output_path": self.output_path,
            "status": self.status,
            "source_location": self.source_location.to_dict(),
            "reason": self.reason,
            "robot_id": self.robot_id,
        }


@dataclass(frozen=True)
class PythonRuleResult:
    """Stable result of migrating one Python source file."""

    source: str
    changed: bool
    changes: tuple[MigrationChange, ...] = ()
    todos: tuple[TodoMarker, ...] = ()
    applications: tuple[RuleApplication, ...] = ()
    applied_rule_ids: tuple[str, ...] = ()

    @property
    def output(self) -> str:
        return self.source

    @property
    def content(self) -> str:
        return self.source

    @property
    def status(self) -> str:
        if self.changed:
            return "changed"
        if self.todos:
            return "todo"
        return "unchanged"

    @property
    def source_path(self) -> str:
        items = self.changes or self.todos or self.applications
        return items[0].source_path if items else "<memory>"

    @property
    def output_path(self) -> str:
        return self.source_path

    @property
    def rule_id(self) -> str | None:
        return self.applied_rule_ids[0] if self.applied_rule_ids else None

    @property
    def unchanged(self) -> bool:
        return not self.changed

    def to_dict(self) -> dict[str, object]:
        return {
            "changed": self.changed,
            "source": self.source,
            "changes": [item.to_dict() for item in self.changes],
            "todos": [item.to_dict() for item in self.todos],
            "applications": [item.to_dict() for item in self.applications],
            "applied_rule_ids": list(self.applied_rule_ids),
        }


@dataclass(frozen=True)
class _Edit:
    start: int
    end: int
    replacement: str
    application: RuleApplication


@dataclass(frozen=True)
class _Todo:
    node: ast.AST
    rule_id: str
    reason: str


class PythonAstMigration:
    """Apply the ordered, allow-listed Python migration rules."""

    rule_ids = PYTHON_RULE_IDS

    def migrate(
        self,
        source: str,
        *,
        source_path: str = "<memory>",
        robot_id: str | None = None,
    ) -> PythonRuleResult:
        try:
            tree = ast.parse(source, filename=source_path)
        except SyntaxError as exc:
            location = SourceLocation(source_path, exc.lineno or 1, (exc.offset or 1))
            application = RuleApplication(
                "python.parse", source_path, source_path, "todo", location,
                f"Python AST parsing failed: {exc.msg}", robot_id,
            )
            todo = TodoMarker(application.rule_id, source_path, application.reason or "parse failure", robot_id)
            return PythonRuleResult(source, False, todos=(todo,), applications=(application,), applied_rule_ids=(application.rule_id,))

        lines = source.splitlines(keepends=True)
        offsets = _line_offsets(lines)
        parents = _parents(tree)
        comments = _comment_spans(source)
        action_targets = _action_targets(tree)
        edits: list[_Edit] = []
        todos: list[_Todo] = []
        qos_needed = False
        qos_durability_needed = False
        action_import_needed = False
        nav_import_needed = False

        # Imports are handled first in the ordered registry.  Import aliases
        # are deliberately rejected rather than guessed.
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname is not None:
                        continue
                    if alias.name == "rospy":
                        replacement = "import rclpy"
                        if _has_qos_call(tree):
                            replacement += "\nfrom rclpy.qos import QoSProfile"
                            if _has_latched_qos(tree):
                                replacement = "import rclpy\nfrom rclpy.qos import QoSProfile, QoSDurabilityPolicy"
                                qos_durability_needed = True
                            qos_needed = True
                        if _has_action_client(tree):
                            replacement += "\nfrom rclpy.action import ActionClient"
                            action_import_needed = True
                        edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.import", robot_id))
                    elif alias.name == "tf":
                        edits.append(self._edit_node(node, source_path, offsets, "import tf2_ros", "python.tf.usage", robot_id))
                    elif alias.name == "actionlib":
                        if _has_action_client(tree):
                            edits.append(self._edit_node(node, source_path, offsets, "from rclpy.action import ActionClient", "python.actionlib.move_base", robot_id))
                            action_import_needed = True
                        else:
                            todos.append(_Todo(node, "python.actionlib.move_base", "actionlib construct is not a supported move_base client"))
            elif isinstance(node, ast.ImportFrom):
                names = tuple(alias.name for alias in node.names)
                if node.module == "move_base_msgs.msg" and set(names).issubset({"MoveBaseAction", "MoveBaseGoal"}):
                    edits.append(self._edit_node(node, source_path, offsets, "from nav2_msgs.action import NavigateToPose", "python.actionlib.move_base", robot_id))
                    nav_import_needed = True
                elif node.module == "rospy":
                    todos.append(_Todo(node, "python.rospy.import", "from-rospy imports require a node-context decision"))

        # Calls and expressions are located structurally.  A full-call edit is
        # used only where argument order or a new ROS 2 expression is needed.
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _dotted_name(node.func)
            if name == "rospy.get_param":
                replacement = self._parameter_replacement(node, source, parents)
                if replacement is None:
                    todos.append(_Todo(node, "python.rospy.parameter", "parameter name or default is dynamic; no declaration was inferred"))
                else:
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.parameter", robot_id))
            elif name in {"rospy.Publisher", "rospy.Subscriber"}:
                replacement, qos_flags, reason = self._communication_replacement(node, name, source, parents)
                if replacement is None:
                    todos.append(_Todo(node, "python.rospy.publisher" if name.endswith("Publisher") else "python.rospy.subscriber", reason or "communication declaration is unsupported"))
                else:
                    qos_needed = qos_needed or qos_flags[0]
                    qos_durability_needed = qos_durability_needed or qos_flags[1]
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.publisher" if name.endswith("Publisher") else "python.rospy.subscriber", robot_id))
            elif name == "rospy.Service":
                replacement = self._service_replacement(node, source, parents)
                if replacement is None:
                    todos.append(_Todo(node, "python.rospy.service", "service declaration is dynamic or has unsupported arguments"))
                else:
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.service", robot_id))
            elif name in {"rospy.init_node", "rospy.spin"}:
                if name == "rospy.init_node" and len(node.args) >= 1 and not node.keywords:
                    edits.append(self._edit_node(node, source_path, offsets, "rclpy.init()", "python.rospy.lifecycle", robot_id))
                elif name == "rospy.spin" and not node.args and not node.keywords:
                    edits.append(self._edit_node(node, source_path, offsets, "rclpy.spin(node)", "python.rospy.lifecycle", robot_id))
                else:
                    todos.append(_Todo(node, "python.rospy.lifecycle", "lifecycle call has dynamic or unsupported arguments"))
            elif name == "actionlib.SimpleActionClient":
                replacement = self._action_replacement(node, source, parents, action_targets)
                if replacement is None:
                    todos.append(_Todo(node, "python.actionlib.move_base", "only a literal move_base SimpleActionClient is supported"))
                else:
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.actionlib.move_base", robot_id))
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "send_goal" and _attribute_base(node.func) in action_targets:
                start, end = _span(node.func, offsets)
                function_source = _segment(node.func, source)
                replacement = function_source[:-len("send_goal")] + "send_goal_async"
                edits.append(_Edit(
                    start,
                    end,
                    replacement,
                    RuleApplication("python.actionlib.move_base", source_path, source_path, "changed", SourceLocation(source_path, node.func.lineno, node.func.col_offset + 1), None, robot_id),
                ))
            elif name in {"MoveBaseGoal", "move_base_msgs.msg.MoveBaseGoal"} and not node.args and not node.keywords:
                edits.append(self._edit_node(node, source_path, offsets, "NavigateToPose.Goal()", "python.actionlib.move_base", robot_id))
            elif name in {"tf.TransformListener", "tf.TransformBroadcaster"}:
                if node.args or node.keywords:
                    todos.append(_Todo(node, "python.tf.usage", "tf construct has arguments requiring a human migration decision"))
                else:
                    target = "tf2_ros.TransformListener" if name.endswith("Listener") else "tf2_ros.TransformBroadcaster"
                    edits.append(self._edit_node(node, source_path, offsets, f"{target}()", "python.tf.usage", robot_id))
            elif name == "tf.transformations":
                todos.append(_Todo(node, "python.tf.usage", "tf.transformations has no deterministic tf2_ros equivalent"))
            elif name is not None and name.startswith("rospy."):
                todos.append(_Todo(node, "python.rospy.lifecycle", f"unsupported rospy operation `{name}` was preserved"))
            elif name is not None and name.startswith("actionlib."):
                todos.append(_Todo(node, "python.actionlib.move_base", f"unsupported actionlib operation `{name}` was preserved"))
            elif name is not None and name.startswith("tf."):
                todos.append(_Todo(node, "python.tf.usage", f"unsupported tf operation `{name}` was preserved"))

        # A direct queue_size/latch expression outside a supported publisher or
        # subscriber is intentionally visible as TODO rather than rewritten.
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg in {"queue_size", "latch"}:
                call = parents.get(node)
                if not isinstance(call, ast.Call) or _dotted_name(call.func) not in {"rospy.Publisher", "rospy.Subscriber"}:
                    todos.append(_Todo(node, "python.qos", f"{node.arg} is outside a supported ROS 1 publisher/subscriber"))

        # Do not replace a construct containing a comment.  This preserves
        # comments byte-for-byte and makes the required human decision explicit.
        valid_edits: list[_Edit] = []
        for edit in edits:
            if _contains_comment(edit.start, edit.end, comments):
                todos.append(_Todo(_node_for_application(edit, tree), edit.application.rule_id, "construct contains a comment and was preserved byte-for-byte"))
            else:
                valid_edits.append(edit)

        # Nested edits are redundant when a parent call was replaced.  Keep the
        # first ordered edit and discard overlapping descendants deterministically.
        valid_edits.sort(key=lambda item: (item.start, -(item.end - item.start), item.application.rule_id))
        selected: list[_Edit] = []
        for edit in valid_edits:
            if selected and edit.start < selected[-1].end:
                continue
            selected.append(edit)

        if qos_needed and not _has_qos_import(tree):
            # The import replacement is the only insertion point.  If a source
            # has no rospy import, do not invent a module location.
            import_edit = next((item for item in selected if item.application.rule_id == "python.rospy.import"), None)
            if import_edit is not None and "rclpy.qos" not in import_edit.replacement:
                suffix = ", QoSDurabilityPolicy" if qos_durability_needed else ""
                selected[selected.index(import_edit)] = _Edit(
                    import_edit.start,
                    import_edit.end,
                    import_edit.replacement + f"\nfrom rclpy.qos import QoSProfile{suffix}",
                    import_edit.application,
                )

        output = _apply_edits(source, selected)
        applications = [edit.application for edit in selected]
        applications.extend(self._todo_application(todo, source_path, offsets, robot_id) for todo in todos)
        if not applications:
            location = SourceLocation(source_path, 1, 1)
            applications = [RuleApplication("python.noop", source_path, source_path, "unchanged", location, "no supported deterministic Python construct found", robot_id)]
        applications.sort(key=lambda item: (item.source_location.path, item.source_location.line or 0, item.source_location.column or 0, item.rule_id, item.status))
        changes = tuple(
            MigrationChange(
                app.rule_id,
                source_path,
                source_path,
                app.status,
                reason=app.reason,
                robot_id=robot_id,
            )
            for app in applications
        )
        todo_markers = tuple(
            TodoMarker(app.rule_id, source_path, app.reason or "human decision required", robot_id)
            for app in applications if app.status == "todo"
        )
        applied_ids = tuple(sorted({application.rule_id for application in applications}))
        return PythonRuleResult(output, any(app.status == "changed" for app in applications), changes, todo_markers, tuple(applications), applied_ids)

    @staticmethod
    def _edit_node(node: ast.AST, path: str, offsets: Sequence[int], replacement: str, rule_id: str, robot_id: str | None) -> _Edit:
        start, end = _span(node, offsets)
        return _Edit(start, end, replacement, RuleApplication(rule_id, path, path, "changed", SourceLocation(path, node.lineno, node.col_offset + 1), None, robot_id))

    @staticmethod
    def _parameter_replacement(node: ast.Call, source: str, parents: dict[ast.AST, ast.AST]) -> str | None:
        if len(node.args) not in {1, 2} or node.keywords:
            return None
        name = _literal_string(node.args[0])
        if name is None:
            return None
        if name.startswith("~"):
            name = name[1:]
        default = _segment(node.args[1], source) if len(node.args) == 2 else None
        expression = f"self.declare_parameter({name!r}"
        if default is not None:
            expression += f", {default}"
        return expression + ").value"

    @staticmethod
    def _communication_replacement(node: ast.Call, name: str, source: str, parents: dict[ast.AST, ast.AST]) -> tuple[str | None, tuple[bool, bool], str | None]:
        if len(node.args) < 2:
            return None, (False, False), "publisher/subscriber has too few positional arguments"
        if any(keyword.arg not in {"queue_size", "latch"} for keyword in node.keywords):
            return None, (False, False), "publisher/subscriber has unsupported keyword arguments"
        queue = next((keyword.value for keyword in node.keywords if keyword.arg == "queue_size"), None)
        latch = next((keyword.value for keyword in node.keywords if keyword.arg == "latch"), None)
        if queue is None:
            return None, (False, False), "queue_size is required to choose a deterministic ROS 2 depth"
        if not isinstance(queue, ast.Constant) or isinstance(queue.value, bool) or not isinstance(queue.value, int):
            return None, (False, False), "queue_size is dynamic; no ROS 2 depth was inferred"
        if latch is not None and not isinstance(latch, ast.Constant) or (latch is not None and not isinstance(latch.value, bool)):
            return None, (False, False), "latch value is dynamic; transient-local durability was not inferred"
        receiver = _receiver(node, parents)
        topic = _segment(node.args[0], source)
        message = _segment(node.args[1], source)
        depth = _segment(queue, source)
        qos = f"QoSProfile(depth={depth}"
        durability = bool(latch is not None and getattr(latch, "value", False))
        if durability:
            qos += ", durability=QoSDurabilityPolicy.TRANSIENT_LOCAL"
        qos += ")"
        if name.endswith("Publisher"):
            replacement = f"{receiver}.create_publisher({message}, {topic}, {qos})"
        else:
            if len(node.args) < 3:
                return None, (False, False), "subscriber callback is required"
            callback = _segment(node.args[2], source)
            replacement = f"{receiver}.create_subscription({message}, {topic}, {callback}, {qos})"
        return replacement, (True, durability), None

    @staticmethod
    def _service_replacement(node: ast.Call, source: str, parents: dict[ast.AST, ast.AST]) -> str | None:
        if len(node.args) != 3 or node.keywords:
            return None
        receiver = _receiver(node, parents)
        return f"{receiver}.create_service({_segment(node.args[1], source)}, {_segment(node.args[0], source)}, {_segment(node.args[2], source)})"

    @staticmethod
    def _action_replacement(node: ast.Call, source: str, parents: dict[ast.AST, ast.AST], targets: set[str]) -> str | None:
        if len(node.args) != 2 or node.keywords or _literal_string(node.args[0]) != "move_base":
            return None
        if _dotted_name(node.args[1]) not in {"MoveBaseAction", "move_base_msgs.msg.MoveBaseAction"}:
            return None
        receiver = _receiver(node, parents)
        return f"ActionClient({receiver}, NavigateToPose, 'navigate_to_pose')"

    @staticmethod
    def _todo_application(todo: _Todo, path: str, offsets: Sequence[int], robot_id: str | None) -> RuleApplication:
        node = todo.node
        line = getattr(node, "lineno", 1)
        column = getattr(node, "col_offset", 0) + 1
        return RuleApplication(todo.rule_id, path, path, "todo", SourceLocation(path, line, column), todo.reason, robot_id)


def migrate_python(source: str, *, source_path: str = "<memory>", robot_id: str | None = None) -> PythonRuleResult:
    """Convenience function for deterministic one-file migration."""
    return PythonAstMigration().migrate(source, source_path=source_path, robot_id=robot_id)


# Public aliases used by callers that describe the component as an engine.
PythonAstRuleEngine = PythonAstMigration
PythonRuleEngine = PythonAstMigration


def _line_offsets(lines: Sequence[str]) -> list[int]:
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line)
        )
    return offsets


def _span(node: ast.AST, offsets: Sequence[int]) -> tuple[int, int]:
    start = offsets[node.lineno - 1] + node.col_offset
    end = offsets[node.end_lineno - 1] + node.end_col_offset  # type: ignore[attr-defined]
    return start, end


def _segment(node: ast.AST, source: str) -> str:
    segment = ast.get_source_segment(source, node)
    if segment is None:
        raise ValueError("AST node has no source segment")
    return segment


def _literal_string(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        left = _dotted_name(node.value)
        return f"{left}.{node.attr}" if left else None
    return None


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    result: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            result[child] = parent
    return result


def _receiver(node: ast.Call, parents: dict[ast.AST, ast.AST]) -> str:
    current: ast.AST | None = node
    while current is not None:
        parent = parents.get(current)
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if parent.args.args and parent.args.args[0].arg == "self":
                return "self"
            break
        current = parent
    return "node"


def _action_targets(tree: ast.AST) -> set[str]:
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _dotted_name(node.value.func) == "actionlib.SimpleActionClient":
            for target in node.targets:
                if isinstance(target, ast.Attribute):
                    targets.add(target.attr)
                elif isinstance(target, ast.Name):
                    targets.add(target.id)
    return targets


def _attribute_base(node: ast.Attribute) -> str | None:
    value = node.value
    if isinstance(value, ast.Attribute):
        return value.attr
    if isinstance(value, ast.Name):
        return value.id
    return None


def _has_action_client(tree: ast.AST) -> bool:
    return any(isinstance(node, ast.Call) and _dotted_name(node.func) == "actionlib.SimpleActionClient" for node in ast.walk(tree))


def _has_qos_call(tree: ast.AST) -> bool:
    return any(isinstance(node, ast.Call) and _dotted_name(node.func) in {"rospy.Publisher", "rospy.Subscriber"} and any(keyword.arg == "queue_size" for keyword in node.keywords) for node in ast.walk(tree))


def _has_latched_qos(tree: ast.AST) -> bool:
    return any(isinstance(node, ast.Call) and _dotted_name(node.func) in {"rospy.Publisher", "rospy.Subscriber"} and any(keyword.arg == "latch" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True for keyword in node.keywords) for node in ast.walk(tree))


def _has_qos_import(tree: ast.AST) -> bool:
    return any(isinstance(node, ast.ImportFrom) and node.module == "rclpy.qos" for node in tree.body)


def _comment_spans(source: str) -> tuple[tuple[int, int], ...]:
    spans: list[tuple[int, int]] = []
    lines = source.splitlines(keepends=True)
    offsets = _line_offsets(lines)
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for token in tokens:
            if token.type == tokenize.COMMENT:
                spans.append((offsets[token.start[0] - 1] + token.start[1], offsets[token.end[0] - 1] + token.end[1]))
    except (IndentationError, tokenize.TokenError):
        return ()
    return tuple(spans)


def _contains_comment(start: int, end: int, comments: Iterable[tuple[int, int]]) -> bool:
    return any(start <= comment_start and comment_end <= end for comment_start, comment_end in comments)


def _node_for_application(edit: _Edit, tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) == edit.application.source_location.line and getattr(node, "col_offset", None) == (edit.application.source_location.column or 1) - 1:
            return node
    return tree


def _apply_edits(source: str, edits: Sequence[_Edit]) -> str:
    result = source
    for edit in sorted(edits, key=lambda item: item.start, reverse=True):
        result = result[:edit.start] + edit.replacement + result[edit.end:]
    return result


__all__ = [
    "PYTHON_RULE_IDS",
    "PythonAstMigration",
    "PythonAstRuleEngine",
    "PythonMigrationResult",
    "PythonRuleEngine",
    "PythonRuleResult",
    "RuleApplication",
    "migrate_python",
]

# Compatibility spelling for callers using the longer result name.
PythonMigrationResult = PythonRuleResult
