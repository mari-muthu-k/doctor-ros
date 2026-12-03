"""Dockerfile and compose conversion (spec 12-full-convert, requirements 6.1-6.6)."""

from __future__ import annotations

from pathlib import Path

import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.data.vendored_sources import SOURCE_TABLE
from doctor_ros.domain.models import MigrationRequest, StageContext
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.rules import MigrationRuleEngine
from doctor_ros.rules.docker_rules import (
    JAZZY_BASE_IMAGE,
    JAZZY_DESKTOP_FULL_IMAGE,
    apt_target,
    convert_compose,
    convert_docker,
    convert_dockerfile,
)
from doctor_ros.rules.launch_rules import LaunchContext
from doctor_ros.rules.metadata_rules import _ros2_dependency
from doctor_ros.services.migration import MigrationService

from example_fleet import HOSPITAL_FLEET as FLEET, needs_hospital_fleet

VENDORED = next(iter(SOURCE_TABLE))

MAPPED = ["dwa-local-planner", "amcl", "map-server", "move-base", "gazebo-ros"]
UNMAPPED = ["zzz-not-a-ros-package", "qqq-other"]


@needs_hospital_fleet
def test_hospital_dockerfile_converts():
    source = (FLEET / "Dockerfile").read_text(encoding="utf-8")
    result = convert_dockerfile("Dockerfile", source)
    text = result.content
    assert result.status == "changed"
    assert f"FROM {JAZZY_DESKTOP_FULL_IMAGE}" in text and "osrf/ros:noetic" not in text and "/opt/ros/noetic" not in text
    assert "ros-jazzy-dwb-core" in text
    assert "colcon build --symlink-install" in text and "catkin_make" not in text
    assert "source /opt/ros/jazzy/setup.bash" in text
    assert "install/setup.bash" in text and "devel/setup.bash" not in text
    assert "python3-vcstool" in text and "vcs import src < fleet.repos" in text
    assert "RUN git clone" not in text  # the ROS 1 clone of the hospital world is replaced by fleet.repos
    assert "# Shared image for the Gazebo simulator" in text  # comments survive
    assert "ros-jazzy-navigation2 ros-jazzy-nav2-bringup" in text
    assert not result.extra_todos
    assert "ros-noetic" not in text.replace("dropped ros-noetic", "")
    again = convert_dockerfile("Dockerfile", text)
    assert again.content == text


def test_dockerfile_without_vendored_context_has_no_vcs_step():
    source = "FROM osrf/ros:noetic-desktop-full\nRUN catkin_make\n"
    result = convert_dockerfile("Dockerfile", source, None, LaunchContext())
    assert "vcs" not in result.content
    assert result.content == f"FROM {JAZZY_DESKTOP_FULL_IMAGE}\nRUN . /opt/ros/jazzy/setup.bash && colcon build --symlink-install\n"


def test_dockerfile_entrypoint_env_and_drops():
    source = (
        "FROM ros:noetic AS base\nFROM base\n"
        "ENV ROS_MASTER_URI=http://m:11311 ROS_HOSTNAME=h\n"
        "ENV ROS_DISTRO=noetic KEEP=1\n"
        "RUN apt-get install -y \\\n    ros-noetic-catkin \\\n    ros-noetic-aws-robomaker-hospital-world\n"
        "RUN rosdep install --from-paths src --rosdistro noetic -y && catkin build -j4 && echo done\n"
        'ENTRYPOINT ["roscore"]\n'
        'CMD ["roslaunch", "pkg", "x.launch"]\n'
    )
    text = convert_dockerfile("Dockerfile", source).content
    assert "FROM ros:jazzy AS base\nFROM base\n" in text
    assert "ROS_MASTER_URI" not in text.replace("removed ROS_MASTER_URI", "")
    assert "ENV ROS_DISTRO=jazzy KEEP=1" in text
    assert "ros-noetic" not in text.replace("dropped ros-noetic", "")
    assert "--rosdistro jazzy" in text
    assert "colcon build --symlink-install && echo done" in text
    assert 'CMD ["ros2", "launch", "pkg", "x.launch"]' in text
    assert "ENTRYPOINT" not in text.replace("from ENTRYPOINT", "")
    assert not text.rstrip().split("\n")[-3].endswith("\\")


def test_unparsable_dockerfile_is_unchanged_and_named():
    for source in ("RUN echo hi\n", "FROM ros:noetic\nBOGUS thing\n"):
        result = convert_dockerfile("deploy/Dockerfile", source)
        assert result.status == "todo" and result.content == source
        assert "deploy/Dockerfile" in result.reason


@needs_hospital_fleet
def test_hospital_compose_converts():
    source = (FLEET / "docker-compose.yaml").read_text(encoding="utf-8")
    result = convert_compose("docker-compose.yaml", source)
    text = result.content
    assert result.status == "changed"
    data = yaml.safe_load(text)
    assert "ros-master" not in data["services"] and "ros-master" not in text.replace("hospital_fleets_ros_master", "")
    assert "ROS_MASTER_URI" not in text and "ROS_HOSTNAME" not in text and "roscore" not in text
    assert "roslaunch" not in text and "ros2 launch hospital_fleets robot.launch" in text
    assert "ros2 launch hospital_fleets hospital_fleets.launch" in text
    assert "depends_on" not in yaml.dump(data["services"]["gazebo-hospital-sim"])
    assert data["services"]["linen-bot"]["environment"][0] == "ROBOT_NAME=linen_bot"
    assert "/opt/ros/noetic" not in text and "hospital_fleets:jazzy" in text
    assert "# Fixed project name" in text and "# home: west of the corridor" in text
    assert convert_compose("docker-compose.yaml", text).status == "unchanged"


def test_compose_list_and_map_forms():
    source = (
        "services:\n"
        "  # master\n"
        "  roscore:\n    image: ros:noetic-ros-core\n    command: roscore\n"
        "  a:\n    image: ros:noetic\n    depends_on: [roscore, b]\n"
        "    environment:\n      ROS_MASTER_URI: http://roscore:11311\n      ROS_HOSTNAME: a\n"
        '    command: ["roslaunch", "pkg", "f.launch"]\n'
        "  b:\n    depends_on:\n      - roscore\n    environment: {ROS_MASTER_URI: x}\n"
        "    command: bash -c 'roslaunch pkg g.launch'\n"
    )
    text = convert_compose("docker-compose.yml", source).content
    data = yaml.safe_load(text)
    assert set(data["services"]) == {"a", "b"}
    assert data["services"]["a"]["depends_on"] == ["b"]
    assert "environment" not in data["services"]["a"] and "environment" not in data["services"]["b"]
    assert "depends_on" not in data["services"]["b"]
    assert data["services"]["a"]["command"] == ["ros2", "launch", "pkg", "f.launch"]
    assert data["services"]["b"]["command"] == "bash -c 'ros2 launch pkg g.launch'"
    assert data["services"]["a"]["image"] == "ros:jazzy"


def test_unparsable_compose_is_unchanged_and_named():
    source = "services:\n  a: [unclosed\n"
    result = convert_compose("docker-compose.yaml", source)
    assert result.status == "todo" and result.content == source and "docker-compose.yaml" in result.reason


def test_engine_claims_compose_and_dockerfile_but_not_plain_yaml():
    engine = MigrationRuleEngine()
    for path in ("Dockerfile", "docker/Dockerfile.sim", "docker-compose.yaml", "x/docker-compose.override.yml"):
        assert engine.handles(path), path
    for path in ("config/move_base_params.yaml", "fleet/fleet.yaml", "pkg/config/costmap.yml"):
        assert not engine.handles(path), path
    result = engine.migrate("name: x\n", source_path="config/params.yaml")
    assert result.todos and result.changes[0].rule_id == "migration.parser.unsupported"


def test_navigation_expands_to_two_jazzy_packages_and_agrees_with_package_xml():
    source = "FROM ros:noetic\nRUN apt-get install -y \\\n    ros-noetic-navigation \\\n    ros-noetic-amcl\n"
    result = convert_dockerfile("Dockerfile", source)
    assert result.content.splitlines()[2:] == [
        "    ros-jazzy-navigation2 ros-jazzy-nav2-bringup \\",
        "    ros-jazzy-nav2-amcl",
    ]
    assert not result.extra_todos
    assert apt_target("navigation") == ("map", "navigation2 nav2_bringup")
    assert _ros2_dependency("navigation", False) == "navigation2"
    assert _ros2_dependency("move_base", False) == apt_target("move_base")[1] == "nav2_bringup"


def test_multi_stage_dockerfile_converts_every_stage():
    source = (
        "FROM ros:noetic AS build\nRUN apt-get install -y ros-noetic-amcl && catkin_make\n"
        "FROM osrf/ros:noetic-desktop AS run\nCOPY --from=build /ws /ws\nRUN apt-get install -y ros-noetic-move-base\n"
        "FROM build\nCMD [\"roslaunch\", \"p\", \"a.launch\"]\n"
    )
    text = convert_dockerfile("Dockerfile", source, None, LaunchContext()).content
    assert text.count(f"FROM {JAZZY_BASE_IMAGE} AS") == 2 and "FROM build\n" in text
    assert "ros-jazzy-nav2-amcl" in text and "ros-jazzy-nav2-bringup" in text
    assert "noetic" not in text and 'CMD ["ros2", "launch", "p", "a.launch"]' in text


def test_compose_removes_master_uri_only_where_present():
    source = (
        "services:\n  a:\n    image: ros:noetic\n    environment:\n      - ROS_MASTER_URI=http://m:11311\n      - KEEP=1\n"
        "  b:\n    image: ros:noetic\n    environment:\n      - OTHER=2\n    command: roslaunch p b.launch\n"
    )
    data = yaml.safe_load(convert_compose("docker-compose.yaml", source).content)
    assert data["services"]["a"]["environment"] == ["KEEP=1"]
    assert data["services"]["b"]["environment"] == ["OTHER=2"]
    assert data["services"]["b"]["command"] == "ros2 launch p b.launch"


class _Git:
    def __init__(self, root):
        self.root = root

    def active_branch(self):
        return "ros2-jazzy"

    def local_branches(self):
        return frozenset({"main", "ros2-jazzy"})

    def dirty_paths(self):
        return ()

    def stage(self, paths):
        pass

    def commit(self, message):
        return "c"

    def is_clean(self):
        return True


def _migrate(root):
    context = StageContext(root, "main", "ros2-jazzy", "baseline")
    return MigrationService(_Git(root), FileSystemAdapter(root)).migrate(MigrationRequest(context, robot_id="robot_1"))


def test_service_unparsable_docker_files_become_todos_and_other_files_convert(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM ros:noetic\nBOGUS x\n", encoding="utf-8")
    (tmp_path / "docker-compose.yaml").write_text("services:\n  a: [unclosed\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "Dockerfile.sim").write_text("FROM ros:noetic\nRUN catkin_make\n", encoding="utf-8")
    (tmp_path / "node.py").write_text("import rospy\nrospy.init_node('n')\n", encoding="utf-8")
    result = _migrate(tmp_path)
    assert (tmp_path / "Dockerfile").read_text(encoding="utf-8") == "FROM ros:noetic\nBOGUS x\n"
    assert (tmp_path / "docker-compose.yaml").read_text(encoding="utf-8") == "services:\n  a: [unclosed\n"
    todo_paths = {todo.source_path for todo in result.todos}
    assert {"Dockerfile", "docker-compose.yaml"} <= todo_paths
    assert "ros:jazzy" in (tmp_path / "sub" / "Dockerfile.sim").read_text(encoding="utf-8")
    assert "import rclpy" in (tmp_path / "node.py").read_text(encoding="utf-8")


def test_service_vcs_step_only_with_vendored_dependencies(tmp_path):
    dockerfile = "FROM ros:noetic\nRUN catkin_make\n"
    package_xml = (
        '<?xml version="1.0"?>\n<package format="2"><name>pkg</name><version>1.0.0</version>'
        "<description>d</description><maintainer email=\"a@b.c\">m</maintainer><license>MIT</license>"
        "<buildtool_depend>catkin</buildtool_depend>{deps}</package>\n"
    )
    for name, deps, expected in (("plain", "", False), ("vendored", f"<depend>{VENDORED}</depend>", True)):
        root = tmp_path / name
        (root / "pkg").mkdir(parents=True)
        (root / "Dockerfile").write_text(dockerfile, encoding="utf-8")
        (root / "pkg" / "package.xml").write_text(package_xml.format(deps=deps), encoding="utf-8")
        _migrate(root)
        text = (root / "Dockerfile").read_text(encoding="utf-8")
        assert ("vcs import src < fleet.repos" in text) is expected
        assert (root / "fleet.repos").exists() is expected


# Feature: 12-full-convert, Property 13: Docker conversion
@settings(max_examples=100, deadline=None)
@given(
    images=st.lists(st.sampled_from(["ros:noetic", "osrf/ros:noetic-desktop-full", "ubuntu:20.04"]), min_size=1, max_size=3),
    mapped=st.lists(st.sampled_from(MAPPED), max_size=3),
    unmapped=st.lists(st.sampled_from(UNMAPPED), max_size=2),
    build=st.sampled_from(["catkin_make", "catkin build", "catkin_make_isolated"]),
)
def test_property_13_dockerfile_conversion(images, mapped, unmapped, build):
    """**Validates: Requirements 6.1, 6.2, 6.3, 6.5**"""
    packages = "".join(f" \\\n    ros-noetic-{name}" for name in [*mapped, *unmapped])
    froms = "".join(f"FROM {image}\n" for image in images)
    source = f"{froms}RUN apt-get install -y git{packages}\nRUN source /opt/ros/noetic/setup.bash && {build}\n"
    result = convert_docker("Dockerfile", source)
    froms_out = [line for line in result.content.splitlines() if line.startswith("FROM")]
    expected = [JAZZY_DESKTOP_FULL_IMAGE if "desktop-full" in image else JAZZY_BASE_IMAGE for image in images]
    assert froms_out == [f"FROM {image}" for image in expected]
    for name in mapped:
        assert f"ros-noetic-{name}" not in result.content
    for name in unmapped:
        assert f"ros-noetic-{name}" in result.content
        assert any(name in todo.reason for todo in result.extra_todos)
    assert "catkin" not in result.content and "colcon build --symlink-install" in result.content


# Feature: 12-full-convert, Property 14: Unparsable infrastructure files
@settings(max_examples=100, deadline=None)
@given(junk=st.text(alphabet="[]{}:,&*!%@ \n", min_size=1, max_size=20))
def test_property_14_unparsable_files_unchanged(junk):
    """**Validates: Requirements 6.6**"""
    source = "services:\n  a: [" + junk
    try:
        yaml.safe_load(source)
    except yaml.YAMLError:
        result = convert_compose("docker-compose.yaml", source)
        assert result.status == "todo" and result.content == source and "docker-compose.yaml" in result.reason
    dockerfile = convert_dockerfile("Dockerfile", "NOPE " + junk)
    assert dockerfile.status == "todo" and dockerfile.content == "NOPE " + junk and "Dockerfile" in dockerfile.reason


def test_vcs_step_lays_the_build_overlay_over_the_vendored_sources(tmp_path):
    # The generated Dockerfile failed on find_package(gazebo_ros): vcs import pulled the upstream
    # world without the overlay that doctor-ros build applies.
    dockerfile = "FROM ros:noetic\nRUN catkin_make\n"
    package_xml = (
        '<?xml version="1.0"?>\n<package format="2"><name>pkg</name><version>1.0.0</version>'
        "<description>d</description><maintainer email=\"a@b.c\">m</maintainer><license>MIT</license>"
        f"<buildtool_depend>catkin</buildtool_depend><depend>{VENDORED}</depend></package>\n"
    )
    root = tmp_path / "fleet"
    (root / "pkg").mkdir(parents=True)
    (root / "Dockerfile").write_text(dockerfile, encoding="utf-8")
    (root / "pkg" / "package.xml").write_text(package_xml, encoding="utf-8")
    _migrate(root)
    text = (root / "Dockerfile").read_text(encoding="utf-8")
    package = SOURCE_TABLE[VENDORED]
    assert "COPY fleet_overlays/ fleet_overlays/" in text
    assert f"cp \"fleet_overlays/{VENDORED}/$f\"" in text
    assert text.index("vcs import src < fleet.repos") < text.index("COPY fleet_overlays/") < text.index("colcon build --symlink-install")
    for relative in package.overlay_files:
        name = relative.split("/", 2)[2]
        copied = root / "fleet_overlays" / VENDORED / f"{name}.overlay"
        assert copied.is_file(), copied
    # No package.xml or CMakeLists.txt under the overlay folder: colcon and analyze must not see a package there.
    assert not list((root / "fleet_overlays").rglob("package.xml"))
    assert not list((root / "fleet_overlays").rglob("CMakeLists.txt"))
