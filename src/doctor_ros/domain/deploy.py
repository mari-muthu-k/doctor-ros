"""Side-effect-free deploy, demo and report models.

Deploy writes on-site rollout files under ``migration/deploy/`` only: bridge
mappings for robots that still run ROS 1, DDS and QoS settings, the
one-robot-at-a-time rollout plan and the demo compose project. A single robot
is a fleet of one and uses the same models.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping

from .models import ServiceResult, StageContext

DeployTarget = Literal["site", "aws"]
DEPLOY_TARGETS: tuple[str, ...] = ("site", "aws")

DEPLOY_ROOT = "migration/deploy"
SETTINGS_PATH = f"{DEPLOY_ROOT}/deploy-settings.yaml"
STATUS_PATH = f"{DEPLOY_ROOT}/deploy.json"
ROLLOUT_PATH = f"{DEPLOY_ROOT}/rollout.md"
FLEET_ENV_PATH = f"{DEPLOY_ROOT}/dds/fleet.env"
BRIDGE_DIR = f"{DEPLOY_ROOT}/bridge"
QOS_DIR = f"{DEPLOY_ROOT}/qos"
DEMO_DIR = f"{DEPLOY_ROOT}/demo"
DEPLOY_ARTIFACTS = (SETTINGS_PATH, STATUS_PATH)
# Files a failed deploy keeps; every other file under migration/deploy/ is removed.
KEPT_ON_FAILURE = frozenset({SETTINGS_PATH, STATUS_PATH})

REPORT_PATH = "migration/report.html"

ROS1_STACK = "ros1_move_base"
ROS2_STACK = "ros2_nav2"
VERDICT_MISSING = "missing"
GATE_VERDICTS = ("PASS", "PARTIAL", "FAIL", "UNRESOLVED", VERDICT_MISSING)
ELIGIBLE_VERDICTS = frozenset({"PASS", "PARTIAL"})
DIRECTIONS = ("1_to_2", "2_to_1")
RELIABILITIES = ("reliable", "best_effort")
DURABILITIES = ("volatile", "transient_local")
HISTORIES = ("keep_last", "keep_all")


def _require(value: str, allowed: tuple[str, ...], name: str) -> None:
    if value not in allowed:
        raise ValueError(f"unsupported {name}: {value!r}")


@dataclass(frozen=True)
class DeployRequest:
    # ``None`` only for target ``aws``, which is rejected before any state is read.
    context: StageContext | None
    target: DeployTarget = "site"

    def __post_init__(self) -> None:
        _require(self.target, DEPLOY_TARGETS, "deploy target")
        if self.context is None and self.target != "aws":
            raise ValueError("a site deploy needs the recorded stage context")


@dataclass(frozen=True)
class RobotGate:
    """Whether one robot may get a rollout step, and why."""

    robot_id: str
    verdict: str
    stack: str
    eligible: bool
    reason: str | None = None
    watch: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require(self.verdict, GATE_VERDICTS, "gate verdict")
        object.__setattr__(self, "watch", tuple(self.watch))

    @property
    def pending(self) -> bool:
        return self.stack != ROS2_STACK

    def to_dict(self) -> dict[str, Any]:
        return {
            "robot_id": self.robot_id,
            "verdict": self.verdict,
            "stack": self.stack,
            "eligible": self.eligible,
            "reason": self.reason,
            "watch": list(self.watch),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RobotGate":
        return cls(str(data["robot_id"]), str(data["verdict"]), str(data["stack"]), bool(data["eligible"]),
                   data.get("reason"), tuple(data.get("watch", ())))


@dataclass(frozen=True)
class QosChoice:
    """One topic's QoS, in the lowercase spelling used by ROS 2 parameter files."""

    reliability: str
    durability: str
    history: str
    depth: int
    source: str

    def __post_init__(self) -> None:
        _require(self.reliability, RELIABILITIES, "reliability")
        _require(self.durability, DURABILITIES, "durability")
        _require(self.history, HISTORIES, "history")
        if int(self.depth) < 1:
            raise ValueError("QoS depth must be positive")
        object.__setattr__(self, "depth", int(self.depth))

    def policies(self) -> dict[str, Any]:
        return {"reliability": self.reliability, "durability": self.durability,
                "history": self.history, "depth": self.depth}

    def to_dict(self) -> dict[str, Any]:
        return {**self.policies(), "source": self.source}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "QosChoice":
        return cls(str(data["reliability"]), str(data["durability"]), str(data["history"]),
                   int(data["depth"]), str(data["source"]))


@dataclass(frozen=True)
class BridgeEntry:
    """One topic bridged for a robot that still runs ROS 1."""

    topic: str
    ros1_type: str
    ros2_type: str
    direction: str
    qos: QosChoice
    origin: str
    renamed_to: str | None = None

    def __post_init__(self) -> None:
        _require(self.direction, DIRECTIONS, "bridge direction")

    @property
    def queue_size(self) -> int:
        return self.qos.depth

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "ros1_type": self.ros1_type,
            "ros2_type": self.ros2_type,
            "direction": self.direction,
            "queue_size": self.queue_size,
            "qos": self.qos.to_dict(),
            "origin": self.origin,
            "renamed_to": self.renamed_to,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BridgeEntry":
        return cls(str(data["topic"]), str(data["ros1_type"]), str(data["ros2_type"]), str(data["direction"]),
                   QosChoice.from_dict(data["qos"]), str(data["origin"]), data.get("renamed_to"))


@dataclass(frozen=True)
class UnsupportedEntry:
    """A mapping deploy cannot express; it is listed, never approximated."""

    robot_id: str
    name: str
    kind: str
    reason: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"robot_id": self.robot_id, "name": self.name, "kind": self.kind,
                "reason": self.reason, "detail": self.detail}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "UnsupportedEntry":
        return cls(str(data["robot_id"]), str(data["name"]), str(data["kind"]), str(data["reason"]),
                   str(data.get("detail", "")))


@dataclass(frozen=True)
class RolloutStep:
    """One step of the plan; it switches exactly one robot from ROS 1 to ROS 2."""

    index: int
    robot_id: str
    verdict: str
    preconditions: tuple[str, ...]
    switch: tuple[str, ...]
    health_checks: tuple[str, ...]
    rollback_trigger: str
    rollback: tuple[str, ...]
    fleet: Mapping[str, str]
    watch: tuple[str, ...] = ()
    after_success: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.index < 1:
            raise ValueError("rollout steps are numbered from one")
        for name in ("preconditions", "switch", "health_checks", "rollback", "watch", "after_success"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        object.__setattr__(self, "fleet", dict(sorted(self.fleet.items())))

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "robot_id": self.robot_id,
            "verdict": self.verdict,
            "preconditions": list(self.preconditions),
            "switch": list(self.switch),
            "health_checks": list(self.health_checks),
            "rollback_trigger": self.rollback_trigger,
            "rollback": list(self.rollback),
            "fleet": dict(self.fleet),
            "watch": list(self.watch),
            "after_success": list(self.after_success),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RolloutStep":
        return cls(
            int(data["index"]), str(data["robot_id"]), str(data["verdict"]),
            tuple(data.get("preconditions", ())), tuple(data.get("switch", ())),
            tuple(data.get("health_checks", ())), str(data.get("rollback_trigger", "")),
            tuple(data.get("rollback", ())), dict(data.get("fleet", {})),
            tuple(data.get("watch", ())), tuple(data.get("after_success", ())),
        )


@dataclass(frozen=True)
class DemoPhase:
    """One phase of the simulated fleet demo: every robot's stack and the active compose profiles."""

    index: int
    switched_robot: str | None
    stacks: Mapping[str, str]
    profiles: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "stacks", dict(sorted(self.stacks.items())))
        object.__setattr__(self, "profiles", tuple(sorted(self.profiles)))

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "switched_robot": self.switched_robot,
                "stacks": dict(self.stacks), "profiles": list(self.profiles)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DemoPhase":
        return cls(int(data["index"]), data.get("switched_robot"), dict(data.get("stacks", {})),
                   tuple(data.get("profiles", ())))


@dataclass(frozen=True)
class DeployResult(ServiceResult):
    target: str = "site"
    gates: tuple[RobotGate, ...] = ()
    rollout: tuple[RolloutStep, ...] = ()
    generated: tuple[str, ...] = ()
    unsupported: tuple[UnsupportedEntry, ...] = ()
    artifact_paths: tuple[str, ...] = DEPLOY_ARTIFACTS
    report_path: str | None = None


__all__ = [
    "BRIDGE_DIR",
    "BridgeEntry",
    "DEMO_DIR",
    "DEPLOY_ARTIFACTS",
    "DEPLOY_ROOT",
    "DEPLOY_TARGETS",
    "DIRECTIONS",
    "DemoPhase",
    "DeployRequest",
    "DeployResult",
    "DeployTarget",
    "ELIGIBLE_VERDICTS",
    "FLEET_ENV_PATH",
    "GATE_VERDICTS",
    "KEPT_ON_FAILURE",
    "QOS_DIR",
    "QosChoice",
    "REPORT_PATH",
    "ROLLOUT_PATH",
    "ROS1_STACK",
    "ROS2_STACK",
    "RobotGate",
    "RolloutStep",
    "SETTINGS_PATH",
    "STATUS_PATH",
    "UnsupportedEntry",
    "VERDICT_MISSING",
]
