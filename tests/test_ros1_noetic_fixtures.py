"""Validation and determinism checks for the ROS 1 Noetic input fixtures."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import pytest


FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "ros1_noetic"
PYTHON_PACKAGE = FIXTURE_ROOT / "python_fleet_bot"
CPP_PACKAGE = FIXTURE_ROOT / "cpp_fleet_bot"
PACKAGES = (PYTHON_PACKAGE, CPP_PACKAGE)

PYTHON_REQUIRED_FILES = {
    "package.xml",
    "CMakeLists.txt",
    "setup.py",
    "src/python_fleet_bot/__init__.py",
    "scripts/fleet_navigation.py",
    "msg/DeliveryStatus.msg",
    "srv/Dispatch.srv",
    "action/Deliver.action",
    "config/params.yaml",
    "config/fleet.yaml",
    "launch/fleet_robot.launch",
    "maps/clinic.yaml",
    "maps/clinic.pgm",
    "missions/delivery.yaml",
}
CPP_REQUIRED_FILES = {
    "package.xml",
    "CMakeLists.txt",
    "src/fleet_listener.cpp",
    "msg/RobotStatus.msg",
    "srv/Dispatch.srv",
    "config/controller.yaml",
    "config/fleet.yaml",
    "launch/fleet_robot.launch",
    "maps/clinic.yaml",
    "maps/clinic.pgm",
    "missions/transport.yaml",
}


def _relative_files(package: Path) -> tuple[str, ...]:
    """Return a stable, POSIX-normalized inventory of one fixture package."""
    return tuple(
        sorted(
            path.relative_to(package).as_posix()
            for path in package.rglob("*")
            if path.is_file()
        )
    )


def _content_identities(package: Path) -> dict[str, str]:
    return {
        relative: hashlib.sha256((package / relative).read_bytes()).hexdigest()
        for relative in _relative_files(package)
    }


def _manifest(package: Path) -> ET.Element:
    return ET.parse(package / "package.xml").getroot()


def _dependency_names(manifest: ET.Element) -> set[str]:
    return {
        element.text.strip()
        for element in manifest
        if element.tag.endswith("depend") and element.text and element.text.strip()
    }


def _interface_lines(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text().splitlines() if line.strip()]


@pytest.mark.parametrize(
    "package, required",
    [(PYTHON_PACKAGE, PYTHON_REQUIRED_FILES), (CPP_PACKAGE, CPP_REQUIRED_FILES)],
)
def test_noetic_packages_have_complete_catkin_fixture_inputs(package: Path, required: set[str]):
    discovered = set(_relative_files(package))
    assert required <= discovered
    manifest = _manifest(package)
    assert manifest.tag == "package"
    assert manifest.attrib["format"] == "2"
    assert manifest.findtext("name") == package.name
    assert manifest.findtext("version") == "0.1.0"
    assert manifest.findtext("license") == "Apache-2.0"
    assert "catkin" in _dependency_names(manifest)
    expected_dependencies = {
        PYTHON_PACKAGE: {"message_generation", "geometry_msgs", "rospy", "move_base_msgs", "tf"},
        CPP_PACKAGE: {"message_generation", "geometry_msgs", "roscpp", "tf"},
    }[package]
    assert expected_dependencies <= _dependency_names(manifest)
    if package == PYTHON_PACKAGE:
        setup = (package / "setup.py").read_text()
        assert "generate_distutils_setup" in setup
        assert "package_dir" in setup


@pytest.mark.parametrize("package", PACKAGES)
def test_package_metadata_and_launch_inputs_are_parseable(package: Path):
    manifest = _manifest(package)
    assert manifest.find("maintainer") is not None
    assert manifest.find("description") is not None

    launch = ET.parse(package / "launch" / "fleet_robot.launch").getroot()
    assert launch.tag == "launch"
    assert launch.find("group") is not None
    assert launch.find("group/node") is not None
    assert launch.find("group/rosparam") is not None

    cmake = (package / "CMakeLists.txt").read_text()
    assert re.search(r"^project\(" + re.escape(package.name) + r"\)", cmake, re.MULTILINE)
    assert "find_package(catkin REQUIRED COMPONENTS" in cmake
    assert "catkin_package" in cmake
    assert "generate_messages" in cmake


@pytest.mark.parametrize("relative", ["setup.py", "src/python_fleet_bot/__init__.py", "scripts/fleet_navigation.py"])
def test_python_fixture_sources_parse_with_python_ast(relative: str):
    source = (PYTHON_PACKAGE / relative).read_text()
    ast.parse(source, filename=relative)


def test_python_fixture_covers_rospy_parameters_navigation_tf_and_qos():
    source = (PYTHON_PACKAGE / "scripts" / "fleet_navigation.py").read_text()
    required_constructs = (
        "import rospy",
        "rospy.get_param",
        "rospy.Publisher",
        "rospy.Service",
        "queue_size=10",
        "latch=True",
        "actionlib.SimpleActionClient",
        '"move_base"',
        "MoveBaseAction",
        "tf.TransformListener",
        '"map"',
        '"odom"',
        '"base_link"',
    )
    for construct in required_constructs:
        assert construct in source

    launch = (PYTHON_PACKAGE / "launch" / "fleet_robot.launch").read_text()
    for construct in ('<rosparam command="load"', 'ns="$(arg robot_namespace)"', '<remap', 'mission_id'):
        assert construct in launch
    assert "status_queue_size: 10" in (PYTHON_PACKAGE / "config" / "params.yaml").read_text()
    assert "status_latched: true" in (PYTHON_PACKAGE / "config" / "params.yaml").read_text()


def test_cpp_fixture_covers_roscpp_interfaces_tf_frames_topics_and_services():
    source = (CPP_PACKAGE / "src" / "fleet_listener.cpp").read_text()
    required_constructs = (
        "#include <ros/ros.h>",
        "ros::NodeHandle",
        "advertise<cpp_fleet_bot::RobotStatus>(\"cpp_status\", 10",
        "nh_.subscribe(\"navigation_goal\", 3",
        "advertiseService(\"cpp_dispatch\"",
        "tf::TransformListener",
        "lookupTransform(map_frame_, base_frame_",
        '"map"',
        '"odom"',
        '"base_link"',
    )
    for construct in required_constructs:
        assert construct in source

    cmake = (CPP_PACKAGE / "CMakeLists.txt").read_text()
    for construct in ("add_message_files", "RobotStatus.msg", "add_service_files", "Dispatch.srv", "add_executable(fleet_listener"):
        assert construct in cmake
    assert _interface_lines(CPP_PACKAGE / "msg" / "RobotStatus.msg") == [
        "string robot_id",
        "string frame_id",
        "float32 battery_percent",
        "bool available",
    ]
    assert "---" in _interface_lines(CPP_PACKAGE / "srv" / "Dispatch.srv")


def test_fixture_declarations_have_source_locations_namespaces_and_fleet_inputs():
    python_fleet = (PYTHON_PACKAGE / "config" / "fleet.yaml").read_text()
    cpp_fleet = (CPP_PACKAGE / "config" / "fleet.yaml").read_text()
    for fleet in (python_fleet, cpp_fleet):
        assert "ros_master_topology: shared_ros_master" in fleet
        assert "namespace: /robot_1" in fleet
        assert "frames: [map, odom, base_link]" in fleet
        assert "source_locations:" in fleet
        assert "path:" in fleet
        assert "topics:" in fleet
        assert "services:" in fleet
    assert "actions:" in python_fleet
    assert "/robot_1/move_base" in python_fleet
    assert "type: move_base_msgs/MoveBaseAction" in python_fleet
    assert "/robot_1/status" in python_fleet
    assert "/robot_1/dispatch" in python_fleet
    assert "/robot_1/cpp_status" in cpp_fleet
    assert "/robot_1/cpp_dispatch" in cpp_fleet


@pytest.mark.parametrize("package", PACKAGES)
def test_fixture_discovery_path_order_is_deterministic(package: Path):
    first = _relative_files(package)
    second = _relative_files(package)
    assert first == second
    assert first == tuple(sorted(first))
    assert len(first) == len(set(first))


@pytest.mark.parametrize("package", PACKAGES)
def test_repeated_fixture_discovery_has_equal_stable_content_identities(package: Path):
    first = _content_identities(package)
    second = _content_identities(package)
    assert first == second
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in first.values())
    assert set(first) == set(_relative_files(package))


@pytest.mark.parametrize("package", PACKAGES)
def test_fixture_files_are_static_inputs_not_generated_outputs(package: Path):
    assert not any(path.parts[-2:] == ("__pycache__", path.name) for path in package.rglob("*"))
    assert not any(path.relative_to(FIXTURE_ROOT).parts[0] == "migration" for path in package.rglob("*"))
    for relative in _relative_files(package):
        assert (package / relative).read_bytes(), relative
