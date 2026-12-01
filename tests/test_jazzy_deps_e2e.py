"""End-to-end Jazzy dependency flow on a ``hospital_fleets``-shaped fixture (task 7.2).

Real analyze and migrate run through ``create_service_bundle``; only the container
runtime of ``build`` is scripted. The fixture is built inline, it does not need the
``examples/`` submodule.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from doctor_ros.cli import ServiceContainer, main
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.rules.jazzy_rename import GAZEBO_PLUGINS_DOC_URL, RENAME_TABLE
from doctor_ros.services.jazzy_dependencies import DEPENDENCY_CLASSES
from doctor_ros.services.wiring import create_service_bundle

from test_build_missing_keys import GatedRuntime, _resolve

MADE_UP = "hospital_made_up_lib"
NAV_DEPENDENCIES = (
    "roscpp", "rospy", "std_msgs", "python3-yaml", "move_base", "dwa_local_planner", "amcl",
    "gazebo_ros", "gazebo_plugins", "gazebo_msgs", MADE_UP,
    "aws_robomaker_hospital_world",
)
ROBOTS = ("robot_1", "robot_2", "robot_3")


def _package_xml(name: str, *deps: str) -> str:
    tags = "".join(f"  <depend>{dep}</depend>\n" for dep in deps)
    return (
        '<?xml version="1.0"?>\n<package format="2">\n'
        f"  <name>{name}</name>\n  <version>0.1.0</version>\n  <description>{name}</description>\n"
        '  <maintainer email="fixtures@example.com">Fixtures</maintainer>\n  <license>Apache-2.0</license>\n'
        f"  <buildtool_depend>catkin</buildtool_depend>\n{tags}</package>\n"
    )


def _cmake(name: str, *components: str) -> str:
    return (
        f"cmake_minimum_required(VERSION 3.0.2)\nproject({name})\n"
        f"find_package(catkin REQUIRED COMPONENTS {' '.join(components)})\n"
        f"catkin_package()\ninclude_directories(${{catkin_INCLUDE_DIRS}})\n"
    )


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ("git", *arguments), cwd=root, text=True, capture_output=True, check=True
    ).stdout.strip()


def _fleet_yaml() -> str:
    robots = "".join(
        f"    - id: {robot}\n      namespace: /{robot}\n      frames: [map, odom, base_link]\n"
        f"      capabilities: [navigation]\n"
        for robot in ROBOTS
    )
    return (
        "fleet:\n  name: hospital_fleet\n  ros_master_topology: shared_ros_master\n"
        "  configuration_format: yaml\n  source_locations:\n"
        "    - path: scripts/hospital_nav.py\n      declarations: [rospy, status_topic]\n"
        f"  robots:\n{robots}"
    )


def _repository(tmp_path: Path) -> Path:
    root = tmp_path / "hospital-fleets"
    nav = root / "src" / "hospital_nav"
    ops = root / "src" / "hospital_ops"
    for folder in (nav / "config", nav / "scripts", ops):
        folder.mkdir(parents=True)
    (nav / "package.xml").write_text(_package_xml("hospital_nav", *NAV_DEPENDENCIES), encoding="utf-8")
    (nav / "CMakeLists.txt").write_text(
        _cmake("hospital_nav", "roscpp", "rospy", "std_msgs", "move_base", "amcl", "gazebo_ros", "gazebo_plugins"),
        encoding="utf-8",
    )
    (nav / "config" / "fleet.yaml").write_text(_fleet_yaml(), encoding="utf-8")
    (nav / "scripts" / "hospital_nav.py").write_text(
        "#!/usr/bin/env python3\nimport rospy\nfrom std_msgs.msg import String\n\n"
        "rospy.init_node('hospital_nav')\npub = rospy.Publisher('status', String, queue_size=10)\n"
        "rospy.spin()\n",
        encoding="utf-8",
    )
    (ops / "package.xml").write_text(
        _package_xml("hospital_ops", "hospital_nav", "roscpp", "tf", "amcl", MADE_UP), encoding="utf-8"
    )
    (ops / "CMakeLists.txt").write_text(_cmake("hospital_ops", "roscpp", "tf", "amcl"), encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "hospital fleets baseline")
    _git(root, "branch", "-M", "main")
    return root


def _run(root: Path, runtime: GatedRuntime, capsys, *command: str, codes=(0, 1)) -> dict:
    def factory(repository: Path) -> ServiceContainer:
        bundle = create_service_bundle(GitRepositoryAdapter(repository))
        bundle["build"].container_runtime = runtime  # only the container runtime is scripted
        return ServiceContainer(**bundle)

    code = main([*command, "--repository", str(root), "--json"], service_factory=factory)
    output = json.loads(capsys.readouterr().out)
    assert code in codes, output
    return output


def test_hospital_fleets_dependency_flow(tmp_path, capsys):
    root = _repository(tmp_path)
    # Colcon must never run: the resolve step reports unresolved keys and gates it.
    # The real analyze runs on the pre-migration tree, but build runs on the migrated tree,
    # where ROS 1 names are already renamed. The scripted rosdep therefore reports only
    # names that stay unresolved after migration: the made-up key and renamed targets
    # (ros_gz_bridge, nav2_bringup, nav2_amcl) it claims it cannot resolve.
    runtime = GatedRuntime([_resolve(MADE_UP, "ros_gz_bridge", "nav2_bringup", "nav2_amcl")])

    # --- analyze: Dependency_Table on the pre-migration fixture -----------------------
    analysis = _run(root, runtime, capsys, "analyze", codes=(0,))
    table = analysis["data"]["jazzy_dependencies"]
    assert set(table["counts"]) == set(DEPENDENCY_CLASSES)
    assert all(table["counts"][kind] > 0 for kind in DEPENDENCY_CLASSES), table["counts"]
    assert sum(table["counts"].values()) == len(table["rows"])
    rows = {(row["package"], row["dependency"]): row for row in table["rows"]}
    assert rows["hospital_ops", "hospital_nav"]["class"] == "workspace"
    assert rows["hospital_nav", "std_msgs"]["class"] == "on jazzy"
    assert rows["hospital_nav", "python3-yaml"]["class"] == "system key"
    assert rows["hospital_nav", MADE_UP]["class"] == "not on jazzy"
    assert rows["hospital_nav", "aws_robomaker_hospital_world"]["class"] == "vendored"
    for name in ("move_base", "dwa_local_planner", "amcl", "gazebo_ros", "gazebo_plugins", "gazebo_msgs"):
        row = rows["hospital_nav", name]
        assert row["class"] == "renamed" and row["ros2_target"] == RENAME_TABLE[name].ros2_target
    # Robots that use the shared package are listed on its rows.
    assert list(rows["hospital_nav", "move_base"]["robots"]) == list(ROBOTS)

    # --- migrate: renames, TODO markers, incomplete outcome ----------------------------
    migration = _run(root, runtime, capsys, "migrate")
    assert migration["outcome"] == "incomplete", migration.get("diagnostics")
    nav_xml = (root / "src/hospital_nav/package.xml").read_text(encoding="utf-8")
    ops_xml = (root / "src/hospital_ops/package.xml").read_text(encoding="utf-8")
    for old, new in (
        ("move_base", "nav2_bringup"), ("dwa_local_planner", "dwb_core"), ("amcl", "nav2_amcl"),
        ("gazebo_ros", "ros_gz_sim"), ("gazebo_msgs", "ros_gz_interfaces"), ("gazebo_plugins", "ros_gz_bridge"),
    ):
        assert f"<depend>{new}</depend>" in nav_xml and f"<depend>{old}</depend>" not in nav_xml
    assert "<depend>nav2_amcl</depend>" in ops_xml and "<depend>amcl</depend>" not in ops_xml
    assert f"<depend>{MADE_UP}</depend>" in nav_xml
    nav_cmake = (root / "src/hospital_nav/CMakeLists.txt").read_text(encoding="utf-8")
    assert "nav2_bringup" in nav_cmake and "move_base" not in nav_cmake
    assert "ros_gz_sim" in nav_cmake and "gazebo_ros" not in nav_cmake
    assert "ros_gz_bridge" in nav_cmake and "gazebo_plugins" not in nav_cmake

    todos = migration["data"]["todos"]
    renames = {t["ros1_name"]: t for t in todos if t["rule_id"] == "metadata.dependency_rename.package_xml"}
    for name in ("move_base", "dwa_local_planner", "amcl", "gazebo_ros", "gazebo_plugins", "gazebo_msgs"):
        assert renames[name]["ros2_target"] == RENAME_TABLE[name].ros2_target
        assert renames[name]["doc_url"] == RENAME_TABLE[name].doc_url
        assert RENAME_TABLE[name].doc_url in renames[name]["reason"]
    assert "tf" not in renames  # tf is a plain rename without a TODO
    gazebo = [t for t in todos if t["ros1_name"] == "gazebo_plugins"]
    assert gazebo and all(t["doc_url"] == GAZEBO_PLUGINS_DOC_URL for t in gazebo)
    assert {t["source_path"] for t in gazebo} >= {
        "src/hospital_nav/package.xml", "src/hospital_nav/CMakeLists.txt"
    }

    # --- build: one Missing_Keys_List across packages, colcon not run ------------------
    build = _run(root, runtime, capsys, "build", "--image", "custom:jazzy", codes=(1,))
    assert build["outcome"] == "failure"
    assert runtime.colcon_runs == 0 and runtime.rosdep_installs == 0

    log = json.loads((root / "migration/logs/build.json").read_text(encoding="utf-8"))
    expected = [
        ("hospital_nav", MADE_UP), ("hospital_nav", "nav2_bringup"), ("hospital_nav", "ros_gz_bridge"),
        ("hospital_ops", MADE_UP), ("hospital_ops", "nav2_amcl"),
    ]
    # hospital_nav also declares nav2_amcl after migration (renamed from amcl).
    expected.insert(2, ("hospital_nav", "nav2_amcl"))
    expected.sort()
    for items in (build["data"]["missing_keys"], log["missing_keys"]):
        assert [(i["package"], i["rosdep_key"]) for i in items] == expected
    assert build["data"]["missing_keys"] == log["missing_keys"]
    by_pair = {(i["package"], i["rosdep_key"]): i for i in log["missing_keys"]}
    assert "ros2_target" not in by_pair["hospital_nav", MADE_UP]
    assert "colcon" not in log
