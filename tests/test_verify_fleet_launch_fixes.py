"""Verify and Docker fixes for the hospital fleet, tested with the recording runtime (no Docker, no ROS)."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import yaml

from doctor_ros.data.vendored_sources import SOURCE_TABLE, ros1_vendored
from doctor_ros.domain.baseline import InputsSpec, RosGraph, TopicsSpec
from doctor_ros.domain.models import RobotInterface, WorkspaceLayout
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.process import ProcessResult
from doctor_ros.ports.ros import BaselinePlan, VerificationPlan
from doctor_ros.ports.ros_containers import JazzySimRunner, NoeticBaselineRecorder
from doctor_ros.rules.docker_rules import convert_compose, convert_dockerfile
from doctor_ros.services.compose_robots import ComposeRobotReader
from doctor_ros.verification import topics_draft
from fakes.verify import RecordingRuntime

HOSPITAL = SOURCE_TABLE["aws_robomaker_hospital_world"]
ROS1_COMMIT = "39969a9d250135835cf13b480865647d1a87b6f4"

COMPOSE = """
services:
  linen_bot:
    command: roslaunch cart_pkg robot.launch name:=linen_bot x:=${SPAWN_X} y:=2.5
    environment:
      SPAWN_X: "-5.00"
  other_bot:
    command: roslaunch cart_pkg robot.launch name:=other_bot x:=1 y:=2
"""
ANALYSIS = {"inventory": [
    {"path": "cart_pkg/launch/build_map.launch", "category": "launch"},
    {"path": "cart_pkg/launch/robot.launch", "category": "launch"},
    {"path": "docker-compose.yml", "category": "compose"},
]}
CHANGES = {"changes": [{
    "rule_id": "launch.ros2", "source_path": "cart_pkg/launch/robot.launch",
    "output_path": "cart_pkg/launch/robot.launch.xml", "status": "changed",
}]}


def _compose():
    return ComposeRobotReader().read(yaml.safe_load(COMPOSE))


# 1. the robot's compose service gives the launch file and its arguments -------------------------

def test_draft_uses_the_compose_service_launch_arguments_and_renames():
    spec = topics_draft.draft(
        RobotInterface("linen_bot", "/linen_bot"), changes=CHANGES, analysis=ANALYSIS, compose_launches=_compose(),
    )
    assert spec.launch_ros1 == "cart_pkg/launch/robot.launch"
    assert spec.launch_ros2 == "cart_pkg/launch/robot.launch.xml"
    assert spec.launch_args_ros1 == spec.launch_args_ros2 == {"name": "linen_bot", "x": "-5.00", "y": "2.5"}
    again = TopicsSpec.from_yaml(spec.to_yaml())
    assert again.launch_args_ros2["x"] == "-5.00"
    assert topics_draft.merge(spec.to_dict(), spec.to_dict()) == spec.to_dict()


def test_draft_without_a_service_keeps_the_first_launch_and_maps_it_to_the_xml_launch():
    spec = topics_draft.draft(RobotInterface("robot_1"), changes=CHANGES, analysis=ANALYSIS)
    assert spec.launch_ros1 == "cart_pkg/launch/build_map.launch"
    assert spec.launch_ros2 == "cart_pkg/launch/build_map.launch.xml"
    assert not spec.launch_args_ros1
    renamed = topics_draft.draft(
        RobotInterface("robot_1"),
        changes={"changes": [{"source_path": "cart_pkg/launch/build_map.launch",
                              "output_path": "cart_pkg/launch/build_map.launch.xml"}]},
        analysis=ANALYSIS,
    )
    assert renamed.launch_ros2 == "cart_pkg/launch/build_map.launch.xml"


def test_a_migrated_compose_file_gives_the_same_arguments():
    migrated = COMPOSE.replace("roslaunch cart_pkg robot.launch", "ros2 launch cart_pkg robot.launch.xml")
    launches = ComposeRobotReader(accept_ros2=True).read(yaml.safe_load(migrated))
    spec = topics_draft.draft(
        RobotInterface("linen_bot"), changes=CHANGES, analysis=ANALYSIS, compose_launches=launches,
    )
    assert spec.launch_ros1 == "cart_pkg/launch/robot.launch"
    assert spec.launch_args_ros2["name"] == "linen_bot"
    assert ComposeRobotReader().read(yaml.safe_load(migrated)) == ()


# helpers for the recorder and the runner -------------------------------------------------------

def _noetic_plan(tmp_path: Path, scenario: str = "", **overrides) -> BaselinePlan:
    root = tmp_path / "worktree"
    for relative in ("package.xml", "launch/robot.launch", "launch/hospital_sim.launch", "worlds/clinic.world", "urdf/robot.xacro"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("x\n", encoding="utf-8")
    inputs = InputsSpec.from_yaml(
        "scenario:\n  classic_world: worlds/clinic.world\n  robot_model: urdf/robot.xacro\n"
        "  goals: [{id: lab, x: 3, y: 4}]\n" + scenario
    )
    values = dict(
        robot_id="linen_bot", worktree=root, output_dir=tmp_path / "out", image="doctor-ros-noetic:latest",
        launch="launch/robot.launch", inputs=inputs,
        layout=WorkspaceLayout("single_package", "fleet_bot", root, "/ws/src/fleet_bot"),
    )
    values.update(overrides)
    return BaselinePlan(**values)


def _jazzy_plan(tmp_path: Path, scenario: str = "", **overrides) -> VerificationPlan:
    root = tmp_path / "repo"
    for relative in ("package.xml", "launch/robot.launch.xml", "launch/hospital_sim.launch.xml", "worlds/clinic.sdf", "urdf/robot.xacro"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("x\n", encoding="utf-8")
    inputs = InputsSpec.from_yaml(
        "scenario:\n  harmonic_world: worlds/clinic.sdf\n  robot_model: urdf/robot.xacro\n"
        "  goals: [{id: lab, x: 3, y: 4}]\n" + scenario
    )
    values = dict(
        robot_id="linen_bot", workspace=root, output_dir=tmp_path / "out", image="doctor-ros-jazzy-sim:latest",
        launch="launch/robot.launch.xml", scenario=inputs.scenario, odometry_topic="/odom",
        layout=WorkspaceLayout("single_package", "fleet_bot", root, "/ws/src/fleet_bot"),
    )
    values.update(overrides)
    return VerificationPlan(**values)


def _noetic_hook(runtime: RecordingRuntime, output: Path, *, fail: str | None = None):
    def hook(command: str):
        if fail and fail in command:
            return ProcessResult("docker", ("exec",), 1, stderr="failed")
        if command.endswith("rosnode list"):
            return ProcessResult("docker", ("exec",), 0, stdout="/rosout\n/amcl\n")
        if "ros1_probe.py graph" in command:
            (output / "graph.json").write_text(json.dumps({"nodes": ["/amcl"]}), encoding="utf-8")
        if "ros1_probe.py navigate" in command:
            (output / "navigation.json").write_text(json.dumps({"goals": [
                {"goal_id": "lab", "order": 1, "reached": True, "time_to_goal_s": 1.0, "path_length_m": 1.0}]}),
                encoding="utf-8")
        return None
    runtime.on_exec = hook


def _jazzy_hook(runtime: RecordingRuntime, output: Path, *, fail: str | None = None):
    def hook(command: str):
        if fail and fail in command:
            return ProcessResult("docker", ("exec",), 1, stderr="failed")
        if command.endswith("ros2 node list"):
            return ProcessResult("docker", ("exec",), 0, stdout="/amcl\n")
        if "ros2_probe.py graph" in command:
            (output / "graph.json").write_text(json.dumps({"nodes": ["/amcl"]}), encoding="utf-8")
        if "ros2_probe.py navigate" in command:
            (output / "navigation.json").write_text(json.dumps({"goals": [
                {"goal_id": "lab", "order": 1, "reached": True, "time_to_goal_s": 1.0, "path_length_m": 1.0}]}),
                encoding="utf-8")
        return None
    runtime.on_exec = hook


def test_launch_arguments_reach_roslaunch_and_the_ros2_include(tmp_path):
    args = {"name": "linen_bot", "x": "-5.00"}
    plan = _noetic_plan(tmp_path, launch_args=args)
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plan.output_dir)
    NoeticBaselineRecorder(runtime).record(plan)
    assert any("roslaunch /repo/launch/robot.launch name:=linen_bot x:=-5.00 >" in c for c in runtime.commands)

    jazzy = _jazzy_plan(tmp_path / "j", launch_args=args)
    runtime = RecordingRuntime()
    _jazzy_hook(runtime, jazzy.output_dir)
    JazzySimRunner(runtime).run(jazzy)
    wrapper = (jazzy.output_dir / "verify.launch.xml").read_text(encoding="utf-8")
    assert '<arg name="name" value="linen_bot"/>' in wrapper and '<arg name="x" value="-5.00"/>' in wrapper
    assert '<include file="/repo/launch/robot.launch.xml">' in wrapper


# 2. ROS 1 vendored source in the Noetic workspace ------------------------------------------------

def test_noetic_build_clones_the_ros1_source_before_rosdep_and_catkin(tmp_path):
    assert ros1_vendored([HOSPITAL])[0].ros1_commit == ROS1_COMMIT
    plan = _noetic_plan(tmp_path, vendored=(HOSPITAL,))
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plan.output_dir)
    NoeticBaselineRecorder(runtime).record(plan)
    commands = runtime.commands
    clone = next(i for i, c in enumerate(commands) if "git clone" in c)
    checkout = next(i for i, c in enumerate(commands) if "checkout --quiet --detach" in c)
    build = next(i for i, c in enumerate(commands) if "catkin_make" in c)
    assert clone < checkout < build
    assert "--branch ros1 https://github.com/aws-robotics/aws-robomaker-hospital-world" in commands[clone]
    assert ROS1_COMMIT in commands[checkout]
    assert "--from-paths catkin_src" in commands[build] and "catkin_make --source catkin_src" in commands[build]
    assert "/ws/vendor/*" in commands[build]

    failing = RecordingRuntime()
    _noetic_hook(failing, plan.output_dir, fail="git clone")
    observation = NoeticBaselineRecorder(failing).record(plan)
    assert isinstance(observation.graph, Unavailable) and "failed at clone" in observation.graph.detail


# 3. the Jazzy verify workspace gets the vendored sources and overlay -----------------------------

def test_jazzy_verify_clones_and_overlays_the_vendored_source_before_rosdep(tmp_path):
    plan = _jazzy_plan(tmp_path, vendored=(HOSPITAL,))
    runtime = RecordingRuntime()
    _jazzy_hook(runtime, plan.output_dir)
    JazzySimRunner(runtime).run(plan)
    commands = runtime.commands
    clone = next(i for i, c in enumerate(commands) if "git clone" in c)
    overlay = next(i for i, c in enumerate(commands) if c.startswith("cp -a /out/overlay/aws_robomaker_hospital_world"))
    build = next(i for i, c in enumerate(commands) if "colcon build" in c)
    assert clone < overlay < build
    assert "--branch ros2" in commands[clone] and HOSPITAL.commit in "".join(commands)
    assert "rosdep install --from-paths src vendor --ignore-src -y && colcon build" in commands[build]
    assert (plan.output_dir / "overlay" / HOSPITAL.name / "CMakeLists.txt").is_file()
    assert (plan.output_dir / "overlay" / HOSPITAL.name / "hooks" / "gz_resource_path.sh.in").is_file()

    failing = RecordingRuntime()
    _jazzy_hook(failing, plan.output_dir, fail="git clone")
    observation = JazzySimRunner(failing).run(plan)
    assert isinstance(observation.graph, Unavailable) and observation.graph.dependency == "build"
    assert not any("colcon build" in c for c in failing.commands)


# 4. world_launch and robot_spawns_itself ---------------------------------------------------------

WORLD_LAUNCH = (
    "  world_launch: {ros1: launch/hospital_sim.launch, ros2: launch/hospital_sim.launch.xml}\n"
    "  robot_spawns_itself: true\n"
)


def test_noetic_self_spawning_robot_starts_the_world_launch_and_waits_for_move_base(tmp_path):
    plan = _noetic_plan(tmp_path, WORLD_LAUNCH)
    (plan.worktree / "worlds/clinic.world").unlink()  # the world file is not needed with a world launch
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plan.output_dir)
    observation = NoeticBaselineRecorder(runtime).record(plan)
    commands = runtime.commands
    assert [goal.goal_id for goal in observation.navigation] == ["lab"]
    assert any("roslaunch /repo/launch/hospital_sim.launch >" in c for c in commands)
    assert not any("empty_world" in c or "spawn_model" in c or "xacro" in c for c in commands)
    world = next(i for i, c in enumerate(commands) if "hospital_sim.launch" in c)
    robot = next(i for i, c in enumerate(commands) if "roslaunch /repo/launch/robot.launch" in c)
    wait = next(i for i, c in enumerate(commands) if "/move_base/status" in c)
    probe = next(i for i, c in enumerate(commands) if "ros1_probe.py navigate" in c)
    assert world < robot < wait < probe

    failing = RecordingRuntime()
    _noetic_hook(failing, plan.output_dir, fail="/move_base/status")
    navigation = NoeticBaselineRecorder(failing).record(plan).navigation
    assert isinstance(navigation, Unavailable) and "move_base" in navigation.detail


def test_jazzy_self_spawning_robot_skips_spawn_and_nav2_and_waits_for_its_own_navigation(tmp_path):
    plan = _jazzy_plan(tmp_path, WORLD_LAUNCH)
    (plan.workspace / "worlds/clinic.sdf").unlink()
    runtime = RecordingRuntime()
    _jazzy_hook(runtime, plan.output_dir)
    observation = JazzySimRunner(runtime).run(plan)
    commands = runtime.commands
    assert [goal.goal_id for goal in observation.navigation] == ["lab"]
    assert any("ros2 launch /repo/launch/hospital_sim.launch.xml" in c for c in commands)
    assert not any("ros_gz_sim create" in c or "nav2_bringup" in c or "gz sim -s" in c or "xacro" in c for c in commands)
    world = next(i for i, c in enumerate(commands) if "hospital_sim.launch.xml" in c)
    robot = next(i for i, c in enumerate(commands) if "ros2 launch /out/verify.launch.xml" in c)
    wait = next(i for i, c in enumerate(commands) if "grep -q navigate_to_pose" in c)
    probe = next(i for i, c in enumerate(commands) if "ros2_probe.py navigate" in c)
    assert world < robot < wait < probe

    failing = RecordingRuntime()
    _jazzy_hook(failing, plan.output_dir, fail="grep -q navigate_to_pose")
    navigation = JazzySimRunner(failing).run(plan).navigation
    assert isinstance(navigation, Unavailable) and navigation.dependency == "nav2"


# 5. headless rendering and a lidar that does not start --------------------------------------------

def test_gazebo_runs_with_software_rendering_and_a_dead_sensor_is_unresolved(tmp_path):
    plan = _jazzy_plan(tmp_path)
    runtime = RecordingRuntime()
    _jazzy_hook(runtime, plan.output_dir)
    JazzySimRunner(runtime).run(plan)
    env = runtime.sessions[0]["env"]
    assert env["LIBGL_ALWAYS_SOFTWARE"] == "1" and env["GALLIUM_DRIVER"] == "llvmpipe"
    assert any("xvfb-run -a gz sim -s -r /repo/worlds/clinic.sdf" in c for c in runtime.commands)
    assert any("timeout 60 bash -c" in c and "gz topic -l" in c for c in runtime.commands)

    dead = RecordingRuntime()
    _jazzy_hook(dead, plan.output_dir, fail="gz topic -l")
    navigation = JazzySimRunner(dead).run(plan).navigation
    assert isinstance(navigation, Unavailable) and navigation.dependency == "gazebo"
    assert "lidar" in navigation.detail
    assert not any("nav2_bringup" in c for c in dead.commands)


# 6. docker rules ------------------------------------------------------------------------------

def test_desktop_full_base_and_ros_commands_are_converted():
    dockerfile = convert_dockerfile("Dockerfile", "FROM osrf/ros:noetic-desktop-full\nRUN rospack find nav_pkg && rosrun a b\n")
    assert dockerfile.content.startswith("FROM osrf/ros:jazzy-desktop-full\n")
    assert "ros2 pkg prefix --share nav_pkg && ros2 run a b" in dockerfile.content
    plain = convert_dockerfile("Dockerfile", "FROM ros:noetic\nRUN true\n")
    assert plain.content.startswith("FROM ros:jazzy\n")
    again = convert_dockerfile("Dockerfile", dockerfile.content)
    assert again.content == dockerfile.content

    source = (
        "services:\n  bot:\n    image: osrf/ros:noetic-desktop-full\n"
        "    command: [\"rosrun\", \"pkg\", \"node\"]\n"
        "    healthcheck:\n"
        "      test: [\"CMD-SHELL\", \"rosservice list | grep -q /gazebo/spawn_urdf_model && rostopic list && rospack find pkg\"]\n"
    )
    result = convert_compose("docker-compose.yml", source)
    converted = yaml.safe_load(result.content)["services"]["bot"]
    assert converted["image"] == "osrf/ros:jazzy-desktop-full"
    assert converted["command"] == ["ros2", "run", "pkg", "node"]
    test = converted["healthcheck"]["test"][1]
    assert test == "gz service -l | grep -q /create && ros2 topic list && ros2 pkg prefix --share pkg"
    assert "$" not in result.content


# 7. build's strict checks flag ROS 1 commands in Docker files ----------------------------------------

def _verify_fleet():
    path = Path(__file__).parents[1] / "src" / "doctor_ros" / "data" / "verify_fleet.py"
    spec = importlib.util.spec_from_file_location("verify_fleet_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_strict_checks_flag_ros1_commands_in_dockerfile_and_compose(tmp_path):
    fleet = _verify_fleet()
    package = tmp_path / "src" / "pkg"
    package.mkdir(parents=True)
    (package / "package.xml").write_text("<package><name>pkg</name></package>\n", encoding="utf-8")
    (tmp_path / "src" / "Dockerfile").write_text(
        "FROM ros:jazzy\n# roscore is gone\nRUN rosrun a b && ros2 run a b\nCMD [\"roslaunch\", \"p\", \"f\"]\n", encoding="utf-8")
    (tmp_path / "src" / "docker-compose.yml").write_text(
        "services:\n  a:\n    command: roscore\n    healthcheck:\n      test: rosservice list\n  b:\n"
        "    command: ros2 launch p f.launch.xml\n", encoding="utf-8")
    report = fleet.verify(str(tmp_path / "src"))
    hits = {(Path(item["path"]).name, item["line"], item["reference"]) for item in report["banned_references"]["failures"]}
    assert hits == {
        ("Dockerfile", 3, "rosrun"), ("Dockerfile", 4, "roslaunch"),
        ("docker-compose.yml", 3, "roscore"), ("docker-compose.yml", 5, "rosservice"),
    }
    (tmp_path / "src" / "Dockerfile").write_text("FROM ros:jazzy\nRUN ros2 run a b\n", encoding="utf-8")
    (tmp_path / "src" / "docker-compose.yml").write_text("services:\n  b:\n    command: ros2 run a b\n", encoding="utf-8")
    assert fleet.verify(str(tmp_path / "src"))["failure_count"] == 0


# 7. ROS_NAMESPACE is not applied to the whole session ---------------------------------------------

def _launch_commands(runtime: RecordingRuntime) -> list[str]:
    return [c for c in runtime.commands if "roslaunch /repo/launch/robot.launch" in c]


def test_noetic_session_has_no_ros_namespace_and_probes_use_qualified_names(tmp_path):
    plan = _noetic_plan(tmp_path, WORLD_LAUNCH, namespace="/linen_bot", odometry_topic="odom")
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plan.output_dir)
    NoeticBaselineRecorder(runtime).record(plan)
    assert "ROS_NAMESPACE" not in runtime.sessions[0]["env"]
    commands = runtime.commands
    world = next(c for c in commands if "hospital_sim.launch" in c)
    assert "ROS_NAMESPACE" not in world
    assert any("grep -q /linen_bot/move_base/status" in c for c in commands)
    probe = next(c for c in commands if "ros1_probe.py navigate" in c)
    assert "--action /linen_bot/move_base" in probe and "--odom /linen_bot/odom" in probe


def test_noetic_keeps_an_absolute_odometry_topic_and_unnamespaced_names(tmp_path):
    plan = _noetic_plan(tmp_path, WORLD_LAUNCH, namespace="linen_bot", odometry_topic="/fleet/odom")
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plan.output_dir)
    NoeticBaselineRecorder(runtime).record(plan)
    assert "--odom /fleet/odom" in next(c for c in runtime.commands if "ros1_probe.py navigate" in c)

    bare = _noetic_plan(tmp_path / "bare", WORLD_LAUNCH)
    runtime = RecordingRuntime()
    _noetic_hook(runtime, bare.output_dir)
    NoeticBaselineRecorder(runtime).record(bare)
    probe = next(c for c in runtime.commands if "ros1_probe.py navigate" in c)
    assert "--action" not in probe and probe.endswith("--odom odom")
    assert any("grep -q /move_base/status" in c for c in runtime.commands)
    assert not any("ROS_NAMESPACE" in c for c in runtime.commands)


def test_roslaunch_is_prefixed_only_when_the_launch_does_not_namespace_itself(tmp_path):
    plan = _noetic_plan(tmp_path, namespace="/linen_bot")
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plan.output_dir)
    NoeticBaselineRecorder(runtime).record(plan)
    (launch,) = _launch_commands(runtime)
    assert "ROS_NAMESPACE=linen_bot roslaunch /repo/launch/robot.launch" in launch

    own = _noetic_plan(tmp_path / "own", namespace="/linen_bot")
    (own.worktree / "launch/robot.launch").write_text(
        '<launch><group ns="$(arg name)"><node pkg="a" type="b" name="c"/></group></launch>', encoding="utf-8")
    runtime = RecordingRuntime()
    _noetic_hook(runtime, own.output_dir)
    NoeticBaselineRecorder(runtime).record(own)
    assert not any("ROS_NAMESPACE" in c for c in runtime.commands)


def test_roslaunch_is_not_prefixed_for_a_namespacing_include_or_a_namespace_argument(tmp_path):
    plan = _noetic_plan(tmp_path, namespace="/linen_bot")
    (plan.worktree / "package.xml").write_text("<package><name>fleet_bot</name></package>", encoding="utf-8")
    (plan.worktree / "launch/robot.launch").write_text(
        '<launch><include file="$(find fleet_bot)/launch/inner.launch"/></launch>', encoding="utf-8")
    (plan.worktree / "launch/inner.launch").write_text(
        '<launch><node pkg="a" type="b" name="c" ns="linen_bot"/></launch>', encoding="utf-8")
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plan.output_dir)
    NoeticBaselineRecorder(runtime).record(plan)
    assert not any("ROS_NAMESPACE" in c for c in runtime.commands)

    plain = _noetic_plan(tmp_path / "arg", namespace="/linen_bot", launch_args={"name": "linen_bot"})
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plain.output_dir)
    NoeticBaselineRecorder(runtime).record(plain)
    assert not any("ROS_NAMESPACE" in c for c in runtime.commands)


def test_jazzy_session_has_no_ros_namespace_and_probes_use_qualified_names(tmp_path):
    plan = _jazzy_plan(tmp_path, WORLD_LAUNCH, namespace="/linen_bot", odometry_topic="odom")
    runtime = RecordingRuntime()
    _jazzy_hook(runtime, plan.output_dir)
    JazzySimRunner(runtime).run(plan)
    assert "ROS_NAMESPACE" not in runtime.sessions[0]["env"]
    assert not any("ROS_NAMESPACE" in c for c in runtime.commands)
    assert any("grep -q /linen_bot/navigate_to_pose" in c for c in runtime.commands)
    probe = next(c for c in runtime.commands if "ros2_probe.py navigate" in c)
    assert "--action /linen_bot/navigate_to_pose" in probe and "--odom /linen_bot/odom" in probe

    bare = _jazzy_plan(tmp_path / "bare", WORLD_LAUNCH)
    runtime = RecordingRuntime()
    _jazzy_hook(runtime, bare.output_dir)
    JazzySimRunner(runtime).run(bare)
    probe = next(c for c in runtime.commands if "ros2_probe.py navigate" in c)
    assert "--action" not in probe and probe.endswith("--odom /odom")
    assert any("grep -q navigate_to_pose" in c for c in runtime.commands)


# 8. a migrated robot_description is a string ------------------------------------------------------

def test_command_params_and_str_params_get_type_str():
    from doctor_ros.rules.launch_rules import convert_launch_xml

    source = (
        '<launch>\n'
        '  <param name="robot_description" command="$(find xacro)/xacro $(find fleet_bot)/urdf/robot.xacro"/>\n'
        '  <node pkg="robot_state_publisher" type="robot_state_publisher" name="rsp"/>\n'
        '  <node pkg="a" type="b" name="c">\n'
        '    <param name="label" value="7" type="str"/>\n'
        '    <param name="gain" value="7"/>\n'
        '    <param name="urdf" command="cat /tmp/x"/>\n'
        '  </node>\n'
        '</launch>\n'
    )
    result = convert_launch_xml(source, source_path="pkg/robot.launch", package_name="pkg")
    text = result.content
    assert '<param name="robot_description" value="$(command' in text
    assert re.search(r'<param name="robot_description"[^>]*type="str"', text)
    assert re.search(r'<param name="urdf"[^>]*type="str"', text)
    assert re.search(r'<param name="label"[^>]*type="str"', text)
    assert not re.search(r'<param name="gain"[^>]*type=', text)
