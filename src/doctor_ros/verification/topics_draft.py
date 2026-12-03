"""Pure draft and merge of the editable per-robot ``topics.yaml``."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from doctor_ros.domain.baseline import RosGraph, TopicMapping, TopicsSpec, Tolerances
from doctor_ros.domain.models import InterfaceEndpoint, RobotInterface

if TYPE_CHECKING:  # annotation only: the package stays free of service imports
    from doctor_ros.services.compose_robots import ComposeLaunch

# Nodes started by ROS itself, by bag tooling or by the Doctor ROS probes.
INFRASTRUCTURE_NODE_PREFIXES = (
    "/rosout", "/doctor_ros_probe", "/rosbag2", "/_ros2cli", "/launch_ros",
    "/record_", "/play_", "/rosbag_", "/gazebo", "/gz_", "/ros_gz",
)
INFRASTRUCTURE_TOPICS = frozenset({
    "/rosout", "/rosout_agg", "/parameter_events", "/clock", "/tf", "/tf_static",
})

MOVE_BASE_RULE_ID = "python.actionlib.move_base"
# Recorded by migrate when a launch file's move_base became a Nav2 parameter file.
NAV2_RULE_ID = "launch.nav2_params"
# Mapping values that are edited as a whole: a draft must never add keys back.
ATOMIC_KEYS = frozenset({"field_map", "expected_qos"})
KNOWN_ACTION_MAPPINGS: Mapping[str, Mapping[str, Any]] = {
    "move_base": {
        "ros2_name": "navigate_to_pose",
        "ros1_type": "move_base_msgs/MoveBaseAction",
        "ros2_type": "nav2_msgs/action/NavigateToPose",
        "semantic": "target_pose",
        # MoveBaseGoal.target_pose is NavigateToPose.Goal.pose.
        "field_map": {"goal.target_pose": "pose"},
        "rule_id": MOVE_BASE_RULE_ID,
    },
}


def is_infrastructure_node(name: str) -> bool:
    name = name if name.startswith("/") else "/" + name
    return any(name.startswith(prefix) for prefix in INFRASTRUCTURE_NODE_PREFIXES)


def ros1_type(value: str | None) -> str:
    """Normalize ``pkg.msg.Name``, ``pkg/msg/Name`` or ``pkg/Name`` to ``pkg/Name``."""

    if not value:
        return ""
    parts = [part for part in str(value).replace(".", "/").split("/") if part]
    if len(parts) >= 3 and parts[1] in ("msg", "srv", "action"):
        return f"{parts[0]}/{parts[-1]}"
    return "/".join(parts)


def ros2_type(value: str | None) -> str:
    """Return the ROS 2 ``pkg/msg/Name`` spelling of a ROS 1 message type."""

    value = ros1_type(value)
    parts = value.split("/") if value else []
    if len(parts) == 2:
        return f"{parts[0]}/msg/{parts[1]}"
    return value


def _qualified(name: str, namespace: str | None) -> str:
    name = name.strip().lstrip("~")
    if name.startswith("/"):
        return name
    prefix = "/" + namespace.strip("/") if namespace and namespace.strip("/") else ""
    return f"{prefix}/{name}"


def expected_qos(qos: Mapping[str, str]) -> dict[str, str]:
    """Map recorded ROS 1 QoS (queue_size, latch) to the expected ROS 2 profile."""

    result: dict[str, str] = {}
    depth = str(qos.get("queue_size") or qos.get("depth") or "")
    if depth.isdigit():
        result["history"] = "KEEP_LAST"
        result["depth"] = depth
    latch = qos.get("latch")
    if latch is not None:
        result["durability"] = "TRANSIENT_LOCAL" if str(latch).lower() in ("true", "1", "yes") else "VOLATILE"
    elif qos.get("durability"):
        value = str(qos["durability"]).upper().split(".")[-1]
        result["durability"] = "TRANSIENT_LOCAL" if "TRANSIENT" in value else value
    elif result:
        result["durability"] = "VOLATILE"
    if qos.get("reliability"):
        result["reliability"] = str(qos["reliability"]).upper().split(".")[-1]
    elif result:
        # ROS 1 TCPROS transport is reliable.
        result["reliability"] = "RELIABLE"
    return result


def _rule_ids(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        rule = value.get("rule_id")
        if isinstance(rule, str):
            found.add(rule)
        for item in value.values():
            found |= _rule_ids(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            found |= _rule_ids(item)
    return found


def _ros2_node(node: str, nav2: bool) -> str:
    """The ROS 2 node that replaces a ROS 1 node: ``/<ns>/move_base`` becomes ``/<ns>/bt_navigator`` under Nav2."""
    prefix, _, base = node.rpartition("/")
    if nav2 and base == "move_base":
        return f"{prefix}/bt_navigator"
    return node


def _direction(name: str, graph: RosGraph | None) -> str:
    if graph is None:
        return "output"
    publishers = [e for e in graph.publishers.get(name, ()) if not is_infrastructure_node(e.node)]
    subscribers = [e for e in graph.subscribers.get(name, ()) if not is_infrastructure_node(e.node)]
    if publishers:
        return "output"
    if subscribers:
        return "input"
    return "output"


def _launch(analysis: Mapping[str, Any] | None) -> str | None:
    if not isinstance(analysis, Mapping):
        return None
    paths = sorted(
        str(item.get("path")) for item in analysis.get("inventory", ())
        if isinstance(item, Mapping) and item.get("category") == "launch" and item.get("path")
    )
    ros1 = [path for path in paths if path.endswith(".launch")]
    return (ros1 or paths or [None])[0]


def _renames(changes: Mapping[str, Any] | None) -> dict[str, str]:
    """Files that migrate moved, ``old path -> new path`` (a launch file becomes ``*.launch.xml``)."""

    renames: dict[str, str] = {}
    items = changes.get("changes", ()) if isinstance(changes, Mapping) else ()
    for item in items if isinstance(items, (list, tuple)) else ():
        if not isinstance(item, Mapping):
            continue
        old, new = item.get("source_path"), item.get("output_path")
        if isinstance(old, str) and isinstance(new, str) and old != new:
            renames[old.replace("\\", "/")] = new.replace("\\", "/")
    return renames


def _ros2_launch(launch: str, renames: Mapping[str, str]) -> str:
    """The ROS 2 path of a ROS 1 launch file: the recorded rename, else ``x.launch`` -> ``x.launch.xml``."""

    if launch in renames:
        return renames[launch]
    return launch + ".xml" if launch.endswith(".launch") else launch


def _compose_service(robot: RobotInterface, launches: Sequence[ComposeLaunch]) -> ComposeLaunch | None:
    """The compose service that starts this robot: named like it, or passing its name as a launch argument."""

    ids = {value for value in (robot.robot_id, (robot.namespace or "").strip("/")) if value}
    for launch in launches:
        if launch.service in ids:
            return launch
    for launch in launches:
        if any(value is not None and value.strip("/") in ids for value in launch.arguments.values()):
            return launch
    return None


def _service_launch(
    analysis: Mapping[str, Any] | None, service: ComposeLaunch, renames: Mapping[str, str],
) -> str | None:
    """Repository path of the ROS 1 launch file a compose service starts, or ``None``."""

    if not isinstance(analysis, Mapping):
        return None
    migrated = {PurePosixPath(new).name: PurePosixPath(old).name for old, new in renames.items()}
    name = migrated.get(PurePosixPath(service.launch_file).name, PurePosixPath(service.launch_file).name)
    if name.endswith(".launch.xml"):
        # No recorded rename: the ROS 1 file has the same name without ".xml".
        name = name[: -len(".xml")]
    paths = sorted(
        str(item.get("path")) for item in analysis.get("inventory", ())
        if isinstance(item, Mapping) and item.get("category") == "launch" and item.get("path")
        and PurePosixPath(str(item.get("path"))).name == name
    )
    preferred = [path for path in paths if f"/{service.package}/" in "/" + path]
    return (preferred or paths or [None])[0]


def _topic_mapping(name: str, endpoints: list[InterfaceEndpoint], graph: RosGraph | None) -> TopicMapping:
    # The recorded graph carries fully qualified types; source analysis may
    # only know the imported class name.
    message_type = graph.topics.get(name) if graph is not None else None
    if not message_type:
        message_type = next((e.message_type for e in endpoints if e.message_type), None)
    qos = next((dict(e.qos) for e in endpoints if e.qos), {})
    return TopicMapping(
        ros1_name=name,
        ros2_name=name,
        ros1_type=ros1_type(message_type),
        ros2_type=ros2_type(message_type),
        direction=_direction(name, graph),  # type: ignore[arg-type]
        expected_qos=expected_qos(qos),
    )


def _action_mapping(name: str, endpoints: list[InterfaceEndpoint], rule_ids: set[str]) -> TopicMapping:
    key = name.rstrip("/").split("/")[-1]
    message_type = next((e.message_type for e in endpoints if e.message_type), "") or ""
    known = KNOWN_ACTION_MAPPINGS.get(key)
    if known is None and "MoveBase" in message_type:
        known = KNOWN_ACTION_MAPPINGS["move_base"]
    if known is None:
        return TopicMapping(name, name, ros1_type(message_type), ros2_type(message_type).replace("/msg/", "/action/"),
                            "output", "action")
    prefix = name.rsplit("/", 1)[0]
    return TopicMapping(
        ros1_name=name,
        ros2_name=f"{prefix}/{known['ros2_name']}",
        ros1_type=str(known["ros1_type"]),
        ros2_type=str(known["ros2_type"]),
        direction="output",
        kind="action",
        semantic=str(known["semantic"]),
        field_map=dict(known["field_map"]),
        rule_id=str(known["rule_id"]) if known["rule_id"] in rule_ids else None,
    )


def draft(
    robot: RobotInterface,
    *,
    changes: Mapping[str, Any] | None = None,
    ros1_graph: RosGraph | None = None,
    analysis: Mapping[str, Any] | None = None,
    compose_launches: Sequence[ComposeLaunch] = (),
) -> TopicsSpec:
    """Draft a robot's topics.yaml from recorded analysis, migration and graph data.

    The robot's compose service gives the launch file and its arguments. Without one, the
    alphabetically first launch file of the analysis is the fallback.
    """

    rule_ids = _rule_ids(changes or {})
    grouped: dict[tuple[str, str], list[InterfaceEndpoint]] = {}
    for endpoint in robot.endpoints:
        if endpoint.kind not in ("topic", "action"):
            continue
        name = _qualified(endpoint.name, robot.namespace)
        grouped.setdefault((endpoint.kind, name), []).append(endpoint)
    mappings: list[TopicMapping] = []
    for (kind, name), endpoints in sorted(grouped.items(), key=lambda item: item[0][1]):
        if kind == "topic":
            mappings.append(_topic_mapping(name, endpoints, ros1_graph))
        else:
            mappings.append(_action_mapping(name, endpoints, rule_ids))
    unique: dict[str, TopicMapping] = {}
    for mapping in mappings:
        unique.setdefault(mapping.ros1_name, mapping)
    node_map = {}
    if ros1_graph is not None:
        # Migrated to Nav2, the robot has no move_base node; bt_navigator takes over its goals.
        nav2 = NAV2_RULE_ID in rule_ids
        node_map = {
            node: _ros2_node(node, nav2)
            for node in sorted(ros1_graph.nodes) if not is_infrastructure_node(node)
        }
    odometry = next(
        (m.ros1_name for m in unique.values()
         if m.kind == "topic" and (m.ros1_type.endswith("/Odometry") or m.ros1_name.endswith("/odom"))),
        None,
    )
    renames = _renames(changes)
    service = _compose_service(robot, compose_launches)
    launch = _service_launch(analysis, service, renames) if service is not None else None
    arguments: dict[str, str] = {}
    if launch is not None and service is not None:
        arguments = {key: value for key, value in service.arguments.items() if value is not None}
    else:
        launch = _launch(analysis)
    return TopicsSpec(
        robot_id=robot.robot_id,
        launch_ros1=launch,
        launch_ros2=_ros2_launch(launch, renames) if launch else None,
        launch_args_ros1=arguments,
        launch_args_ros2=arguments,
        odometry_topic=odometry,
        node_map=node_map,
        topics=tuple(unique.values()),
        tolerances=Tolerances(),
    )


def _merge_topics(existing: Iterable[Any], draft_items: Iterable[Any]) -> list[Any]:
    existing = list(existing)
    by_name = {
        item.get("ros1_name"): item for item in draft_items
        if isinstance(item, Mapping) and item.get("ros1_name")
    }
    names = set()
    merged: list[Any] = []
    for item in existing:
        if isinstance(item, Mapping) and item.get("ros1_name") in by_name:
            merged.append(merge(item, by_name[item["ros1_name"]]))
        else:
            merged.append(item)
        if isinstance(item, Mapping):
            names.add(item.get("ros1_name"))
    merged.extend(item for name, item in by_name.items() if name not in names)
    return merged


def merge(existing: Mapping[str, Any], draft_data: Mapping[str, Any]) -> dict[str, Any]:
    """Merge a fresh draft into an edited file: existing values always win.

    The draft only adds keys and topic entries that the existing file lacks,
    so every user or Kiro edit survives re-recording. ``merge(x, x) == x``.
    """

    result: dict[str, Any] = dict(existing)
    for key, value in draft_data.items():
        if key not in existing:
            result[key] = value
        elif key == "topics" and isinstance(existing[key], list) and isinstance(value, list):
            result[key] = _merge_topics(existing[key], value)
        elif key in ATOMIC_KEYS:
            continue
        elif isinstance(existing[key], Mapping) and isinstance(value, Mapping):
            result[key] = merge(existing[key], value)
    return result


def merge_specs(existing: TopicsSpec, draft_spec: TopicsSpec) -> TopicsSpec:
    return TopicsSpec.from_dict(merge(existing.to_dict(), draft_spec.to_dict()))


__all__ = [
    "INFRASTRUCTURE_NODE_PREFIXES",
    "INFRASTRUCTURE_TOPICS",
    "KNOWN_ACTION_MAPPINGS",
    "MOVE_BASE_RULE_ID",
    "draft",
    "expected_qos",
    "is_infrastructure_node",
    "merge",
    "merge_specs",
    "ros1_type",
    "ros2_type",
]
