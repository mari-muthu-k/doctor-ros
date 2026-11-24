"""Task 9.1: the jazzy-sim migrated runner adapter, tested with a recording runtime."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doctor_ros.domain.baseline import RosGraph, ScenarioSpec
from doctor_ros.domain.models import WorkspaceLayout
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.process import ProcessResult
from doctor_ros.ports.ros import VerificationPlan
from doctor_ros.ports.ros_containers import JazzySimRunner
from fakes.verify import RecordingRuntime

SCENARIO = ScenarioSpec.from_dict({
    "harmonic_world": "worlds/clinic.sdf",
    "robot_model": "urdf/robot.urdf.xacro",
    "map": "maps/clinic.yaml",
    "spawn": {"x": 1.0},
    "goals": [{"id": "ward", "x": 5, "y": 6}, {"id": "lab", "x": 3, "y": 4}],
})


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for relative in ("package.xml", "launch/fleet.launch", "worlds/clinic.sdf", "urdf/robot.urdf.xacro", "maps/clinic.yaml"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("x\n", encoding="utf-8")
    (tmp_path / "input_bag").mkdir(parents=True, exist_ok=True)
    return root


def _plan(tmp_path: Path, **overrides) -> VerificationPlan:
    root = _workspace(tmp_path)
    values = dict(
        robot_id="robot_1",
        workspace=root,
        output_dir=tmp_path / "out",
        image="doctor-ros-jazzy-sim:latest",
        input_bag=tmp_path / "input_bag",
        launch="launch/fleet.launch",
        input_topics=("/battery",),
        output_topics=("/low_battery", "/status"),
        scenario=SCENARIO,
        odometry_topic="/odom",
        layout=WorkspaceLayout("single_package", "fleet_bot", root, "/ws/src/fleet_bot"),
    )
    values.update(overrides)
    return VerificationPlan(**values)


def _simulate(runtime: RecordingRuntime, output: Path, *, fail: str | None = None, nav_exit: int = 0):
    def hook(command: str):
        if fail and fail in command:
            return ProcessResult("docker", ("exec",), 1, stderr="failed")
        if command.endswith("ros2 node list"):
            return ProcessResult("docker", ("exec",), 0, stdout="/battery_monitor\n")
        if "ros2_probe.py graph" in command:
            (output / "graph.json").write_text(json.dumps({
                "nodes": ["/battery_monitor"],
                "topics": {"/low_battery": "std_msgs/msg/Bool"},
                "publishers": {"/low_battery": [{"node": "/battery_monitor", "qos": {
                    "reliability": "RELIABLE", "durability": "VOLATILE", "history": "KEEP_LAST", "depth": "10"}}]},
                "subscribers": {},
            }), encoding="utf-8")
        if "ros2 bag record" in command:
            (output / "output").mkdir(exist_ok=True)
        if "ros2_probe.py navigate" in command:
            if nav_exit:
                return ProcessResult("docker", ("exec",), nav_exit)
            (output / "navigation.json").write_text(json.dumps({"goals": [
                {"goal_id": "ward", "order": 1, "reached": True, "time_to_goal_s": 9.0, "path_length_m": 5.0},
                {"goal_id": "lab", "order": 2, "reached": False},
            ]}), encoding="utf-8")
        return None

    runtime.on_exec = hook


def _index(commands, text):
    return next(i for i, command in enumerate(commands) if text in command)


def test_runs_build_launch_probe_replay_and_scenario_in_order(tmp_path):
    plan = _plan(tmp_path)
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir)
    observation = JazzySimRunner(runtime).run(plan)
    assert isinstance(observation.graph, RosGraph)
    assert observation.graph.publishers["/low_battery"][0].qos["reliability"] == "RELIABLE"
    assert observation.output_bag == plan.output_dir / "output"
    assert [goal.goal_id for goal in observation.navigation] == ["ward", "lab"]
    assert observation.loaded_assets == ("worlds/clinic.sdf", "maps/clinic.yaml", "urdf/robot.urdf.xacro")

    commands = runtime.commands
    sequence = [
        _index(commands, "colcon build"),
        _index(commands, "gz sim -s -r /repo/worlds/clinic.sdf"),
        _index(commands, "ros_gz_sim create"),
        _index(commands, "nav2_bringup bringup_launch.py use_sim_time:=True map:=/repo/maps/clinic.yaml"),
        _index(commands, "ros2 launch /out/verify.launch.xml"),
        _index(commands, "ros2_probe.py graph"),
        _index(commands, "ros2 bag record"),
        _index(commands, "ros2 bag play"),
        _index(commands, "ros2_probe.py navigate"),
    ]
    assert sequence == sorted(sequence)
    assert "rosdep install --from-paths src --ignore-src -y && colcon build" in commands[0]
    record = commands[_index(commands, "ros2 bag record")]
    assert "-s mcap" in record and "--topics /battery /low_battery /status" in record
    assert "ros2 bag play /bags/input --clock --topics /battery" in commands[_index(commands, "ros2 bag play")]
    wrapper = (plan.output_dir / "verify.launch.xml").read_text(encoding="utf-8")
    assert '<set_parameter name="use_sim_time" value="true"/>' in wrapper
    assert '<include file="/repo/launch/fleet.launch"/>' in wrapper
    goals = json.loads((plan.output_dir / "goals.json").read_text(encoding="utf-8"))
    assert [goal["id"] for goal in goals] == ["ward", "lab"]
    mounts = {mount.target: mount for mount in runtime.sessions[0]["mounts"]}
    assert mounts["/bags/input"].readonly
    assert mounts["/ws/install"].kind == "volume" and "verify-install" in mounts["/ws/install"].source
    assert all(str(tmp_path) not in command for command in commands)
    assert runtime.removed == 1


@pytest.mark.parametrize(
    "fail,part,dependency",
    (
        ("colcon build", "graph", "build"),
        ("pgrep -f 'gz sim'", "navigation", "gazebo"),
        ("ros_gz_sim create", "navigation", "gazebo"),
        ("navigate_to_pose; do sleep", "navigation", "nav2"),
        ("ros2 bag play", "output_bag", "bag"),
        ("ros2_probe.py graph", "graph", "migrated_app"),
    ),
)
def test_injected_failures_give_unavailable_never_a_value(tmp_path, fail, part, dependency):
    plan = _plan(tmp_path)
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir, fail=fail)
    value = getattr(JazzySimRunner(runtime).run(plan), part)
    assert isinstance(value, Unavailable)
    assert value.dependency == dependency


def test_nav2_server_missing_and_no_app_nodes(tmp_path):
    plan = _plan(tmp_path)
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir, nav_exit=3)
    navigation = JazzySimRunner(runtime).run(plan).navigation
    assert isinstance(navigation, Unavailable) and navigation.dependency == "nav2"

    empty = RecordingRuntime()
    empty.on_exec = lambda command: ProcessResult("docker", (), 0, stdout="") if command.endswith("ros2 node list") else None
    observation = JazzySimRunner(empty).run(_plan(tmp_path / "b"))
    for part in (observation.graph, observation.output_bag, observation.navigation):
        assert isinstance(part, Unavailable) and part.dependency == "migrated_app"


def test_missing_assets_and_no_scenario_or_bag(tmp_path):
    plan = _plan(tmp_path)
    (plan.workspace / "worlds/clinic.sdf").unlink()
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir)
    observation = JazzySimRunner(runtime).run(plan)
    assert isinstance(observation.navigation, Unavailable)
    assert observation.navigation.dependency == "asset" and "worlds/clinic.sdf" in observation.navigation.detail
    assert not any("gz sim" in command for command in runtime.commands)
    assert isinstance(observation.graph, RosGraph)

    bare = RecordingRuntime()
    _simulate(bare, tmp_path / "c" / "out")
    result = JazzySimRunner(bare).run(_plan(tmp_path / "c", scenario=None, input_bag=None))
    assert isinstance(result.navigation, Unavailable) and result.navigation.dependency == "baseline"
    assert isinstance(result.output_bag, Unavailable) and result.output_bag.dependency == "baseline"


def test_configured_missing_map_is_an_unavailable_asset(tmp_path):
    plan = _plan(tmp_path)
    (plan.workspace / "maps/clinic.yaml").unlink()
    runtime = RecordingRuntime()
    _simulate(runtime, plan.output_dir)

    observation = JazzySimRunner(runtime).run(plan)

    assert isinstance(observation.navigation, Unavailable)
    assert observation.navigation.dependency == "asset"
    assert "maps/clinic.yaml" in observation.navigation.detail
    assert observation.loaded_assets == ()
    assert not any("nav2_bringup" in command for command in runtime.commands)
