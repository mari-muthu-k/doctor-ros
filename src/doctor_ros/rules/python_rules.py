"""Deterministic Python ``ast`` migration rules for ROS 1 source.

The rules intentionally use the AST only for locating constructs and reading
literal arguments.  Source is never regenerated with ``ast.unparse``.  Every
replacement is applied to the original text by byte offsets, which keeps
comments and unrelated formatting intact.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Iterable, Sequence

from doctor_ros.domain.models import MigrationChange, SourceLocation, TodoMarker
from doctor_ros.rules.rclpy_support import compose_preamble, has_import


PYTHON_RULE_IDS = (
    "python.rospy.import",
    "python.rospy.node",
    "python.rospy.parameter",
    "python.rospy.publisher",
    "python.rospy.subscriber",
    "python.rospy.service",
    "python.rospy.logging",
    "python.rospy.lifecycle",
    "python.actionlib.move_base",
    "python.tf.usage",
    "python.qos",
    "python.rospy.time",
    "python.rospy.exception",
    "python.gazebo.msgs",
)

# rospy logging calls with a direct rclpy logger equivalent.
_LOG_LEVELS = {
    "rospy.logdebug": "debug",
    "rospy.loginfo": "info",
    "rospy.logwarn": "warning",
    "rospy.logerr": "error",
    "rospy.logfatal": "fatal",
}

# Calls that, inside a method, make the enclosing class an rclpy Node.
_NODE_API_CALLS = frozenset({
    "rospy.get_param",
    "rospy.Publisher",
    "rospy.Subscriber",
    "rospy.Service",
    "actionlib.SimpleActionClient",
    "tf.TransformListener",
    "tf.TransformBroadcaster",
    "rospy.Time.now",
    "rospy.get_rostime",
    "rospy.get_time",
    "rospy.sleep",
    "rospy.Rate",
    "rospy.get_namespace",
    "rospy.get_published_topics",
    "rospy.wait_for_message",
    "rospy.wait_for_service",
    "rospy.ServiceProxy",
    *_LOG_LEVELS,
})

# Calls that block the thread they run on.  A file containing one needs a
# background executor so callbacks keep running (Blocking_Node).
_BLOCKING_CALLS = frozenset({
    "rospy.sleep",
    "rospy.Rate",
    "rospy.wait_for_message",
    "rospy.wait_for_service",
    "time.sleep",
})
_BLOCKING_ACTION_METHODS = frozenset({"wait_for_result", "wait_for_server"})

# ROS 1 actionlib_msgs.GoalStatus constants that have an action_msgs equivalent.
_GOAL_STATUS = {
    "PENDING": "STATUS_ACCEPTED",
    "ACTIVE": "STATUS_EXECUTING",
    "PREEMPTED": "STATUS_CANCELED",
    "SUCCEEDED": "STATUS_SUCCEEDED",
    "ABORTED": "STATUS_ABORTED",
}

# gazebo_msgs names and the ros_gz_bridge topic or service to configure for
# each.  The ros_gz types differ in shape (ModelStates vs TFMessage, ModelState
# vs SetEntityPose), so no usage has a mechanical one-to-one rewrite.  The code
# stays and gets a TODO naming both sides.
_GAZEBO_MAPPINGS: dict[str, tuple[str, str]] = {
    "/gazebo/model_states": (
        "gazebo_msgs/msg/ModelStates",
        "ros_gz_bridge topic /world/<world>/dynamic_pose/info (tf2_msgs/msg/TFMessage from gz.msgs.Pose_V)",
    ),
    "ModelStates": (
        "gazebo_msgs/msg/ModelStates",
        "ros_gz_bridge topic /world/<world>/dynamic_pose/info (tf2_msgs/msg/TFMessage from gz.msgs.Pose_V)",
    ),
    "/gazebo/set_model_state": (
        "gazebo_msgs/srv/SetModelState",
        "ros_gz_bridge service /world/<world>/set_pose (ros_gz_interfaces/srv/SetEntityPose)",
    ),
    "SetModelState": (
        "gazebo_msgs/srv/SetModelState",
        "ros_gz_bridge service /world/<world>/set_pose (ros_gz_interfaces/srv/SetEntityPose)",
    ),
    "ModelState": (
        "gazebo_msgs/msg/ModelState",
        "ros_gz_bridge service /world/<world>/set_pose (ros_gz_interfaces/srv/SetEntityPose, pose and entity name)",
    ),
}

_NODE_API_RULES = {
    "rospy.get_param": "python.rospy.parameter",
    "rospy.Publisher": "python.rospy.publisher",
    "rospy.Subscriber": "python.rospy.subscriber",
    "rospy.Service": "python.rospy.service",
    "actionlib.SimpleActionClient": "python.actionlib.move_base",
    "tf.TransformListener": "python.tf.usage",
    "tf.TransformBroadcaster": "python.tf.usage",
}

# Private ROS 1 parameter names that map directly to a ROS 2 node parameter.
_PRIVATE_PARAMETER = "~"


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
    """Replace ``source[start:end]``.

    ``replacement`` may hold references made with ``_ref``; each stands for the
    text of a source expression with the edits inside it applied, so nested
    constructs convert together.  ``application`` is None for comment lines.
    """

    start: int
    end: int
    replacement: str
    application: RuleApplication | None


@dataclass
class _Context:
    """Facts and requests shared by the call rules of one file."""

    source: str
    offsets: Sequence[int]
    parents: dict[ast.AST, ast.AST]
    proxies: dict[str, ast.Call]
    duration_names: set[str]
    goal_status_imported: bool = False
    defines_time_methods: bool = False
    imports: list[str] = field(default_factory=list)
    pieces: set[str] = field(default_factory=set)
    assumed: set[str] = field(default_factory=set)
    latched_topics: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _Todo:
    node: ast.AST
    rule_id: str
    reason: str


class PythonAstMigration:
    """Apply the ordered, allow-listed Python migration rules."""

    rule_ids = PYTHON_RULE_IDS
    # Topics some ROS 1 publisher of the fleet latches (set by the rule engine from the fleet).
    # Their subscribers and wait_for_message calls get TRANSIENT_LOCAL: ROS 1 gave a late
    # subscriber the last latched message on its own, ROS 2 only does so when both sides ask.
    latched_topics: frozenset[str] = frozenset()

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
        goal_names = _assigned_names(tree, {"MoveBaseGoal", "move_base_msgs.msg.MoveBaseGoal"})
        tf_listener_targets = _assigned_names(tree, {"tf.TransformListener"})
        publisher_targets = _assigned_names(tree, {"rospy.Publisher"})
        publisher_types = _publisher_types(tree)
        response_names = _service_helper_imports(tree)
        node_name = _init_node_name(tree)
        rospkg_paths = _rospkg_get_path_calls(tree)
        node_name_expression = _node_name_expression(tree)
        edits: list[_Edit] = []
        todos: list[_Todo] = []
        notes: list[_Todo] = []
        qos_needed = False
        qos_durability_needed = False
        latched_topics = frozenset(self.latched_topics) | latched_publisher_topics(tree)
        proxies = _service_proxies(tree)
        duration_names = _assigned_names(tree, {"rospy.Duration", "rospy.Duration.from_sec"})
        blocking = _is_blocking(tree, proxies, action_targets)
        ctx = _Context(
            source, offsets, parents, proxies, duration_names, goal_status_imported=_imports_goal_status(tree),
            defines_time_methods=_defines_methods(tree, {"to_sec", "is_zero"}),
        )
        ctx.latched_topics = latched_topics

        # Classes whose methods use the ROS API become rclpy Nodes.  The class
        # header and the first statement of __init__ are the only insertions.
        node_classes = _node_classes(tree, parents)
        converted_classes: set[ast.ClassDef] = set()
        for cls in node_classes:
            if _class_has_node_base(cls):
                if blocking:
                    todos.append(_Todo(cls, "python.rospy.node", f"class `{cls.name}` blocks its thread; start a MultiThreadedExecutor for its node on a daemon thread"))
                continue
            outcome = self._node_class_edits(cls, node_name_expression, source, lines, offsets, source_path, robot_id, blocking)
            if isinstance(outcome, str):
                todos.append(_Todo(cls, "python.rospy.node", outcome))
            else:
                edits.extend(outcome)
                converted_classes.add(cls)
                if _name_expression_uses_uuid(node_name_expression):
                    ctx.imports.append("import uuid")
                if blocking:
                    ctx.pieces.add("spin")
        node_import_needed = any(
            not _class_has_node_base(cls) for cls in converted_classes
        )
        script_style = not node_classes
        # Calls outside a Node method are rewritten onto a variable named
        # `node`; that is only valid when such a node exists.
        instance_var = None if script_style or _assigns_name(tree, "node") else _node_instance_variable(tree, converted_classes, parents)
        if instance_var is not None:
            parents.node_var = instance_var  # type: ignore[attr-defined]
        module_node_available = (script_style and node_name is not None) or _assigns_name(tree, "node") or instance_var is not None
        init_declared = _init_declared_parameters(tree, parents)

        # Imports are handled first in the ordered registry.  Import aliases
        # are deliberately rejected rather than guessed.
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname is not None:
                        continue
                    if alias.name == "rospy":
                        replacement = "import rclpy"
                        if node_import_needed:
                            replacement += "\nfrom rclpy.node import Node"
                        if _has_qos_call(tree):
                            if _has_latched_qos(tree) or _has_latched_subscriber(tree, latched_topics):
                                replacement += "\nfrom rclpy.qos import QoSProfile, QoSDurabilityPolicy"
                                qos_durability_needed = True
                            else:
                                replacement += "\nfrom rclpy.qos import QoSProfile"
                            qos_needed = True
                        edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.import", robot_id))
                        ctx.assumed.add("import rclpy")
                        if node_import_needed:
                            ctx.assumed.add("from rclpy.node import Node")
                    elif alias.name == "tf":
                        edits.append(self._edit_node(node, source_path, offsets, "import tf2_ros", "python.tf.usage", robot_id))
                    elif alias.name == "rospkg" and len(node.names) == 1 and rospkg_paths is not None:
                        edits.append(self._edit_node(node, source_path, offsets, "from ament_index_python.packages import get_package_share_directory", "python.rospkg.get_path", robot_id))
                        ctx.assumed.add("from ament_index_python.packages import get_package_share_directory")
                        for call in rospkg_paths:
                            edits.append(self._edit_node(call, source_path, offsets, f"get_package_share_directory({_ref(call.args[0])})", "python.rospkg.get_path", robot_id))
                    elif alias.name == "actionlib":
                        if _has_action_client(tree):
                            edits.append(self._edit_node(node, source_path, offsets, "from rclpy.action import ActionClient", "python.actionlib.move_base", robot_id))
                            ctx.assumed.add("from rclpy.action import ActionClient")
                        else:
                            todos.append(_Todo(node, "python.actionlib.move_base", "actionlib construct is not a supported move_base client"))
            elif isinstance(node, ast.ImportFrom):
                names = tuple(alias.name for alias in node.names)
                if node.module == "move_base_msgs.msg" and set(names).issubset({"MoveBaseAction", "MoveBaseGoal"}):
                    edits.append(self._edit_node(node, source_path, offsets, "from nav2_msgs.action import NavigateToPose", "python.actionlib.move_base", robot_id))
                    ctx.assumed.add("from nav2_msgs.action import NavigateToPose")
                elif node.module == "move_base_msgs.msg":
                    todos.append(_Todo(node, "python.actionlib.move_base", f"move_base_msgs has no ROS 2 equivalent for {', '.join(names)}; use nav2_msgs (NavigateToPose action) or the action's own topics"))
                elif node.module == "actionlib_msgs.msg" and set(names) == {"GoalStatus"} and all(alias.asname is None for alias in node.names):
                    edits.append(self._edit_node(node, source_path, offsets, "from action_msgs.msg import GoalStatus", "python.actionlib.move_base", robot_id))
                    ctx.assumed.add("from action_msgs.msg import GoalStatus")
                elif node.module == "actionlib_msgs.msg":
                    todos.append(_Todo(node, "python.actionlib.move_base", f"actionlib_msgs.msg {', '.join(names)} has no direct ROS 2 equivalent; use action_msgs.msg and the action's status topic"))
                elif node.module is not None and (node.module == "gazebo_msgs" or node.module.startswith("gazebo_msgs.")):
                    todos.append(_Todo(node, "python.gazebo.msgs", _gazebo_todo(f"{', '.join(names)} ({node.module})", names)))
                elif node.module == "rospy":
                    todos.append(_Todo(node, "python.rospy.import", "from-rospy imports require a node-context decision"))
                elif any(alias.name in response_names for alias in node.names):
                    helpers = ", ".join(sorted(alias.name for alias in node.names if alias.name in response_names))
                    todos.append(_Todo(node, "python.rospy.service", f"ROS 2 generates no {helpers} class; import the service type and use <Service>.Request / <Service>.Response"))

        # Calls and expressions are located structurally.  A full-call edit is
        # used only where argument order or a new ROS 2 expression is needed.
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "target_pose" and isinstance(node.value, ast.Name) and node.value.id in goal_names and isinstance(node.ctx, (ast.Load, ast.Store)):
                # MoveBaseGoal.target_pose is NavigateToPose.Goal.pose.
                _, end = _span(node, offsets)
                edits.append(_Edit(
                    end - len("target_pose"),
                    end,
                    "pose",
                    RuleApplication("python.actionlib.move_base", source_path, source_path, "changed", SourceLocation(source_path, node.lineno, node.col_offset + 1), None, robot_id),
                ))
                continue
            if not isinstance(node, ast.Call):
                continue
            name = _dotted_name(node.func)
            if name in _NODE_API_CALLS and not module_node_available and _receiver(node, parents) == "node":
                if name in _LOG_LEVELS:
                    # No node in scope: a named rclpy logger logs the same way.
                    replacement = self._log_replacement(node, name, source, parents)
                    if replacement is not None:
                        logger_name = node_name if isinstance(node_name, str) and node_name else PurePosixPath(source_path).stem
                        replacement = replacement.replace("node.get_logger()", f"_doctor_ros_get_logger({logger_name!r})", 1)
                        ctx.imports.append("from rclpy.logging import get_logger as _doctor_ros_get_logger")
                        edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.logging", robot_id))
                        continue
                todos.append(_Todo(node, _NODE_API_RULES.get(name, "python.rospy.logging"), f"`{name}` is outside a Node method and no rclpy node is in scope; create one with rclpy.create_node(...) or move it into a Node subclass"))
                continue
            if self._extended_call(ctx, node, name, edits, todos, source_path, robot_id):
                continue
            if name == "rospy.get_param":
                replacement, reason = self._parameter_replacement(node, source, parents, init_declared)
                if replacement is None:
                    todos.append(_Todo(node, "python.rospy.parameter", reason or "parameter name or default is dynamic; no declaration was inferred"))
                else:
                    if replacement.startswith("_doctor_ros_dict_parameter("):
                        ctx.pieces.add("dict_parameter")
                    if "ParameterDescriptor(dynamic_typing=True)" in replacement:
                        ctx.imports.append("from rcl_interfaces.msg import ParameterDescriptor")
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.parameter", robot_id))
            elif name in _LOG_LEVELS:
                replacement = self._log_replacement(node, name, source, parents)
                if replacement is None:
                    todos.append(_Todo(node, "python.rospy.logging", f"`{name}` has keyword arguments; convert it to the node logger manually"))
                else:
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.logging", robot_id))
            elif name in {"rospy.Publisher", "rospy.Subscriber"}:
                replacement, qos_flags, reason = self._communication_replacement(node, name, source, parents, ctx.latched_topics)
                if replacement is None:
                    todos.append(_Todo(node, "python.rospy.publisher" if name.endswith("Publisher") else "python.rospy.subscriber", reason or "communication declaration is unsupported"))
                else:
                    qos_needed = qos_needed or qos_flags[0]
                    qos_durability_needed = qos_durability_needed or qos_flags[1]
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.publisher" if name.endswith("Publisher") else "python.rospy.subscriber", robot_id))
                    if not any(keyword.arg == "queue_size" for keyword in node.keywords):
                        kind = "publisher" if name.endswith("Publisher") else "subscriber"
                        notes.append(_Todo(node, "python.qos", f"no queue_size was given, so this {kind} uses the default depth 10"))
            elif name == "rospy.Service":
                replacement = self._service_replacement(node, source, parents)
                if replacement is None:
                    todos.append(_Todo(node, "python.rospy.service", "service declaration is dynamic or has unsupported arguments"))
                else:
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.service", robot_id))
                    callback = _segment(node.args[2], source)
                    todos.append(_Todo(node, "python.rospy.service", f"ROS 2 calls `{callback}` with (request, response); it must fill and return the response object"))
            elif name == "rospy.init_node":
                anonymous = _init_anonymous(node)
                if len(node.args) == 1 and anonymous is not None and _literal_string(node.args[0]) is not None:
                    if script_style:
                        statement = parents.get(node)
                        if isinstance(statement, ast.Expr) and statement.value is node:
                            indent = _indentation(lines, node.lineno)
                            literal = _literal_string(node.args[0])
                            expression = _anonymous_expression(literal) if anonymous else repr(literal)
                            replacement = f"rclpy.init()\n{indent}node = rclpy.create_node({expression})"
                            if anonymous:
                                ctx.imports.append("import uuid")
                            if blocking:
                                replacement += f"\n{indent}_doctor_ros_spin_in_background(node)"
                                ctx.pieces.add("spin")
                            edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.lifecycle", robot_id))
                        else:
                            todos.append(_Todo(node, "python.rospy.lifecycle", "init_node is not a standalone statement; create the rclpy node manually"))
                    else:
                        # The node name moves into the Node subclass constructor.
                        edits.append(self._edit_node(node, source_path, offsets, "rclpy.init()", "python.rospy.lifecycle", robot_id))
                else:
                    todos.append(_Todo(node, "python.rospy.lifecycle", "init_node needs a literal node name and no keyword arguments other than anonymous=True/False"))
            elif name == "rospy.spin":
                if not node.args and not node.keywords and blocking and (converted_classes or (script_style and node_name is not None)):
                    # A background executor already spins the node.
                    edits.append(self._edit_node(node, source_path, offsets, "_doctor_ros_wait_for_shutdown()", "python.rospy.lifecycle", robot_id))
                    ctx.pieces.add("spin")
                elif not node.args and not node.keywords and (script_style or _assigns_name(tree, "node") or instance_var is not None):
                    edits.append(self._edit_node(node, source_path, offsets, f"rclpy.spin({parents.node_var})", "python.rospy.lifecycle", robot_id))  # type: ignore[attr-defined]
                else:
                    todos.append(_Todo(node, "python.rospy.lifecycle", "rospy.spin() has no node variable named `node` to pass to rclpy.spin()"))
            elif name == "actionlib.SimpleActionClient":
                replacement = self._action_replacement(node, source, parents, action_targets)
                if replacement is None:
                    todos.append(_Todo(node, "python.actionlib.move_base", "only a literal move_base SimpleActionClient is supported"))
                else:
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.actionlib.move_base", robot_id))
                    ctx.pieces.add("move_base")
            elif isinstance(node.func, ast.Attribute) and _attribute_base(node.func) in action_targets:
                method = node.func.attr
                # The inlined move_base client provides these with the actionlib signatures.
                one_goal = method == "send_goal" and len(node.args) == 1 and not node.keywords
                one_timeout = method in {"wait_for_result", "wait_for_server"} and len(node.args) + len(node.keywords) <= 1 and all(keyword.arg == "timeout" for keyword in node.keywords)
                plain = method in {"get_state", "get_goal_status_text", "cancel_goal"} and not node.args and not node.keywords
                if not (one_goal or one_timeout or plain):
                    todos.append(_Todo(node, "python.actionlib.move_base", f"SimpleActionClient.{method}() with these arguments has no equivalent on the NavigateToPose client; use ActionClient.send_goal_async and its futures"))
            elif name in {"MoveBaseGoal", "move_base_msgs.msg.MoveBaseGoal"} and not node.args and not node.keywords:
                edits.append(self._edit_node(node, source_path, offsets, "NavigateToPose.Goal()", "python.actionlib.move_base", robot_id))
            elif name in {"tf.TransformListener", "tf.TransformBroadcaster"}:
                if node.args or node.keywords:
                    todos.append(_Todo(node, "python.tf.usage", "tf construct has arguments requiring a human migration decision"))
                else:
                    receiver = _receiver(node, parents)
                    if name.endswith("Listener"):
                        replacement = f"tf2_ros.TransformListener(tf2_ros.Buffer(), {receiver})"
                    else:
                        replacement = f"tf2_ros.TransformBroadcaster({receiver})"
                    edits.append(self._edit_node(node, source_path, offsets, replacement, "python.tf.usage", robot_id))
            elif isinstance(node.func, ast.Attribute) and _attribute_base(node.func) in tf_listener_targets:
                todos.append(_Todo(node, "python.tf.usage", f"tf listener `{node.func.attr}` has no tf2_ros listener equivalent; query the listener's buffer (e.g. buffer.lookup_transform(target, source, rclpy.time.Time()))"))
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "publish" and _attribute_base(node.func) in publisher_targets and node.args:
                message_type = publisher_types.get(_attribute_base(node.func) or "")
                if node.keywords or any(isinstance(arg, ast.Starred) for arg in node.args) or message_type is None:
                    if len(node.args) == 1 and _is_string_expression(node.args[0]):
                        todos.append(_Todo(node, "python.rospy.publisher", "rclpy publishers require a message instance, not a plain string (e.g. String(data=...))"))
                    continue
                argument = node.args[0]
                if len(node.args) == 1 and _is_message_of(argument, message_type, _enclosing_function(node, parents) or tree):
                    continue  # already a message of the publisher's type
                # rospy builds the message from non-message arguments (publish(True) is Bool(data=True)).
                ctx.pieces.add("message")
                values = ", ".join(_ref(arg) for arg in node.args)
                replacement = f"{_ref(node.func)}(_doctor_ros_message({message_type}, {values}))"
                edits.append(self._edit_node(node, source_path, offsets, replacement, "python.rospy.publisher", robot_id))
            elif name in response_names:
                todos.append(_Todo(node, "python.rospy.service", f"`{name}(...)` does not exist in ROS 2; populate the response argument passed to the callback instead"))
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

        # Names that are not calls: exception classes, GoalStatus constants,
        # gazebo_msgs topic and service names, and any other rospy name.
        self._name_edits(ctx, tree, edits, todos, source_path, robot_id)

        # Do not replace a construct containing a comment.  This preserves
        # comments byte-for-byte and makes the required human decision explicit.
        valid_edits: list[_Edit] = []
        for edit in edits:
            if edit.application is not None and _contains_comment(edit.start, edit.end, comments):
                todos.append(_Todo(_node_for_application(edit, tree), edit.application.rule_id, "construct contains a comment and was preserved byte-for-byte"))
            else:
                valid_edits.append(edit)

        selected = _select_edits(valid_edits)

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

        selected = _finish_import_edits(tree, source, selected, offsets)

        # Imports and helper code the converted constructs need, pasted after the last import.
        preamble = compose_preamble(tree, ctx.imports, ctx.pieces, frozenset(ctx.assumed))
        if preamble:
            at, prefix = _preamble_position(tree, source, offsets)
            # Plain import lines continue the import block; helper code is set off by blank lines.
            if "\n\n\n" in preamble:
                text = f"{prefix}\n{preamble}\n" + ("\n" if source[at:at + 1] in {"\n", "\r"} else "\n\n")
            else:
                text = f"{prefix}{preamble}\n"
            selected.append(_Edit(
                at, at, text,
                RuleApplication("python.rospy.import", source_path, source_path, "changed", SourceLocation(source_path, 1, 1), None, robot_id),
            ))

        todos = _unique_todos(todos, parents)
        comment_edits = self._comment_edits(todos, notes, lines, offsets, parents)
        output = _apply_edits(source, [*selected, *comment_edits], offsets)
        applications = [edit.application for edit in selected if edit.application is not None]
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
        return PythonRuleResult(output, output != source, changes, todo_markers, tuple(applications), applied_ids)

    @staticmethod
    def _edit_node(node: ast.AST, path: str, offsets: Sequence[int], replacement: str, rule_id: str, robot_id: str | None) -> _Edit:
        start, end = _span(node, offsets)
        return _Edit(start, end, replacement, RuleApplication(rule_id, path, path, "changed", SourceLocation(path, node.lineno, node.col_offset + 1), None, robot_id))

    @staticmethod
    def _node_class_edits(
        cls: ast.ClassDef,
        node_name: str | None,
        source: str,
        lines: Sequence[str],
        offsets: Sequence[int],
        path: str,
        robot_id: str | None,
        blocking: bool = False,
    ) -> list[_Edit] | str:
        """Make ``cls`` an rclpy Node, or explain why that needs a human.

        ``node_name`` is a Python expression for the node name.  When the file
        blocks, the node also starts spinning on a background executor.
        """
        init = next((item for item in cls.body if isinstance(item, ast.FunctionDef) and item.name == "__init__"), None)
        if _class_has_node_base(cls):
            return []
        if cls.bases or cls.keywords:
            return f"class `{cls.name}` already has base classes; add rclpy.node.Node inheritance manually"
        if init is None:
            return f"class `{cls.name}` uses the ROS API but has no __init__ to call Node.__init__ from"
        if node_name is None:
            return f"class `{cls.name}` needs a node name, but no literal rospy.init_node(...) name was found"
        if any(_dotted_name(call.func) == "super().__init__" or (isinstance(call.func, ast.Attribute) and call.func.attr == "__init__") for call in ast.walk(init) if isinstance(call, ast.Call)):
            return f"class `{cls.name}` __init__ already calls a base constructor; pass the node name to Node.__init__ manually"
        body = list(init.body)
        if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) and isinstance(body[0].value.value, str):
            body = body[1:]
        if not body or body[0].lineno == init.lineno:
            return f"class `{cls.name}` __init__ has no separate statement line to insert Node.__init__ before"

        # Header: `class Name:` -> `class Name(Node):`.  Locate the name with a
        # plain string search on the header line, starting at the class token.
        header_line = lines[cls.lineno - 1]
        name_index = header_line.find(cls.name, cls.col_offset)
        if name_index < 0:
            return f"class `{cls.name}` header could not be located"
        after = name_index + len(cls.name)
        line_start = offsets[cls.lineno - 1]
        if header_line[after:after + 2] == "()":
            header_edit = (line_start + after + 1, line_start + after + 1, "Node")
        elif header_line[after:after + 1] == ":":
            header_edit = (line_start + after, line_start + after, "(Node)")
        else:
            return f"class `{cls.name}` header has an unsupported shape"

        first = body[0]
        indent = _indentation(lines, first.lineno)
        insert_at = offsets[first.lineno - 1]
        location = SourceLocation(path, cls.lineno, cls.col_offset + 1)
        init_location = SourceLocation(path, first.lineno, 1)
        return [
            _Edit(header_edit[0], header_edit[1], header_edit[2], RuleApplication("python.rospy.node", path, path, "changed", location, None, robot_id)),
            _Edit(insert_at, insert_at, f"{indent}super().__init__({node_name})\n" + (f"{indent}_doctor_ros_spin_in_background(self)\n" if blocking else ""), RuleApplication("python.rospy.node", path, path, "changed", init_location, None, robot_id)),
        ]

    @staticmethod
    def _parameter_replacement(
        node: ast.Call,
        source: str,
        parents: dict[ast.AST, ast.AST],
        init_declared: set[str] | frozenset[str] = frozenset(),
    ) -> tuple[str | None, str | None]:
        if len(node.args) not in {1, 2} or node.keywords:
            return None, "parameter call has keyword arguments or an unsupported argument count"
        name = _literal_string(node.args[0])
        if name is None:
            return None, "parameter name or default is dynamic; no declaration was inferred"
        if not name.startswith(_PRIVATE_PARAMETER) or not name[1:].isidentifier():
            return None, f"`{name}` is not a private (~name) parameter; ROS 2 has no global or namespace parameters, so its owner must be decided manually"
        name = name[1:]
        receiver = _receiver(node, parents)
        function = _enclosing_function(node, parents)
        if receiver == "self" and function is not None and function.name != "__init__":
            if name in init_declared:
                return f"self.get_parameter({name!r}).value", None
            return None, f"parameter `{name}` is read outside __init__; declare it once in __init__ (declare_parameter raises if called again)"
        if len(node.args) == 2 and isinstance(node.args[1], (ast.Dict, ast.DictComp)):
            # declare_parameter raises on a dict; ROS 2 passes a mapping as nested <name>.<key> parameters.
            return f"_doctor_ros_dict_parameter({receiver}, {name!r}, {_ref(node.args[1])})", None
        default = _ref(node.args[1]) if len(node.args) == 2 else None
        expression = f"{receiver}.declare_parameter({name!r}"
        if default is not None:
            expression += f", {default}"
            if _is_number_literal(node.args[1]):
                # ROS 1 parameters had no fixed type: a launch value of 120 met a default of 120.0.
                # rclpy rejects an int for a double parameter unless the type is dynamic.
                return expression + ", ParameterDescriptor(dynamic_typing=True)).value", None
        return expression + ").value", None

    @staticmethod
    def _log_replacement(node: ast.Call, name: str, source: str, parents: dict[ast.AST, ast.AST]) -> str | None:
        if node.keywords or not node.args or any(isinstance(arg, ast.Starred) for arg in node.args):
            return None
        receiver = _receiver(node, parents)
        message = _ref(node.args[0])
        if len(node.args) > 1:
            # rospy formats extra arguments with the % operator.
            values = [_ref(arg) for arg in node.args[1:]]
            joined = f"{values[0]}," if len(values) == 1 else ", ".join(values)
            message = f"{message} % ({joined})"
        return f"{receiver}.get_logger().{_LOG_LEVELS[name]}({message})"

    @staticmethod
    def _communication_replacement(
        node: ast.Call, name: str, source: str, parents: dict[ast.AST, ast.AST], latched_topics: frozenset[str] = frozenset(),
    ) -> tuple[str | None, tuple[bool, bool], str | None]:
        publisher = name.endswith("Publisher")
        allowed = {"queue_size", "latch"} if publisher else {"queue_size", "callback_args"}
        if len(node.args) < 2:
            return None, (False, False), "publisher/subscriber has too few positional arguments"
        if len(node.args) > (2 if publisher else 4):
            return None, (False, False), "publisher/subscriber has positional arguments beyond topic, type and callback (callback_args)"
        if any(keyword.arg not in allowed for keyword in node.keywords):
            return None, (False, False), "publisher/subscriber has unsupported keyword arguments"
        queue = next((keyword.value for keyword in node.keywords if keyword.arg == "queue_size"), None)
        latch = next((keyword.value for keyword in node.keywords if keyword.arg == "latch"), None)
        callback_args = next((keyword.value for keyword in node.keywords if keyword.arg == "callback_args"), None)
        if len(node.args) == 4:
            callback_args = node.args[3]
        if queue is not None and (not isinstance(queue, ast.Constant) or isinstance(queue.value, bool) or not isinstance(queue.value, int)):
            return None, (False, False), "queue_size is dynamic; no ROS 2 depth was inferred"
        if latch is not None and not isinstance(latch, ast.Constant) or (latch is not None and not isinstance(latch.value, bool)):
            return None, (False, False), "latch value is dynamic; transient-local durability was not inferred"
        receiver = _receiver(node, parents)
        topic = _ref(node.args[0])
        message = _ref(node.args[1])
        # Without queue_size ROS 2 needs a depth; 10 is the rclpy default.
        depth = _segment(queue, source) if queue is not None else "10"
        qos = f"QoSProfile(depth={depth}"
        durability = bool(latch is not None and getattr(latch, "value", False))
        if not publisher and is_latched_topic(node.args[0], latched_topics):
            # A ROS 1 subscriber got the last latched message even when it subscribed late.
            durability = True
        if durability:
            qos += ", durability=QoSDurabilityPolicy.TRANSIENT_LOCAL"
        qos += ")"
        if publisher:
            replacement = f"{receiver}.create_publisher({message}, {topic}, {qos})"
        else:
            if len(node.args) < 3:
                return None, (False, False), "subscriber callback is required"
            callback = _ref(node.args[2])
            if callback_args is not None:
                # rospy calls callback(msg, callback_args); the default argument binds the value now.
                callback = f"lambda msg, _arg={_ref(callback_args)}: {callback}(msg, _arg)"
            replacement = f"{receiver}.create_subscription({message}, {topic}, {callback}, {qos})"
        return replacement, (True, durability), None

    @staticmethod
    def _service_replacement(node: ast.Call, source: str, parents: dict[ast.AST, ast.AST]) -> str | None:
        if len(node.args) != 3 or node.keywords:
            return None
        receiver = _receiver(node, parents)
        return f"{receiver}.create_service({_ref(node.args[1])}, {_ref(node.args[0])}, {_ref(node.args[2])})"

    @staticmethod
    def _action_replacement(node: ast.Call, source: str, parents: dict[ast.AST, ast.AST], targets: set[str]) -> str | None:
        if len(node.args) != 2 or node.keywords or _literal_string(node.args[0]) != "move_base":
            return None
        if _dotted_name(node.args[1]) not in {"MoveBaseAction", "move_base_msgs.msg.MoveBaseAction"}:
            return None
        receiver = _receiver(node, parents)
        # The inlined client wraps ActionClient(node, NavigateToPose, 'navigate_to_pose').
        return f"_DoctorRosMoveBaseClient({receiver})"

    def _extended_call(
        self,
        c: _Context,
        node: ast.Call,
        name: str | None,
        edits: list[_Edit],
        todos: list[_Todo],
        path: str,
        robot_id: str | None,
    ) -> bool:
        """Time, sleep, shutdown, namespace, message and service rules.  True when handled."""
        func = node.func
        receiver = _receiver(node, c.parents)

        def add(target: ast.AST, text: str, rule: str = "python.rospy.time") -> None:
            edits.append(self._edit_node(target, path, c.offsets, text, rule, robot_id))

        def unsupported(reason: str, rule: str = "python.rospy.time") -> bool:
            todos.append(_Todo(node, rule, reason))
            return True

        if (
            isinstance(func, ast.Attribute)
            and func.attr in {"to_sec", "is_zero"}
            and not node.args
            and not node.keywords
            and not c.defines_time_methods
            and not (isinstance(func.value, ast.Name) and func.value.id in {"self", "cls"})
            and not (name or "").startswith("rospy.")
        ):
            helper = "_doctor_ros_to_sec" if func.attr == "to_sec" else "_doctor_ros_is_zero"
            c.pieces.add("tosec")
            add(node, f"{helper}({_ref(func.value)})")
            return True

        if name in {"rospy.Time.now", "rospy.get_rostime"}:
            if node.args or node.keywords:
                return unsupported(f"`{name}` takes no arguments in ROS 2")
            text = f"{receiver}.get_clock().now()"
            parent = c.parents.get(node)
            if isinstance(parent, ast.Assign) and parent.value is node and any(isinstance(target, ast.Attribute) and target.attr == "stamp" for target in parent.targets):
                text += ".to_msg()"  # a message stamp holds a builtin_interfaces/Time
            add(node, text)
            return True
        if name == "rospy.get_time":
            if node.args or node.keywords:
                return unsupported("`rospy.get_time` takes no arguments in ROS 2")
            add(node, f"({receiver}.get_clock().now().nanoseconds / 1e9)")
            return True
        if name in {"rospy.Time", "rospy.Time.from_sec", "rospy.Duration", "rospy.Duration.from_sec"}:
            arguments = _time_arguments(node)
            if arguments is None or len(arguments) > 2 or (name.endswith("from_sec") and len(arguments) != 1):
                return unsupported(f"`{name}` has arguments with no rclpy equivalent")
            is_time = name.startswith("rospy.Time")
            parts = []
            if arguments:
                parts.append(f"seconds={arguments[0]}")
            if len(arguments) == 2:
                parts.append(f"nanoseconds={arguments[1]}")
            if is_time:
                # rospy times follow the ROS clock, so build ROS-time values that compare with clock.now().
                parts.append("clock_type=ClockType.ROS_TIME")
                c.imports.extend(["from rclpy.time import Time", "from rclpy.clock import ClockType"])
            else:
                c.imports.append("from rclpy.duration import Duration")
            add(node, f"{'Time' if is_time else 'Duration'}({', '.join(parts)})")
            return True
        if name == "rospy.sleep":
            if len(node.args) != 1 or node.keywords:
                return unsupported("`rospy.sleep` needs exactly one duration argument", "python.rospy.lifecycle")
            argument = node.args[0]
            if _is_duration_expr(argument, c.duration_names):
                duration = _ref(argument)
            else:
                duration = f"Duration(seconds={_ref(argument)})"
                c.imports.append("from rclpy.duration import Duration")
            add(node, f"{receiver}.get_clock().sleep_for({duration})", "python.rospy.lifecycle")
            return True
        if name == "rospy.Rate":
            if len(node.args) != 1 or node.keywords:
                return unsupported("`rospy.Rate` needs exactly one frequency argument", "python.rospy.lifecycle")
            c.pieces.add("rate")
            add(node, f"_DoctorRosRate({receiver}, {_ref(node.args[0])})", "python.rospy.lifecycle")
            return True
        if name == "rospy.is_shutdown":
            if node.args or node.keywords:
                return unsupported("`rospy.is_shutdown` takes no arguments", "python.rospy.lifecycle")
            parent = c.parents.get(node)
            if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
                add(parent, "rclpy.ok()", "python.rospy.lifecycle")
            else:
                add(node, "(not rclpy.ok())", "python.rospy.lifecycle")
            return True
        if name == "rospy.signal_shutdown":
            if len(node.args) > 1 or node.keywords:
                return unsupported("`rospy.signal_shutdown` has arguments with no rclpy equivalent", "python.rospy.lifecycle")
            add(node, "rclpy.try_shutdown()", "python.rospy.lifecycle")
            return True
        if name == "rospy.on_shutdown":
            if len(node.args) != 1 or node.keywords:
                return unsupported("`rospy.on_shutdown` needs exactly one callback", "python.rospy.lifecycle")
            # rclpy has no module-level on_shutdown; the default context runs the callback.
            add(node, f"rclpy.get_default_context().on_shutdown({_ref(node.args[0])})", "python.rospy.lifecycle")
            return True
        if name == "rospy.get_namespace":
            if node.args or node.keywords:
                return unsupported("`rospy.get_namespace` takes no arguments", "python.rospy.lifecycle")
            add(node, f"{receiver}.get_namespace()", "python.rospy.lifecycle")
            return True
        if name == "rospy.get_published_topics":
            if node.args or node.keywords:
                return unsupported("`rospy.get_published_topics` with a namespace has no direct rclpy equivalent; filter get_topic_names_and_types() yourself", "python.rospy.lifecycle")
            add(node, f"{receiver}.get_topic_names_and_types()", "python.rospy.lifecycle")
            return True
        if name == "rospy.wait_for_message":
            keywords = {keyword.arg: keyword.value for keyword in node.keywords}
            if not 2 <= len(node.args) <= 3 or set(keywords) - {"timeout"} or (len(node.args) == 3 and "timeout" in keywords):
                return unsupported("`rospy.wait_for_message` needs a topic, a type and an optional timeout", "python.rospy.lifecycle")
            timeout = node.args[2] if len(node.args) == 3 else keywords.get("timeout")
            text = f"_doctor_ros_wait_for_message({receiver}, {_ref(node.args[0])}, {_ref(node.args[1])}"
            text += f", timeout={_ref(timeout)}" if timeout is not None else ""
            text += ", latched=True)" if is_latched_topic(node.args[0], c.latched_topics) else ")"
            c.pieces.add("wait_for_message")
            add(node, text, "python.rospy.lifecycle")
            return True
        if name == "rospy.wait_for_service":
            keywords = {keyword.arg: keyword.value for keyword in node.keywords}
            if not 1 <= len(node.args) <= 2 or set(keywords) - {"timeout"} or (len(node.args) == 2 and "timeout" in keywords):
                return unsupported("`rospy.wait_for_service` needs a service name and an optional timeout", "python.rospy.service")
            timeout = node.args[1] if len(node.args) == 2 else keywords.get("timeout")
            text = f"_doctor_ros_wait_for_service({receiver}, {_ref(node.args[0])}"
            text += f", timeout={_ref(timeout)})" if timeout is not None else ")"
            c.pieces.add("wait_for_service")
            add(node, text, "python.rospy.service")
            return True
        if name == "rospy.ServiceProxy":
            if len(node.args) != 2 or node.keywords:
                return unsupported("`rospy.ServiceProxy` has arguments with no rclpy client equivalent", "python.rospy.service")
            add(node, f"{receiver}.create_client({_ref(node.args[1])}, {_ref(node.args[0])})", "python.rospy.service")
            return True
        key = _proxy_key(func, c.proxies)
        if key is not None:
            service_type = c.proxies[key].args[1]
            if not node.args and not node.keywords:
                request = f"{_ref(service_type)}.Request()"
            elif len(node.args) == 1 and not node.keywords and isinstance(node.args[0], (ast.Name, ast.Attribute, ast.Call)):
                request = _ref(node.args[0])  # a request object
            else:
                return unsupported(f"call of service proxy `{key}` passes request fields; build `{_segment(service_type, c.source)}.Request(...)` and call it through the client", "python.rospy.service")
            c.pieces.add("call_service")
            add(node, f"_doctor_ros_call_service({_ref(func)}, {request})", "python.rospy.service")
            return True
        return False

    def _name_edits(
        self,
        c: _Context,
        tree: ast.AST,
        edits: list[_Edit],
        todos: list[_Todo],
        path: str,
        robot_id: str | None,
    ) -> None:
        """Rules for names that are not calls."""
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                dotted = _dotted_name(node)
                parent = c.parents.get(node)
                if dotted in {"rospy.ROSInterruptException", "rospy.exceptions.ROSInterruptException"}:
                    c.imports.append("from rclpy.executors import ExternalShutdownException")
                    edits.append(self._edit_node(node, path, c.offsets, "ExternalShutdownException", "python.rospy.exception", robot_id))
                elif dotted in {"rospy.ServiceException", "rospy.exceptions.ServiceException"}:
                    c.pieces.add("call_service")
                    edits.append(self._edit_node(node, path, c.offsets, "_DoctorRosServiceException", "python.rospy.exception", robot_id))
                elif dotted is not None and dotted.startswith("rospy.") and not isinstance(parent, ast.Attribute) and not (isinstance(parent, ast.Call) and parent.func is node):
                    todos.append(_Todo(node, "python.rospy.lifecycle", f"unsupported rospy name `{dotted}` was preserved"))
                elif c.goal_status_imported and isinstance(node.value, ast.Name) and node.value.id == "GoalStatus" and node.attr.isupper():
                    if node.attr in _GOAL_STATUS:
                        _, end = _span(node, c.offsets)
                        edits.append(_Edit(
                            end - len(node.attr), end, _GOAL_STATUS[node.attr],
                            RuleApplication("python.actionlib.move_base", path, path, "changed", SourceLocation(path, node.lineno, node.col_offset + 1), None, robot_id),
                        ))
                    else:
                        todos.append(_Todo(node, "python.actionlib.move_base", f"GoalStatus.{node.attr} has no action_msgs.msg.GoalStatus equivalent"))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(("/gazebo/", "gazebo/")):
                todos.append(_Todo(node, "python.gazebo.msgs", _gazebo_todo(f"topic or service {node.value}", [node.value])))

    @staticmethod
    def _comment_edits(
        todos: Sequence[_Todo],
        notes: Sequence[_Todo],
        lines: Sequence[str],
        offsets: Sequence[int],
        parents: dict[ast.AST, ast.AST],
    ) -> list[_Edit]:
        """One comment line above the statement of each TODO and note.

        A comment already present above the statement is not repeated, so
        migrating a migrated file adds nothing.
        """
        edits: list[_Edit] = []
        seen: set[tuple[int, str]] = set()
        # Notes first, so a TODO is always the comment directly above its statement.
        for marker, items in ((_NOTE_MARKER, notes), (_TODO_MARKER, todos)):
            for item in items:
                statement = _statement_of(item.node, parents)
                if statement is None:
                    continue
                text = f"{marker}: {' '.join(item.reason.split())}"
                if (statement.lineno, text) in seen or _comment_above(lines, statement.lineno, text):
                    continue
                seen.add((statement.lineno, text))
                at = offsets[statement.lineno - 1]
                edits.append(_Edit(at, at, f"{_indentation(lines, statement.lineno)}# {text}\n", None))
        return edits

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


class _Parents(dict):
    """Child to parent map.  ``node_var`` names the node used outside Node methods."""

    node_var = "node"


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    result = _Parents()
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
    return getattr(parents, "node_var", "node")


def _node_instance_variable(tree: ast.AST, classes: set[ast.ClassDef], parents: dict[ast.AST, ast.AST]) -> str | None:
    """Variable holding the first module-level instance of a converted Node class."""
    names = {cls.name for cls in classes}
    for node in sorted((item for item in ast.walk(tree) if isinstance(item, ast.Assign)), key=lambda item: item.lineno):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id in names
            and _enclosing_function(node, parents) is None
        ):
            return node.targets[0].id
    return None


def _action_targets(tree: ast.AST) -> set[str]:
    return _assigned_names(tree, {"actionlib.SimpleActionClient"})


def _assigned_names(tree: ast.AST, constructors: set[str]) -> set[str]:
    """Names/attributes assigned from a call to one of ``constructors``."""
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _dotted_name(node.value.func) in constructors:
            for target in node.targets:
                if isinstance(target, ast.Attribute):
                    targets.add(target.attr)
                elif isinstance(target, ast.Name):
                    targets.add(target.id)
    return targets


def _is_message_of(argument: ast.AST, message_type: str, scope: ast.AST) -> bool:
    """Whether ``argument`` is a ``message_type(...)`` call or a name only assigned from one in ``scope``."""
    def constructs(value: ast.AST) -> bool:
        return isinstance(value, ast.Call) and _dotted_name(value.func) == message_type

    if constructs(argument):
        return True
    if not isinstance(argument, ast.Name):
        return False
    values = [
        node.value for node in ast.walk(scope)
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == argument.id for t in node.targets)
    ]
    return bool(values) and all(constructs(value) for value in values)


def _publisher_types(tree: ast.AST) -> dict[str, str]:
    """Publisher name/attribute -> its message type name, when one plain type is used for it."""
    found: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _dotted_name(node.value.func) == "rospy.Publisher"):
            continue
        call = node.value
        type_node = call.args[1] if len(call.args) >= 2 else next((k.value for k in call.keywords if k.arg == "data_class"), None)
        type_name = _dotted_name(type_node) if type_node is not None else None
        for target in node.targets:
            key = target.attr if isinstance(target, ast.Attribute) else target.id if isinstance(target, ast.Name) else None
            if key is not None:
                found.setdefault(key, set()).add(type_name or "")
    return {key: next(iter(types)) for key, types in found.items() if len(types) == 1 and "" not in types}


def _rospkg_get_path_calls(tree: ast.AST) -> list[ast.Call] | None:
    """``rospkg.RosPack().get_path(pkg)`` calls, or None when rospkg is used any other way.

    In ROS 2 the installed package files live in the share directory, which
    ``ament_index_python.packages.get_package_share_directory`` returns.
    """
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get_path"
            and isinstance(node.func.value, ast.Call)
            and _dotted_name(node.func.value.func) == "rospkg.RosPack"
            and not node.func.value.args
            and not node.func.value.keywords
            and len(node.args) == 1
            and not node.keywords
            and not isinstance(node.args[0], ast.Starred)
        ):
            calls.append(node)
    uses = sum(1 for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "rospkg")
    return calls if calls and uses == len(calls) else None


def _assigns_name(tree: ast.AST, name: str) -> bool:
    return any(
        isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
        for node in ast.walk(tree)
    )


def _service_helper_imports(tree: ast.AST) -> set[str]:
    """ROS 1 ``<Srv>Request``/``<Srv>Response`` classes imported from a .srv module."""
    helpers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith(".srv"):
            imported = {alias.name for alias in node.names if alias.asname is None}
            for name in imported:
                for suffix in ("Request", "Response"):
                    if name.endswith(suffix) and name[: -len(suffix)] in imported:
                        helpers.add(name)
    return helpers


def _init_node_name(tree: ast.AST) -> str | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _dotted_name(node.func) == "rospy.init_node" and node.args:
            name = _literal_string(node.args[0])
            if name:
                return name
    return None


def _enclosing_function(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    current = parents.get(node)
    while current is not None and not isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
        current = parents.get(current)
    return current


def _node_classes(tree: ast.AST, parents: dict[ast.AST, ast.AST]) -> list[ast.ClassDef]:
    """Classes with a ``self`` method that calls the ROS 1 node API, in source order."""
    found: list[ast.ClassDef] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _dotted_name(node.func) not in _NODE_API_CALLS:
            continue
        if _receiver(node, parents) != "self":
            continue
        function = _enclosing_function(node, parents)
        cls = parents.get(function) if function is not None else None
        if isinstance(cls, ast.ClassDef) and cls not in found:
            found.append(cls)
    return sorted(found, key=lambda item: (item.lineno, item.col_offset))


def _class_has_node_base(cls: ast.ClassDef) -> bool:
    return any(_dotted_name(base) in {"Node", "rclpy.node.Node"} for base in cls.bases)


def _init_declared_parameters(tree: ast.AST, parents: dict[ast.AST, ast.AST]) -> set[str]:
    declared: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _dotted_name(node.func) == "rospy.get_param" and node.args:
            name = _literal_string(node.args[0])
            function = _enclosing_function(node, parents)
            if name and name.startswith(_PRIVATE_PARAMETER) and function is not None and function.name == "__init__":
                declared.add(name[1:])
    return declared


def _indentation(lines: Sequence[str], lineno: int) -> str:
    line = lines[lineno - 1]
    return line[: len(line) - len(line.lstrip(" \t"))]


def _is_string_expression(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return _is_string_expression(node.left) or _is_string_expression(node.right)
    return False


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
    return any(isinstance(node, ast.Call) and _dotted_name(node.func) in {"rospy.Publisher", "rospy.Subscriber"} for node in ast.walk(tree))


def _has_latched_qos(tree: ast.AST) -> bool:
    return any(isinstance(node, ast.Call) and _dotted_name(node.func) in {"rospy.Publisher", "rospy.Subscriber"} and any(keyword.arg == "latch" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True for keyword in node.keywords) for node in ast.walk(tree))


# Topics that Nav2 publishes TRANSIENT_LOCAL (latched): a ROS 1 subscriber of them never needed to
# ask for the last message. Subscriptions to anything else stay VOLATILE, because a TRANSIENT_LOCAL
# subscription does not match a VOLATILE publisher.
NAV2_LATCHED_TOPICS = frozenset({"amcl_pose", "map", "map_metadata"})
_PLACEHOLDER = re.compile(r"%[-+ #0-9.]*[a-zA-Z]|\{[^{}]*\}")


def topic_tail(node: ast.AST) -> str | None:
    """The literal end of a topic expression, without a leading slash.

    ``'mission/ready'`` -> ``mission/ready``; ``'/%s/amcl_pose' % cart`` and ``f'/{cart}/amcl_pose'``
    -> ``amcl_pose``; ``ns + '/map'`` -> ``map``. ``None`` when the end is not a literal.
    """
    text: str | None = None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        text = node.value
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        if isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
            text = _PLACEHOLDER.split(node.left.value)[-1]
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        text = topic_tail(node.right)
        return text
    elif isinstance(node, ast.JoinedStr) and node.values:
        last = node.values[-1]
        if isinstance(last, ast.Constant) and isinstance(last.value, str):
            text = last.value
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        if isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str):
            text = _PLACEHOLDER.split(node.func.value.value)[-1]
    if text is None:
        return None
    text = text.strip("/")
    return text or None


def latched_publisher_topics(tree: ast.AST) -> frozenset[str]:
    """Topic tails of the ``rospy.Publisher(..., latch=True)`` calls in one file."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _dotted_name(node.func) == "rospy.Publisher" and node.args):
            continue
        if any(keyword.arg == "latch" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True for keyword in node.keywords):
            tail = topic_tail(node.args[0])
            if tail:
                found.add(tail)
    return frozenset(found)


def is_latched_topic(node: ast.AST, latched_topics: frozenset[str]) -> bool:
    """Whether a subscribed topic expression names a latched topic (matched on the topic end)."""
    tail = topic_tail(node)
    if not tail:
        return False
    for topic in latched_topics | NAV2_LATCHED_TOPICS:
        if tail == topic or tail.endswith("/" + topic):
            return True
    return False


def _has_latched_subscriber(tree: ast.AST, latched_topics: frozenset[str]) -> bool:
    return any(
        isinstance(node, ast.Call) and _dotted_name(node.func) == "rospy.Subscriber" and node.args
        and is_latched_topic(node.args[0], latched_topics)
        for node in ast.walk(tree)
    )


def _is_number_literal(node: ast.AST) -> bool:
    """An int or float literal (also negative); bool is not a number here."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        node = node.operand
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)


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


def _ref(node: ast.AST) -> str:
    """Placeholder for the converted text of ``node`` inside an edit replacement."""
    return f"\x00{node.lineno}:{node.col_offset}:{node.end_lineno}:{node.end_col_offset}\x00"  # type: ignore[attr-defined]


_REF = re.compile("\x00(\\d+):(\\d+):(\\d+):(\\d+)\x00")


def _select_edits(edits: Sequence[_Edit]) -> list[_Edit]:
    """Drop a duplicate of an edit's span and edits that cross another edit's span.

    Edits nested inside another edit stay: the outer replacement decides whether
    it refers to them.
    """
    ordered = sorted(edits, key=lambda item: (item.start, item.start != item.end, -item.end, item.application.rule_id if item.application else ""))
    selected: list[_Edit] = []
    for edit in ordered:
        if edit.start != edit.end:
            if any(item.start != item.end and (item.start, item.end) == (edit.start, edit.end) for item in selected):
                continue
            if any(item.start != item.end and item.start < edit.start < item.end < edit.end for item in selected):
                continue
        selected.append(edit)
    return selected


def _apply_edits(source: str, edits: Sequence[_Edit], offsets: Sequence[int]) -> str:
    return _stitch(source, 0, len(source), edits, offsets, frozenset(), True)


def _stitch(
    source: str,
    low: int,
    high: int,
    edits: Sequence[_Edit],
    offsets: Sequence[int],
    active: frozenset[int],
    top: bool,
) -> str:
    """``source[low:high]`` with the outermost edits inside that range applied."""
    inside = [
        edit for edit in edits
        if low <= edit.start and edit.end <= high and id(edit) not in active and (top or edit.start != edit.end)
    ]
    inside.sort(key=lambda item: (item.start, item.start != item.end, -item.end))
    parts: list[str] = []
    cursor = low
    for edit in inside:
        if edit.start < cursor:
            continue  # nested in an edit already applied; its replacement decides
        parts.append(source[cursor:edit.start])
        parts.append(_render(source, edit, edits, offsets, active | {id(edit)}))
        cursor = edit.end
    parts.append(source[cursor:high])
    return "".join(parts)


def _render(source: str, edit: _Edit, edits: Sequence[_Edit], offsets: Sequence[int], active: frozenset[int]) -> str:
    text = edit.replacement
    parts: list[str] = []
    position = 0
    for match in _REF.finditer(text):
        parts.append(text[position:match.start()])
        line, column, end_line, end_column = (int(group) for group in match.groups())
        start = offsets[line - 1] + column
        end = offsets[end_line - 1] + end_column
        parts.append(_stitch(source, start, end, edits, offsets, active, False))
        position = match.end()
    parts.append(text[position:])
    return "".join(parts)


_TODO_MARKER = "TODO(doctor-ros)"
_NOTE_MARKER = "NOTE(doctor-ros)"


def _statement_of(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.stmt | None:
    current: ast.AST | None = node
    while current is not None and not isinstance(current, ast.stmt):
        current = parents.get(current)
    return current


def _comment_above(lines: Sequence[str], lineno: int, text: str) -> bool:
    index = lineno - 2
    while index >= 0 and lines[index].strip().startswith("#"):
        if text in lines[index]:
            return True
        index -= 1
    return False


def _unique_todos(todos: Sequence[_Todo], parents: dict[ast.AST, ast.AST]) -> list[_Todo]:
    seen: set[tuple[object, str, str]] = set()
    unique: list[_Todo] = []
    for todo in todos:
        statement = _statement_of(todo.node, parents)
        key = (statement.lineno if statement is not None else id(todo.node), todo.rule_id, todo.reason)
        if key not in seen:
            seen.add(key)
            unique.append(todo)
    return unique


def _preamble_position(tree: ast.Module, source: str, offsets: Sequence[int]) -> tuple[int, str]:
    """Offset just after the last top-level import, and a prefix that ends that line."""
    imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    if imports:
        at = offsets[imports[-1].end_lineno]  # type: ignore[index]
    else:
        body = tree.body
        first = body[0] if body else None
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            first = body[1] if len(body) > 1 else None
        at = offsets[first.lineno - 1] if first is not None else len(source)
    return at, ("" if at == 0 or source[at - 1:at] == "\n" else "\n")


def _init_anonymous(call: ast.Call) -> bool | None:
    """The anonymous flag of init_node, or None when other keywords are present."""
    value = False
    for keyword in call.keywords:
        if keyword.arg == "anonymous" and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, bool):
            value = keyword.value.value
        else:
            return None
    return value


def _anonymous_expression(name: str) -> str:
    # ROS 1 anonymous=True appended a suffix that differed per run; so does this.
    return f"{name!r} + '_' + uuid.uuid4().hex[:8]"


def _node_name_expression(tree: ast.AST) -> str | None:
    """Python expression for the node name given to the first literal init_node."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _dotted_name(node.func) == "rospy.init_node" and node.args:
            name = _literal_string(node.args[0])
            if name:
                return _anonymous_expression(name) if _init_anonymous(node) else repr(name)
    return None


def _name_expression_uses_uuid(expression: str | None) -> bool:
    return expression is not None and "uuid." in expression


def _service_proxies(tree: ast.AST) -> dict[str, ast.Call]:
    """Variables and attributes assigned from ``rospy.ServiceProxy(name, type)``."""
    proxies: dict[str, ast.Call] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _dotted_name(node.value.func) == "rospy.ServiceProxy" and len(node.value.args) >= 2:
            for target in node.targets:
                if isinstance(target, ast.Attribute):
                    proxies[target.attr] = node.value
                elif isinstance(target, ast.Name):
                    proxies[target.id] = node.value
    return proxies


def _proxy_key(func: ast.AST, proxies: dict[str, ast.Call]) -> str | None:
    if isinstance(func, ast.Name) and func.id in proxies:
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "self" and func.attr in proxies:
        return func.attr
    return None


def _is_blocking(tree: ast.AST, proxies: dict[str, ast.Call], action_targets: set[str]) -> bool:
    """True when the file calls something that blocks its thread (a Blocking_Node)."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _dotted_name(node.func) in _BLOCKING_CALLS or _proxy_key(node.func, proxies) is not None:
            return True
        if isinstance(node.func, ast.Attribute) and node.func.attr in _BLOCKING_ACTION_METHODS and _attribute_base(node.func) in action_targets:
            return True
    return False


def _imports_goal_status(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "actionlib_msgs.msg"
        and {alias.name for alias in node.names} == {"GoalStatus"}
        and all(alias.asname is None for alias in node.names)
        for node in tree.body
    )


def _defines_methods(tree: ast.AST, names: set[str]) -> bool:
    return any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names for node in ast.walk(tree))


def _is_duration_expr(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.Call):
        return _dotted_name(node.func) in {"rospy.Duration", "rospy.Duration.from_sec"}
    if isinstance(node, ast.Name):
        return node.id in names
    return isinstance(node, ast.Attribute) and node.attr in names


def _time_arguments(call: ast.Call) -> list[str] | None:
    """Seconds and nanoseconds arguments of a rospy Time or Duration call."""
    if call.keywords:
        if call.args or {keyword.arg for keyword in call.keywords} - {"secs", "nsecs"}:
            return None
        values = {keyword.arg: _ref(keyword.value) for keyword in call.keywords}
        return [values.get("secs", "0"), values["nsecs"]] if "nsecs" in values else [values["secs"]]
    return [_ref(argument) for argument in call.args]


def _bound_names(tree: ast.AST) -> set[str]:
    """Every name the module binds somewhere: imports, definitions, assignments, parameters."""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
    return bound


def _restore_imports(tree: ast.Module, output: str) -> list[tuple[ast.stmt, str]]:
    """Original imports whose name the migrated text still uses but no longer binds."""
    try:
        migrated = ast.parse(output)
    except SyntaxError:
        return []
    bound = _bound_names(migrated)
    loaded = {node.id for node in ast.walk(migrated) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}
    restored: list[tuple[ast.stmt, str]] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (alias.asname or alias.name).split(".")[0] in loaded - bound:
                    restored.append((node, f"import {alias.name}" + (f" as {alias.asname}" if alias.asname else "")))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (alias.asname or alias.name) in loaded - bound:
                    restored.append((node, f"from {'.' * node.level}{node.module or ''} import {alias.name}" + (f" as {alias.asname}" if alias.asname else "")))
    return restored


def _finish_import_edits(tree: ast.Module, source: str, selected: list[_Edit], offsets: Sequence[int]) -> list[_Edit]:
    """Make the import edits safe and repeatable.

    Replacement lines that the file already imports are dropped, so migrating a
    migrated file adds no duplicate.  An original import whose name the migrated
    text still uses (a construct kept in place) stays alongside the new import.
    An import left empty is removed together with its line.
    """
    spans = {_span(node, offsets): node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))}
    edits = list(selected)
    for index, edit in enumerate(edits):
        if edit.application is not None and (edit.start, edit.end) in spans and edit.start != edit.end:
            lines = [line for line in edit.replacement.split("\n") if line and not has_import(tree, line)]
            edits[index] = _Edit(edit.start, edit.end, "\n".join(lines), edit.application)
    for node, line in _restore_imports(tree, _apply_edits(source, edits, offsets)):
        for index, edit in enumerate(edits):
            if (edit.start, edit.end) == _span(node, offsets) and edit.application is not None:
                edits[index] = _Edit(edit.start, edit.end, "\n".join(part for part in (edit.replacement, line) if part), edit.application)
                break
    result: list[_Edit] = []
    for edit in edits:
        if edit.application is not None and (edit.start, edit.end) in spans and edit.start != edit.end:
            if edit.replacement == source[edit.start:edit.end]:
                continue  # the import is already in its migrated form
            if edit.replacement == "":
                end = edit.end + (2 if source[edit.end:edit.end + 2] == "\r\n" else 1 if source[edit.end:edit.end + 1] == "\n" else 0)
                edit = _Edit(edit.start, end, "", edit.application)
        result.append(edit)
    return result


def _gazebo_todo(subject: str, keys: Sequence[str]) -> str:
    targets: list[str] = []
    for key in keys:
        mapping = _GAZEBO_MAPPINGS.get(key)
        if mapping is not None and mapping[1] not in targets:
            targets.append(mapping[1])
    bridge = "; ".join(targets) or "the matching ros_gz_bridge topic or service under /world/<world>/ (see ros_gz_interfaces)"
    return f"gazebo_msgs {subject} has no mechanical ros_gz equivalent; keep the code and configure {bridge}"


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
