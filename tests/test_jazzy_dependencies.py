"""Tests for the Jazzy dependency classifier and table builder."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest
from hypothesis import given, settings, strategies as st

from doctor_ros.resources import JazzySnapshot
from doctor_ros.rules.jazzy_rename import RENAME_TABLE
from doctor_ros.services.jazzy_dependencies import (
    DEPENDENCY_CLASSES,
    DependencyManifestError,
    build_dependency_table,
    classify,
)
from doctor_ros.services.repository import manifest_package_name

SNAPSHOT = JazzySnapshot(
    snapshot_date="2026-01-02",
    packages=frozenset({"rclcpp", "std_msgs", "nav2_bringup", "tf2_ros"}),
    system_keys=frozenset({"libboost-dev", "python3-numpy"}),
    sources=(),
)


def manifest(name: str, *deps: str, tag: str = "depend") -> str:
    body = "".join(f"<{tag}>{dep}</{tag}>" for dep in deps)
    return f'<package format="3"><name>{name}</name>{body}</package>'


def test_classes_one_each():
    workspace = {"mine"}
    assert classify("mine", "other", SNAPSHOT, workspace) == "workspace"
    assert classify("move_base", "other", SNAPSHOT, workspace) == "renamed"
    assert classify("rclcpp", "other", SNAPSHOT, workspace) == "on jazzy"
    assert classify("libboost-dev", "other", SNAPSHOT, workspace) == "system key"
    assert classify("mystery_pkg", "other", SNAPSHOT, workspace) == "not on jazzy"


def test_workspace_beats_rename_and_snapshot():
    assert classify("move_base", "a", SNAPSHOT, {"move_base"}) == "workspace"
    assert classify("rclcpp", "a", SNAPSHOT, {"rclcpp"}) == "workspace"


def test_renamed_row_has_target_and_others_do_not():
    table = build_dependency_table({"a/package.xml": manifest("a", "move_base", "rclcpp")}, SNAPSHOT)
    by_dep = {row.dependency: row for row in table.rows}
    assert by_dep["move_base"].ros2_target == "nav2_bringup"
    assert by_dep["rclcpp"].ros2_target is None


def test_dependencies_migrate_converts_are_classified_with_the_migrate_mapping():
    from doctor_ros.rules.metadata_rules import _ros2_dependency

    names = ("catkin", "rospy", "message_generation", "message_runtime", "actionlib", "move_base_msgs")
    python = build_dependency_table({"a/package.xml": manifest("a", *names)}, SNAPSHOT)
    cpp = build_dependency_table({"b/package.xml": manifest("b", "roscpp", *names)}, SNAPSHOT)
    for table, uses_cpp in ((python, False), (cpp, True)):
        rows = {row.dependency: row for row in table.rows}
        for name in (*names, *(("roscpp",) if uses_cpp else ())):
            assert rows[name].dependency_class == "renamed", name
            assert rows[name].ros2_target == _ros2_dependency(name, uses_cpp), name
    assert {row.dependency: row.ros2_target for row in python.rows}["actionlib"] is None
    assert {row.dependency: row.ros2_target for row in cpp.rows}["actionlib"] == "rclcpp_action"
    assert {row.dependency: row.ros2_target for row in python.rows}["rospy"] == "rclpy"


def test_counts_sum_to_rows_with_zero_for_empty_classes():
    table = build_dependency_table({"a/package.xml": manifest("a", "rclcpp", "std_msgs")}, SNAPSHOT)
    assert table.snapshot_date == "2026-01-02"
    assert set(table.counts) == set(DEPENDENCY_CLASSES)
    assert table.counts["on jazzy"] == 2
    assert table.counts["renamed"] == table.counts["workspace"] == 0
    assert sum(table.counts.values()) == len(table.rows)


def test_shared_dependency_lists_each_package_and_robot_once():
    xmls = {
        "a/package.xml": manifest("a", "rclcpp"),
        "b/package.xml": manifest("b", "rclcpp"),
    }
    robots = {"r2": ("a", "b"), "r1": ("a",), "r3": None}
    table = build_dependency_table(xmls, SNAPSHOT, robots)
    rows = {row.package: row for row in table.rows}
    assert [row.dependency for row in table.rows] == ["rclcpp", "rclcpp"]
    assert rows["a"].robots == ("r1", "r2")
    assert rows["b"].robots == ("r2",)


def test_all_dependency_tags_read_and_pairs_distinct():
    text = (
        '<package><name>a</name><buildtool_depend>x</buildtool_depend><run_depend>x</run_depend>'
        "<doc_depend>y</doc_depend><test_depend>z</test_depend><export><depend>q</depend></export></package>"
    )
    table = build_dependency_table({"a/package.xml": text}, SNAPSHOT)
    assert [row.dependency for row in table.rows] == ["x", "y", "z"]


def test_order_and_repeatability():
    xmls = {
        "z/package.xml": manifest("zeta", "std_msgs", "rclcpp"),
        "a/package.xml": manifest("alpha", "tf2_ros"),
    }
    first = build_dependency_table(xmls, SNAPSHOT)
    second = build_dependency_table(dict(reversed(list(xmls.items()))), SNAPSHOT)
    assert first == second
    assert [(r.package, r.dependency) for r in first.rows] == [
        ("alpha", "tf2_ros"), ("zeta", "rclcpp"), ("zeta", "std_msgs"),
    ]


def test_unparsable_manifest_is_named():
    with pytest.raises(DependencyManifestError) as caught:
        build_dependency_table({"bad/package.xml": "<package>"}, SNAPSHOT)
    assert "bad/package.xml" in str(caught.value)


def test_manifest_package_name_falls_back():
    assert manifest_package_name("<package/>", "dir") == "dir"
    assert manifest_package_name(manifest("real"), "dir") == "real"


_NAMES = st.sampled_from(
    ["rclcpp", "std_msgs", "tf2_ros", "libboost-dev", "python3-numpy", "move_base", "amcl", "tf",
     "pkg_a", "pkg_b", "pkg_c", "unknown_x", "unknown_y"]
)


@settings(max_examples=100, deadline=None)
@given(
    packages=st.dictionaries(
        st.sampled_from(["pkg_a", "pkg_b", "pkg_c"]),
        st.lists(_NAMES, max_size=8),
        min_size=1,
    )
)
def test_every_dependency_gets_exactly_one_class(packages):
    """Feature: 11-jazzy-deps, Property 2: Every dependency gets exactly one class

    **Validates: Requirements 4.1, 4.2**
    """
    xmls = {f"{name}/package.xml": manifest(name, *deps) for name, deps in packages.items()}
    table = build_dependency_table(xmls, SNAPSHOT)
    expected_pairs = {(name, dep) for name, deps in packages.items() for dep in deps}
    assert [(r.package, r.dependency) for r in table.rows] == sorted(expected_pairs)
    workspace = set(packages)
    for row in table.rows:
        if row.dependency != row.package and row.dependency in workspace:
            expected = "workspace"
        elif row.dependency in RENAME_TABLE:
            expected = "renamed"
        elif row.dependency in SNAPSHOT.packages:
            expected = "on jazzy"
        elif row.dependency in SNAPSHOT.system_keys:
            expected = "system key"
        else:
            expected = "not on jazzy"
        assert row.dependency_class == expected
    assert sum(table.counts.values()) == len(table.rows)
