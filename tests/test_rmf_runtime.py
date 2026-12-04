"""Open-RMF runtime files: the fleet_manager yaml section, the compose override and the scripts."""

from __future__ import annotations

import re
import subprocess

import yaml

from doctor_ros.domain.fleet_profile import FleetConfigRequest
from doctor_ros.domain.models import StageContext
from doctor_ros.fleet.runtime import PASS_THROUGH_ENV
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.analysis import SafeYamlParser
from doctor_ros.services.fleet_config import FleetConfigService
from doctor_ros.services.rmf_runners import find_runners, gate_runner_nodes, runner_nodes
from fakes.fleet import write_fleet_repo
from fakes.rmf_runtime import DATA, generated_files, load_script
from fakes.verify import FakeGit

# Names of the example fleets and the pieces they were built from; nothing generic may mention them.
FORBIDDEN = re.compile(r"hospital|linen|meal_bot|corridor|waste_bot", re.IGNORECASE)
RUNNERS = {"cart-a": ("mission_runner",), "cart-b": ("mission_runner", "task_executor")}


def _yaml(files, name):
    return yaml.safe_load(files[name].decode("utf-8"))


# -- fleet_adapter.yaml fleet_manager section -----------------------------------------------

def test_fleet_manager_section_has_what_rmf_demos_fleet_adapter_reads():
    section = _yaml(generated_files(), "fleet_adapter.yaml")["fleet_manager"]
    # fleet_adapter.py reads ip, port, user, password and robot_state_update_frequency.
    assert section["ip"] == "127.0.0.1" and section["port"] == 22011
    assert isinstance(section["user"], str) and isinstance(section["password"], str)
    assert section["robot_state_update_frequency"] == 10.0  # equals rmf_fleet.publish_fleet_state
    assert "reference_coordinates" not in section  # that key would switch rmf_demos into GPS mode


def test_the_section_matches_what_fleet_manager_py_serves():
    fm = load_script("rmf_fleet_manager.py", "rmf_fleet_manager_runtime_test")
    data = _yaml(generated_files(), "fleet_adapter.yaml")
    config = fm.parse_config(data)
    manager = data["fleet_manager"]
    assert (config.ip, config.port) == (manager["ip"], manager["port"])
    assert config.update_hz == manager["robot_state_update_frequency"]
    assert config.default_battery == manager["default_battery"]
    assert (config.pose_source, config.goal_frame, config.base_frame) == (
        manager["pose_source"], manager["goal_frame"], manager["base_frame"])
    assert [robot.name for robot in config.robots] == sorted(data["rmf_fleet"]["robots"])


# -- docker-compose.rmf.yml -------------------------------------------------------------------

def _compose(runners=None):
    return _yaml(generated_files(runners), "docker-compose.rmf.yml")["services"]


def test_override_adds_the_rmf_services_with_the_generated_config():
    services = _compose()
    assert set(services) == {"rmf-traffic-schedule", "rmf-task-dispatcher", "rmf-fleet-manager", "rmf-fleet-adapter"}
    command = lambda name: services[name]["command"][-1]  # noqa: E731
    assert "rmf_traffic_schedule" in command("rmf-traffic-schedule")
    assert "rmf_task_dispatcher" in command("rmf-task-dispatcher")
    assert "/rmf/fleet_manager.py --config /rmf/fleet_adapter.yaml" in command("rmf-fleet-manager")
    adapter = command("rmf-fleet-adapter")
    assert "ros2 run rmf_demos_fleet_adapter fleet_adapter" in adapter
    assert "--config_file /rmf/fleet_adapter.yaml" in adapter and "--nav_graph /rmf/nav_graphs/ward_fleet.yaml" in adapter
    for name in ("rmf-fleet-manager", "rmf-fleet-adapter"):
        assert any(volume.endswith("/fleet/rmf:/rmf:ro") for volume in services[name]["volumes"])


def test_adapter_reaches_the_manager_on_the_address_in_the_yaml():
    services = _compose()
    assert services["rmf-fleet-adapter"]["network_mode"] == "service:rmf-fleet-manager"
    assert "rmf-fleet-manager" in services["rmf-fleet-adapter"]["depends_on"]


def test_override_hardcodes_no_rmw_and_passes_the_environment_through():
    files = generated_files(RUNNERS)
    text = files["docker-compose.rmf.yml"].decode("utf-8")
    assert "rmw_" not in text
    assert "RMW_IMPLEMENTATION=" not in text and "RMW_IMPLEMENTATION:" not in text
    for name, service in _compose(RUNNERS).items():
        if name.startswith("rmf-"):
            assert set(PASS_THROUGH_ENV) <= set(service["environment"]), name  # bare names: no values
            assert all("=" not in item for item in service["environment"])
            assert {"RMW_IMPLEMENTATION", "ZENOH_ROUTER_CONFIG_URI", "ZENOH_SESSION_CONFIG_URI"} <= set(
                service["environment"])
            env_file = service["env_file"][0]
            assert env_file["path"].endswith("/deploy/dds/fleet.env") and env_file["required"] is False


def test_fleet_runners_are_switched_off_by_environment_not_removed():
    services = _compose(RUNNERS)
    assert services["cart-a"] == {"environment": {
        "DOCTOR_ROS_RMF_MODE": "1", "DOCTOR_ROS_RMF_DISABLE_NODES": "mission_runner"}}
    assert services["cart-b"]["environment"]["DOCTOR_ROS_RMF_DISABLE_NODES"] == "mission_runner,task_executor"
    # Only environment is touched: no profiles, replicas, command or deploy keys that would delete a service.
    assert all(set(services[name]) == {"environment"} for name in RUNNERS)


def test_without_runners_the_override_names_no_base_service():
    assert {name for name in _compose() if not name.startswith("rmf-")} == set()


# -- the scripts ------------------------------------------------------------------------------

def test_scripts_are_generic_and_use_lf_with_a_shebang():
    files = generated_files()
    for name in ("fleet_manager.py", "dispatch.py"):
        content = files[name]
        assert content.startswith(b"#!/usr/bin/env python3\n") and b"\r" not in content, name
        assert not FORBIDDEN.search(content.decode("utf-8")), name
    for resource in ("rmf_fleet_manager.py", "rmf_dispatch.py"):
        assert b"\r" not in (DATA / resource).read_bytes(), resource
    assert not FORBIDDEN.search(generated_files(RUNNERS)["docker-compose.rmf.yml"].decode("utf-8"))
    runtime = (DATA.parent / "fleet" / "runtime.py").read_text(encoding="utf-8")
    assert not FORBIDDEN.search(runtime)


def test_staged_scripts_are_recorded_100755(tmp_path):
    def git(*args):
        return subprocess.run(("git", *args), cwd=tmp_path, check=True, capture_output=True, text=True).stdout

    git("init", "-q")
    git("config", "core.filemode", "false")
    paths = []
    for name, content in generated_files().items():
        target = tmp_path / "migration/fleet/rmf" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        paths.append(f"migration/fleet/rmf/{name}")
    GitRepositoryAdapter(tmp_path).stage(tuple(paths))
    modes = {line.split()[-1]: line.split()[0] for line in git("ls-files", "-s").splitlines()}
    assert modes["migration/fleet/rmf/fleet_manager.py"] == "100755"
    assert modes["migration/fleet/rmf/dispatch.py"] == "100755"
    assert modes["migration/fleet/rmf/docker-compose.rmf.yml"] == "100644"
    assert modes["migration/fleet/rmf/fleet_adapter.yaml"] == "100644"


# -- finding the fleet's own runner nodes ----------------------------------------------------------

ROS1_LAUNCH = """<launch>
  <node pkg="nav" type="move_base" name="move_base"/>
  <node pkg="fleet" type="mission_runner.py" name="runner"/>
  <node pkg="fleet" type="trip_scheduler.py"/>
</launch>"""
ROS2_XML = '<launch><node pkg="x" exec="task_executor" name="exec"/><node pkg="x" exec="nav"/></launch>'
ROS2_PY = "Node(package='x', executable='mission_runner', name='m')\nNode(package='x', executable='amcl')"


def test_runner_nodes_are_found_in_ros1_ros2_and_python_launch_files():
    assert runner_nodes("a.launch", ROS1_LAUNCH) == ("runner", "trip_scheduler")
    assert runner_nodes("a.launch.xml", ROS2_XML) == ("exec",)
    assert runner_nodes("a.launch.py", ROS2_PY) == ("mission_runner",)
    assert runner_nodes("a.launch", "<launch><node pkg='p' type='move_base'/></launch>") == ()
    assert runner_nodes("a.launch", "not xml") == ()


class _Files:
    def __init__(self, files):
        self.files = files

    def read_text(self, path):
        return self.files[path]


def test_services_are_matched_to_their_launch_files_through_the_compose_commands():
    compose = {"services": {
        "cart-a": {"command": "ros2 launch fleet robot.launch.xml name:=a"},
        "cart-b": {"command": ["roslaunch", "fleet", "robot.launch"]},
        "sim": {"command": "ros2 launch fleet world.launch.xml"},
        "other": {"command": "sleep 1"},
    }}
    files = _Files({"docker-compose.yaml": yaml.safe_dump(compose), "l/robot.launch.xml": ROS2_XML,
                    "l/robot.launch": ROS1_LAUNCH, "l/world.launch.xml": "<launch><node pkg='w' exec='gz'/></launch>"})
    inventory = [{"category": "compose", "path": "docker-compose.yaml"},
                 {"category": "launch", "path": "l/robot.launch.xml"}, {"category": "launch", "path": "l/robot.launch"},
                 {"category": "launch", "path": "l/world.launch.xml"}]
    assert find_runners(files, inventory, SafeYamlParser()) == {"cart-a": ("exec",), "cart-b": ("runner", "trip_scheduler")}


def test_fleet_config_writes_the_runtime_files_and_the_switches_for_the_repository_runners(tmp_path):
    root = write_fleet_repo(tmp_path / "repo")
    (root / "docker-compose.yaml").write_text(yaml.safe_dump({"services": {
        "robot-one": {"command": "ros2 launch fleet robot.launch.xml"}}}), encoding="utf-8")
    (root / "robot.launch.xml").write_text(ROS2_XML, encoding="utf-8")
    analysis = root / "migration/analysis.json"
    import json

    data = json.loads(analysis.read_text(encoding="utf-8"))
    data["inventory"] += [{"category": "compose", "path": "docker-compose.yaml"},
                          {"category": "launch", "path": "robot.launch.xml"}]
    analysis.write_text(json.dumps(data), encoding="utf-8")
    git = FakeGit(root)
    result = FleetConfigService(git).fleet_config(
        FleetConfigRequest(StageContext(root, "main", "ros2-jazzy", "baseline"), ("docs/fleet.xlsx",)))
    assert result.outcome == "success", result.diagnostics
    rmf = root / "migration/fleet/rmf"
    override = yaml.safe_load((rmf / "docker-compose.rmf.yml").read_text(encoding="utf-8"))["services"]
    assert override["robot-one"]["environment"] == {"DOCTOR_ROS_RMF_MODE": "1", "DOCTOR_ROS_RMF_DISABLE_NODES": "exec"}
    staged = set(git.staged[0])
    assert {f"migration/fleet/rmf/{name}" for name in ("fleet_manager.py", "dispatch.py", "docker-compose.rmf.yml")} <= staged


def test_runner_nodes_get_the_rmf_mode_condition_and_nothing_else_changes():
    text = ('<launch>\n  <node pkg="x" exec="task_executor" name="exec"/>\n  <node pkg="x" exec="nav"/>\n'
            '  <node pkg="x" exec="mission_runner" if="$(var sim)"/>\n</launch>')
    gated_text, gated, skipped = gate_runner_nodes(text)
    assert gated == ("exec",) and skipped == ("mission_runner",)
    assert '<node unless="$(env DOCTOR_ROS_RMF_MODE 0)" pkg="x" exec="task_executor" name="exec"/>' in gated_text
    assert '<node pkg="x" exec="nav"/>' in gated_text
    again, gated_again, skipped_again = gate_runner_nodes(gated_text)
    assert again == gated_text and gated_again == () and skipped_again == ("mission_runner",)


def test_a_compose_service_finds_its_launch_file_across_the_migrate_rename():
    compose = {"services": {"cart-a": {"command": "ros2 launch fleet robot.launch.xml"}}}
    files = _Files({"docker-compose.yaml": yaml.safe_dump(compose), "l/robot.launch": ROS1_LAUNCH})
    inventory = [{"category": "compose", "path": "docker-compose.yaml"}, {"category": "launch", "path": "l/robot.launch"}]
    assert find_runners(files, inventory, SafeYamlParser()) == {"cart-a": ("runner", "trip_scheduler")}
