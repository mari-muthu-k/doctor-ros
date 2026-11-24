"""Task 6.1: container sessions, Git worktrees, ROS port protocols and fakes."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import pytest

from doctor_ros.domain.baseline import RosGraph
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.containers import DockerRuntime, Mount, PodmanRuntime
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.ports.process import ProcessResult
from doctor_ros.ports.ros import (
    BagConverter,
    BagReader,
    BaselineObservation,
    BaselinePlan,
    BaselineRecorder,
    MigratedObservation,
    MigratedRunner,
    VerificationPlan,
    is_unavailable,
)
from fakes.verify import (
    FakeBagConverter,
    FakeBagReader,
    FakeBaselineRecorder,
    FakeGit,
    FakeMigratedRunner,
    RecordingRuntime,
)


class Runner:
    def __init__(self, *, start_exit=0, start_stdout="abc123\n"):
        self.calls: list[tuple[str, ...]] = []
        self.start_exit = start_exit
        self.start_stdout = start_stdout

    def run(self, argv, *, cwd=None, env=None, timeout=None):
        argv = tuple(argv)
        self.calls.append(argv)
        if argv[1] == "run":
            return ProcessResult(argv[0], argv[1:], self.start_exit, stdout=self.start_stdout, stderr="no daemon")
        return ProcessResult(argv[0], argv[1:], 0)


@pytest.mark.parametrize("runtime_class", (DockerRuntime, PodmanRuntime))
def test_session_start_exec_and_removal(runtime_class, tmp_path):
    runner = Runner()
    runtime = runtime_class(runner)
    host = tmp_path / "work space"
    mounts = (Mount(str(host), "/ws/src", "bind", readonly=True), Mount("doctor-ros-x-install", "/ws/install", "volume"))
    with runtime.start_session("img:1", mounts, {"B": "2", "A": "1"}) as session:
        session.exec("ros2 node list")
        session.exec("ros2 launch pkg x.launch.xml", detach=True)
    name = runtime.name
    start = runner.calls[0]
    assert start[:6] == (name, "run", "--detach", "--rm", "--workdir", "/ws")
    assert f"type=bind,src={host},dst=/ws/src,readonly" in start
    assert "type=volume,src=doctor-ros-x-install,dst=/ws/install" in start
    assert start.index("A=1") < start.index("B=2")
    assert start[-3:] == ("img:1", "sleep", "infinity")
    assert runner.calls[1] == (name, "exec", "abc123", "bash", "-lc", "ros2 node list")
    assert runner.calls[2] == (name, "exec", "--detach", "abc123", "bash", "-lc", "ros2 launch pkg x.launch.xml")
    assert runner.calls[-1] == (name, "rm", "--force", "abc123")
    # The host path never appears inside an in-container command string.
    assert all(str(host) not in call[-1] for call in runner.calls[1:3])


def test_session_is_removed_when_the_body_raises():
    runner = Runner()
    with pytest.raises(ValueError):
        with DockerRuntime(runner).start_session("img", (), {}):
            raise ValueError("boom")
    assert runner.calls[-1] == ("docker", "rm", "--force", "abc123")


def test_session_start_failure_raises():
    runner = Runner(start_exit=125, start_stdout="")
    with pytest.raises(RuntimeError, match="no daemon"):
        with DockerRuntime(runner).start_session("img", (), {}):
            pass
    assert all(call[1] != "rm" for call in runner.calls)


def test_mount_validation():
    with pytest.raises(ValueError):
        Mount("x", "relative")
    with pytest.raises(ValueError):
        Mount("a,b", "/x")
    assert Mount("v", "/x", "volume").argument() == "type=volume,src=v,dst=/x"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True).stdout.strip()


def test_real_git_worktree_leaves_the_working_tree_untouched(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    (root / "node.py").write_text("v1\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "v1")
    _git(root, "branch", "-M", "main")
    baseline = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-qb", "ros2-jazzy")
    (root / "node.py").write_text("v2\n", encoding="utf-8")
    _git(root, "commit", "-qam", "v2")

    adapter = GitRepositoryAdapter(root)
    before = adapter.snapshot()
    worktree = Path(tempfile.mkdtemp(prefix="doctor-ros-test-")) / "baseline"
    adapter.add_worktree(worktree, baseline)
    try:
        assert (worktree / "node.py").read_text(encoding="utf-8") == "v1\n"
        assert (root / "node.py").read_text(encoding="utf-8") == "v2\n"
        assert adapter.active_branch() == "ros2-jazzy"
    finally:
        adapter.remove_worktree(worktree)
    after = adapter.snapshot()
    assert after == before
    assert not worktree.exists()
    assert str(worktree.resolve()).replace("\\", "/") not in _git(root, "worktree", "list").replace("\\", "/")


def test_fakes_satisfy_the_port_protocols(tmp_path):
    graph = RosGraph(frozenset({"/a"}))
    recorder: BaselineRecorder = FakeBaselineRecorder(BaselineObservation(graph))
    runner: MigratedRunner = FakeMigratedRunner(
        MigratedObservation(graph, Unavailable("bag", "none"), Unavailable("gazebo", "missing"))
    )
    converter: BagConverter = FakeBagConverter()
    reader: BagReader = FakeBagReader({"output": {"/x": ()}})
    assert recorder.record(BaselinePlan("r1", tmp_path, tmp_path, "img")).graph == graph
    observation = runner.run(VerificationPlan("r1", tmp_path, tmp_path, "img"))
    assert is_unavailable(observation.navigation) and not is_unavailable(observation.graph)
    converted = converter.to_ros2(tmp_path / "baseline.bag", tmp_path / "out")
    assert Path(converted).is_dir()
    assert reader.read(tmp_path / "output", ["/x", "/y"]) == {"/x": ()}
    git = FakeGit(tmp_path)
    git.add_worktree(tmp_path / "wt", "baseline")
    git.remove_worktree(tmp_path / "wt")
    assert git.worktree_log == [("add", str(tmp_path / "wt")), ("remove", str(tmp_path / "wt"))]
    runtime = RecordingRuntime()
    with runtime.start_session("img", (), {}) as session:
        assert session.exec("true").succeeded
    assert runtime.removed == 1
