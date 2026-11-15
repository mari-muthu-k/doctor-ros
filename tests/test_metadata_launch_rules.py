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
    assert 'format="3"' in first.content
    assert "ament_cmake" in first.content
    assert "<depend>" in first.content
    second = convert_package_xml(first.content, source_path=first.output_path)
    assert second.status == "unchanged"
    assert second.content == first.content


@pytest.mark.parametrize("package", PACKAGES)
def test_catkin_cmake_conversion_is_deterministic_and_idempotent(package):
    source = (package / "CMakeLists.txt").read_text()
    first = convert_cmake(source, source_path=f"{package.name}/CMakeLists.txt", package_name=package.name)
    assert first.status == "changed"
    assert "ament_cmake" in first.content
    assert "ament_package()" in first.content
    assert "catkin" not in first.content
    second = convert_cmake(first.content, source_path=first.output_path, package_name=package.name)
    assert second.status == "unchanged"
    assert second.content == first.content


def test_setup_py_conversion_uses_ament_python_convention_without_unparsing_source():
    source = (FIXTURES / "python_fleet_bot" / "setup.py").read_text()
    result = convert_setup_py(source, source_path="python_fleet_bot/setup.py", package_name="python_fleet_bot")
    assert result.status == "changed"
    assert "from setuptools import setup" in result.content
    assert "package_name = 'python_fleet_bot'" in result.content
    assert "data_files" in result.content
    assert convert_setup_py(result.content, source_path=result.output_path).status == "unchanged"


@pytest.mark.parametrize("relative", [
    "python_fleet_bot/msg/DeliveryStatus.msg",
    "python_fleet_bot/srv/Dispatch.srv",
    "python_fleet_bot/action/Deliver.action",
    "cpp_fleet_bot/msg/RobotStatus.msg",
])
def test_interfaces_preserve_bytes_and_move_to_rosidl_package(relative):
    source_path = FIXTURES / relative
    source = source_path.read_text()
    result = convert_interface(source, source_path=relative, package_name=source_path.parts[0] + "_interfaces")
    assert result.status == "changed"
    assert result.content == source
    assert result.output_path.endswith(("/msg/" + source_path.name, "/srv/" + source_path.name, "/action/" + source_path.name))
    repeated = convert_interface(result.content, source_path=result.output_path, package_name=source_path.parts[0] + "_interfaces")
    assert repeated.status == "unchanged"
    assert repeated.content == source


@pytest.mark.parametrize("package", PACKAGES)
def test_launch_conversion_preserves_interface_declarations(package):
    path = package / "launch" / "fleet_robot.launch"
    source = path.read_text()
    result = convert_launch_xml(source, source_path=f"{package.name}/launch/fleet_robot.launch")
    assert result.status == "changed"
    assert 'name="robot_namespace"' in result.content
    assert 'default="/robot_1"' in result.content
    assert 'namespace="$(var robot_namespace)"' in result.content
    assert 'from="$(var config_file)"' in result.content
    assert "<remap" in result.content
    assert "<param" in result.content
    second = convert_launch_xml(result.content, source_path=result.output_path)
    assert second.status == "unchanged"
    assert second.content == result.content


def test_launch_conversion_preserves_arguments_remaps_namespaces_and_parameters():
    path = PACKAGES[0] / "launch" / "fleet_robot.launch"
    source = path.read_text()
    result = convert_launch_xml(source, source_path="python_fleet_bot/launch/fleet_robot.launch")
    assert result.status == "changed"
    assert 'name="mission_id" value="$(var mission_id)"' in result.content
    assert 'from="status" to="delivery_status"' in result.content
    assert 'from="$(var config_file)"' in result.content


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
    assert engine.rule_ids[-5:] == (
        "metadata.package_format_3",
        "metadata.ament_cmake",
        "metadata.ament_python",
        "interfaces.rosidl",
        "launch.ros2_xml",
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
