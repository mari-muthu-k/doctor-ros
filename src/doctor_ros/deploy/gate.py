"""The deploy gate: a fresh successful fleet_config and a PASS or PARTIAL verdict per robot."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Mapping

from doctor_ros.domain.deploy import ELIGIBLE_VERDICTS, ROS1_STACK, ROS2_STACK, VERDICT_MISSING, RobotGate
from doctor_ros.domain.fleet_profile import PROFILE_PATH, STATUS_PATH, FleetProfile
from doctor_ros.domain.models import Diagnostic
from doctor_ros.domain.verification import VERIFICATION_JSON, VerificationReport

STAGE = "deploy"


@dataclass(frozen=True)
class GateResult:
    blocking: tuple[Diagnostic, ...]
    gates: tuple[RobotGate, ...]
    outcome: str

    @property
    def stopped(self) -> bool:
        return bool(self.blocking)

    @property
    def eligible(self) -> tuple[RobotGate, ...]:
        return tuple(gate for gate in self.gates if gate.eligible)

    @property
    def blocked(self) -> tuple[RobotGate, ...]:
        return tuple(gate for gate in self.gates if not gate.eligible)


def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, stage=STAGE, **kwargs)


def parse_report(data: Any) -> VerificationReport | None:
    if not isinstance(data, Mapping):
        return None
    try:
        return VerificationReport.from_dict(data)
    except (KeyError, TypeError, ValueError, StopIteration):
        return None


def fleet_config_issues(fleet_status: Any, profile_bytes: bytes | None) -> tuple[Diagnostic, ...]:
    if not isinstance(fleet_status, Mapping) or fleet_status.get("outcome") != "success" or profile_bytes is None:
        return (_diagnostic(
            "fleet_config_required",
            "run fleet_config first; deploy needs a successful fleet configuration.", path=STATUS_PATH),)
    if fleet_status.get("profile_sha256") != hashlib.sha256(profile_bytes).hexdigest():
        return (_diagnostic(
            "fleet_config_stale",
            "the fleet profile changed after the last fleet_config run; run fleet_config again.",
            path=PROFILE_PATH),)
    return ()


def stack(profile: FleetProfile, robot_id: str) -> str:
    return ROS2_STACK if profile.robot_value(robot_id, "navigation_stack") == ROS2_STACK else ROS1_STACK


def robot_gate(robot_id: str, robot_stack: str, report: VerificationReport) -> RobotGate:
    robot = report.robot(robot_id)
    if robot is None:
        return RobotGate(robot_id, VERDICT_MISSING, robot_stack, False, "robot_not_verified")
    verdict = robot.overall
    watch = tuple(sorted(
        f"{check.check}: {criterion.name}"
        for check in robot.checks for criterion in check.criteria
        if not criterion.hard and criterion.passed is False
    )) if verdict == "PARTIAL" else ()
    if verdict in ELIGIBLE_VERDICTS:
        return RobotGate(robot_id, verdict, robot_stack, True, None, watch)
    deciding = ", ".join(robot.deciding_checks) or "overall"
    return RobotGate(robot_id, verdict, robot_stack, False, f"verify_{verdict.lower()}: {deciding}")


def gate(
    fleet_status: Any,
    profile_bytes: bytes | None,
    verification: Any,
    profile: FleetProfile,
) -> GateResult:
    """Check the fleet configuration, then give every profile robot its gate and the outcome."""

    blocking = fleet_config_issues(fleet_status, profile_bytes)
    if blocking:
        return GateResult(blocking, (), "failure")
    report = verification if isinstance(verification, VerificationReport) else parse_report(verification)
    if report is None:
        return GateResult((_diagnostic(
            "verification_missing", "run verify first; deploy needs a verification result per robot.",
            path=VERIFICATION_JSON),), (), "failure")
    gates = tuple(robot_gate(robot_id, stack(profile, robot_id), report) for robot_id in profile.robot_ids())
    eligible = sum(1 for item in gates if item.eligible)
    if not gates or eligible == 0:
        return GateResult((_diagnostic(
            "no_robot_eligible", "no robot has a PASS or PARTIAL verdict; nothing can be rolled out.",
            path=VERIFICATION_JSON),), gates, "failure")
    return GateResult((), gates, "success" if eligible == len(gates) else "incomplete")


__all__ = ["GateResult", "fleet_config_issues", "gate", "parse_report", "robot_gate", "stack"]
