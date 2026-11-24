"""Config and a compose project for a simulated Open-RMF fleet that switches robots one at a time.

Phase 0 runs pending robots on ROS 1 behind their bridges and switched
robots on ROS 2. Phase *k* switches the robot of rollout step *k*; blocked
robots stay on ROS 1 in every phase. ``compose.yaml`` uses only image names
and paths relative to ``migration/deploy/demo/``; each robot stack has a
compose profile (``ros1-<id>`` or ``ros2-<id>``) and ``phases.json`` lists the
profiles that are active in each phase. The demo runs only in the opt-in
``fleet_demo`` test.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from doctor_ros.domain.deploy import DEMO_DIR, ROS1_STACK, ROS2_STACK, BridgeEntry, DemoPhase, RobotGate, RolloutStep
from doctor_ros.domain.fleet_profile import FleetProfile
from doctor_ros.fleet.emit import dump_json, dump_yaml
from doctor_ros.resources import bundled_resource

from .bridge import resolve
from .rollout import initial_stacks

SCRIPTS = ("demo_robot.py", "demo_fleet_adapter.py")
RMF_IMAGE = "doctor-ros-rmf-demo:latest"
BRIDGE_IMAGE = "doctor-ros-ros1-bridge:latest"
NOETIC_IMAGE = "doctor-ros-noetic:latest"
JAZZY_IMAGE = "doctor-ros-jazzy:latest"
PROJECT = "doctor-ros-demo"


def profile_name(robot_id: str, stack: str) -> str:
    return f"{'ros2' if stack == ROS2_STACK else 'ros1'}-{robot_id}"


def phases(gates: Sequence[RobotGate], steps: Sequence[RolloutStep]) -> tuple[DemoPhase, ...]:
    stacks = initial_stacks(gates)
    result = [DemoPhase(0, None, stacks, tuple(profile_name(robot, stack) for robot, stack in stacks.items()))]
    for step in steps:
        result.append(DemoPhase(step.index, step.robot_id, dict(step.fleet),
                                tuple(profile_name(robot, stack) for robot, stack in step.fleet.items())))
    return tuple(result)


def _start(profile: FleetProfile, robot_id: str) -> tuple[float, float]:
    name = profile.robot_value(robot_id, "start") or profile.section_robot_value("charging", robot_id, "charger")
    for waypoint in profile.waypoints():
        if waypoint.get("name") == name:
            return float(waypoint.get("x", 0.0)), float(waypoint.get("y", 0.0))
    return 0.0, 0.0


def _linear(profile: FleetProfile) -> float:
    limits = profile.value("fleet.limits.linear")
    try:
        return float(limits[0] if isinstance(limits, (list, tuple)) else limits)
    except (TypeError, ValueError, IndexError):
        return 0.5


def _shell(*parts: str) -> list[str]:
    return ["bash", "-lc", " && ".join(parts)]


def _robot_command(profile: FleetProfile, robot_id: str, ros: str) -> str:
    namespace = profile.robot_value(robot_id, "namespace") or ""
    odom = resolve(profile.section_robot_value("state_tracking", robot_id, "odometry_topic") or "odom", namespace)
    battery = resolve(profile.section_robot_value("state_tracking", robot_id, "battery_topic") or "battery", namespace)
    x, y = _start(profile, robot_id)
    return (f"python3 /demo/demo_robot.py --ros {ros} --robot {robot_id} --namespace '{namespace}' "
            f"--odom-topic {odom} --battery-topic {battery} --start {x:g},{y:g} --linear {_linear(profile):g}")


def compose(profile: FleetProfile, gates: Sequence[RobotGate], steps: Sequence[RolloutStep]) -> dict[str, Any]:
    fleet = str(profile.value("fleet.name") or "fleet")
    level = next((str(item["name"]) for item in profile.levels() if item.get("name")), "L1")
    services: dict[str, Any] = {
        "rmf": {
            "image": RMF_IMAGE,
            "env_file": ["../dds/fleet.env"],
            "volumes": ["../../fleet/rmf:/rmf:ro", "./scripts:/demo:ro"],
            "command": _shell(
                "source /opt/ros/jazzy/setup.bash",
                f"(ros2 launch rmf_demos common.launch.xml headless:=true use_sim_time:=false "
                f"initial_map:={level} config_file:=/rmf/{fleet}.building.yaml &)",
                f"python3 /demo/demo_fleet_adapter.py --config /rmf/fleet_adapter.yaml "
                f"--nav-graph /rmf/nav_graphs/{fleet}.yaml --level {level}",
            ),
        },
    }
    switching = {step.robot_id for step in steps}
    for gate in sorted(gates, key=lambda item: item.robot_id):
        robot = gate.robot_id
        if gate.pending:
            services[f"{robot}-ros1"] = {
                "image": NOETIC_IMAGE,
                "hostname": f"{robot}-ros1",
                "profiles": [profile_name(robot, ROS1_STACK)],
                "volumes": ["./scripts:/demo:ro"],
                "command": _shell("source /opt/ros/noetic/setup.bash", "(roscore &)", "sleep 3",
                                  _robot_command(profile, robot, "1")),
            }
            services[f"{robot}-bridge"] = {
                "image": BRIDGE_IMAGE,
                "profiles": [profile_name(robot, ROS1_STACK)],
                "env_file": [f"../bridge/{robot}.env"],
                "environment": {"ROS_MASTER_URI": f"http://{robot}-ros1:11311"},
                "volumes": ["../bridge:/bridge:ro"],
                "depends_on": [f"{robot}-ros1"],
                "command": _shell("source /opt/ros1/setup.bash", "sleep 5", f"rosparam load /bridge/{robot}.yaml",
                                  "source /opt/ros/jazzy/setup.bash",
                                  "source /opt/ros1_bridge/install/local_setup.bash",
                                  "ros2 run ros1_bridge parameter_bridge"),
            }
        if not gate.pending or robot in switching:
            services[f"{robot}-ros2"] = {
                "image": JAZZY_IMAGE,
                "profiles": [profile_name(robot, ROS2_STACK)],
                "env_file": ["../dds/fleet.env"],
                "volumes": ["./scripts:/demo:ro", "../qos:/qos:ro"],
                "command": _shell("source /opt/ros/jazzy/setup.bash", _robot_command(profile, robot, "2")),
            }
    return {"name": PROJECT, "services": services}


def demo_files(
    *,
    profile: FleetProfile,
    gates: Sequence[RobotGate],
    steps: Sequence[RolloutStep],
    settings: Mapping[str, Any] | None = None,
    bridges: Mapping[str, Sequence[BridgeEntry]] | None = None,
) -> dict[str, bytes]:
    """The demo tree under ``migration/deploy/demo/``."""

    files = {
        f"{DEMO_DIR}/compose.yaml": dump_yaml(compose(profile, gates, steps)).encode("utf-8"),
        f"{DEMO_DIR}/phases.json": dump_json({
            "schema_version": 1,
            "project": PROJECT,
            "fleet": str(profile.value("fleet.name") or "fleet"),
            "phases": [phase.to_dict() for phase in phases(gates, steps)],
        }).encode("utf-8"),
    }
    for name in SCRIPTS:
        files[f"{DEMO_DIR}/scripts/{name}"] = bundled_resource(name).read_bytes()
    return files


__all__ = ["BRIDGE_IMAGE", "JAZZY_IMAGE", "NOETIC_IMAGE", "PROJECT", "RMF_IMAGE", "compose", "demo_files",
           "phases", "profile_name"]
