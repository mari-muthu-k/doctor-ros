"""Rename_Table hook in the package.xml and CMakeLists.txt rewrites."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from doctor_ros.domain.models import MigrationRequest, StageContext
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.rules import MigrationRuleEngine
from doctor_ros.rules.jazzy_rename import RENAME_TABLE
from doctor_ros.rules.metadata_rules import convert_cmake, convert_package_xml
from doctor_ros.services.migration import MigrationService

PACKAGE_RULE = "metadata.dependency_rename.package_xml"
CMAKE_RULE = "metadata.dependency_rename.cmake_find_package"
RENAMES = sorted((name, entry.ros2_target) for name, entry in RENAME_TABLE.items())


def _package_xml(*names: str, tag: str = "depend") -> str:
    deps = "".join(f"  <{tag}>{name}</{tag}>\n" for name in names)
    return (
        '<?xml version="1.0"?>\n<package format="2">\n  <name>demo</name>\n  <version>0.1.0</version>\n'
        "  <description>demo</description>\n  <maintainer email=\"a@b.c\">a</maintainer>\n"
        "  <license>MIT</license>\n  <buildtool_depend>catkin</buildtool_depend>\n"
        f"{deps}</package>\n"
    )


def _cmake(*names: str) -> str:
    return (
        "cmake_minimum_required(VERSION 3.0.2)\nproject(demo)\n"
        f"find_package(catkin REQUIRED COMPONENTS roscpp {' '.join(names)})\n"
        "catkin_package()\n"
    )


def _depends(content: str, tag: str = "depend") -> list[str]:
    return re.findall(rf"<{tag}>([^<]*)</{tag}>", content)


@pytest.mark.parametrize(("ros1", "ros2"), RENAMES)
def test_package_xml_renames_each_table_entry(ros1, ros2):
    result = convert_package_xml(_package_xml("roscpp", ros1, "std_msgs"))
    assert result.status == "changed"
    assert _depends(result.content) == ["rclcpp", ros2, "std_msgs"]
    ids = [change.rule_id for change in result.to_rule_result().changes]
    assert ids == ["metadata.package_format_3", PACKAGE_RULE]


@pytest.mark.parametrize(("ros1", "ros2"), RENAMES)
def test_cmake_renames_each_table_entry(ros1, ros2):
    result = convert_cmake(_cmake(ros1, "std_msgs"), package_name="demo")
    assert result.status == "changed"
    finds = re.findall(r"find_package\((\w+) REQUIRED\)", result.content)
    assert finds == ["ament_cmake", "rclcpp", ros2, "std_msgs"]
    ids = [change.rule_id for change in result.to_rule_result().changes]
    assert ids == ["metadata.ament_cmake", CMAKE_RULE]


def test_package_xml_target_written_once_per_tag_type_with_one_change_per_replacement():
    source = _package_xml("roscpp", "dwa_local_planner", "base_local_planner", "navfn", "global_planner")
    result = convert_package_xml(source)
    assert _depends(result.content).count("dwb_core") == 1
    assert _depends(result.content).count("nav2_navfn_planner") == 1
    rename_changes = [c for c in result.extra_changes if c.rule_id == PACKAGE_RULE]
    assert len(rename_changes) == 4


def test_cmake_target_written_once_per_find_package_list():
    result = convert_cmake(_cmake("navfn", "global_planner", "dwa_local_planner", "base_local_planner"), package_name="demo")
    assert result.content.count("find_package(nav2_navfn_planner REQUIRED)") == 1
    assert result.content.count("find_package(dwb_core REQUIRED)") == 1
    assert len([c for c in result.extra_changes if c.rule_id == CMAKE_RULE]) == 4


def test_other_names_stay_in_place_and_order():
    package = convert_package_xml(_package_xml("zeta", "roscpp", "amcl", "alpha_pkg", "std_msgs"))
    assert _depends(package.content) == ["zeta", "rclcpp", "nav2_amcl", "alpha_pkg", "std_msgs"]
    cmake = convert_cmake(_cmake("zeta", "amcl", "alpha_pkg"), package_name="demo")
    assert re.findall(r"find_package\((\w+) REQUIRED\)", cmake.content) == [
        "ament_cmake", "rclcpp", "zeta", "nav2_amcl", "alpha_pkg",
    ]


def test_no_rename_changes_without_table_names():
    result = convert_package_xml(_package_xml("roscpp", "std_msgs"))
    assert result.extra_changes == ()
    assert convert_cmake(_cmake("std_msgs"), package_name="demo").extra_changes == ()


def test_unparsable_files_are_unchanged_with_parser_failure_and_no_rename():
    broken = "<package><depend>amcl</depend>"
    result = MigrationRuleEngine().migrate(broken, source_path="demo/package.xml")
    assert result.source == broken and not result.changed
    assert result.todos and "package.xml parser failure" in result.todos[0].reason
    assert [c.rule_id for c in result.changes] == ["metadata.package_format_3"]
    cmake = "find_package(catkin REQUIRED COMPONENTS amcl\n"
    cmake_result = MigrationRuleEngine().migrate(cmake, source_path="demo/CMakeLists.txt")
    assert cmake_result.source == cmake and not cmake_result.changed
    assert all(c.rule_id != CMAKE_RULE for c in cmake_result.changes)


class RecordingGit:
    def __init__(self, root: Path):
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
        return "migration-commit"

    def is_clean(self):
        return True


def _migrate(root: Path):
    git = RecordingGit(root)
    context = StageContext(root, "main", "ros2-jazzy", "baseline")
    return MigrationService(git, FileSystemAdapter(root)).migrate(MigrationRequest(context))


def test_service_records_changes_leaves_unreadable_file_and_creates_no_other_files(tmp_path):
    good = tmp_path / "good"
    bad = tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    (good / "package.xml").write_text(_package_xml("roscpp", "amcl"), encoding="utf-8")
    (good / "CMakeLists.txt").write_text(_cmake("amcl"), encoding="utf-8")
    unreadable = b"<package>\xff\xfe amcl</package>"
    (bad / "package.xml").write_bytes(unreadable)

    result = _migrate(tmp_path)

    assert result.outcome != "failure"
    assert (bad / "package.xml").read_bytes() == unreadable
    changes = json.loads((tmp_path / "migration" / "changes.json").read_text(encoding="utf-8"))["changes"]
    by_rule = {}
    for change in changes:
        by_rule.setdefault(change["rule_id"], []).append(change["source_path"])
    assert by_rule[PACKAGE_RULE] == ["good/package.xml"]
    assert by_rule[CMAKE_RULE] == ["good/CMakeLists.txt"]
    assert "bad/package.xml" in by_rule["migration.source.read"]
    created = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    assert not any(
        "nav2" in name or name.endswith((".launch", ".launch.py", ".sdf", ".world", ".urdf"))
        for name in created
    )


# --- TODO markers (task 2.3) -------------------------------------------------

from doctor_ros.rules.jazzy_rename import GAZEBO_PLUGINS_DOC_URL  # noqa: E402

CONFIG_RENAMES = sorted(name for name, entry in RENAME_TABLE.items() if entry.config_rename)


def _assert_one_sentence_text(text: str, url: str) -> None:
    assert len(text) <= 200
    assert url in text
    prose = text.replace(url, "")
    # A period inside the URL is not a sentence end; the prose itself has no
    # sentence terminator and no line break, and the text is not empty.
    assert not re.search(r"[.!?](\s|$)", prose) and "\n" not in text
    assert prose.strip(" ,;") and not text.rstrip().endswith((".", "!", "?")) or text.rstrip().endswith(url)
    assert "automatic" not in text.lower()
    assert "manual" in text.lower()


@pytest.mark.parametrize("ros1", CONFIG_RENAMES)
def test_package_xml_config_rename_todo_has_all_fields(ros1):
    entry = RENAME_TABLE[ros1]
    result = convert_package_xml(_package_xml("roscpp", ros1, ros1, "std_msgs")).to_rule_result()
    assert len(result.todos) == 1
    todo = result.todos[0]
    assert (todo.rule_id, todo.source_path, todo.ros1_name, todo.ros2_target, todo.doc_url) == (
        PACKAGE_RULE, "package.xml", ros1, entry.ros2_target, entry.doc_url,
    )
    _assert_one_sentence_text(todo.reason, entry.doc_url)


@pytest.mark.parametrize("ros1", CONFIG_RENAMES)
def test_cmake_config_rename_todo_has_all_fields(ros1):
    entry = RENAME_TABLE[ros1]
    result = convert_cmake(_cmake(ros1, ros1), package_name="demo").to_rule_result()
    assert [(t.rule_id, t.ros1_name, t.ros2_target, t.doc_url) for t in result.todos] == [
        (CMAKE_RULE, ros1, entry.ros2_target, entry.doc_url),
    ]


@pytest.mark.parametrize("name", sorted(RENAME_TABLE))
def test_every_table_entry_todo_text_fits_in_one_sentence(name):
    from doctor_ros.rules.metadata_rules import _rename_todo_text

    entry = RENAME_TABLE[name]
    _assert_one_sentence_text(_rename_todo_text(entry), entry.doc_url)


def test_tf_rename_gets_no_todo():
    assert convert_package_xml(_package_xml("roscpp", "tf")).to_rule_result().todos == ()


def test_one_todo_per_distinct_name_even_with_shared_target():
    result = convert_package_xml(
        _package_xml("dwa_local_planner", "base_local_planner", "navfn")
    ).to_rule_result()
    assert sorted(t.ros1_name for t in result.todos) == ["base_local_planner", "dwa_local_planner", "navfn"]


def test_gazebo_plugins_becomes_ros_gz_bridge_with_a_plugin_todo():
    package = convert_package_xml(_package_xml("roscpp", "gazebo_plugins", "gazebo_plugins")).to_rule_result()
    assert "gazebo_plugins" not in _depends(package.content)
    assert "ros_gz_bridge" in _depends(package.content)
    assert len(package.todos) == 1
    todo = package.todos[0]
    assert (todo.rule_id, todo.ros1_name, todo.doc_url, todo.ros2_target) == (
        PACKAGE_RULE, "gazebo_plugins", GAZEBO_PLUGINS_DOC_URL, "ros_gz_bridge",
    )
    assert "libgazebo_ros_*.so" in todo.reason and "gz-sim system plugins" in todo.reason
    _assert_one_sentence_text(todo.reason, GAZEBO_PLUGINS_DOC_URL)
    cmake = convert_cmake(_cmake("gazebo_plugins"), package_name="demo").to_rule_result()
    assert "find_package(ros_gz_bridge REQUIRED)" in cmake.content
    assert "gazebo_plugins" not in cmake.content
    assert [t.rule_id for t in cmake.todos] == [CMAKE_RULE]


def test_map_server_becomes_nav2_map_server_without_a_todo():
    package = convert_package_xml(_package_xml("roscpp", "map_server")).to_rule_result()
    assert "nav2_map_server" in _depends(package.content) and "map_server" not in _depends(package.content)
    assert package.todos == ()


def test_unmapped_names_get_no_todo():
    result = convert_package_xml(_package_xml("roscpp", "std_msgs", "gazebo_ros_pkgs", "foo")).to_rule_result()
    assert result.todos == ()
    assert convert_cmake(_cmake("std_msgs", "foo"), package_name="demo").to_rule_result().todos == ()


def test_todo_serializes_extra_fields_only_when_set():
    plain = MigrationRuleEngine().migrate("x = 1\n", source_path="a.txt").todos[0].to_dict()
    assert "ros1_name" not in plain and "doc_url" not in plain
    full = convert_package_xml(_package_xml("amcl")).to_rule_result().todos[0].to_dict()
    assert set(full) == {"rule_id", "source_path", "reason", "robot_id", "ros1_name", "ros2_target", "doc_url"}


def test_service_todos_make_outcome_incomplete_and_are_listed(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "package.xml").write_text(_package_xml("roscpp", "move_base", "gazebo_plugins"), encoding="utf-8")

    result = _migrate(tmp_path)

    assert result.outcome == "incomplete"
    data = json.loads((tmp_path / "migration" / "changes.json").read_text(encoding="utf-8"))
    todos = {t["ros1_name"]: t for t in data["todos"] if t["rule_id"] == PACKAGE_RULE}
    move = todos["move_base"]
    assert (move["ros1_name"], move["ros2_target"], move["doc_url"], move["source_path"]) == (
        "move_base", "nav2_bringup", RENAME_TABLE["move_base"].doc_url, "pkg/package.xml",
    )
    assert todos["gazebo_plugins"]["ros2_target"] == "ros_gz_bridge"
    markdown = (tmp_path / "migration" / "changes.md").read_text(encoding="utf-8")
    section = markdown.split("## TODO Markers", 1)[1]
    assert move["reason"] in section and todos["gazebo_plugins"]["reason"] in section
