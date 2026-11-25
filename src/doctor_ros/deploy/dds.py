"""DDS discovery and domain environment files.

Every ROS 2 participant (switched robots, bridges, Open-RMF and the demo)
reads ``dds/fleet.env``. ``ROS_LOCALHOST_ONLY`` is never written, because ROS 2
Jazzy deprecates it in favour of ``ROS_AUTOMATIC_DISCOVERY_RANGE``.
"""

from __future__ import annotations

from typing import Any, Mapping

from .settings import value


def _lines(variables: Mapping[str, Any]) -> str:
    return "".join(f"{key}={variables[key]}\n" for key in sorted(variables))


def fleet_variables(settings: Mapping[str, Any]) -> dict[str, str]:
    peers = value(settings, "static_peers") or []
    return {
        "RMW_IMPLEMENTATION": str(value(settings, "rmw_implementation")),
        "ROS_DOMAIN_ID": str(value(settings, "ros_domain_id")),
        "ROS_AUTOMATIC_DISCOVERY_RANGE": str(value(settings, "discovery_range")),
        "ROS_STATIC_PEERS": ";".join(str(peer) for peer in peers),
    }


def fleet_env(settings: Mapping[str, Any]) -> str:
    return _lines(fleet_variables(settings))


def bridge_env(settings: Mapping[str, Any], robot_id: str) -> str:
    variables = fleet_variables(settings)
    variables["ROS_MASTER_URI"] = str(value(settings, f"robots.{robot_id}.ros_master_uri"))
    return _lines(variables)


def parse_env(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        key, separator, item = line.partition("=")
        if separator:
            result[key] = item
    return result


__all__ = ["bridge_env", "fleet_env", "fleet_variables", "parse_env"]
