"""Task 8.1: the Noetic baseline recorder adapter, tested with a recording runtime."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doctor_ros.domain.baseline import InputsSpec, RosGraph
from doctor_ros.domain.models import WorkspaceLayout
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.containers import ContainerStartError
from doctor_ros.ports.process import ProcessResult
from doctor_ros.ports.ros import BaselinePlan
from doctor_ros.ports.ros_containers import NoeticBaselineRecorder
from fakes.verify import RecordingRuntime

INPUTS = """
topics:
  - name: battery
    type: sensor_msgs/BatteryState
    rate_hz: 5
    messages: [{percentage: 0.5}, {percentage: 0.1}]
scenario:
  classic_world: worlds/clinic.world
  harmonic_world: worlds/clinic.sdf
  robot_model: urdf/robot.urdf.xacro
  spawn: {x: 1.0, y: 2.0}
  goals:
    - {id: lab, x: 3, y: 4}
    - {id: ward, x: 5, y: 6}
"""


def _worktree(tmp_path: Path) -> Path:
    root = tmp_path / "worktree"
    for relative in ("package.xml", "launch/fleet.launch", "worlds/clinic.world", "urdf/robot.urdf.xacro"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("x\n", encoding="utf-8")
    return root


def _plan(tmp_path: Path, **overrides) -> BaselinePlan:
    root = _worktree(tmp_path)
    values = dict(
        robot_id="robot_1",
        worktree=root,
        output_dir=tmp_path / "out",
        image="doctor-ros-noetic:latest",
        namespace="/robot_1",
        launch="launch/fleet.launch",
        inputs=InputsSpec.from_yaml(INPUTS),
        record_topics=("/robot_1/battery", "/robot_1/low_battery"),
        odometry_topic="/robot_1/odom",
        layout=WorkspaceLayout("single_package", "fleet_bot", root, "/ws/src/fleet_bot"),
    )
    values.update(overrides)
    return BaselinePlan(**values)


def _simulate(runtime: RecordingRuntime, output: Path, *, fail: str | None = None):
    def hook(command: str):
        if fail and fail in command:
            return ProcessResult("docker", ("exec",), 1, stderr="failed")
        if command.endswith("rosnode list"):
            return ProcessResult("docker", ("exec",), 0, stdout="/rosout\n/robot_1/fleet_navigation\n")
        if "ros1_probe.py graph" in command:
            (output / "graph.json").write_text(json.dumps({
                "nodes": ["/rosout", "/robot_1/fleet_navigation"],
                "topics": {"/robot_1/low_battery": "std_msgs/Bool"},
                "publishers": {"/robot_1/low_battery": [{"node": "/robot_1/fleet_navigation", "qos": None}]},
                "subscribers": {},
            }), encoding="utf-8")
        if "rosbag record" in command:
            (output / "baseline.bag").write_bytes(b"bag")
        if "ros1_probe.py navigate" in command:
            (output / "navigation.json").write_text(json.dumps({"goals": [
                {"goal_id": "lab", "order": 1, "reached": True, "time_to_goal_s": 10.0, "path_length_m": 4.0},
                {"goal_id": "ward", "order": 2, "reached": True, "time_to_goal_s": 12.0, "path_length_m": 5.0},
            ]}), encoding="utf-8")
        return None

    runtime.on_exec = hook


def test_records_graph_bag_and_navigation_in_order(tmp_path):
    plan = _plan(tmp_path)
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir)
    observation = NoeticBaselineRecorder(runtime).record(plan)
    assert isinstance(observation.graph, RosGraph)
    assert "/robot_1/fleet_navigation" in observation.graph.nodes
    assert observation.bag == plan.output_dir / "baseline.bag"
    assert [goal.goal_id for goal in observation.navigation] == ["lab", "ward"]

    session = runtime.sessions[0]
    assert session["image"] == "doctor-ros-noetic:latest"
    assert session["env"] == {}
    # The launch file ("x") does not namespace itself, so only its roslaunch gets ROS_NAMESPACE.
    assert any("ROS_NAMESPACE=robot_1 roslaunch /repo/launch/fleet.launch" in c for c in runtime.commands)
    assert not any("ROS_NAMESPACE" in c for c in runtime.commands if "empty_world.launch" in c)
    mounts = {mount.target: mount for mount in session["mounts"]}
    assert mounts["/ws/src/fleet_bot"].readonly and mounts["/ws/src/fleet_bot"].source == str(plan.worktree.resolve())
    assert mounts["/repo"].readonly
    assert not mounts["/out"].readonly
    assert mounts["/ws/devel"].kind == "volume"
    commands = runtime.commands
    order = [
        next(i for i, c in enumerate(commands) if "catkin_make" in c),
        next(i for i, c in enumerate(commands) if "empty_world.launch" in c),
        next(i for i, c in enumerate(commands) if "spawn_model" in c),
        next(i for i, c in enumerate(commands) if "roslaunch /repo/launch/fleet.launch" in c),
        next(i for i, c in enumerate(commands) if "ros1_probe.py graph" in c),
        next(i for i, c in enumerate(commands) if "rosbag record" in c),
        next(i for i, c in enumerate(commands) if "ros1_probe.py play" in c),
        next(i for i, c in enumerate(commands) if "ros1_probe.py navigate" in c),
    ]
    assert order == sorted(order)
    assert "rosdep install --from-paths src --ignore-src -y" in commands[0]
    assert any("gui:=false headless:=true" in c for c in commands)
    assert any("/robot_1/battery /robot_1/low_battery" in c for c in commands if "rosbag record" in c)
    assert any("--odom /robot_1/odom" in c for c in commands)
    assert all(str(tmp_path) not in c for c in commands)
    goals = json.loads((plan.output_dir / "goals.json").read_text(encoding="utf-8"))
    assert [goal["id"] for goal in goals] == ["lab", "ward"]
    assert (plan.output_dir / "ros1_probe.py").is_file()
    assert runtime.removed == 1


def test_imported_bag_skips_recording(tmp_path):
    plan = _plan(tmp_path, imported_bag=tmp_path / "user.bag")
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir)
    observation = NoeticBaselineRecorder(runtime).record(plan)
    assert observation.bag is None
    assert not any("rosbag record" in c or "ros1_probe.py play" in c for c in runtime.commands)
    assert isinstance(observation.graph, RosGraph)


def test_no_inputs_records_graph_only(tmp_path):
    plan = _plan(tmp_path, inputs=None)
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir)
    observation = NoeticBaselineRecorder(runtime).record(plan)
    assert isinstance(observation.graph, RosGraph)
    assert observation.bag is None
    assert isinstance(observation.navigation, Unavailable) and observation.navigation.dependency == "baseline"
    assert not any("empty_world" in c or "rosbag record" in c for c in runtime.commands)


@pytest.mark.parametrize(
    "fail,part,dependency",
    (
        ("catkin_make", "graph", "baseline"),
        ("spawn_urdf_model", "navigation", "gazebo"),
        ("ros1_probe.py navigate", "navigation", "baseline"),
        ("ros1_probe.py graph", "graph", "baseline"),
    ),
)
def test_injected_failures_map_to_unavailable(tmp_path, fail, part, dependency):
    plan = _plan(tmp_path)
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir, fail=fail)
    observation = NoeticBaselineRecorder(runtime).record(plan)
    value = getattr(observation, part)
    assert isinstance(value, Unavailable)
    assert value.dependency == dependency
    assert observation.log_text


def test_missing_asset_launch_runtime_and_container(tmp_path):
    plan = _plan(tmp_path)
    (plan.worktree / "worlds/clinic.world").unlink()
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir)
    observation = NoeticBaselineRecorder(runtime).record(plan)
    assert isinstance(observation.navigation, Unavailable) and observation.navigation.dependency == "asset"
    assert "worlds/clinic.world" in observation.navigation.detail

    missing_launch = NoeticBaselineRecorder(RecordingRuntime()).record(_plan(tmp_path / "b", launch=None))
    assert isinstance(missing_launch.graph, Unavailable)

    class NoRuntime(RecordingRuntime):
        def start_session(self, image, mounts, env):
            raise ContainerStartError("docker not found", missing_executable=True)

    no_runtime = NoeticBaselineRecorder(NoRuntime()).record(_plan(tmp_path / "c"))
    assert isinstance(no_runtime.graph, Unavailable) and no_runtime.graph.dependency == "runtime"

    broken = NoeticBaselineRecorder(RecordingRuntime(start_error="daemon down")).record(_plan(tmp_path / "d"))
    assert isinstance(broken.graph, Unavailable) and broken.graph.dependency == "container"
