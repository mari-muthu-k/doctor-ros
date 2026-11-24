"""Task 10.1: BaselineService with fakes and a real temporary Git repository."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from doctor_ros.domain.baseline import EndpointInfo, GoalOutcome, RosGraph, TopicsSpec
from doctor_ros.domain.models import InterfaceEndpoint, RobotInterface, SourceLocation, StageContext
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.ports.ros import BaselineObservation
from doctor_ros.services.baseline import BaselineService, baseline_dir, fleet_interface_from_dict
from fakes.verify import FakeBaselineRecorder, FakeGit, RecordingRuntime

INPUTS = """topics:
  - {name: /battery, type: sensor_msgs/BatteryState, messages: [{percentage: 0.5}]}
scenario:
  classic_world: worlds/clinic.world
  goals: [{id: lab, x: 1, y: 2}]
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True).stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    (root / "package.xml").write_text("<package><name>fleet_bot</name></package>\n", encoding="utf-8")
    (root / "launch").mkdir()
    (root / "launch/fleet.launch").write_text("<launch/>\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "ros1")
    _git(root, "branch", "-M", "main")
    baseline = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-qb", "ros2-jazzy")
    (root / "launch/fleet.launch").write_text("<launch><!-- ros2 --></launch>\n", encoding="utf-8")
    _git(root, "commit", "-qam", "migrated")
    return root, baseline


def _robot() -> RobotInterface:
    location = SourceLocation("node.py", 1, 1)
    return RobotInterface("robot_1", endpoints=(
        InterfaceEndpoint("topic", "battery", "sensor_msgs/BatteryState", {"queue_size": "5"}, "robot_1", "robot", location),
        InterfaceEndpoint("topic", "low_battery", "std_msgs/Bool", {"queue_size": "1", "latch": "True"}, "robot_1", "robot", location),
    ))


GRAPH = RosGraph(
    frozenset({"/battery_monitor", "/rosout"}),
    {"/battery": "sensor_msgs/BatteryState", "/low_battery": "std_msgs/Bool"},
    {"/low_battery": (EndpointInfo("/battery_monitor"),)},
    {"/battery": (EndpointInfo("/battery_monitor"),)},
)
ANALYSIS = {"inventory": [{"category": "launch", "path": "launch/fleet.launch"}]}


def _recorded(plan):
    plan.output_dir.mkdir(parents=True, exist_ok=True)
    bag = plan.output_dir / "baseline.bag"
    bag.write_bytes(b"recorded bag")
    return BaselineObservation(GRAPH, bag, (GoalOutcome("lab", 1, True, 5.0, 2.0),), log_text="ok\n")


def _service(root: Path, observation, **kwargs) -> tuple[BaselineService, FakeBaselineRecorder]:
    recorder = FakeBaselineRecorder(observation)
    git = kwargs.pop("git", None) or GitRepositoryAdapter(root)
    return BaselineService(git, FileSystemAdapter(root), recorder=recorder,
                           container_runtime=RecordingRuntime(), **kwargs), recorder


def _raise(plan):
    raise RuntimeError("recorder crashed")


def _unavailable(plan):
    missing = Unavailable("gazebo", "no gzserver")
    return BaselineObservation(GRAPH, missing, missing)


def _outside_migration(snapshot):
    return {path: digest for path, digest in snapshot.tracked_file_hashes.items() if not path.startswith("migration/")}


# Feature: verify, Property 12: worktree isolation
@pytest.mark.parametrize("outcome", (_recorded, _unavailable, _raise))
def test_property_worktree_isolation(tmp_path, outcome):
    root, baseline = _repo(tmp_path)
    adapter = GitRepositoryAdapter(root)
    before = adapter.snapshot()
    service, recorder = _service(root, outcome)
    result = service.record(StageContext(root, "main", "ros2-jazzy", baseline), _robot(), analysis=ANALYSIS)
    after = adapter.snapshot()
    assert after.active_branch == before.active_branch == "ros2-jazzy"
    assert after.branch_heads == before.branch_heads
    assert _outside_migration(after) == _outside_migration(before)
    assert not after.staged_paths and not after.unstaged_paths
    assert all(path.startswith("migration/baseline/robot_1/") for path in after.untracked_paths)
    assert len(_git(root, "worktree", "list").splitlines()) == 1
    assert recorder.plans and not recorder.plans[0].worktree.exists()
    # The recorder saw the baseline commit, not the migrated working tree.
    assert result.manifest.baseline_commit == baseline


def test_recorder_sees_baseline_commit_content(tmp_path):
    root, baseline = _repo(tmp_path)
    seen = {}

    def observe(plan):
        seen["launch"] = (plan.worktree / "launch/fleet.launch").read_text(encoding="utf-8")
        seen["layout"] = plan.layout
        return _recorded(plan)

    service, _ = _service(root, observe)
    service.record(StageContext(root, "main", "ros2-jazzy", baseline), _robot(), analysis=ANALYSIS)
    assert seen["launch"] == "<launch/>\n"
    assert seen["layout"].kind == "single_package"


def test_scripted_inputs_write_all_baseline_artifacts(tmp_path):
    root, baseline = _repo(tmp_path)
    (root / baseline_dir("robot_1")).mkdir(parents=True)
    (root / baseline_dir("robot_1") / "inputs.yaml").write_text(INPUTS, encoding="utf-8")
    service, recorder = _service(root, _recorded)
    result = service.record(StageContext(root, "main", "ros2-jazzy", baseline), _robot(), analysis=ANALYSIS)
    directory = root / "migration/baseline/robot_1"
    assert (directory / "baseline.bag").read_bytes() == b"recorded bag"
    assert result.manifest.source == "scripted"
    assert result.manifest.bag == "migration/baseline/robot_1/baseline.bag"
    assert RosGraph.from_dict(json.loads((directory / "graph.json").read_text())) == GRAPH
    assert (directory / "navigation.json").is_file()
    topics = TopicsSpec.from_yaml((directory / "topics.yaml").read_text(encoding="utf-8"))
    assert {m.ros1_name: m.direction for m in topics.topics} == {"/battery": "input", "/low_battery": "output"}
    assert topics.launch_ros1 == "launch/fleet.launch"
    assert recorder.plans[0].inputs is not None and recorder.plans[0].inputs.topics[0].name == "/battery"
    assert recorder.plans[0].record_topics == ("/battery", "/low_battery")
    assert set(result.artifacts) >= {
        "migration/baseline/robot_1/baseline.bag", "migration/baseline/robot_1/topics.yaml",
        "migration/baseline/robot_1/baseline.yaml", "migration/baseline/robot_1/graph.json",
    }


def test_imported_bag_is_copied(tmp_path):
    root, baseline = _repo(tmp_path)
    imported = tmp_path / "user.bag"
    imported.write_bytes(b"user bag")
    service, recorder = _service(root, lambda plan: BaselineObservation(GRAPH, None, Unavailable("baseline", "no goals")))
    result = service.record(StageContext(root, "main", "ros2-jazzy", baseline), _robot(), import_bag=imported,
                            analysis=ANALYSIS)
    assert result.manifest.source == "imported"
    assert (root / "migration/baseline/robot_1/baseline.bag").read_bytes() == b"user bag"
    assert recorder.plans[0].imported_bag == imported
    assert result.manifest.navigation is None


def test_no_inputs_and_no_bag_records_source_none(tmp_path):
    root, baseline = _repo(tmp_path)
    service, _ = _service(root, lambda plan: BaselineObservation(GRAPH, None, Unavailable("baseline", "no goals")))
    result = service.record(StageContext(root, "main", "ros2-jazzy", baseline), _robot(), analysis=ANALYSIS)
    assert result.manifest.source == "none"
    assert result.manifest.bag is None
    assert result.manifest.graph == "migration/baseline/robot_1/graph.json"
    assert any(d.code == "inputs_missing" for d in result.diagnostics)
    assert (root / "migration/baseline/robot_1/topics.yaml").is_file()


def test_rerecording_preserves_topics_yaml_edits(tmp_path):
    root, baseline = _repo(tmp_path)
    context = StageContext(root, "main", "ros2-jazzy", baseline)
    service, _ = _service(root, _recorded)
    service.record(context, _robot(), analysis=ANALYSIS)
    path = root / "migration/baseline/robot_1/topics.yaml"
    spec = TopicsSpec.from_yaml(path.read_text(encoding="utf-8"))
    edited = spec.to_dict()
    edited["topics"][1]["ros2_name"] = "/battery_low"
    edited["topics"][1]["field_map"] = {"data": "data"}
    edited["tolerances"]["count_abs"] = 2
    path.write_text(TopicsSpec.from_dict(edited).to_yaml(), encoding="utf-8")
    service.record(context, _robot(), analysis=ANALYSIS)
    again = TopicsSpec.from_yaml(path.read_text(encoding="utf-8"))
    low = next(m for m in again.topics if m.ros1_name == "/low_battery")
    assert low.ros2_name == "/battery_low"
    assert low.field_map == {"data": "data"}
    assert again.tolerances.count_abs == 2


def test_worktree_failure_leaves_the_repository_unchanged(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git = FakeGit(root, fail="worktree")
    service, recorder = _service(root, _recorded, git=git)
    result = service.record(StageContext(root, "main", "ros2-jazzy", "baseline"), _robot())
    assert any(d.code == "worktree_failed" for d in result.diagnostics)
    assert not recorder.plans
    assert not git.worktrees and not git.messages and not git.staged
    assert any(item.dependency == "baseline" for item in result.unavailable)


def test_image_failure_skips_the_recorder(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()

    class Broken(RecordingRuntime):
        def build_image(self, dockerfile, image):
            from doctor_ros.ports.process import ProcessResult
            return ProcessResult(self.name, ("build",), 1, stderr="no network")

    recorder = FakeBaselineRecorder(_recorded)
    service = BaselineService(FakeGit(root), FileSystemAdapter(root), recorder=recorder,
                              container_runtime=Broken(image_present=False))
    result = service.record(StageContext(root, "main", "ros2-jazzy", "baseline"), _robot())
    assert not recorder.plans
    assert any(item.dependency == "image" for item in result.unavailable)


def test_robot_id_and_fleet_interface_helpers():
    with pytest.raises(ValueError):
        baseline_dir("../evil")
    fleet = fleet_interface_from_dict({"topology": "shared_ros_master", "robots": [_robot().to_dict()]})
    assert fleet.robots[0] == _robot()
