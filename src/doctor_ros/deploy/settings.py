"""``migration/deploy/deploy-settings.yaml``: site values for DDS, bridges and the rollout.

The file uses the fleet profile's tagged values, but only ``provided``
(edited by the user or Kiro) and ``default`` (with a basis key) are allowed:
nothing in deploy is inferred. ``skeleton`` lists every field with its
documented default, ``merge`` keeps every existing value and only adds
missing ones, and ``validate`` reports each problem with its field path.
"""

from __future__ import annotations

import copy
import ipaddress
import re
from typing import Any, Iterable, Mapping, Sequence

from doctor_ros.domain.fleet_profile import ProfileIssue, default, is_tagged, iter_tagged

SCHEMA_NAME = "doctor-ros/deploy-settings"
SCHEMA_VERSION = 1
DISCOVERY_RANGES = ("SUBNET", "LOCALHOST", "OFF", "SYSTEM_DEFAULT")
# The ROS 2 docs call domain IDs 0 to 101 safe on every platform.
MAX_DOMAIN_ID = 101

# basis key -> (value, explanation). The table is the documentation; rollout.md renders it.
SETTINGS_DEFAULTS: dict[str, tuple[Any, str]] = {
    "jazzy_default_rmw": ("rmw_fastrtps_cpp", "the default RMW implementation of ROS 2 Jazzy"),
    "ros2_default_domain": (0, "the ROS 2 default domain ID"),
    "jazzy_default_discovery": ("SUBNET", "the default automatic discovery range of ROS 2 Jazzy"),
    "no_static_peers": ([], "no static discovery peers"),
    "bridge_on_robot": ("http://localhost:11311",
                        "the bridge runs on the robot, next to its roscore"),
    "computed_order": ([], "the computed order: PASS robots before PARTIAL robots, each sorted by robot ID"),
    "health_window": (600, "observe each switched robot for 10 minutes before the next step"),
    "state_timeout": (5.0, "a robot's Open-RMF state may pause for at most 5 seconds"),
    "task_timeout": (300, "the switched robot finishes one go-to-place task within 5 minutes"),
}
FLEET_FIELDS: tuple[tuple[str, str], ...] = (
    ("rmw_implementation", "jazzy_default_rmw"),
    ("ros_domain_id", "ros2_default_domain"),
    ("discovery_range", "jazzy_default_discovery"),
    ("static_peers", "no_static_peers"),
    ("rollout_order", "computed_order"),
    ("health_window_s", "health_window"),
    ("state_timeout_s", "state_timeout"),
    ("task_timeout_s", "task_timeout"),
)
ROBOT_FIELDS: tuple[tuple[str, str], ...] = (("ros_master_uri", "bridge_on_robot"),)

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*$")
_MASTER = re.compile(r"^http://(?P<host>[^:/\s]+):(?P<port>[0-9]{1,5})/?$")
_RMW = re.compile(r"^rmw_[a-z0-9_]+$")


def _default(basis: str) -> dict[str, Any]:
    return default(copy.deepcopy(SETTINGS_DEFAULTS[basis][0]), basis)


def skeleton(robot_ids: Iterable[str]) -> dict[str, Any]:
    """Every settings field with its documented default, one ``robots`` entry per robot."""

    data: dict[str, Any] = {"schema": SCHEMA_NAME, "version": SCHEMA_VERSION}
    for name, basis in FLEET_FIELDS:
        data[name] = _default(basis)
    data["robots"] = {robot_id: {name: _default(basis) for name, basis in ROBOT_FIELDS}
                      for robot_id in sorted(set(robot_ids))}
    return data


def _merge(existing: Any, fresh: Any) -> Any:
    if is_tagged(existing) or not isinstance(existing, Mapping) or not isinstance(fresh, Mapping):
        return copy.deepcopy(existing)
    merged = {key: copy.deepcopy(value) for key, value in existing.items()}
    for key, value in fresh.items():
        merged[key] = _merge(existing[key], value) if key in existing else copy.deepcopy(value)
    return merged


def merge(existing: Mapping[str, Any], fresh: Mapping[str, Any]) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Keep every existing field and add missing ones; return the robots unknown to ``fresh``."""

    merged = _merge(dict(existing), dict(fresh))
    known = set((fresh.get("robots") or {}))
    robots = existing.get("robots") if isinstance(existing.get("robots"), Mapping) else {}
    return merged, tuple(sorted(str(robot_id) for robot_id in robots if robot_id not in known))


def value(settings: Mapping[str, Any], dotted: str, fallback: Any = None) -> Any:
    node: Any = settings
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return fallback
        node = node[part]
    return node.get("value") if is_tagged(node) else fallback


def _issue(code: str, path: str, message: str) -> ProfileIssue:
    return ProfileIssue(code, path, message)


def _is_int(item: Any) -> bool:
    return isinstance(item, int) and not isinstance(item, bool)


def _is_number(item: Any) -> bool:
    return isinstance(item, (int, float)) and not isinstance(item, bool)


def _valid_host(item: Any) -> bool:
    if not isinstance(item, str) or not item:
        return False
    try:
        ipaddress.ip_address(item)
        return True
    except ValueError:
        return bool(_HOST.match(item))


def _tags(settings: Mapping[str, Any]) -> list[ProfileIssue]:
    issues: list[ProfileIssue] = []
    for path, node in iter_tagged(settings):
        provenance = node.get("provenance")
        if provenance == "provided":
            continue
        if provenance != "default":
            issues.append(_issue("settings_schema_invalid", path,
                                 "deploy settings values are 'provided' or 'default'; nothing is inferred."))
            continue
        basis = node.get("basis")
        if basis not in SETTINGS_DEFAULTS:
            issues.append(_issue("settings_schema_invalid", path, f"unknown default basis {basis!r}."))
        elif node.get("value") != SETTINGS_DEFAULTS[basis][0]:
            issues.append(_issue("default_value_modified", path,
                                 "this value differs from its documented default; retag it as 'provided'."))
    return issues


def validate(settings: Mapping[str, Any], eligible_pending: Sequence[str]) -> tuple[ProfileIssue, ...]:
    """Return every settings problem, sorted by field path and code."""

    issues: list[ProfileIssue] = []
    if settings.get("schema") != SCHEMA_NAME or settings.get("version") != SCHEMA_VERSION:
        issues.append(_issue("settings_schema_invalid", "schema",
                             f"the deploy settings must declare schema {SCHEMA_NAME} version {SCHEMA_VERSION}."))
    for name, _ in FLEET_FIELDS:
        if not is_tagged(settings.get(name)):
            issues.append(_issue("settings_schema_invalid", name, "the field must be a tagged value."))
    issues.extend(_tags(settings))

    rmw = value(settings, "rmw_implementation")
    if rmw is not None and not (isinstance(rmw, str) and _RMW.match(rmw)):
        issues.append(_issue("settings_schema_invalid", "rmw_implementation", "expected an rmw_* package name."))
    domain = value(settings, "ros_domain_id")
    if domain is not None:
        if not _is_int(domain):
            issues.append(_issue("settings_schema_invalid", "ros_domain_id", "the domain ID must be an integer."))
        elif not 0 <= domain <= MAX_DOMAIN_ID:
            issues.append(_issue("domain_id_out_of_range", "ros_domain_id",
                                 f"use a domain ID from 0 to {MAX_DOMAIN_ID}."))
    discovery = value(settings, "discovery_range")
    if discovery is not None and discovery not in DISCOVERY_RANGES:
        issues.append(_issue("discovery_range_unknown", "discovery_range",
                             f"use one of {', '.join(DISCOVERY_RANGES)}."))
    peers = value(settings, "static_peers")
    if peers is not None:
        if not isinstance(peers, list):
            issues.append(_issue("settings_schema_invalid", "static_peers", "static peers must be a list."))
        else:
            issues.extend(_issue("peer_invalid", f"static_peers[{index}]", f"{peer!r} is not a host name or IP address.")
                          for index, peer in enumerate(peers) if not _valid_host(peer))
    for name in ("health_window_s", "state_timeout_s", "task_timeout_s"):
        duration = value(settings, name)
        if duration is not None and not (_is_number(duration) and duration > 0):
            issues.append(_issue("settings_schema_invalid", name, "durations must be positive numbers of seconds."))

    robots = settings.get("robots")
    if not isinstance(robots, Mapping):
        issues.append(_issue("settings_schema_invalid", "robots", "robots must be a mapping keyed by robot ID."))
        robots = {}
    for robot_id in sorted(robots, key=str):
        uri = value(settings, f"robots.{robot_id}.ros_master_uri")
        match = _MASTER.match(uri) if isinstance(uri, str) else None
        if uri is None or match is None or not _valid_host(match.group("host")) \
                or not 1 <= int(match.group("port")) <= 65535:
            issues.append(_issue("master_uri_invalid", f"robots.{robot_id}.ros_master_uri",
                                 "expected http://host:port."))

    order = value(settings, "rollout_order")
    if order is not None:
        if not isinstance(order, list) or any(not isinstance(item, str) for item in order):
            issues.append(_issue("rollout_order_invalid", "rollout_order", "the rollout order is a list of robot IDs."))
        elif order and sorted(order) != sorted(set(eligible_pending)):
            issues.append(_issue("rollout_order_invalid", "rollout_order",
                                 "the rollout order must list each eligible pending robot exactly once: "
                                 + ", ".join(sorted(set(eligible_pending))) + "."))
    return tuple(sorted(issues, key=lambda item: (item.path, item.code)))


__all__ = [
    "DISCOVERY_RANGES",
    "FLEET_FIELDS",
    "MAX_DOMAIN_ID",
    "ROBOT_FIELDS",
    "SCHEMA_NAME",
    "SCHEMA_VERSION",
    "SETTINGS_DEFAULTS",
    "merge",
    "skeleton",
    "validate",
    "value",
]
