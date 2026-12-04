"""Open-RMF runtime files generated next to the fleet adapter config.

* the ``fleet_manager`` section of ``fleet_adapter.yaml``: the address and credentials that
  ``rmf_demos_fleet_adapter`` connects to, plus the values ``fleet_manager.py`` reads;
* ``fleet_manager.py`` and ``dispatch.py``: bundled scripts, copied byte for byte (they read
  the robots, namespaces, waypoints and map name from the generated files at run time);
* ``docker-compose.rmf.yml``: a compose override that adds the Open-RMF services.

Reference: ``rmf_demos`` branch ``jazzy``, ``rmf_demos_fleet_adapter`` (``fleet_adapter.py``
reads ``fleet_manager.ip``, ``port``, ``user``, ``password`` and
``robot_state_update_frequency``; ``RobotClientAPI.py`` calls ``/open-rmf/rmf_demos_fm/*``).
Nothing here names a robot, a map or an RMW implementation: robot data comes from the
profile and the compose override only passes the environment through.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from doctor_ros.domain.fleet_profile import FleetProfile
from doctor_ros.resources import bundled_resource

from .emit import dump_yaml

MANAGER_IP = "127.0.0.1"
MANAGER_PORT = 22011
# RobotAPI keeps these and never sends them; they only have to exist in the config.
MANAGER_USER = "doctor_ros"
MANAGER_PASSWORD = "doctor_ros"
DEFAULT_BATTERY_PERCENT = 100.0

RMF_IMAGE = "${DOCTOR_ROS_RMF_IMAGE:-doctor-ros-rmf-demo:latest}"
MIGRATION_DIR = "${DOCTOR_ROS_MIGRATION_DIR:-./migration}"
RMF_MODE_ENV = "DOCTOR_ROS_RMF_MODE"
DISABLE_NODES_ENV = "DOCTOR_ROS_RMF_DISABLE_NODES"
# Passed through from the shell or the base compose project; none has a value here.
PASS_THROUGH_ENV = (
    "RMW_IMPLEMENTATION", "ROS_DOMAIN_ID", "ROS_AUTOMATIC_DISCOVERY_RANGE", "ROS_STATIC_PEERS",
    "ZENOH_ROUTER_CONFIG_URI", "ZENOH_SESSION_CONFIG_URI", "ZENOH_CONFIG_OVERRIDE",
    "ZENOH_ROUTER_CHECK_ATTEMPTS", "RUST_LOG",
)

SCRIPTS = (("fleet_manager.py", "rmf_fleet_manager.py"), ("dispatch.py", "rmf_dispatch.py"))
COMPOSE_NAME = "docker-compose.rmf.yml"

SERVICE_SCHEDULE = "rmf-traffic-schedule"
SERVICE_DISPATCHER = "rmf-task-dispatcher"
SERVICE_MANAGER = "rmf-fleet-manager"
SERVICE_ADAPTER = "rmf-fleet-adapter"


def fleet_manager_section(view: FleetProfile) -> dict[str, Any]:
    """The ``fleet_manager`` block of ``fleet_adapter.yaml`` that ``fleet_manager.py`` serves."""

    rate = view.value("fleet.publish_fleet_state")
    return {
        "ip": MANAGER_IP,
        "port": MANAGER_PORT,
        "user": MANAGER_USER,
        "password": MANAGER_PASSWORD,
        "robot_state_update_frequency": float(rate) if isinstance(rate, (int, float)) else 10.0,
        # Read only by fleet_manager.py; rmf_demos ignores them.
        "default_battery": DEFAULT_BATTERY_PERCENT,
        "pose_source": "amcl_pose",
        "goal_frame": "map",
        "base_frame": "base_link",
        "max_goal_attempts": 10,
        "retry_delay_s": 2.0,
    }


def _shell(command: str) -> list[str]:
    return ["bash", "-lc", f"source /opt/ros/jazzy/setup.bash && {command}"]


def _service(command: str, **extra: Any) -> dict[str, Any]:
    service: dict[str, Any] = {
        "image": RMF_IMAGE,
        "environment": list(PASS_THROUGH_ENV),
        "env_file": [{"path": f"{MIGRATION_DIR}/deploy/dds/fleet.env", "required": False}],
        "command": _shell(command),
    }
    service.update(extra)
    return service


def compose_override(view: FleetProfile, runners: Mapping[str, Sequence[str]] | None = None) -> dict[str, Any]:
    """Compose services for RMF mode, and the switches that turn off the fleet's own runners.

    ``runners`` maps a service of the base compose project to the mission or task runner nodes
    its launch file starts. Those services get ``DOCTOR_ROS_RMF_MODE=1`` and the node names in
    ``DOCTOR_ROS_RMF_DISABLE_NODES``; nothing is removed from the base project.
    """

    fleet = str(view.value("fleet.name"))
    rmf_volume = f"{MIGRATION_DIR}/fleet/rmf:/rmf:ro"
    services: dict[str, Any] = {
        SERVICE_SCHEDULE: _service(
            "(ros2 run rmf_traffic_ros2 rmf_traffic_blockade &) && exec ros2 run rmf_traffic_ros2 rmf_traffic_schedule"),
        SERVICE_DISPATCHER: _service(
            "exec ros2 run rmf_task_ros2 rmf_task_dispatcher", depends_on=[SERVICE_SCHEDULE]),
        SERVICE_MANAGER: _service(
            "exec python3 /rmf/fleet_manager.py --config /rmf/fleet_adapter.yaml",
            volumes=[rmf_volume]),
        # The adapter connects to fleet_manager.ip (127.0.0.1), so it shares the manager's network.
        SERVICE_ADAPTER: _service(
            f"exec ros2 run rmf_demos_fleet_adapter fleet_adapter "
            f"--config_file /rmf/fleet_adapter.yaml --nav_graph /rmf/nav_graphs/{fleet}.yaml",
            volumes=[rmf_volume], network_mode=f"service:{SERVICE_MANAGER}",
            depends_on=[SERVICE_MANAGER, SERVICE_SCHEDULE, SERVICE_DISPATCHER]),
    }
    for service, nodes in sorted((runners or {}).items()):
        services[service] = {"environment": {RMF_MODE_ENV: "1", DISABLE_NODES_ENV: ",".join(sorted(set(nodes)))}}
    return {"services": services}


def runtime_files(view: FleetProfile, runners: Mapping[str, Sequence[str]] | None = None) -> dict[str, bytes]:
    """The scripts and the compose override, keyed by path below ``migration/fleet/rmf/``."""

    files = {name: bundled_resource(resource).read_bytes().replace(b"\r\n", b"\n") for name, resource in SCRIPTS}
    files[COMPOSE_NAME] = (
        "# Open-RMF mode. Add it to the fleet's compose project from the repository root:\n"
        "#   docker compose -f <base compose file> -f migration/fleet/rmf/docker-compose.rmf.yml up\n"
        + dump_yaml(compose_override(view, runners))
    ).encode("utf-8")
    return files


__all__ = ["COMPOSE_NAME", "compose_override", "fleet_manager_section", "runtime_files"]
