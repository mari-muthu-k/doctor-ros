"""Fixture-backed tests for the deterministic metadata/interface/launch rules."""

from pathlib import Path

import pytest

from doctor_ros.rules import MigrationRuleEngine
from doctor_ros.rules.launch_rules import convert_launch_xml
from doctor_ros.rules.metadata_rules import (
    convert_cmake,
    convert_interface,
    convert_package_xml,
    convert_setup_py,
)


FIXTURES = Path(__file__).parent / "fixtures" / "ros1_noetic"
PACKAGES = (FIXTURES / "python_fleet_bot", FIXTURES / "cpp_fleet_bot")


@pytest.mark.parametrize("package", PACKAGES)
def test_package_metadata_is_format_three_and_repeatable(package):
    source = (package / "package.xml").read_text()
    first = convert_package_xml(source, source_path=f"{package.name}/package.xml")
    assert first.status == "changed"
    assert first.content.startswith('<?xml version="1.0"?>\n<package format="3">')
    assert "<buildtool_depend>ament_cmake</buildtool_depend>" in first.content
    assert "<buildtool_depend>rosidl_default_generators</buildtool_depend>" in first.content
    assert "<exec_depend>rosidl_default_runtime</exec_depend>" in first.content
    assert "<member_of_group>rosidl_interface_packages</member_of_group>" in first.content
    assert "<build_type>ament_cmake</build_type>" in first.content
    # ROS 1-only packages are mapped or dropped, never carried over.
    for ros1_only in ("catkin", "roscpp", "rospy", "message_generation", "message_runtime", "<depend>tf</depend>", "rosparam", "roslaunch", "move_base_msgs", "actionlib"):
        assert ros1_only not in first.content
    second = convert_package_xml(first.content, source_path=first.output_path)
    assert second.status == "unchanged"
    assert second.content == first.content


def test_package_dependencies_map_to_their_ros2_packages():
    python = convert_package_xml((PACKAGES[0] / "package.xml").read_text()).content
    for ros2 in ("tf2_ros", "nav2_msgs", "action_msgs", "geometry_msgs", "std_msgs"):
        assert f"<build_depend>{ros2}</build_depend>" in python
    for ros2 in ("rclpy", "tf2_ros", "nav2_msgs", "ros2launch", "geometry_msgs", "std_msgs"):
        assert f"<exec_depend>{ros2}</exec_depend>" in python
    cpp = convert_package_xml((PACKAGES[1] / "package.xml").read_text()).content
    assert "<build_depend>rclcpp</build_depend>" in cpp and "<exec_depend>tf2_ros</exec_depend>" in cpp


def test_package_dependencies_keep_their_ros1_tag_kind():
    source = (
        '<?xml version="1.0"?>\n<package format="2">\n  <name>demo</name>\n  <version>0.1.0</version>\n'
        '  <description>d</description>\n  <maintainer email="a@b.c">a</maintainer>\n  <license>MIT</license>\n'
        "  <buildtool_depend>catkin</buildtool_depend>\n"
        "  <depend>std_msgs</depend>\n  <build_depend>roscpp</build_depend>\n"
        "  <build_export_depend>geometry_msgs</build_export_depend>\n"
        "  <exec_depend>aws_robomaker_hospital_world</exec_depend>\n  <exec_depend>map_server</exec_depend>\n"
        "  <test_depend>rostest</test_depend>\n</package>\n"
    )
    content = convert_package_xml(source).content
    assert "<depend>std_msgs</depend>" in content
    assert "<build_depend>rclcpp</build_depend>" in content
    assert "<build_export_depend>geometry_msgs</build_export_depend>" in content
    assert "<exec_depend>aws_robomaker_hospital_world</exec_depend>" in content
    assert "<exec_depend>nav2_map_server</exec_depend>" in content
    assert "<test_depend>rostest</test_depend>" in content
    for name in ("rclcpp", "geometry_msgs", "aws_robomaker_hospital_world", "nav2_map_server"):
        assert f"<depend>{name}</depend>" not in content


@pytest.mark.parametrize("package", PACKAGES)
def test_catkin_cmake_conversion_is_deterministic_and_idempotent(package):
    source = (package / "CMakeLists.txt").read_text()
    first = convert_cmake(source, source_path=f"{package.name}/CMakeLists.txt", package_name=package.name)
    assert first.status == "changed"
    assert "find_package(ament_cmake REQUIRED)" in first.content
    assert "find_package(rosidl_default_generators REQUIRED)" in first.content
    assert "rosidl_generate_interfaces(${PROJECT_NAME}" in first.content
    assert "ament_export_dependencies(" in first.content and "rosidl_default_runtime" in first.content
    assert "ament_package()" in first.content
    for ros1_only in ("catkin", "CATKIN", "generate_messages", "add_message_files", "roscpp", "rospy", "find_package(tf REQUIRED)", "${ament_INCLUDE_DIRS}", "${ament_LIBRARIES}"):
        assert ros1_only not in first.content
    second = convert_cmake(first.content, source_path=first.output_path, package_name=package.name)
    assert second.status == "unchanged"
    assert second.content == first.content


def test_cpp_cmake_links_targets_to_ros2_dependencies_and_own_interfaces():
    result = convert_cmake((PACKAGES[1] / "CMakeLists.txt").read_text(), package_name="cpp_fleet_bot")
    assert '  "msg/RobotStatus.msg"\n  "srv/Dispatch.srv"\n  DEPENDENCIES geometry_msgs std_msgs\n)' in result.content
    assert "find_package(rclcpp REQUIRED)" in result.content
    assert "find_package(tf2_ros REQUIRED)" in result.content
    assert "ament_target_dependencies(fleet_listener geometry_msgs rclcpp std_msgs tf2_ros)" in result.content
    assert "rosidl_get_typesupport_target(cpp_typesupport_target ${PROJECT_NAME} rosidl_typesupport_cpp)" in result.content
    assert 'target_link_libraries(fleet_listener "${cpp_typesupport_target}")' in result.content
    assert "install(TARGETS fleet_listener RUNTIME DESTINATION lib/${PROJECT_NAME})" in result.content
    assert "install(DIRECTORY launch config maps missions DESTINATION share/${PROJECT_NAME})" in result.content
    assert "add_dependencies" not in result.content
    assert "include_directories(include)" in result.content


_MINIMAL_CATKIN = """cmake_minimum_required(VERSION {version})
project(demo)
# scripts are installed with catkin_install_python elsewhere
find_package(catkin REQUIRED COMPONENTS roscpp)
catkin_package(CATKIN_DEPENDS roscpp)
"""


def test_cmake_comment_mentioning_catkin_does_not_block_conversion():
    result = convert_cmake(_MINIMAL_CATKIN.format(version="3.0.2"), package_name="demo")
    assert result.status == "changed"
    assert "find_package(ament_cmake REQUIRED)" in result.content


@pytest.mark.parametrize("version, expected", [("2.8.3", "3.8"), ("3.0.2", "3.8"), ("3.16", "3.16"), ("3.8", "3.8")])
def test_cmake_minimum_is_raised_only_below_3_8(version, expected):
    result = convert_cmake(_MINIMAL_CATKIN.format(version=version), package_name="demo")
    assert f"cmake_minimum_required(VERSION {expected})" in result.content


def test_python_cmake_installs_scripts_and_generates_actions():
    result = convert_cmake((PACKAGES[0] / "CMakeLists.txt").read_text(), package_name="python_fleet_bot")
    assert '"action/Deliver.action"' in result.content
    assert "DEPENDENCIES action_msgs geometry_msgs std_msgs" in result.content
    assert "install(PROGRAMS scripts/fleet_navigation.py DESTINATION lib/${PROJECT_NAME})" in result.content
    assert "find_package(rclpy REQUIRED)" in result.content
    assert "find_package(nav2_msgs REQUIRED)" in result.content


def test_catkin_setup_py_is_a_todo_because_the_package_becomes_ament_cmake():
    source = (FIXTURES / "python_fleet_bot" / "setup.py").read_text()
    result = convert_setup_py(source, source_path="python_fleet_bot/setup.py", package_name="python_fleet_bot")
    # Rewriting it as ament_python would give the package two build types.
    assert result.status == "todo"
    assert result.content == source
    assert "ament_cmake" in (result.reason or "")


@pytest.mark.parametrize("relative", [
    "python_fleet_bot/msg/DeliveryStatus.msg",
    "python_fleet_bot/srv/Dispatch.srv",
    "python_fleet_bot/action/Deliver.action",
    "cpp_fleet_bot/msg/RobotStatus.msg",
])
def test_valid_interfaces_stay_in_place_and_are_reported_unchanged(relative):
    source_path = FIXTURES / relative
    source = source_path.read_text()
    result = convert_interface(source, source_path=relative, package_name=source_path.parts[0])
    assert result.status == "unchanged"
    assert result.content == source
    assert result.output_path == relative
    assert "rosidl_generate_interfaces" in (result.reason or "")


def test_ros1_builtin_interface_types_are_renamed():
    source = "Header header\ntime stamp\nduration[] timeouts\nuint8 MODE_A=1\n"
    result = convert_interface(source, source_path="robot/msg/Stamped.msg")
    assert result.status == "changed"
    assert result.content == "std_msgs/Header header\nbuiltin_interfaces/Time stamp\nbuiltin_interfaces/Duration[] timeouts\nuint8 MODE_A=1\n"
    assert convert_interface(result.content, source_path="robot/msg/Stamped.msg").status == "unchanged"


@pytest.mark.parametrize("source, needle", [
    ("float64 robotSpeed\n", "snake_case"),
    ("uint8 modeA=1\n", "upper-case"),
])
def test_interface_names_ros2_rejects_are_todos(source, needle):
    result = convert_interface(source, source_path="robot/msg/Bad.msg")
    assert result.status == "todo"
    assert result.content == source
    assert needle in (result.reason or "")


@pytest.mark.parametrize("package", PACKAGES)
def test_group_level_rosparam_load_is_preserved_as_a_todo(package):
    path = package / "launch" / "fleet_robot.launch"
    source = path.read_text()
    result = convert_launch_xml(source, source_path=f"{package.name}/launch/fleet_robot.launch")
    # ROS 2 has no parameter server; loading a file for a whole group is a decision.
    assert result.status == "todo"
    assert result.content == source
    assert "outside <node>" in (result.reason or "")


def test_launch_conversion_preserves_arguments_remaps_namespaces_and_parameters():
    source = (
        '<launch>\n'
        '  <arg name="robot_namespace" default="/robot_1" />\n'
        '  <arg name="config_file" default="$(find fleet_bot)/config/params.yaml" />\n'
        '  <arg name="mission_id" default="deliver_lab_samples" />\n'
        '  <group ns="$(arg robot_namespace)">\n'
        '    <param name="mission_id" value="$(arg mission_id)" />\n'
        '    <node pkg="fleet_bot" type="fleet_navigation.py" name="navigation">\n'
        '      <rosparam command="load" file="$(arg config_file)" />\n'
        '      <remap from="status" to="delivery_status" />\n'
        '    </node>\n'
        '  </group>\n'
        '</launch>\n'
    )
    result = convert_launch_xml(source, source_path="fleet_bot/launch/fleet_robot.launch")
    assert result.status == "changed"
    assert 'name="robot_namespace"' in result.content and 'default="/robot_1"' in result.content
    assert 'default="$(find-pkg-share fleet_bot)/config/params.yaml"' in result.content
    assert '<push-ros-namespace namespace="$(var robot_namespace)" />' in result.content
    # A group-level param applies to the nodes after it: ROS 2 <set_parameter>.
    assert '<set_parameter name="mission_id" value="$(var mission_id)" />' in result.content
    assert '<param from="$(var config_file)" />' in result.content
    assert 'exec="fleet_navigation.py"' in result.content
    assert 'from="status" to="delivery_status"' in result.content
    second = convert_launch_xml(result.content, source_path=result.output_path)
    assert second.status == "unchanged"
    assert second.content == result.content


def test_parse_failures_and_unsupported_constructs_are_byte_preserving_todos():
    bad_package = "<package><name>broken"
    package_result = convert_package_xml(bad_package)
    assert package_result.status == "todo"
    assert package_result.content == bad_package
    unsupported_launch = "<launch><include file=\"other.launch\" /></launch>"
    launch_result = convert_launch_xml(unsupported_launch)
    assert launch_result.status == "todo"
    assert launch_result.content == unsupported_launch
    unsupported_setup = "setup(value=dynamic_value)\n"
    setup_result = convert_setup_py(unsupported_setup)
    assert setup_result.status == "todo"
    assert setup_result.content == unsupported_setup


def test_rule_engine_has_stable_allow_list_and_sorted_repeatable_dispatch():
    engine = MigrationRuleEngine()
    assert engine.rule_ids[-7:] == (
        "metadata.package_format_3",
        "metadata.ament_cmake",
        "metadata.ament_python",
        "interfaces.rosidl",
        "launch.ros2_xml",
        "gazebo.harmonic",
        "docker.jazzy",
    )
    sources = [("b/package.xml", "<package format=\"3\" />"), ("a/unknown.txt", "value\n")]
    first = engine.apply_many(sources, robot_id="robot_1")
    second = engine.apply_many(tuple(reversed(sources)), robot_id="robot_1")
    assert first == second
    assert first[0].source_path == "a/unknown.txt"
    assert first[0].status == "todo"
    assert first[0].robot_id == "robot_1"


def test_interface_parser_rejects_ambiguous_separator_without_guessing():
    source = "string request\n---\nstring response\n---\nstring extra\n"
    result = convert_interface(source, source_path="srv/Bad.srv")
    assert result.status == "todo"
    assert result.content == source
    assert "separator" in (result.reason or "")


def test_rule_outputs_do_not_bypass_artifact_policy_boundary():
    from doctor_ros.domain.paths import ArtifactPolicy, ArtifactPolicyViolation

    policy = ArtifactPolicy()
    assert policy.validate("migrate", "migration/changes.json") == "migration/changes.json"
    assert policy.validate("migrate", "python_fleet_bot/package.xml", source_path=True) == "python_fleet_bot/package.xml"
    with pytest.raises(ArtifactPolicyViolation):
        policy.validate("migrate", "reports/generated-package.xml")
