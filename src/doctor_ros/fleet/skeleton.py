"""Build the skeleton fleet profile from the recorded analysis.

Every value is ``inferred`` and names its repository source. The skeleton
uses only the Fleet Interface, the ``analysis.json`` inventory and mission
YAML files with the documented ``waypoints: [{name, x, y}]`` shape; it never
reads user documents. One robot and many robots use the same function.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Mapping, Sequence

from doctor_ros.domain.fleet_profile import (
    FLEET_INTERFACE_PATH,
    SCHEMA_NAME,
    SCHEMA_VERSION,
    inferred,
)
from doctor_ros.domain.models import FleetInterface, InterfaceEndpoint, RobotInterface

_YAML_SUFFIXES = (".yaml", ".yml")
DEFAULT_LEVEL = "L1"

# Topic roles chosen from a robot's analyzed endpoints, by message type or name.
_STATE_TOPICS = (
    ("odometry_topic", lambda e: (e.message_type or "").endswith("Odometry")),
    ("battery_topic", lambda e: (e.message_type or "").endswith("BatteryState")),
    ("mode_topic", lambda e: "mode" in e.name.rsplit("/", 1)[-1].lower()),
)


def _source(endpoint: InterfaceEndpoint) -> str | None:
    location = endpoint.source_location
    if not location.path or location.path == "unknown":
        return None
    return f"{location.path}:{location.line}" if location.line else location.path


def _state_topics(robot: RobotInterface) -> dict[str, Any]:
    topics = sorted((e for e in robot.endpoints if e.kind == "topic"), key=lambda e: e.name)
    section: dict[str, Any] = {}
    for role, matches in _STATE_TOPICS:
        for endpoint in topics:
            source = _source(endpoint)
            if source and matches(endpoint):
                section[role] = inferred(endpoint.name, source)
                break
    return section


def map_yaml_files(inventory: Sequence[Mapping[str, Any]]) -> list[str]:
    return sorted({
        str(item["path"]) for item in inventory
        if isinstance(item, Mapping) and item.get("category") == "map" and item.get("path")
        and str(item["path"]).lower().endswith(_YAML_SUFFIXES)
    })


def mission_yaml_files(inventory: Sequence[Mapping[str, Any]]) -> list[str]:
    return sorted({
        str(item["path"]) for item in inventory
        if isinstance(item, Mapping) and item.get("category") == "mission" and item.get("path")
        and str(item["path"]).lower().endswith(_YAML_SUFFIXES)
    })


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def mission_waypoints(data: Any) -> list[dict[str, Any]]:
    """Waypoints from a mission document with the documented shape; other shapes give none."""

    items = data.get("waypoints") if isinstance(data, Mapping) else None
    if not isinstance(items, list):
        return []
    waypoints = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        name, x, y = item.get("name"), item.get("x"), item.get("y")
        if not isinstance(name, str) or not name.strip() or not _number(x) or not _number(y):
            continue
        waypoint: dict[str, Any] = {"name": name, "x": float(x), "y": float(y)}
        if item.get("charger") is True:
            waypoint["is_charger"] = True
        waypoints.append(waypoint)
    return waypoints


def skeleton(
    fleet: FleetInterface,
    inventory: Sequence[Mapping[str, Any]] = (),
    missions: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the skeleton profile; ``missions`` maps mission paths to parsed YAML."""

    robots: list[dict[str, Any]] = []
    state: dict[str, Any] = {}
    for robot in sorted(fleet.robots, key=lambda item: item.robot_id):
        anchor = f"{FLEET_INTERFACE_PATH}#robots/{robot.robot_id}"
        entry: dict[str, Any] = {"id": robot.robot_id}
        if robot.namespace:
            entry["namespace"] = inferred(robot.namespace, f"{anchor}/namespace")
        # navigation_stack is left unset so the documented default (ros2_nav2) fills it in;
        # the user can override it to ros1_move_base in the profile for a not-yet-migrated robot.
        robots.append(entry)
        topics = _state_topics(robot)
        if topics:
            state[robot.robot_id] = topics

    profile: dict[str, Any] = {"schema": SCHEMA_NAME, "version": SCHEMA_VERSION, "robots": robots}
    if state:
        profile["state_tracking"] = {"robots": state}

    maps = map_yaml_files(inventory)
    single_level = len(maps) == 1
    if single_level:
        profile["maps"] = {"levels": [inferred(
            {"name": DEFAULT_LEVEL, "map_file": maps[0], "elevation": 0.0}, maps[0])]}

    waypoints: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted((missions or {})):
        if not str(path).lower().endswith(_YAML_SUFFIXES):
            continue
        for waypoint in mission_waypoints(missions[path]):
            if waypoint["name"] in seen:
                continue
            seen.add(waypoint["name"])
            if single_level:
                waypoint["level"] = DEFAULT_LEVEL
            waypoints.append(inferred(waypoint, str(PurePosixPath(path))))
    if waypoints:
        profile["traffic"] = {"waypoints": waypoints}
    return profile


__all__ = ["DEFAULT_LEVEL", "map_yaml_files", "mission_waypoints", "mission_yaml_files", "skeleton"]
