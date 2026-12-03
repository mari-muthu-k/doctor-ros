"""Fixes found by verifying hospital_fleets on Jazzy: reserved world name, model paths, Nav2 ints,
CRLF shebangs and the move_base node of the verify graph check."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import xml.etree.ElementTree as ET
from importlib.resources import files
from pathlib import Path

import yaml

from doctor_ros.cli import ServiceContainer, main
from doctor_ros.domain.baseline import RosGraph
from doctor_ros.domain.models import InterfaceEndpoint, RobotInterface, SourceLocation
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.rules.gazebo_rules import convert_gazebo, renamed_world
from doctor_ros.rules.launch_rules import LaunchContext, convert_launch_xml
from doctor_ros.rules.nav2_params import ParamEntry, build_nav2_params
from doctor_ros.services.build import VERIFICATION_CHECKS, verification_diagnostics, verification_failures
from doctor_ros.services.wiring import create_service_bundle
from doctor_ros.verification.topics_draft import NAV2_RULE_ID, draft

_SCRIPT = Path(str(files("doctor_ros").joinpath("data", "verify_fleet.py")))
_spec = importlib.util.spec_from_file_location("verify_fleet_script", _SCRIPT)
verify_fleet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify_fleet)  # type: ignore[union-attr]


# --- 1a: reserved world name ----------------------------------------------------------------

WORLD = '<?xml version="1.0"?>\n<sdf version="1.6">\n  <world name="world">\n    <gravity>0 0 -9.8</gravity>\n  </world>\n</sdf>\n'


def test_world_named_world_is_renamed_to_the_file_stem():
    result = convert_gazebo("pkg/worlds/hospital_fleets.world", WORLD, "pkg")
    assert result.status == "changed"
    assert ET.fromstring(result.content).find("world").get("name") == "hospital_fleets"
    assert renamed_world("pkg/worlds/hospital_fleets.world", WORLD) == "hospital_fleets"


def test_world_file_stemmed_world_gets_a_non_reserved_name():
    assert renamed_world("pkg/worlds/world.world", WORLD) == "world_sim"
    result = convert_gazebo("pkg/worlds/world.world", WORLD, "pkg")
    assert ET.fromstring(result.content).find("world").get("name") == "world_sim"


def test_other_world_names_are_kept():
    source = WORLD.replace('name="world"', 'name="hospital"')
    assert renamed_world("pkg/worlds/a.world", source) is None
    assert ET.fromstring(convert_gazebo("pkg/worlds/a.world", source, "pkg").content).find("world").get("name") == "hospital"


# --- 1a + 1b end to end ---------------------------------------------------------------------

def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(("git", *arguments), cwd=root, text=True, capture_output=True, check=True).stdout.strip()


def _manifest(name: str, export: str = "") -> str:
    return (
        '<?xml version="1.0"?>\n<package format="2">\n'
        f"  <name>{name}</name>\n  <version>0.1.0</version>\n  <description>{name}</description>\n"
        '  <maintainer email="a@example.com">A</maintainer>\n  <license>Apache-2.0</license>\n'
        "  <buildtool_depend>catkin</buildtool_depend>\n  <depend>rospy</depend>\n"
        f"  <depend>aws_robomaker_hospital_world</depend>\n{export}</package>\n"
    )


def _fleet_repo(tmp_path: Path) -> Path:
    root = tmp_path / "fleet"
    pkg = root / "src" / "sim_pkg"
    for folder in ("worlds", "launch", "scripts", "models/bed"):
        (pkg / folder).mkdir(parents=True)
    export = '  <export>\n    <gazebo_ros gazebo_model_path="${prefix}/models" gazebo_media_path="${prefix}"/>\n  </export>\n'
    (pkg / "package.xml").write_text(_manifest("sim_pkg", export), encoding="utf-8")
    (pkg / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.0.2)\nproject(sim_pkg)\nfind_package(catkin REQUIRED COMPONENTS rospy)\ncatkin_package()\n",
        encoding="utf-8",
    )
    (pkg / "worlds" / "hospital_sim.world").write_text(WORLD, encoding="utf-8")
    (pkg / "launch" / "sim.launch").write_text(
        '<launch>\n  <include file="$(find gazebo_ros)/launch/empty_world.launch">\n'
        '    <arg name="world_name" value="$(find sim_pkg)/worlds/hospital_sim.world"/>\n'
        '    <arg name="gui" value="false"/>\n  </include>\n</launch>\n',
        encoding="utf-8",
    )
    (pkg / "scripts" / "pose.py").write_text(
        "#!/usr/bin/env python3\nSERVICE = '/world/world/set_pose'\nTOPIC = '/world/world/dynamic_pose/info'\n",
        encoding="utf-8",
    )
    (pkg / "launch" / "bridge.launch.xml").write_text(
        '<launch>\n  <node pkg="ros_gz_bridge" exec="parameter_bridge" args="/world/world/dynamic_pose/info@x"/>\n'
        '  <node pkg="ros_gz_sim" exec="create" args="-world world -name bot"/>\n</launch>\n',
        encoding="utf-8",
    )
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "baseline")
    _git(root, "branch", "-M", "main")
    return root


def _run(root: Path, capsys, command: str) -> dict:
    def factory(repository: Path) -> ServiceContainer:
        return ServiceContainer(**create_service_bundle(GitRepositoryAdapter(repository)))

    code = main([command, "--repository", str(root), "--json"], service_factory=factory)
    output = json.loads(capsys.readouterr().out)
    assert code in (0, 1), output
    return output


def test_migrate_renames_the_world_everywhere_and_sets_the_resource_path(tmp_path, capsys):
    root = _fleet_repo(tmp_path)
    _run(root, capsys, "analyze")
    _run(root, capsys, "migrate")
    pkg = root / "src" / "sim_pkg"
    world = (pkg / "worlds" / "hospital_sim.world").read_text(encoding="utf-8")
    assert '<world name="hospital_sim">' in world and 'name="world"' not in world
    script = (pkg / "scripts" / "pose.py").read_text(encoding="utf-8")
    assert "/world/hospital_sim/set_pose" in script and "/world/hospital_sim/dynamic_pose/info" in script
    assert "/world/world/" not in script
    bridge = (pkg / "launch" / "bridge.launch.xml").read_text(encoding="utf-8")
    assert "/world/hospital_sim/dynamic_pose/info" in bridge and "-world hospital_sim" in bridge
    launch = ET.fromstring((pkg / "launch" / "sim.launch.xml").read_text(encoding="utf-8"))
    tags = [element.tag for element in launch]
    env = [e for e in launch if e.tag == "append_env"]
    values = {e.get("value") for e in env}
    assert "$(find-pkg-share sim_pkg)/models" in values
    assert "$(find-pkg-share aws_robomaker_hospital_world)/models" in values
    assert "$(find-pkg-share aws_robomaker_hospital_world)/fuel_models" in values
    assert {e.get("name") for e in env} == {"GZ_SIM_RESOURCE_PATH"}
    first_include = next(i for i, tag in enumerate(tags) if tag == "include")
    assert all(i < first_include for i, tag in enumerate(tags) if tag == "append_env")


def test_launch_without_model_paths_adds_no_environment():
    source = (
        '<launch><include file="$(find gazebo_ros)/launch/empty_world.launch">'
        '<arg name="world_name" value="a.world"/></include></launch>'
    )
    result = convert_launch_xml(source, source_path="p/launch/a.launch", package_name="p", context=LaunchContext())
    assert "append_env" not in result.content


# --- 2: Nav2 costmap width and height are integers ------------------------------------------

def _costmap(**values) -> list[ParamEntry]:
    return [(("local_costmap", key), value, "local_costmap_params.yaml") for key, value in values.items()]


def test_whole_number_costmap_size_is_emitted_as_an_integer():
    built = build_nav2_params(_costmap(width=4.0, height=4.0, resolution=0.05))
    params = built.tree["local_costmap"]["local_costmap"]["ros__parameters"]
    assert params["width"] == 4 and type(params["width"]) is int
    assert params["height"] == 4 and type(params["height"]) is int
    assert params["resolution"] == 0.05
    assert "width: 4\n" in built.text and "4.0" not in built.text
    assert built.notes == []


def test_fractional_costmap_size_is_rounded_up_with_a_note():
    built = build_nav2_params(_costmap(width=4.5, height=3.0), header="generated")
    params = built.tree["local_costmap"]["local_costmap"]["ros__parameters"]
    assert (params["width"], params["height"]) == (5, 3)
    assert len(built.notes) == 1 and "width" in built.notes[0] and "4.5" in built.notes[0]
    assert "# Note: local_costmap width 4.5 was rounded up to 5" in built.text
    assert yaml.safe_load(built.text)["local_costmap"]["local_costmap"]["ros__parameters"]["width"] == 5


# --- 3: CRLF shebang ------------------------------------------------------------------------

def _script(directory: Path, name: str, data: bytes, executable: bool = True) -> Path:
    path = directory / name
    path.write_bytes(data)
    path.chmod(0o755 if executable else 0o644)
    return path


def _package(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    pkg = src / "robot_pkg"
    (pkg / "scripts").mkdir(parents=True)
    (pkg / "package.xml").write_text("<package><name>robot_pkg</name></package>\n", encoding="utf-8")
    return src


def test_crlf_shebang_of_an_executable_script_fails_and_names_the_file(tmp_path):
    src = _package(tmp_path)
    scripts = src / "robot_pkg" / "scripts"
    bad = _script(scripts, "mission_runner.py", b"#!/usr/bin/env python3\r\nprint(1)\r\n")
    _script(scripts, "good.py", b"#!/usr/bin/env python3\nprint(1)\n")
    _script(scripts, "plain.txt", b"no shebang\r\n")
    report = verify_fleet.verify(str(src))
    failures = report["crlf_scripts"]["failures"]
    assert [item["path"] for item in failures] == [str(bad)]
    assert "text=auto eol=lf" in failures[0]["error"] and "renormalize" in failures[0]["error"]
    assert report["failure_count"] >= 1


def test_crlf_shebang_check_is_clean_for_lf_scripts(tmp_path):
    src = _package(tmp_path)
    _script(src / "robot_pkg" / "scripts", "run.py", b"#!/usr/bin/env python3\nprint(1)\n")
    assert verify_fleet.verify(str(src))["crlf_scripts"]["failures"] == []


def test_build_turns_a_crlf_script_into_a_failing_diagnostic():
    item = {"path": "/ws/src/robot_pkg/scripts/mission_runner.py", "line": 1, "shebang": "#!/usr/bin/env python3",
            "error": "shebang line ends in CR"}
    report = {"crlf_scripts": {"failures": [item]}}
    failures = verification_failures(report)
    assert "crlf_scripts" in VERIFICATION_CHECKS and failures["crlf_scripts"] == [item]
    (diagnostic,) = [d for d in verification_diagnostics(failures) if d.code == "fleet_crlf_shebang"]
    assert diagnostic.path == item["path"]
    assert ".gitattributes" in diagnostic.message and "* text=auto eol=lf" in diagnostic.message
    assert "renormalize" in diagnostic.message


# --- 4: move_base node of the verify graph --------------------------------------------------

def _graph(*nodes: str) -> RosGraph:
    return RosGraph(nodes=frozenset(nodes), topics={}, publishers={}, subscribers={})


def _robot() -> RobotInterface:
    endpoint = InterfaceEndpoint("topic", "status", "std_msgs/String", {}, "linen_bot", "robot", SourceLocation("a.py", 1, 1))
    return RobotInterface("linen_bot", namespace="/linen_bot", endpoints=(endpoint,))


def test_move_base_maps_to_bt_navigator_when_migrated_to_nav2():
    graph = _graph("/linen_bot/move_base", "/linen_bot/amcl", "/move_base")
    changes = {"changes": [{"rule_id": NAV2_RULE_ID, "source_path": "a.launch"}]}
    spec = draft(_robot(), changes=changes, ros1_graph=graph)
    assert spec.node_map["/linen_bot/move_base"] == "/linen_bot/bt_navigator"
    assert spec.node_map["/move_base"] == "/bt_navigator"
    assert spec.node_map["/linen_bot/amcl"] == "/linen_bot/amcl"


def test_move_base_maps_to_itself_without_a_nav2_migration():
    spec = draft(_robot(), changes={"changes": []}, ros1_graph=_graph("/linen_bot/move_base"))
    assert spec.node_map == {"/linen_bot/move_base": "/linen_bot/move_base"}
