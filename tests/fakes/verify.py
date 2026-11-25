"""Configurable fakes for the verify ports. None of them needs Docker or ROS."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from doctor_ros.domain.baseline import MessageSample
from doctor_ros.domain.models import RepositorySnapshot
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.process import ProcessResult
from doctor_ros.ports.ros import (
    BaselineObservation,
    BaselinePlan,
    MigratedObservation,
    VerificationPlan,
)


class FakeGit:
    """In-memory Git port with worktree support and a recorded commit log."""

    def __init__(self, root: Path, *, branch: str = "ros2-jazzy", fail: str | None = None):
        self.root = Path(root)
        self.branch = branch
        self.branches = {"main", "ros2-jazzy"}
        self.heads = {"main": "baseline", "ros2-jazzy": "head"}
        self.fail = fail
        self.staged: list[tuple[str, ...]] = []
        self.messages: list[str] = []
        self.worktrees: dict[str, str] = {}
        self.worktree_log: list[tuple[str, str]] = []
        self.dirty: set[str] = set()

    def snapshot(self) -> RepositorySnapshot:
        return RepositorySnapshot(
            self.root, self.branch, frozenset(self.branches), self.heads[self.branch],
            untracked_paths=tuple(sorted(self.dirty)), branch_heads=dict(self.heads),
        )

    def active_branch(self) -> str:
        return self.branch

    def local_branches(self) -> frozenset[str]:
        return frozenset(self.branches)

    def head_commit(self, branch: str | None = None) -> str:
        return self.heads[branch or self.branch]

    def checkout(self, name: str) -> None:
        self.branch = name

    def create_branch(self, name: str, at_commit: str) -> None:
        raise AssertionError("verify must not create branches")

    def stage(self, paths: Sequence[str]) -> None:
        self.staged.append(tuple(paths))

    def commit(self, message: str) -> str:
        if self.fail == "commit":
            raise RuntimeError("commit failed")
        self.messages.append(message)
        self.dirty.clear()
        return f"commit-{len(self.messages)}"

    def unstage(self, paths: Sequence[str]) -> None:
        return None

    def restore(self, snapshot) -> None:
        raise AssertionError("verify must not restore or discard work")

    def is_clean(self) -> bool:
        return not self.dirty

    def dirty_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self.dirty))

    def add_worktree(self, path: Path | str, commit: str) -> None:
        if self.fail == "worktree":
            raise RuntimeError("worktree add failed")
        Path(path).mkdir(parents=True, exist_ok=True)
        self.worktrees[str(path)] = commit
        self.worktree_log.append(("add", str(path)))

    def remove_worktree(self, path: Path | str) -> None:
        self.worktrees.pop(str(path), None)
        self.worktree_log.append(("remove", str(path)))


class FakeBaselineRecorder:
    def __init__(self, observation: BaselineObservation | Callable[[BaselinePlan], BaselineObservation]):
        self.observation = observation
        self.plans: list[BaselinePlan] = []

    def record(self, plan: BaselinePlan) -> BaselineObservation:
        self.plans.append(plan)
        if callable(self.observation):
            return self.observation(plan)
        return self.observation


class FakeMigratedRunner:
    def __init__(self, observation: MigratedObservation | Callable[[VerificationPlan], MigratedObservation]):
        self.observation = observation
        self.plans: list[VerificationPlan] = []

    def run(self, plan: VerificationPlan) -> MigratedObservation:
        self.plans.append(plan)
        if callable(self.observation):
            return self.observation(plan)
        return self.observation


class FakeBagConverter:
    def __init__(self, result: Unavailable | None = None):
        self.result = result
        self.calls: list[tuple[Path, Path]] = []

    def to_ros2(self, ros1_bag: Path, out_dir: Path):
        self.calls.append((Path(ros1_bag), Path(out_dir)))
        if self.result is not None:
            return self.result
        target = Path(out_dir) / "converted"
        target.mkdir(parents=True, exist_ok=True)
        (target / "source.txt").write_text(str(ros1_bag), encoding="utf-8")
        return target


class FakeBagReader:
    """Return samples by bag file/directory name: ``{"baseline.bag": {...}, "output": {...}}``."""

    def __init__(self, samples: Mapping[str, Mapping[str, Sequence[MessageSample]]] | None = None,
                 unavailable: Unavailable | None = None):
        self.samples = dict(samples or {})
        self.unavailable = unavailable
        self.calls: list[tuple[Path, tuple[str, ...]]] = []

    def read(self, bag: Path, topics: Sequence[str]):
        self.calls.append((Path(bag), tuple(topics)))
        if self.unavailable is not None:
            return self.unavailable
        data = self.samples.get(Path(bag).name, {})
        return {topic: tuple(data.get(topic, ())) for topic in topics if topic in data}


class RecordingSession:
    def __init__(self, runtime: "RecordingRuntime"):
        self.runtime = runtime

    def exec(self, command: str, *, detach: bool = False, timeout: float | None = None) -> ProcessResult:
        self.runtime.commands.append(command)
        if detach:
            self.runtime.detached.append(command)
        if self.runtime.on_exec is not None:
            hooked = self.runtime.on_exec(command)
            if hooked is not None:
                return hooked
        result = self.runtime.results.get(command)
        for prefix, value in self.runtime.prefix_results.items():
            if prefix in command:
                result = value
                break
        return result or ProcessResult(self.runtime.name, ("exec", command), 0)


class RecordingRuntime:
    """ContainerRuntime fake that records sessions, images and commands."""

    def __init__(self, name: str = "docker", *, image_present: bool = True, start_error: str | None = None):
        self.name = name
        self.present = image_present
        self.start_error = start_error
        self.sessions: list[dict[str, Any]] = []
        self.commands: list[str] = []
        self.image_builds: list[tuple[Path, str]] = []
        self.results: dict[str, ProcessResult] = {}
        self.prefix_results: dict[str, ProcessResult] = {}
        self.detached: list[str] = []
        self.on_exec: Callable[[str], ProcessResult | None] | None = None
        self.removed = 0

    def image_present(self, image: str) -> ProcessResult:
        return ProcessResult(self.name, ("image", "inspect", image), 0 if self.present else 1)

    def pull_or_verify(self, image: str) -> ProcessResult:
        return self.image_present(image)

    def build_image(self, dockerfile: Path, image: str) -> ProcessResult:
        self.image_builds.append((Path(dockerfile), image))
        return ProcessResult(self.name, ("build", image), 0)

    @contextmanager
    def start_session(self, image: str, mounts, env):
        if self.start_error:
            raise RuntimeError(self.start_error)
        self.sessions.append({"image": image, "mounts": list(mounts), "env": dict(env)})
        try:
            yield RecordingSession(self)
        finally:
            self.removed += 1
