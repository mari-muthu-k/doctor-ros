"""Small serialization helpers for structured domain result boundaries."""

from __future__ import annotations

import json
from typing import Any


def to_json(value: Any, *, indent: int | None = None) -> str:
    """Serialize domain objects through their explicit ``to_dict`` boundary."""
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    return json.dumps(value, indent=indent, sort_keys=True, default=_default)


def verification_summary(result: Any) -> dict[str, Any] | None:
    """The verify payload shared by the CLI and MCP adapters."""

    report = getattr(result, "report", None)
    if report is None:
        return None
    return {
        "overall": report.overall,
        "deciding_robots": list(report.deciding_robots),
        "artifact_paths": list(getattr(result, "artifact_paths", ())),
        "robots": {
            robot.robot_id: {
                "overall": robot.overall,
                "deciding_checks": list(robot.deciding_checks),
                "checks": {check.check: check.verdict for check in robot.checks},
                "failures": [failure.to_dict() for check in robot.checks for failure in check.failures],
                "attempt": robot.attempt,
                "repair_allowed": robot.repair_allowed,
            }
            for robot in report.robots
        },
    }


def fleet_config_summary(result: Any) -> dict[str, Any] | None:
    """The fleet_config payload shared by the CLI and MCP adapters."""

    from doctor_ros.domain.fleet_profile import FleetConfigResult

    if not isinstance(result, FleetConfigResult):
        return None
    return {
        "profile_path": result.profile_path,
        "generated": list(result.generated),
        "validation": [failure.to_dict() for failure in result.validation],
        "counts": dict(result.counts),
        "unsupported": [rule.to_dict() for rule in result.unsupported],
        "artifact_paths": list(result.artifact_paths),
    }


def deploy_summary(result: Any) -> dict[str, Any] | None:
    """The deploy payload shared by the CLI and MCP adapters."""

    from doctor_ros.domain.deploy import DeployResult

    if not isinstance(result, DeployResult):
        return None
    return {
        "target": result.target,
        "gates": [gate.to_dict() for gate in result.gates],
        "rollout": [step.to_dict() for step in result.rollout],
        "generated": list(result.generated),
        "unsupported": [item.to_dict() for item in result.unsupported],
        "artifact_paths": list(result.artifact_paths),
        "report_path": result.report_path,
    }


def _default(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "__fspath__"):
        return str(value)
    raise TypeError(f"cannot serialize {type(value).__name__}")
