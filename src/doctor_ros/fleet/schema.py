"""Structural and reference validation of a fleet profile after defaults.

A field that was absent before defaults is never an error by itself; this
check runs on the profile with defaults applied and reports every problem
with its field path.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from doctor_ros.domain.fleet_profile import (
    AREAS,
    NAVIGATION_STACKS,
    SCHEMA_NAME,
    SCHEMA_VERSION,
    UNSUPPORTED_REASONS,
    ProfileIssue,
    is_tagged,
    join,
    list_item_key,
)

NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
FINISHING_REQUESTS = ("park", "charge", "nothing")
DOOR_TYPES = ("hinged", "sliding")
EMERGENCY_STOP = ("pause",)

_TOP = {"schema", "version", "fleet", "robots", "traffic", "state_tracking", "tasks", "charging", "maps",
        "access", "unsupported_rules"}
_SECTIONS: dict[str, set[str]] = {
    "fleet": {"name", "limits", "footprint", "vicinity", "reversible", "battery_system", "mechanical_system",
              "ambient_system", "tool_system", "finishing_request", "account_for_battery_drain",
              "publish_fleet_state"},
    "fleet.limits": {"linear", "angular"},
    "fleet.battery_system": {"voltage", "capacity", "charging_current"},
    "fleet.mechanical_system": {"mass", "moment_of_inertia", "friction_coefficient"},
    "fleet.ambient_system": {"power"},
    "fleet.tool_system": {"power"},
    "traffic": {"waypoints", "lanes"},
    "state_tracking": {"robots"},
    "tasks": {"task_types"},
    "charging": {"robots", "recharge_threshold", "recharge_soc"},
    "maps": {"levels", "robots"},
    "access": {"doors", "emergency_stop", "manual_mode_topic"},
}
_ROBOT_FIELDS = {"id", "namespace", "navigation_stack", "start"}
_PER_ROBOT = {
    "state_tracking": {"odometry_topic", "battery_topic", "mode_topic"},
    "charging": {"charger"},
    "maps": {"level", "transform"},
}


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _positive(value: Any) -> str | None:
    return None if _number(value) and value > 0 else "must be a number greater than 0"


def _non_negative(value: Any) -> str | None:
    return None if _number(value) and value >= 0 else "must be a number of at least 0"


def _boolean(value: Any) -> str | None:
    return None if isinstance(value, bool) else "must be true or false"


def _text(value: Any) -> str | None:
    return None if isinstance(value, str) and value.strip() else "must be a non-empty string"


def _optional_text(value: Any) -> str | None:
    return None if value is None else _text(value)


def _name(value: Any) -> str | None:
    return None if isinstance(value, str) and NAME.match(value) else "must be a name of letters, digits, _, . or -"


def _enum(choices: tuple[str, ...]) -> Callable[[Any], str | None]:
    return lambda value: None if value in choices else f"must be one of {', '.join(choices)}"


def _pair(value: Any) -> str | None:
    ok = isinstance(value, list) and len(value) == 2 and all(_number(item) and item > 0 for item in value)
    return None if ok else "must be [velocity, acceleration] with both greater than 0"


def _fraction(value: Any) -> str | None:
    return None if _number(value) and 0 < value <= 1 else "must be a number in (0, 1]"


class _Checker:
    def __init__(self) -> None:
        self.issues: list[ProfileIssue] = []

    def add(self, code: str, path: str, message: str) -> None:
        self.issues.append(ProfileIssue(code, path, message))

    def keys(self, node: Any, path: str, allowed: set[str]) -> None:
        if not isinstance(node, Mapping):
            if node is not None:
                self.add("field_invalid", path, "must be a mapping")
            return
        for key in sorted(set(map(str, node)) - allowed):
            self.add("unknown_field", join(path, key), "is not a field of fleet profile schema v1")

    def leaf(self, node: Any, path: str, check: Callable[[Any], str | None] | None = None,
             *, required: bool = True) -> Any:
        if node is None:
            if required:
                self.add("field_missing", path, "is required")
            return None
        if not is_tagged(node):
            self.add("untagged_value", path, "must be a tagged value with value and provenance")
            return None
        value = node.get("value")
        if check is not None:
            problem = check(value)
            if problem:
                self.add("field_invalid", path, problem)
                return None
        return value

    def item_fields(self, value: Any, path: str, fields: Mapping[str, tuple[Callable[[Any], str | None], bool]]) -> bool:
        if not isinstance(value, Mapping):
            self.add("field_invalid", path, "must be a mapping")
            return False
        ok = True
        for key in sorted(set(map(str, value)) - set(fields)):
            self.add("unknown_field", join(path, key), "is not a field of fleet profile schema v1")
            ok = False
        for key, (check, required) in fields.items():
            if key not in value or value[key] is None:
                if required:
                    self.add("field_missing", join(path, key), "is required")
                    ok = False
                continue
            problem = check(value[key])
            if problem:
                self.add("field_invalid", join(path, key), problem)
                ok = False
        return ok


def _get(data: Any, dotted: str) -> Any:
    node = data
    for part in dotted.split("."):
        node = node.get(part) if isinstance(node, Mapping) else None
    return node


def _tagged_items(c: _Checker, data: Mapping[str, Any], dotted: str) -> list[tuple[str, Any]]:
    node = _get(data, dotted)
    if node is None:
        return []
    if not isinstance(node, list):
        c.add("field_invalid", dotted, "must be a list")
        return []
    items = []
    for index, item in enumerate(node):
        key = list_item_key(dotted, item)
        path = f"{dotted}[{key if key is not None else index}]"
        if not is_tagged(item):
            c.add("untagged_value", path, "must be a tagged value with value and provenance")
            continue
        items.append((path, item.get("value")))
    return items


def validate_schema(profile: Mapping[str, Any]) -> tuple[ProfileIssue, ...]:
    c = _Checker()
    if profile.get("schema") != SCHEMA_NAME or profile.get("version") != SCHEMA_VERSION:
        c.add("schema_mismatch", "schema", f"the profile must declare schema {SCHEMA_NAME} version {SCHEMA_VERSION}")
    c.keys(profile, "", _TOP)
    for section, allowed in _SECTIONS.items():
        c.keys(_get(profile, section), section, allowed)

    fleet = lambda name: _get(profile, f"fleet.{name}")  # noqa: E731
    c.leaf(fleet("name"), "fleet.name", _name)
    c.leaf(fleet("limits.linear"), "fleet.limits.linear", _pair)
    c.leaf(fleet("limits.angular"), "fleet.limits.angular", _pair)
    for name in ("footprint", "vicinity", "battery_system.voltage", "battery_system.capacity",
                 "battery_system.charging_current", "mechanical_system.mass",
                 "mechanical_system.moment_of_inertia", "mechanical_system.friction_coefficient",
                 "publish_fleet_state"):
        c.leaf(fleet(name), f"fleet.{name}", _positive)
    for name in ("ambient_system.power", "tool_system.power"):
        c.leaf(fleet(name), f"fleet.{name}", _non_negative)
    c.leaf(fleet("reversible"), "fleet.reversible", _boolean)
    c.leaf(fleet("account_for_battery_drain"), "fleet.account_for_battery_drain", _boolean)
    c.leaf(fleet("finishing_request"), "fleet.finishing_request", _enum(FINISHING_REQUESTS))

    # Levels and waypoints first: robots, lanes and doors refer to them.
    levels: set[str] = set()
    for path, value in _tagged_items(c, profile, "maps.levels"):
        if c.item_fields(value, path, {"name": (_name, True), "map_file": (_text, True),
                                       "elevation": (lambda v: None if _number(v) else "must be a number", True)}):
            if value["name"] in levels:
                c.add("duplicate", path, "level names must be unique")
            levels.add(value["name"])
    if not levels:
        c.add("field_missing", "maps.levels", "at least one level with a ROS map file is required")

    waypoints: dict[str, str] = {}
    number = lambda v: None if _number(v) else "must be a number"  # noqa: E731
    for path, value in _tagged_items(c, profile, "traffic.waypoints"):
        if not c.item_fields(value, path, {"name": (_text, True), "level": (_text, True), "x": (number, True),
                                           "y": (number, True), "is_charger": (_boolean, False)}):
            continue
        if value["name"] in waypoints:
            c.add("duplicate", path, "waypoint names must be unique")
        if value["level"] not in levels:
            c.add("reference_invalid", join(path, "level"), f"names no level: {value['level']}")
        waypoints[value["name"]] = value["level"]

    lanes: set[tuple[str, str]] = set()
    for path, value in _tagged_items(c, profile, "traffic.lanes"):
        if not c.item_fields(value, path, {
            "from": (_text, True), "to": (_text, True), "bidirectional": (_boolean, True),
            "speed_limit": (_positive, False), "closed": (_boolean, False),
            "capacity": (lambda v: None if isinstance(v, int) and v >= 1 else "must be a positive integer", False),
        }):
            continue
        ends = (value["from"], value["to"])
        for key, name in zip(("from", "to"), ends):
            if name not in waypoints:
                c.add("reference_invalid", join(path, key), f"names no waypoint: {name}")
        if ends[0] == ends[1]:
            c.add("field_invalid", path, "a lane must join two different waypoints")
        elif all(name in waypoints for name in ends) and waypoints[ends[0]] != waypoints[ends[1]]:
            c.add("field_invalid", path, "a lane must join waypoints on the same level")
        if ends in lanes:
            c.add("duplicate", path, "lanes must be unique")
        lanes.add(ends)

    robots = _get(profile, "robots")
    robot_ids: list[str] = []
    if not isinstance(robots, list) or not robots:
        c.add("field_missing", "robots", "at least one robot is required")
        robots = []
    for index, entry in enumerate(robots):
        robot_id = entry.get("id") if isinstance(entry, Mapping) else None
        path = f"robots[{robot_id if robot_id is not None else index}]"
        if not isinstance(robot_id, str) or not NAME.match(robot_id):
            c.add("field_invalid", join(path, "id"), "must be a robot name of letters, digits, _, . or -")
            continue
        if robot_id in robot_ids:
            c.add("duplicate", path, "robot ids must be unique")
        robot_ids.append(robot_id)
        c.keys(entry, path, _ROBOT_FIELDS)
        c.leaf(entry.get("namespace"), join(path, "namespace"), _optional_text, required=False)
        c.leaf(entry.get("navigation_stack"), join(path, "navigation_stack"), _enum(NAVIGATION_STACKS))
        start = c.leaf(entry.get("start"), join(path, "start"), _text)
        if start is not None and start not in waypoints:
            c.add("reference_invalid", join(path, "start"), f"names no waypoint: {start}")

    for section, fields in _PER_ROBOT.items():
        per_robot = _get(profile, f"{section}.robots")
        if isinstance(per_robot, Mapping):
            for robot_id in sorted(set(map(str, per_robot)) - set(robot_ids)):
                c.add("reference_invalid", f"{section}.robots.{robot_id}", "names no robot in robots")
        elif per_robot is not None:
            c.add("field_invalid", f"{section}.robots", "must be a mapping of robot ids")
        for robot_id in robot_ids:
            base = f"{section}.robots.{robot_id}"
            entry = per_robot.get(robot_id) if isinstance(per_robot, Mapping) else None
            c.keys(entry, base, fields)
            get = (lambda name: entry.get(name) if isinstance(entry, Mapping) else None)  # noqa: E731
            if section == "state_tracking":
                c.leaf(get("odometry_topic"), f"{base}.odometry_topic", _text)
                c.leaf(get("battery_topic"), f"{base}.battery_topic", _optional_text)
                c.leaf(get("mode_topic"), f"{base}.mode_topic", _optional_text)
            elif section == "charging":
                charger = c.leaf(get("charger"), f"{base}.charger", _text)
                if charger is not None and charger not in waypoints:
                    c.add("reference_invalid", f"{base}.charger", f"names no waypoint: {charger}")
            else:
                level = c.leaf(get("level"), f"{base}.level", _text)
                if level is not None and level not in levels:
                    c.add("reference_invalid", f"{base}.level", f"names no level: {level}")
                transform = c.leaf(get("transform"), f"{base}.transform")
                if transform is not None:
                    c.item_fields(transform, f"{base}.transform", {
                        "tx": (number, True), "ty": (number, True), "yaw": (number, True), "scale": (_positive, True)})

    types = c.leaf(_get(profile, "tasks.task_types"), "tasks.task_types",
                   lambda v: None if isinstance(v, list) and v and all(isinstance(i, str) and i for i in v)
                   else "must be a non-empty list of task type names")
    if types is not None and len(set(types)) != len(types):
        c.add("duplicate", "tasks.task_types", "task types must be unique")
    threshold = c.leaf(_get(profile, "charging.recharge_threshold"), "charging.recharge_threshold", _fraction)
    soc = c.leaf(_get(profile, "charging.recharge_soc"), "charging.recharge_soc", _fraction)
    if threshold is not None and soc is not None and threshold > soc:
        c.add("field_invalid", "charging.recharge_threshold", "must not exceed recharge_soc")

    doors = c.leaf(_get(profile, "access.doors"), "access.doors",
                   lambda v: None if isinstance(v, list) else "must be a list of doors")
    door_names: set[str] = set()
    for index, door in enumerate(doors or ()):
        path = f"access.doors[{door.get('name') if isinstance(door, Mapping) and door.get('name') else index}]"
        if not c.item_fields(door, path, {
            "name": (_name, True), "type": (_enum(DOOR_TYPES), True), "width": (_positive, True),
            "lane": (lambda v: None if isinstance(v, list) and len(v) == 2 and all(isinstance(i, str) for i in v)
                     else "must be [from, to]", True),
        }):
            continue
        if door["name"] in door_names:
            c.add("duplicate", path, "door names must be unique")
        door_names.add(door["name"])
        a, b = door["lane"]
        if (a, b) not in lanes and (b, a) not in lanes:
            c.add("reference_invalid", join(path, "lane"), f"names no lane: {a}->{b}")
    c.leaf(_get(profile, "access.emergency_stop"), "access.emergency_stop", _enum(EMERGENCY_STOP))
    c.leaf(_get(profile, "access.manual_mode_topic"), "access.manual_mode_topic", _optional_text, required=False)

    for path, value in _tagged_items(c, profile, "unsupported_rules"):
        c.item_fields(value, path, {"area": (_enum(AREAS), True), "description": (_text, True),
                                    "reason": (_enum(UNSUPPORTED_REASONS), True)})
    return tuple(sorted(c.issues, key=lambda issue: (issue.path, issue.code, issue.message)))


__all__ = ["DOOR_TYPES", "EMERGENCY_STOP", "FINISHING_REQUESTS", "NAME", "validate_schema"]
