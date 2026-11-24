"""Opt-in real-container verify tests: ``uv run pytest -m ros_containers``.

These start real Noetic and jazzy-sim containers with Docker or Podman and
are deselected from the default suite by the ``addopts`` in pyproject.toml.
They build the images on first use, which takes a long time.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from doctor_ros.domain.models import SetupState, StageContext
from doctor_ros.domain.verification import VerifyRequest
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.baseline import default_runtime
from doctor_ros.services.verify import VerifyService

pytestmark = pytest.mark.ros_containers

FIXTURE = Path(__file__).parent / "fixtures" / "verify"
RUNTIME = next((name for name in ("docker", "podman") if shutil.which(name)), None)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if RUNTIME is None:
        pytest.skip("Docker or Podman is required for real-container verify tests")
    root = tmp_path / "repo"
    shutil.copytree(FIXTURE / "ros1" / "battery_monitor", root)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "ROS 1 baseline")
    _git(root, "branch", "-M", "main")
    baseline = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-qb", "ros2-jazzy")
    for item in list(root.iterdir()):
        if item.name != ".git":
            shutil.rmtree(item) if item.is_dir() else item.unlink()
    shutil.copytree(FIXTURE / "battery_monitor", root, dirs_exist_ok=True)
    migration = root / "migration"
    shutil.copytree(FIXTURE / "migration", migration)
    for recorded in ("baseline.yaml", "graph.json", "navigation.json"):
        (migration / "baseline/robot_1" / recorded).unlink()
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "migrated")
    state = root / ".git/doctor-ros/state.yaml"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(SetupState(1, "main", "ros2-jazzy", baseline, True, True).to_yaml(), encoding="utf-8")
    return root


def _verify(root: Path, *, record: bool):
    context = StageContext(root, "main", "ros2-jazzy", _git(root, "rev-parse", "main"))
    service = VerifyService(GitRepositoryAdapter(root), runtime_factory=default_runtime)
    return service.verify(VerifyRequest(context, record_baseline=record, runtime=RUNTIME))


def _inject_and_commit(root: Path, relative: str, old: str, new: str) -> None:
    path = root / relative
    path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    _git(root, "commit", "-qam", f"fault in {relative}")


def test_real_baseline_and_verify_of_the_fixture(repo):
    result = _verify(repo, record=True)
    robot = result.report.robot("robot_1")
    verdicts = {check.check: check.verdict for check in robot.checks}
    assert verdicts["graph"] == "PASS", robot.check("graph").failures
    assert verdicts["qos"] == "PASS", robot.check("qos").failures
    assert verdicts["replay"] == "PASS", robot.check("replay").failures
    # The fixture world has no navigation stack configuration, so the
    # scenario may be UNRESOLVED; it must never be a silent PASS without goals.
    assert verdicts["scenario"] in ("PASS", "UNRESOLVED")
    assert _git(repo, "status", "--porcelain") == ""


def test_real_inverted_threshold_fails_replay(repo):
    _verify(repo, record=True)
    _inject_and_commit(repo, "battery_monitor/monitor.py",
                       "message.data < LOW_BATTERY_THRESHOLD", "message.data > LOW_BATTERY_THRESHOLD")
    assert _verify(repo, record=False).report.robot("robot_1").check("replay").verdict == "FAIL"


def test_real_wrong_qos_fails_qos(repo):
    _verify(repo, record=True)
    _inject_and_commit(repo, "battery_monitor/monitor.py",
                       "qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE",
                       "qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT")
    assert _verify(repo, record=False).report.robot("robot_1").check("qos").verdict == "FAIL"


def test_real_wrong_waypoint_fails_scenario(repo):
    baseline = _verify(repo, record=True).report.robot("robot_1").check("scenario")
    if baseline.verdict != "PASS":
        pytest.skip("the baseline scenario is UNRESOLVED on this host: " + baseline.failures[0].observed)
    _inject_and_commit(repo, "config/waypoints.yaml", "lab: {x: 2.0, y: 0.0}", "lab: {x: 6.0, y: 0.0}")
    assert _verify(repo, record=False).report.robot("robot_1").check("scenario").verdict == "FAIL"
