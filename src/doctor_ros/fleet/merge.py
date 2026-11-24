"""Merge the skeleton into an existing fleet profile without losing edits.

Every field present in the existing profile wins; the skeleton only adds
what is missing. Keyed lists (robots, waypoints, lanes, levels, unsupported
rules) are matched by their keys, so ``merge(p, p) == p``.
"""

from __future__ import annotations

import copy
from typing import Any, Mapping

from doctor_ros.domain.fleet_profile import FleetProfile, is_tagged, join, list_item_key
from doctor_ros.domain.models import FleetInterface


def _merge_list(existing: list[Any], addition: list[Any], path: str) -> list[Any]:
    result = list(existing)
    position: dict[str, int] = {}
    for index, item in enumerate(existing):
        key = list_item_key(path, item)
        if key is not None and key not in position:
            position[key] = index
    for item in addition:
        key = list_item_key(path, item)
        if key is None:
            continue
        if key in position:
            match = result[position[key]]
            # Untagged entries (robots) gain missing fields; tagged items stay as they are.
            if isinstance(match, Mapping) and isinstance(item, Mapping) and not is_tagged(match):
                result[position[key]] = _merge(match, item, path)
            continue
        position[key] = len(result)
        result.append(copy.deepcopy(item))
    return result


def _merge(existing: Mapping[str, Any], addition: Mapping[str, Any], path: str) -> dict[str, Any]:
    result = dict(existing)
    for key, value in addition.items():
        sub = join(path, str(key))
        current = existing.get(key)
        if key not in existing or current is None:
            result[key] = copy.deepcopy(value)
        elif is_tagged(current):
            continue
        elif isinstance(current, Mapping) and isinstance(value, Mapping) and not is_tagged(value):
            result[key] = _merge(current, value, sub)
        elif isinstance(current, list) and isinstance(value, list):
            result[key] = _merge_list(current, value, sub)
    return result


def merge(existing: Mapping[str, Any], skeleton: Mapping[str, Any]) -> dict[str, Any]:
    return _merge(copy.deepcopy(dict(existing)), skeleton, "")


def unknown_robots(profile: Mapping[str, Any], fleet: FleetInterface) -> tuple[str, ...]:
    """Robots kept in the profile that the Fleet Interface no longer lists."""

    known = {robot.robot_id for robot in fleet.robots}
    return tuple(robot_id for robot_id in FleetProfile(profile).robot_ids() if robot_id not in known)


__all__ = ["merge", "unknown_robots"]
