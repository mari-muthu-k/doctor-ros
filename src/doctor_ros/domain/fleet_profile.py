"""The versioned Doctor ROS fleet profile and the fleet_config stage models.

``migration/fleet/fleet-profile.yaml`` is a Doctor ROS summary, not an
Open-RMF format. Every leaf value, and every item of the keyed lists
(waypoints, lanes, levels, unsupported rules), is a tagged mapping::

    {value: ..., provenance: provided|inferred|default, source: ..., basis: ...}

``provided`` values name the user configuration file in ``source``,
``inferred`` values name the repository evidence in ``source`` and
``default`` values name a documented default in ``basis``. Pure functions
work on the plain mapping; :class:`FleetProfile` adds read accessors.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Iterator, Mapping

from .models import ServiceResult, StageContext

PROFILE_PATH = "migration/fleet/fleet-profile.yaml"
ASSUMPTIONS_PATH = "migration/fleet/assumptions.md"
STATUS_PATH = "migration/fleet/fleet-config.json"
FLEET_INTERFACE_PATH = "migration/fleet/fleet-interface.yaml"
RMF_ROOT = "migration/fleet/rmf"
FLEET_CONFIG_ARTIFACTS = (PROFILE_PATH, ASSUMPTIONS_PATH, STATUS_PATH)

SCHEMA_NAME = "doctor-ros/fleet-profile"
SCHEMA_VERSION = 1
PROVENANCES = ("provided", "inferred", "default")
AREAS = ("traffic", "state_tracking", "tasks", "charging", "maps", "access")
NAVIGATION_STACKS = ("ros1_move_base", "ros2_nav2")
UNSUPPORTED_REASONS = ("not_expressible_in_open_rmf", "not_in_profile_schema_v1")


def _item_value(item: Any) -> Any:
    return item.get("value") if is_tagged(item) else item


def _lane_key(item: Any) -> str | None:
    value = _item_value(item)
    if isinstance(value, Mapping) and value.get("from") is not None and value.get("to") is not None:
        return f"{value['from']}->{value['to']}"
    return None


def _named_key(item: Any) -> str | None:
    value = _item_value(item)
    if isinstance(value, Mapping) and value.get("name") is not None:
        return str(value["name"])
    return None


def _robot_key(item: Any) -> str | None:
    if isinstance(item, Mapping) and item.get("id") is not None:
        return str(item["id"])
    return None


def _rule_key(item: Any) -> str | None:
    value = _item_value(item)
    if isinstance(value, Mapping) and value.get("description") is not None:
        return f"{value.get('area')}:{value['description']}"
    return None


# Keyed lists are matched by these keys when profiles are merged and are
# addressed by them in field paths, e.g. ``traffic.waypoints[kitchen]``.
LIST_KEYS = {
    "robots": _robot_key,
    "traffic.waypoints": _named_key,
    "traffic.lanes": _lane_key,
    "maps.levels": _named_key,
    "unsupported_rules": _rule_key,
}


def is_tagged(node: Any) -> bool:
    return isinstance(node, Mapping) and "provenance" in node and "value" in node


def provided(value: Any, source: str) -> dict[str, Any]:
    return {"value": value, "provenance": "provided", "source": source}


def inferred(value: Any, source: str) -> dict[str, Any]:
    return {"value": value, "provenance": "inferred", "source": source}


def default(value: Any, basis: str) -> dict[str, Any]:
    return {"value": value, "provenance": "default", "basis": basis}


def join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else str(key)


def list_item_key(list_path: str, item: Any) -> str | None:
    key = LIST_KEYS.get(list_path)
    return key(item) if key else None


def iter_tagged(data: Any, path: str = "") -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Yield ``(field path, tagged node)`` for every tagged value, in a stable order."""

    if is_tagged(data):
        yield path, data
        return
    if isinstance(data, Mapping):
        for key in sorted(data, key=str):
            yield from iter_tagged(data[key], join(path, str(key)))
    elif isinstance(data, list):
        for index, item in enumerate(data):
            key = list_item_key(path, item)
            yield from iter_tagged(item, f"{path}[{key if key is not None else index}]")


@dataclass(frozen=True)
class Tagged:
    value: Any
    provenance: str
    source: str | None = None
    basis: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"value": self.value, "provenance": self.provenance}
        if self.source is not None:
            data["source"] = self.source
        if self.basis is not None:
            data["basis"] = self.basis
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Tagged":
        return cls(data.get("value"), str(data.get("provenance")), data.get("source"), data.get("basis"))


@dataclass(frozen=True)
class ProfileIssue:
    """A provenance, default or schema problem at one profile field path."""

    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "path": self.path, "message": self.message}


@dataclass(frozen=True)
class ValidationFailure:
    check: str
    element: str
    detail: str
    cells: tuple[tuple[int, int], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "element": self.element,
            "detail": self.detail,
            "cells": [list(cell) for cell in self.cells],
        }


@dataclass(frozen=True)
class UnsupportedRule:
    area: str
    description: str
    reason: str
    provenance: str
    source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "area": self.area,
            "description": self.description,
            "reason": self.reason,
            "provenance": self.provenance,
            "source": self.source,
        }


class FleetProfile:
    """Read accessors over a plain profile mapping. The mapping is copied."""

    def __init__(self, data: Mapping[str, Any]):
        self._data = copy.deepcopy(dict(data))

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FleetProfile":
        return cls(data)

    def value(self, dotted: str, fallback: Any = None) -> Any:
        node: Any = self._data
        for part in dotted.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return fallback
            node = node[part]
        if is_tagged(node):
            return node.get("value")
        return fallback if node is None else node

    def _items(self, dotted: str) -> list[Any]:
        node: Any = self._data
        for part in dotted.split("."):
            node = node.get(part) if isinstance(node, Mapping) else None
        return list(node) if isinstance(node, list) else []

    def robots(self) -> list[Mapping[str, Any]]:
        return [item for item in self._items("robots") if isinstance(item, Mapping)]

    def robot_ids(self) -> list[str]:
        return sorted(str(item["id"]) for item in self.robots() if item.get("id") is not None)

    def robot_value(self, robot_id: str, name: str) -> Any:
        for item in self.robots():
            if str(item.get("id")) == robot_id:
                node = item.get(name)
                return node.get("value") if is_tagged(node) else node
        return None

    def section_robot_value(self, section: str, robot_id: str, name: str) -> Any:
        return self.value(f"{section}.robots.{robot_id}.{name}")

    def _values(self, dotted: str) -> list[Mapping[str, Any]]:
        values = [_item_value(item) for item in self._items(dotted)]
        return [value for value in values if isinstance(value, Mapping)]

    def waypoints(self) -> list[Mapping[str, Any]]:
        return self._values("traffic.waypoints")

    def lanes(self) -> list[Mapping[str, Any]]:
        return self._values("traffic.lanes")

    def levels(self) -> list[Mapping[str, Any]]:
        return self._values("maps.levels")

    def unsupported(self) -> tuple[UnsupportedRule, ...]:
        rules = []
        for item in self._items("unsupported_rules"):
            value = _item_value(item)
            if not isinstance(value, Mapping):
                continue
            rules.append(UnsupportedRule(
                str(value.get("area", "")),
                str(value.get("description", "")),
                str(value.get("reason", "")),
                str(item.get("provenance", "")) if isinstance(item, Mapping) else "",
                item.get("source") if isinstance(item, Mapping) else None,
            ))
        return tuple(sorted(rules, key=lambda rule: (rule.area, rule.description)))


def load_profile(text: str, parser: Any = None) -> dict[str, Any]:
    """Parse profile text with the safe YAML parser port; the top level must be a mapping."""

    if parser is not None:
        data = parser.parse(text, path=PROFILE_PATH)
    else:
        import yaml

        data = yaml.safe_load(text)
    if not isinstance(data, Mapping):
        raise ValueError("the fleet profile must be a YAML mapping")
    return dict(data)


def dump_profile(profile: Mapping[str, Any]) -> str:
    from doctor_ros.fleet.emit import dump_yaml

    return dump_yaml(profile)


@dataclass(frozen=True)
class FleetConfigRequest:
    context: StageContext
    # Repository-relative (or absolute inside the repository) user configuration files.
    config_paths: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "config_paths", tuple(str(item) for item in self.config_paths))


@dataclass(frozen=True)
class FleetConfigResult(ServiceResult):
    profile_path: str = PROFILE_PATH
    generated: tuple[str, ...] = ()
    validation: tuple[ValidationFailure, ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)
    unsupported: tuple[UnsupportedRule, ...] = ()
    artifact_paths: tuple[str, ...] = FLEET_CONFIG_ARTIFACTS


__all__ = [
    "AREAS",
    "ASSUMPTIONS_PATH",
    "FLEET_CONFIG_ARTIFACTS",
    "FLEET_INTERFACE_PATH",
    "FleetConfigRequest",
    "FleetConfigResult",
    "FleetProfile",
    "LIST_KEYS",
    "NAVIGATION_STACKS",
    "PROFILE_PATH",
    "PROVENANCES",
    "ProfileIssue",
    "RMF_ROOT",
    "SCHEMA_NAME",
    "SCHEMA_VERSION",
    "STATUS_PATH",
    "Tagged",
    "UNSUPPORTED_REASONS",
    "UnsupportedRule",
    "ValidationFailure",
    "default",
    "dump_profile",
    "inferred",
    "is_tagged",
    "iter_tagged",
    "join",
    "list_item_key",
    "load_profile",
    "provided",
]
