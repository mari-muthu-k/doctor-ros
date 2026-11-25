"""Task 12.1: the bundled demo images and scripts, and the opt-in demo marker (no Docker or ROS)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import zipfile
from importlib.resources import as_file
from pathlib import Path

import pytest

from doctor_ros import __version__
from doctor_ros.resources import (
    bundled_resource,
    read_demo_script,
    read_rmf_demo_dockerfile,
    read_ros1_bridge_dockerfile,
)
from doctor_ros.services.images import rmf_demo_preparer, ros1_bridge_preparer
from fakes.verify import RecordingRuntime

ROOT = Path(__file__).parents[1]
DATA = ("demo_robot.py", "demo_fleet_adapter.py", "rmf-demo.Dockerfile", "ros1-bridge.Dockerfile")


def _load(name: str):
    with as_file(bundled_resource(name)) as path:
        spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def test_demo_robot_reaches_its_goal_at_the_linear_limit_without_ros():
    robot = _load("demo_robot.py")
    assert "rospy" not in sys.modules and "rclpy" not in sys.modules
    state = robot.State(0.0, 0.0, 0.0, 1.0)
    ticks = 0
    while (state.x, state.y) != (3.0, 4.0):
        previous = state
        state = robot.step(state, (3.0, 4.0), 0.5, 0.1)
        assert ((state.x - previous.x) ** 2 + (state.y - previous.y) ** 2) ** 0.5 <= 0.05 + 1e-9
        ticks += 1
        assert ticks < 200
    assert ticks == 100 and 0.98 < state.battery < 1.0
    assert robot.step(state, None, 0.5, 0.1) == state
    args = robot.parse_args(["--ros", "1", "--robot", "r1", "--odom-topic", "/r1/odom", "--battery-topic", "/r1/b"])
    assert args.linear == 0.5 and robot._goal_topic("/r1", "1") == "/r1/move_base_simple/goal"
    assert robot._goal_topic("/r1", "2") == "/r1/goal_pose"


def test_demo_fleet_adapter_helpers_read_the_doctor_ros_block():
    adapter = _load("demo_fleet_adapter.py")
    config = {"rmf_fleet": {"robots": {"b": {"doctor_ros": {"navigation_stack": "ros2_nav2"}},
                                       "a": {"doctor_ros": {"namespace": "/a"}}}}}
    assert list(adapter.robot_blocks(config)) == ["a", "b"]
    assert adapter.goal_topics("/a") == ("/a/move_base_simple/goal", "/a/goal_pose")
    assert adapter.arrived((1.0, 1.0), (1.3, 1.4), 0.5) and not adapter.arrived((0, 0), (1, 1), 0.5)
    assert read_demo_script("demo_robot.py").startswith('"""A simulated robot')
    with pytest.raises(ValueError):
        read_demo_script("other.py")


def test_dockerfiles_install_open_rmf_and_build_the_bridge_from_source():
    rmf = read_rmf_demo_dockerfile()
    assert "FROM ros:jazzy" in rmf and "ros-jazzy-rmf-fleet-adapter-python" in rmf and "ros-jazzy-rmf-demos-tasks" in rmf
    bridge = read_ros1_bridge_dockerfile()
    assert "FROM ros:jazzy" in bridge and "ros1_bridge" in bridge and "colcon build" in bridge
    assert "/opt/ros1/setup.bash" in bridge


def test_demo_images_are_built_on_first_use_with_a_recording_runtime():
    for preparer, image in ((rmf_demo_preparer(), "doctor-ros-rmf-demo:latest"),
                            (ros1_bridge_preparer(), "doctor-ros-ros1-bridge:latest")):
        runtime = RecordingRuntime(image_present=False)
        diagnostics, operations = [], []
        assert preparer.prepare(runtime, image, "docker", diagnostics, operations) and diagnostics == []
        assert runtime.image_builds[0][1] == image
        assert runtime.image_builds[0][0].name == preparer.dockerfile_resource


def _collect(*arguments: str) -> list[str]:
    # Collection only: nothing is executed, so no container is ever started here.
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *arguments],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    return [line.replace("\\", "/") for line in completed.stdout.splitlines() if "::" in line]


def test_default_suite_deselects_the_fleet_demo_and_the_marker_selects_only_it():
    assert _collect("tests/test_fleet_demo_containers.py") == []
    selected = _collect("-m", "fleet_demo", "tests/test_fleet_demo_containers.py", "tests/test_deploy_demo.py")
    assert selected and all(line.startswith("tests/test_fleet_demo_containers.py::") for line in selected)


def test_built_wheel_contains_the_demo_data_when_present():
    wheels = list((ROOT / "dist").glob(f"doctor_ros_mcp-{__version__}-*.whl"))
    if not wheels:
        pytest.skip("build the versioned wheel before inspecting its contents")
    with zipfile.ZipFile(wheels[-1]) as archive:
        names = set(archive.namelist())
    assert {f"doctor_ros/data/{name}" for name in DATA} <= names
