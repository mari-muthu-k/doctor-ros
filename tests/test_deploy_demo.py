"""Task 11.1: the simulated fleet demo generator (no Docker, ROS or Open-RMF)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from hypothesis import given, settings as hsettings, strategies as st

from doctor_ros.deploy.demo import compose, demo_files, phases
from doctor_ros.deploy.rollout import plan
from doctor_ros.deploy.settings import skeleton
from doctor_ros.domain.deploy import RobotGate
from doctor_ros.domain.fleet_profile import FleetProfile
from doctor_ros.domain.models import StageContext
from doctor_ros.resources import bundled_resource
from fakes.deploy import deploy_profile

CONTEXT = StageContext(Path("."), "main", "ros2-jazzy", "baseline")


def _scenario(spec):
    gates = tuple(RobotGate(robot, verdict, stack, verdict in ("PASS", "PARTIAL")) for robot, verdict, stack in spec)
    profile = FleetProfile(deploy_profile({robot: stack for robot, _, stack in spec}))
    steps = plan(gates, skeleton([gate.robot_id for gate in gates]), CONTEXT)
    return profile, gates, steps


def test_a_fleet_of_one_pending_robot_has_exactly_two_phases():
    profile, gates, steps = _scenario([("solo", "PASS", "ros1_move_base")])
    result = phases(gates, steps)
    assert [phase.index for phase in result] == [0, 1]
    assert result[0].profiles == ("ros1-solo",) and result[1].profiles == ("ros2-solo",)
    assert result[1].switched_robot == "solo"


@hsettings(max_examples=100, deadline=None)
@given(st.lists(st.tuples(st.sampled_from(["PASS", "PARTIAL", "FAIL"]),
                          st.sampled_from(["ros1_move_base", "ros2_nav2"])), min_size=1, max_size=5))
def test_n_steps_give_n_plus_one_phases_each_switching_one_robot(spec):
    profile, gates, steps = _scenario([(f"r{index}", verdict, stack) for index, (verdict, stack) in enumerate(spec)])
    result = phases(gates, steps)
    assert len(result) == len(steps) + 1
    blocked = {gate.robot_id for gate in gates if not gate.eligible}
    for before, after in zip(result, result[1:]):
        changed = {robot for robot in before.stacks if before.stacks[robot] != after.stacks[robot]}
        assert changed == {after.switched_robot}
        assert not changed & blocked
    for phase in result:
        expected = {f"{'ros2' if stack == 'ros2_nav2' else 'ros1'}-{robot}" for robot, stack in phase.stacks.items()}
        assert set(phase.profiles) == expected
    services = compose(profile, gates, steps)["services"]
    declared = {name for service in services.values() for name in service.get("profiles", ())}
    assert {name for phase in result for name in phase.profiles} <= declared


def test_compose_uses_relative_paths_and_image_names_only():
    profile, gates, steps = _scenario([("a", "PASS", "ros1_move_base"), ("b", "FAIL", "ros1_move_base"),
                                       ("c", "PASS", "ros2_nav2")])
    document = compose(profile, gates, steps)
    services = document["services"]
    assert set(services) == {"rmf", "a-ros1", "a-bridge", "a-ros2", "b-ros1", "b-bridge", "c-ros2"}
    for service in services.values():
        assert ":" in service["image"] and "/" not in service["image"].split(":")[0]
        for volume in service.get("volumes", ()):
            assert volume.startswith(("./", "../"))
        for env in service.get("env_file", ()):
            assert env.startswith("../")
    assert services["a-bridge"]["environment"] == {"ROS_MASTER_URI": "http://a-ros1:11311"}
    assert "rosparam load /bridge/a.yaml" in services["a-bridge"]["command"][-1]
    assert "--odom-topic /a/odom" in services["a-ros1"]["command"][-1]


def test_demo_files_are_byte_identical_and_portable(tmp_path):
    profile, gates, steps = _scenario([("a", "PASS", "ros1_move_base"), ("b", "PARTIAL", "ros1_move_base")])
    first = demo_files(profile=profile, gates=gates, steps=steps)
    assert first == demo_files(profile=profile, gates=gates, steps=steps)
    assert set(first) == {"migration/deploy/demo/compose.yaml", "migration/deploy/demo/phases.json",
                          "migration/deploy/demo/scripts/demo_robot.py",
                          "migration/deploy/demo/scripts/demo_fleet_adapter.py"}
    for name in ("demo_robot.py", "demo_fleet_adapter.py"):
        assert first[f"migration/deploy/demo/scripts/{name}"] == bundled_resource(name).read_bytes()
    for path in ("migration/deploy/demo/compose.yaml", "migration/deploy/demo/phases.json"):
        text = first[path].decode("utf-8")
        assert not re.search(r"(^|[\s'\"])(/home|/Users|[A-Za-z]:\\)", text)
        assert str(Path.cwd()) not in text
    data = json.loads(first["migration/deploy/demo/phases.json"])
    assert [phase["switched_robot"] for phase in data["phases"]] == [None, "a", "b"]
    assert yaml.safe_load(first["migration/deploy/demo/compose.yaml"])["name"] == "doctor-ros-demo"


def test_the_deploy_service_writes_the_demo_tree(tmp_path):
    from doctor_ros.domain.deploy import DeployRequest
    from doctor_ros.services.deploy import DeployService
    from fakes.deploy import write_deploy_repo
    from fakes.verify import FakeGit

    root = write_deploy_repo(tmp_path / "repo", {"a": "ros1_move_base"}, {"a": "PASS"})
    service = DeployService(FakeGit(root), demo_generator=demo_files)
    result = service.deploy(DeployRequest(StageContext(root, "main", "ros2-jazzy", "baseline")))
    assert result.outcome == "success", result.diagnostics
    assert (root / "migration/deploy/demo/compose.yaml").is_file()
    assert "migration/deploy/demo/phases.json" in result.generated
