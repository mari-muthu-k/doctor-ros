from __future__ import annotations

from dataclasses import FrozenInstanceError, replace

import pytest

from doctor_ros.rules.jazzy_rename import (
    GAZEBO_PLUGINS_DOC_URL,
    RENAME_TABLE,
    RenameEntry,
    check_rename_table,
)

EXPECTED = {
    "amcl": "nav2_amcl",
    "move_base": "nav2_bringup",
    "dwa_local_planner": "dwb_core",
    "base_local_planner": "dwb_core",
    "navfn": "nav2_navfn_planner",
    "global_planner": "nav2_navfn_planner",
    "gazebo_ros": "ros_gz_sim",
    "gazebo_msgs": "ros_gz_interfaces",
    "gazebo_plugins": "ros_gz_bridge",
    "map_server": "nav2_map_server",
    "tf": "tf2_ros",
}


def test_gazebo_plugins_is_a_config_rename_with_the_gazebo_migration_doc():
    entry = RENAME_TABLE["gazebo_plugins"]
    assert entry.config_rename and entry.doc_url == GAZEBO_PLUGINS_DOC_URL


def test_table_has_the_required_entries():
    assert {k: v.ros2_target for k, v in RENAME_TABLE.items()} == EXPECTED
    assert all(k == v.ros1_name for k, v in RENAME_TABLE.items())


def test_every_url_is_https():
    assert all(e.doc_url.startswith("https://") for e in RENAME_TABLE.values())
    assert GAZEBO_PLUGINS_DOC_URL.startswith("https://")


def test_config_renames_exclude_tf_and_map_server():
    assert not RENAME_TABLE["tf"].config_rename
    assert not RENAME_TABLE["map_server"].config_rename
    assert sum(e.config_rename for e in RENAME_TABLE.values()) == 9


def test_no_entry_names_a_parameter_launch_or_plugin_file():
    for entry in RENAME_TABLE.values():
        for value in (entry.ros1_name, entry.ros2_target):
            assert not value.endswith((".yaml", ".yml", ".launch", ".py", ".xml", ".so"))
            assert "/" not in value


def test_entries_are_frozen():
    with pytest.raises(FrozenInstanceError):
        RENAME_TABLE["amcl"].ros2_target = "x"  # type: ignore[misc]


def test_shipped_table_is_well_formed():
    assert check_rename_table() == []


def test_missing_fields_are_reported_with_name_and_field():
    broken = {
        "foo": RenameEntry("foo", "", "https://example.org", True),
        "bar": RenameEntry("bar", "bar2", "", True),
        "tf": replace(RENAME_TABLE["tf"], ros2_target="", doc_url=""),
    }
    problems = check_rename_table(broken)
    assert [(p.ros1_name, p.missing_field) for p in problems] == [
        ("foo", "ros2_target"),
        ("bar", "doc_url"),
    ]
    assert "foo" in str(problems[0]) and "ros2_target" in str(problems[0])
