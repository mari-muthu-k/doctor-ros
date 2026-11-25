"""ros1_bridge ``parameter_bridge`` configuration for robots that still run ROS 1.

Format reference: the ros2/ros1_bridge README (master branch), sections
"Example 4: bridge only selected topics and services" and "Parametrizing
Quality of Service". The file is loaded into the ROS 1 parameter server with
``rosparam load`` and read by ``ros2 run ros1_bridge parameter_bridge``. Its
``topics`` list holds ``topic`` (the same name on both sides), ``type`` (the
ROS 2 type), ``queue_size`` and an optional ``qos`` block with ``history``,
``depth``, ``reliability`` and ``durability``. Topics in that list are
bridged in both directions; the direction each entry is needed for is
recorded in ``deploy.json`` only. The README documents no action bridging,
so action mappings are listed as unsupported.

Entries come from the robot's ``topics.yaml`` topic mappings, the fleet
profile's state and manual-mode topics, and the ``move_base_simple/goal``
command topic that every ``move_base`` subscribes to.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from doctor_ros.domain.baseline import TopicsSpec
from doctor_ros.domain.deploy import BridgeEntry, UnsupportedEntry
from doctor_ros.domain.fleet_profile import FleetProfile

from .qos import choose_qos
from .types import is_standard, ros2_type

GOAL_TOPIC = "move_base_simple/goal"
GOAL_TYPE = "geometry_msgs/PoseStamped"
GOAL_ORIGIN = "default:move_base_simple_goal"
# fleet profile field -> (section, direction, known ROS 1 type)
PROFILE_TOPICS: tuple[tuple[str, str, str, str | None], ...] = (
    ("odometry_topic", "state_tracking", "1_to_2", "nav_msgs/Odometry"),
    ("battery_topic", "state_tracking", "1_to_2", "sensor_msgs/BatteryState"),
    ("mode_topic", "state_tracking", "1_to_2", None),
    ("manual_mode_topic", "access", "2_to_1", None),
)
UNSUPPORTED_REASONS = {
    "ros1_bridge_actions_unsupported": "ros1_bridge bridges topics and services, not actions",
    "type_mapping_missing": "no ROS 2 message type is known; record ros2_type in topics.yaml",
}


def resolve(name: str, namespace: str | None) -> str:
    """Resolve a profile topic name against the robot namespace, as a ROS 1 node would."""

    name = str(name).strip()
    if name.startswith("/"):
        return name
    base = (namespace or "").rstrip("/")
    return f"{base}/{name}" if base else f"/{name}"


def fleet_topics(
    robot_id: str,
    spec: TopicsSpec | None,
    profile: FleetProfile,
    *,
    known_types: Mapping[str, str] | None = None,
    pairs: Sequence[Mapping[str, Any]] = (),
) -> tuple[tuple[BridgeEntry, ...], tuple[UnsupportedEntry, ...]]:
    """The robot's fleet-facing topics with their QoS, plus what cannot be bridged."""

    known_types = dict(known_types or {})
    namespace = profile.robot_value(robot_id, "namespace")
    pairs_source = f"verification.json#robots/{robot_id}/checks/qos"
    entries: dict[str, BridgeEntry] = {}
    unsupported: dict[tuple[str, str], UnsupportedEntry] = {}

    def skip(name: str, kind: str, reason: str, detail: str) -> None:
        unsupported.setdefault((name, reason), UnsupportedEntry(robot_id, name, kind, reason, detail))

    for mapping in (spec.topics if spec is not None else ()):
        if mapping.kind == "action":
            skip(mapping.ros1_name, "action", "ros1_bridge_actions_unsupported",
                 f"{mapping.ros1_type or 'action'} -> {mapping.ros2_type or mapping.ros2_name}")
            continue
        if mapping.ros1_name in entries:
            continue
        ros1 = mapping.ros1_type or known_types.get(mapping.ros1_name, "")
        ros2 = ros2_type(ros1, mapping.ros2_type)
        if ros2 is None:
            skip(mapping.ros1_name, "topic", "type_mapping_missing", ros1 or "unknown type")
            continue
        qos = choose_qos(message_type=ros2, expected=mapping.expected_qos,
                         expected_source=f"topics.yaml#{mapping.ros1_name}",
                         pairs=pairs, ros2_topic=mapping.ros2_name, pairs_source=pairs_source)
        entries[mapping.ros1_name] = BridgeEntry(
            mapping.ros1_name, ros1, ros2, "1_to_2" if mapping.direction == "output" else "2_to_1", qos,
            "topics.yaml", mapping.ros2_name if mapping.ros2_name != mapping.ros1_name else None,
        )

    for field, section, direction, fixed_type in PROFILE_TOPICS:
        raw = (profile.section_robot_value(section, robot_id, field) if section == "state_tracking"
               else profile.value(f"{section}.{field}"))
        if not isinstance(raw, str) or not raw.strip():
            continue
        topic = resolve(raw, namespace)
        if topic in entries:
            continue
        ros1 = fixed_type or known_types.get(topic, "")
        ros2 = ros2_type(ros1)
        if ros2 is None:
            skip(topic, "topic", "type_mapping_missing", f"fleet profile {section}.{field}: {ros1 or 'unknown type'}")
            continue
        qos = choose_qos(message_type=ros2, pairs=pairs, ros2_topic=topic, pairs_source=pairs_source)
        entries[topic] = BridgeEntry(topic, ros1, ros2, direction, qos, f"profile:{section}.{field}")

    goal = resolve(GOAL_TOPIC, namespace)
    if goal not in entries:
        entries[goal] = BridgeEntry(goal, GOAL_TYPE, ros2_type(GOAL_TYPE) or "", "2_to_1",
                                    choose_qos(message_type=GOAL_TYPE), GOAL_ORIGIN)
    ordered = tuple(entries[name] for name in sorted(entries))
    skipped = tuple(sorted(unsupported.values(), key=lambda item: (item.name, item.reason)))
    return ordered, skipped


def bridge_document(entries: Sequence[BridgeEntry]) -> dict[str, Any]:
    return {"topics": [
        {"topic": entry.topic, "type": entry.ros2_type, "queue_size": entry.queue_size, "qos": entry.qos.policies()}
        for entry in sorted(entries, key=lambda item: item.topic)
    ]}


def custom_packages(entries: Sequence[BridgeEntry]) -> tuple[str, ...]:
    """Message packages the prebuilt bridge does not pair; the bridge must be built with them."""

    return tuple(sorted({entry.ros2_type.split("/")[0] for entry in entries if not is_standard(entry.ros2_type)}))


def renamed(entries: Sequence[BridgeEntry]) -> tuple[BridgeEntry, ...]:
    return tuple(entry for entry in entries if entry.renamed_to)


__all__ = [
    "GOAL_ORIGIN",
    "GOAL_TOPIC",
    "PROFILE_TOPICS",
    "UNSUPPORTED_REASONS",
    "bridge_document",
    "custom_packages",
    "fleet_topics",
    "renamed",
    "resolve",
]
