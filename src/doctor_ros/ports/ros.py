"""ROS ports: every container, simulator, rosbags and ROS graph call sits behind these.

Real adapters live in :mod:`doctor_ros.ports.ros_containers` and
:mod:`doctor_ros.ports.bags`; tests replace them with fakes. Each observed
part is either a value or an :class:`Unavailable` record, never a guess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Protocol, Sequence, TypeVar, Union

from doctor_ros.data.vendored_sources import VendoredPackage
from doctor_ros.domain.baseline import GoalOutcome, InputsSpec, MessageSample, RosGraph, ScenarioSpec
from doctor_ros.domain.models import WorkspaceLayout
from doctor_ros.domain.verification import Unavailable

T = TypeVar("T")
Observed = Union[T, Unavailable]


@dataclass(frozen=True)
class BaselinePlan:
    """What to record for one robot from the temporary baseline worktree."""

    robot_id: str
    worktree: Path
    output_dir: Path
    image: str
    namespace: str | None = None
    launch: str | None = None
    inputs: InputsSpec | None = None
    imported_bag: Path | None = None
    record_topics: tuple[str, ...] = ()
    odometry_topic: str | None = None
    layout: WorkspaceLayout | None = None
    launch_args: Mapping[str, str] = field(default_factory=dict)
    vendored: tuple[VendoredPackage, ...] = ()   # packages cloned from their ROS 1 source
    expected_nodes: tuple[str, ...] = ()         # ROS 1 nodes to wait for before the graph is taken


@dataclass(frozen=True)
class BaselineObservation:
    graph: Observed[RosGraph]
    bag: Observed[Path] | None = None
    navigation: Observed[tuple[GoalOutcome, ...]] | None = None
    loaded_assets: tuple[str, ...] = ()
    log_text: str = ""


@dataclass(frozen=True)
class VerificationPlan:
    """What to run for one robot against the migrated workspace."""

    robot_id: str
    workspace: Path
    output_dir: Path
    image: str
    input_bag: Path | None = None
    namespace: str | None = None
    launch: str | None = None
    input_topics: tuple[str, ...] = ()
    output_topics: tuple[str, ...] = ()
    scenario: ScenarioSpec | None = None
    odometry_topic: str | None = None
    layout: WorkspaceLayout | None = None
    launch_args: Mapping[str, str] = field(default_factory=dict)
    vendored: tuple[VendoredPackage, ...] = ()   # packages cloned and overlaid like build does
    expected_nodes: tuple[str, ...] = ()         # ROS 2 nodes to wait for before the graph is taken


@dataclass(frozen=True)
class MigratedObservation:
    graph: Observed[RosGraph]
    output_bag: Observed[Path]
    navigation: Observed[tuple[GoalOutcome, ...]]
    loaded_assets: tuple[str, ...] = ()
    log_text: str = ""
    operations: tuple[Mapping[str, object], ...] = field(default_factory=tuple)


class BaselineRecorder(Protocol):
    """Records ROS 1 behavior in the Noetic container with Gazebo Classic."""

    def record(self, plan: BaselinePlan) -> BaselineObservation: ...


class MigratedRunner(Protocol):
    """Builds, launches, probes, replays and runs the scenario in the jazzy-sim container."""

    def run(self, plan: VerificationPlan) -> MigratedObservation: ...


class BagConverter(Protocol):
    def to_ros2(self, ros1_bag: Path, out_dir: Path) -> Observed[Path]: ...


class BagReader(Protocol):
    def read(self, bag: Path, topics: Sequence[str]) -> Observed[Mapping[str, tuple[MessageSample, ...]]]: ...


def is_unavailable(value: object) -> bool:
    return isinstance(value, Unavailable)


__all__ = [
    "BagConverter",
    "BagReader",
    "BaselineObservation",
    "BaselinePlan",
    "BaselineRecorder",
    "MigratedObservation",
    "MigratedRunner",
    "Observed",
    "Unavailable",
    "VerificationPlan",
    "is_unavailable",
]
