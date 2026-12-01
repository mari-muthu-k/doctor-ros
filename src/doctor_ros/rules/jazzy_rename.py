"""ROS 1 to ROS 2 Jazzy dependency rename table."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

_NAV2 = "https://docs.nav2.org/jazzy/configuration_and_development/"
_DWB_URL = _NAV2 + "configuration_guide/controller_plugins/dwb_controller/"
_NAVFN_URL = _NAV2 + "configuration_guide/planners_plugins/configuring_navfn/"

GAZEBO_PLUGINS_DOC_URL = "https://gazebosim.org/docs/harmonic/migrating_gazebo_classic_ros2_packages/"


@dataclass(frozen=True)
class RenameEntry:
    """One ROS 1 dependency name and its ROS 2 Jazzy replacement."""

    ros1_name: str
    ros2_target: str
    doc_url: str
    # True: the dependency name is rewritten but config, launch or plugin work stays manual.
    config_rename: bool


RENAME_TABLE: dict[str, RenameEntry] = {
    entry.ros1_name: entry
    for entry in (
        RenameEntry(
            "amcl",
            "nav2_amcl",
            _NAV2 + "configuration_guide/others/configuring_amcl/",
            True,
        ),
        RenameEntry("move_base", "nav2_bringup", _NAV2 + "migration_guides/", True),
        RenameEntry("dwa_local_planner", "dwb_core", _DWB_URL, True),
        RenameEntry("base_local_planner", "dwb_core", _DWB_URL, True),
        RenameEntry("navfn", "nav2_navfn_planner", _NAVFN_URL, True),
        RenameEntry("global_planner", "nav2_navfn_planner", _NAVFN_URL, True),
        RenameEntry("gazebo_ros", "ros_gz_sim", GAZEBO_PLUGINS_DOC_URL, True),
        RenameEntry("gazebo_msgs", "ros_gz_interfaces", GAZEBO_PLUGINS_DOC_URL, True),
        # The libgazebo_ros_*.so plugins in URDF/SDF need gz-sim system plugins.
        RenameEntry("gazebo_plugins", "ros_gz_bridge", GAZEBO_PLUGINS_DOC_URL, True),
        RenameEntry(
            "map_server",
            "nav2_map_server",
            _NAV2 + "configuration_guide/core_servers/map_server/configuring_map_server/",
            False,
        ),
        RenameEntry(
            "tf",
            "tf2_ros",
            "https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Tf2/Introduction-To-Tf2.html",
            False,
        ),
    )
}


@dataclass(frozen=True)
class RenameTableProblem:
    """A Config_Rename entry that lacks a required field."""

    ros1_name: str
    missing_field: str

    def __str__(self) -> str:
        return f"rename table entry '{self.ros1_name}' has no {self.missing_field}"


def check_rename_table(
    table: Mapping[str, RenameEntry] | None = None,
) -> list[RenameTableProblem]:
    """Report each Config_Rename missing its ROS 2 target or documentation URL."""
    problems: list[RenameTableProblem] = []
    for name, entry in (RENAME_TABLE if table is None else table).items():
        if not entry.config_rename:
            continue
        if not entry.ros2_target:
            problems.append(RenameTableProblem(name, "ros2_target"))
        if not entry.doc_url:
            problems.append(RenameTableProblem(name, "doc_url"))
    return problems
