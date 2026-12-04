"""Documented defaults for unset fleet profile fields.

``BASES`` is the documentation rendered into ``assumptions.md``. Defaults
only fill fields that are unset after provided and inferred values; they
never change a provided or inferred value and never create a waypoint or a
coordinate.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Mapping, Sequence

from doctor_ros.domain.fleet_profile import (
    SCHEMA_NAME,
    SCHEMA_VERSION,
    FleetProfile,
    ProfileIssue,
    default,
    is_tagged,
)
from doctor_ros.domain.models import FleetInterface

BASES: dict[str, str] = {
    "fleet_name": "Fleet name `fleet` when no name is known.",
    "fleet_physics": "Limits, footprint, battery, mechanical and power values of a small indoor robot; "
                     "replace them with the robot's data sheet values.",
    "fleet_settings": "Fleet behaviour: nothing when idle (parking sends robots back through shared lanes "
                      "into other robots), account for battery drain, publish fleet state at 10 Hz.",
    "state_from_analyzed_topics": "Robot state topics are chosen by message type from the robot's analyzed "
                                  "endpoints; no endpoint matched, so the topic is unset.",
    "task_types": "Task types `patrol` and `go-to-place`.",
    "charger_per_robot": "One charger per robot: the waypoint named `<robot_id>_charger`, else, in a one-robot "
                         "fleet, the only waypoint flagged as a charger in a mission.",
    "recharge_threshold": "Recharge at 20% battery and charge to 100%.",
    "start_at_charger": "The robot starts at its charger.",
    "single_level": "One map level, with an identity transform from the robot map frame.",
    "no_doors": "No doors.",
    "estop_pause": "Emergency stop pauses the robot.",
    "two_way_lanes": "Two-way lanes between consecutive waypoints of each source sequence (each mission file, "
                     "then the profile order), deduplicated.",
    "migration_target": "Navigation stack is `ros2_nav2` because migrate targets Nav2.",
}

IDENTITY_TRANSFORM = {"tx": 0.0, "ty": 0.0, "yaw": 0.0, "scale": 1.0}

# Fields whose default is a fixed value: (field path pattern, basis, value).
CONSTANTS: tuple[tuple[str, str, Any], ...] = (
    ("fleet.name", "fleet_name", "fleet"),
    ("fleet.limits.linear", "fleet_physics", [0.5, 0.75]),
    ("fleet.limits.angular", "fleet_physics", [0.6, 2.0]),
    ("fleet.footprint", "fleet_physics", 0.3),
    ("fleet.vicinity", "fleet_physics", 0.5),
    ("fleet.reversible", "fleet_physics", True),
    ("fleet.battery_system.voltage", "fleet_physics", 12.0),
    ("fleet.battery_system.capacity", "fleet_physics", 24.0),
    ("fleet.battery_system.charging_current", "fleet_physics", 5.0),
    ("fleet.mechanical_system.mass", "fleet_physics", 20.0),
    ("fleet.mechanical_system.moment_of_inertia", "fleet_physics", 10.0),
    ("fleet.mechanical_system.friction_coefficient", "fleet_physics", 0.22),
    ("fleet.ambient_system.power", "fleet_physics", 20.0),
    ("fleet.tool_system.power", "fleet_physics", 0.0),
    ("fleet.finishing_request", "fleet_settings", "nothing"),
    ("fleet.account_for_battery_drain", "fleet_settings", True),
    ("fleet.publish_fleet_state", "fleet_settings", 10.0),
    ("tasks.task_types", "task_types", ["patrol", "go-to-place"]),
    ("charging.recharge_threshold", "recharge_threshold", 0.2),
    ("charging.recharge_soc", "recharge_threshold", 1.0),
    ("access.doors", "no_doors", []),
    ("access.emergency_stop", "estop_pause", "pause"),
)
ROBOT_CONSTANTS: tuple[tuple[str, str, Any], ...] = (
    ("state_tracking.robots.*.odometry_topic", "state_from_analyzed_topics", None),
    ("state_tracking.robots.*.battery_topic", "state_from_analyzed_topics", None),
    ("state_tracking.robots.*.mode_topic", "state_from_analyzed_topics", None),
    ("maps.robots.*.transform", "single_level", IDENTITY_TRANSFORM),
)
# Fields whose default is computed from other profile values.
COMPUTED: tuple[tuple[str, str], ...] = (
    ("charging.robots.*.charger", "charger_per_robot"),
    ("robots[*].start", "start_at_charger"),
    ("maps.robots.*.level", "single_level"),
    ("traffic.lanes[*]", "two_way_lanes"),
)


def _pattern(pattern: str) -> re.Pattern[str]:
    return re.compile("^" + re.escape(pattern).replace(r"\*", r"[^.\[\]]+") + "$")


_CONSTANT_PATTERNS = tuple((_pattern(p), basis, value) for p, basis, value in CONSTANTS + ROBOT_CONSTANTS)
_COMPUTED_PATTERNS = tuple((_pattern(p), basis) for p, basis in COMPUTED)


def constant_default(path: str) -> tuple[str, Any] | None:
    """The fixed ``(basis, value)`` documented for a field path, if any."""

    for pattern, basis, value in _CONSTANT_PATTERNS:
        if pattern.match(path):
            return basis, copy.deepcopy(value)
    return None


def computed_basis(path: str) -> str | None:
    for pattern, basis in _COMPUTED_PATTERNS:
        if pattern.match(path):
            return basis
    return None


def _get(data: Mapping[str, Any], dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, Mapping):
            return None
        node = node.get(part)
    return node


def _set(data: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        if child is None:
            child = {}
            node[part] = child
        elif not isinstance(child, dict):
            return  # a malformed section is left for schema validation to report
        node = child
    node[parts[-1]] = value


def _fill(data: dict[str, Any], dotted: str, basis: str, value: Any) -> None:
    if _get(data, dotted) is None:
        _set(data, dotted, default(copy.deepcopy(value), basis))


def _sequences(waypoints: Sequence[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    groups: dict[str, list[Mapping[str, Any]]] = {}
    profile_order: list[Mapping[str, Any]] = []
    for item in waypoints:
        value = item.get("value") if is_tagged(item) else None
        if not isinstance(value, Mapping) or not isinstance(value.get("name"), str):
            continue
        if item.get("provenance") == "inferred" and item.get("source"):
            groups.setdefault(str(item["source"]), []).append(value)
        else:
            profile_order.append(value)
    return [*groups.values(), profile_order]


def default_lanes(waypoints: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    lanes: list[dict[str, Any]] = []
    seen: set[frozenset[str]] = set()
    for sequence in _sequences(waypoints):
        for first, second in zip(sequence, sequence[1:]):
            a, b = first["name"], second["name"]
            pair = frozenset((a, b))
            if a == b or pair in seen or first.get("level") != second.get("level"):
                continue
            seen.add(pair)
            lanes.append(default({"from": a, "to": b, "bidirectional": True}, "two_way_lanes"))
    return lanes


def _robot_entry(data: dict[str, Any], robot_id: str) -> dict[str, Any] | None:
    for item in data.get("robots") or ():
        if isinstance(item, dict) and str(item.get("id")) == robot_id:
            return item
    return None


def apply_defaults(
    profile: Mapping[str, Any],
    fleet: FleetInterface | None = None,
) -> tuple[dict[str, Any], tuple[ProfileIssue, ...]]:
    """Fill unset required fields with tagged defaults; return the profile and blocking issues."""

    data = copy.deepcopy(dict(profile))
    issues: list[ProfileIssue] = []
    data.setdefault("schema", SCHEMA_NAME)
    data.setdefault("version", SCHEMA_VERSION)
    if not isinstance(data.get("robots"), list):
        data["robots"] = []
    for robot in sorted((fleet.robots if fleet else ()), key=lambda item: item.robot_id):
        if _robot_entry(data, robot.robot_id) is None:
            data["robots"].append({"id": robot.robot_id})

    for path, basis, value in CONSTANTS:
        _fill(data, path, basis, value)

    view = FleetProfile(data)
    robot_ids = view.robot_ids()
    levels = [level.get("name") for level in view.levels()]
    for robot_id in robot_ids:
        for path, basis, value in ROBOT_CONSTANTS:
            _fill(data, path.replace("*", robot_id), basis, value)
        if len(levels) == 1 and isinstance(levels[0], str):
            _fill(data, f"maps.robots.{robot_id}.level", "single_level", levels[0])

    if data.get("traffic") is None:
        data["traffic"] = {}
    traffic = data["traffic"]
    names = [value.get("name") for value in FleetProfile(data).waypoints()]
    if not names:
        issues.append(ProfileIssue(
            "waypoints_missing", "traffic.waypoints",
            "no waypoints are known; add waypoints to the profile instead of letting Doctor ROS invent them.",
        ))
    elif isinstance(traffic, dict) and not traffic.get("lanes"):
        waypoints = traffic.get("waypoints") if isinstance(traffic.get("waypoints"), list) else []
        traffic["lanes"] = default_lanes(waypoints)

    flagged = [value.get("name") for value in FleetProfile(data).waypoints() if value.get("is_charger") is True]
    for robot_id in robot_ids:
        path = f"charging.robots.{robot_id}.charger"
        if _get(data, path) is None:
            if f"{robot_id}_charger" in names:
                _set(data, path, default(f"{robot_id}_charger", "charger_per_robot"))
            elif len(robot_ids) == 1 and len(flagged) == 1:
                _set(data, path, default(flagged[0], "charger_per_robot"))
            elif names:
                issues.append(ProfileIssue(
                    "charger_missing", path,
                    f"no charger waypoint is known for {robot_id}; name one in the profile.",
                ))
        charger = FleetProfile(data).section_robot_value("charging", robot_id, "charger")
        entry = _robot_entry(data, robot_id)
        if entry is not None and entry.get("start") is None and isinstance(charger, str):
            entry["start"] = default(charger, "start_at_charger")
        # After migrate the target stack is Nav2; default to ros2_nav2 if the skeleton left ros1_move_base.
        if entry is not None and entry.get("navigation_stack") is None:
            entry["navigation_stack"] = default("ros2_nav2", "migration_target")
    return data, tuple(issues)


__all__ = [
    "BASES",
    "COMPUTED",
    "CONSTANTS",
    "IDENTITY_TRANSFORM",
    "ROBOT_CONSTANTS",
    "apply_defaults",
    "computed_basis",
    "constant_default",
    "default_lanes",
]
