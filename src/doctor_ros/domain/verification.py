"""Side-effect-free verification models: verdicts, criteria, failures, reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Mapping

from .models import RuntimeName, ServiceResult, StageContext

Verdict = Literal["PASS", "PARTIAL", "FAIL", "UNRESOLVED"]
CheckName = Literal["replay", "graph", "qos", "scenario"]
Severity = Literal["hard", "soft", "unresolved"]
Dependency = Literal[
    "runtime", "image", "container", "gazebo", "nav2", "asset",
    "baseline", "build", "migrated_app", "bag",
]

VERDICTS: tuple[str, ...] = ("PASS", "PARTIAL", "FAIL", "UNRESOLVED")
CHECKS: tuple[str, ...] = ("replay", "graph", "qos", "scenario")
SEVERITIES: tuple[str, ...] = ("hard", "soft", "unresolved")
DEPENDENCIES: tuple[str, ...] = (
    "runtime", "image", "container", "gazebo", "nav2", "asset",
    "baseline", "build", "migrated_app", "bag",
)

VERIFICATION_MD = "migration/verification.md"
VERIFICATION_JSON = "migration/verification.json"
VERIFICATION_ARTIFACTS = (VERIFICATION_MD, VERIFICATION_JSON)
MAX_REPAIR_ATTEMPTS = 3


def _require(value: str, allowed: tuple[str, ...], name: str) -> None:
    if value not in allowed:
        raise ValueError(f"unsupported {name}: {value!r}")


@dataclass(frozen=True)
class Unavailable:
    """A dependency that prevented a check from being evaluated."""

    dependency: Dependency
    detail: str
    evidence_path: str | None = None

    def __post_init__(self) -> None:
        _require(self.dependency, DEPENDENCIES, "dependency")
        if not self.detail:
            raise ValueError("unavailable detail must be non-empty")

    def to_dict(self) -> dict[str, Any]:
        return {"dependency": self.dependency, "detail": self.detail, "evidence_path": self.evidence_path}


@dataclass(frozen=True)
class Criterion:
    name: str
    hard: bool
    passed: bool | None
    expected: str = ""
    observed: str = ""
    evidence_path: str | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("criterion name must be non-empty")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "hard": self.hard,
            "passed": self.passed,
            "expected": self.expected,
            "observed": self.observed,
            "evidence_path": self.evidence_path,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Criterion":
        return cls(
            str(data["name"]), bool(data["hard"]), data.get("passed"),
            str(data.get("expected", "")), str(data.get("observed", "")), data.get("evidence_path"),
        )


@dataclass(frozen=True)
class Failure:
    check: CheckName
    robot_id: str
    expected: str
    observed: str
    severity: Severity
    evidence_path: str
    criterion: str = ""

    def __post_init__(self) -> None:
        _require(self.check, CHECKS, "check")
        _require(self.severity, SEVERITIES, "severity")
        if not self.robot_id:
            raise ValueError("failure robot_id must be non-empty")
        if not self.evidence_path:
            raise ValueError("failure evidence_path must be non-empty")

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "robot_id": self.robot_id,
            "criterion": self.criterion,
            "expected": self.expected,
            "observed": self.observed,
            "severity": self.severity,
            "evidence_path": self.evidence_path,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Failure":
        return cls(
            data["check"], str(data["robot_id"]), str(data.get("expected", "")),
            str(data.get("observed", "")), data["severity"], str(data["evidence_path"]),
            str(data.get("criterion", "")),
        )


@dataclass(frozen=True)
class CheckResult:
    check: CheckName
    robot_id: str
    verdict: Verdict
    criteria: tuple[Criterion, ...] = ()
    failures: tuple[Failure, ...] = ()
    evidence: tuple[str, ...] = ()
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require(self.check, CHECKS, "check")
        _require(self.verdict, VERDICTS, "verdict")
        object.__setattr__(self, "criteria", tuple(self.criteria))
        object.__setattr__(self, "failures", tuple(self.failures))
        object.__setattr__(self, "evidence", tuple(self.evidence))
        object.__setattr__(self, "details", dict(self.details))

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "robot_id": self.robot_id,
            "verdict": self.verdict,
            "criteria": [item.to_dict() for item in self.criteria],
            "failures": [item.to_dict() for item in self.failures],
            "evidence": list(self.evidence),
            "details": dict(self.details),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CheckResult":
        return cls(
            data["check"], str(data["robot_id"]), data["verdict"],
            tuple(Criterion.from_dict(item) for item in data.get("criteria", ())),
            tuple(Failure.from_dict(item) for item in data.get("failures", ())),
            tuple(str(item) for item in data.get("evidence", ())),
            dict(data.get("details", {})),
        )


@dataclass(frozen=True)
class RobotVerification:
    robot_id: str
    checks: tuple[CheckResult, ...]
    overall: Verdict
    deciding_checks: tuple[str, ...] = ()
    attempt: int = 0
    repair_allowed: bool = False

    def __post_init__(self) -> None:
        _require(self.overall, VERDICTS, "verdict")
        object.__setattr__(self, "checks", tuple(self.checks))
        object.__setattr__(self, "deciding_checks", tuple(self.deciding_checks))
        if not 0 <= self.attempt <= MAX_REPAIR_ATTEMPTS:
            raise ValueError("attempt must be between zero and three")
        if tuple(check.check for check in self.checks) != CHECKS:
            raise ValueError("a robot verification holds all four checks in fixed order")
        if any(check.robot_id != self.robot_id for check in self.checks):
            raise ValueError("every check must belong to this robot")

    def check(self, name: str) -> CheckResult:
        return next(item for item in self.checks if item.check == name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "robot_id": self.robot_id,
            "overall": self.overall,
            "deciding_checks": list(self.deciding_checks),
            "attempt": self.attempt,
            "repair_allowed": self.repair_allowed,
            "checks": {item.check: item.to_dict() for item in self.checks},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RobotVerification":
        checks = data.get("checks", {})
        values = checks.values() if isinstance(checks, Mapping) else checks
        ordered = sorted((CheckResult.from_dict(item) for item in values), key=lambda item: CHECKS.index(item.check))
        return cls(
            str(data["robot_id"]), tuple(ordered), data["overall"],
            tuple(data.get("deciding_checks", ())), int(data.get("attempt", 0)),
            bool(data.get("repair_allowed", False)),
        )


@dataclass(frozen=True)
class VerificationReport:
    baseline_commit: str
    migration_branch: str
    build_log: Mapping[str, Any]
    overall: Verdict
    robots: tuple[RobotVerification, ...] = ()
    deciding_robots: tuple[str, ...] = ()
    schema_version: int = 1

    def __post_init__(self) -> None:
        _require(self.overall, VERDICTS, "verdict")
        robots = tuple(sorted(self.robots, key=lambda item: item.robot_id))
        object.__setattr__(self, "robots", robots)
        object.__setattr__(self, "deciding_robots", tuple(self.deciding_robots))
        object.__setattr__(self, "build_log", dict(self.build_log))
        ids = [robot.robot_id for robot in robots]
        if len(ids) != len(set(ids)):
            raise ValueError("robot results must be unique")

    def robot(self, robot_id: str) -> RobotVerification | None:
        return next((item for item in self.robots if item.robot_id == robot_id), None)

    @property
    def failures(self) -> tuple[Failure, ...]:
        return tuple(failure for robot in self.robots for check in robot.checks for failure in check.failures)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "baseline_commit": self.baseline_commit,
            "migration_branch": self.migration_branch,
            "build_log": dict(self.build_log),
            "overall": self.overall,
            "deciding_robots": list(self.deciding_robots),
            "robots": {robot.robot_id: robot.to_dict() for robot in self.robots},
            "failures": [failure.to_dict() for failure in self.failures],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "VerificationReport":
        robots = data.get("robots", {})
        values = robots.values() if isinstance(robots, Mapping) else robots
        return cls(
            str(data["baseline_commit"]), str(data["migration_branch"]), dict(data.get("build_log", {})),
            data["overall"], tuple(RobotVerification.from_dict(item) for item in values),
            tuple(data.get("deciding_robots", ())), int(data.get("schema_version", 1)),
        )


@dataclass(frozen=True)
class VerifyRequest:
    context: StageContext
    robot_ids: tuple[str, ...] = ()
    record_baseline: bool = False
    import_bag: Path | None = None
    repair_cycle: bool = False
    runtime: RuntimeName = "docker"

    def __post_init__(self) -> None:
        object.__setattr__(self, "robot_ids", tuple(sorted(set(self.robot_ids))))
        if self.runtime not in ("docker", "podman"):
            raise ValueError(f"runtime must be docker or podman, got {self.runtime}")
        if self.import_bag is not None:
            object.__setattr__(self, "import_bag", Path(self.import_bag))


@dataclass(frozen=True)
class VerifyResult(ServiceResult):
    report: VerificationReport | None = None
    artifact_paths: tuple[str, ...] = VERIFICATION_ARTIFACTS

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["artifact_paths"] = list(self.artifact_paths)
        data["report"] = self.report.to_dict() if self.report is not None else None
        return data


__all__ = [
    "CHECKS",
    "CheckName",
    "CheckResult",
    "Criterion",
    "DEPENDENCIES",
    "Failure",
    "MAX_REPAIR_ATTEMPTS",
    "RobotVerification",
    "Unavailable",
    "VERDICTS",
    "VERIFICATION_ARTIFACTS",
    "VERIFICATION_JSON",
    "VERIFICATION_MD",
    "Verdict",
    "VerificationReport",
    "VerifyRequest",
    "VerifyResult",
]
