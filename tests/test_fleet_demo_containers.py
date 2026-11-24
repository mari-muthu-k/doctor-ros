"""Opt-in simulated fleet demo: ``uv run pytest -m fleet_demo``.

The test deploys the fleet fixture, prepares the demo images from the bundled
Dockerfiles (or uses prepared ones from ``DOCTOR_ROS_RMF_IMAGE`` and
``DOCTOR_ROS_BRIDGE_IMAGE``), and runs every phase of
``migration/deploy/demo/phases.json`` with ``docker compose`` or
``podman compose``. At every phase every robot must report state on the
Open-RMF ``fleet_states`` topic, the robot switched in that phase must finish
one ``go-to-place`` task, and no other robot's state may pause for longer
than ``state_timeout_s`` while it switches. It is deselected from the default
suite by the ``addopts`` in pyproject.toml and needs Docker or Podman.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from doctor_ros.deploy.demo import BRIDGE_IMAGE, JAZZY_IMAGE, NOETIC_IMAGE, RMF_IMAGE
from doctor_ros.domain.deploy import DeployRequest
from doctor_ros.domain.models import StageContext
from doctor_ros.ports.containers import DockerRuntime, PodmanRuntime
from doctor_ros.services.build import JAZZY_IMAGE_PREPARER
from doctor_ros.services.deploy import DeployService
from doctor_ros.services.images import noetic_preparer, rmf_demo_preparer, ros1_bridge_preparer
from doctor_ros.deploy.demo import demo_files
from fakes.deploy import write_fleet_deploy_repo
from fakes.verify import FakeGit

pytestmark = pytest.mark.fleet_demo

RUNTIME = next((name for name in ("docker", "podman") if shutil.which(name)), None)
STATE_TIMEOUT_S = 5.0
TASK_TIMEOUT_S = 300.0
# The fixture waypoints the go-to-place tasks target (tests/fixtures/fleet/profiles/complete.yaml).
WAYPOINTS = {"east": (9.0, 4.5), "west": (1.0, 4.5)}
SAMPLER = r"""
import json, sys, time
import rclpy
from rmf_fleet_msgs.msg import FleetState
duration = float(sys.argv[1])
rclpy.init()
node = rclpy.create_node("doctor_ros_demo_sampler")
seen = {}
def on_state(message):
    now = time.monotonic()
    for robot in message.robots:
        entry = seen.setdefault(robot.name, {"last": now, "max_gap": 0.0, "x": 0.0, "y": 0.0})
        entry["max_gap"] = max(entry["max_gap"], now - entry["last"])
        entry.update(last=now, x=robot.location.x, y=robot.location.y)
node.create_subscription(FleetState, "fleet_states", on_state, 10)
end = time.monotonic() + duration
while time.monotonic() < end:
    rclpy.spin_once(node, timeout_sec=0.1)
print(json.dumps({name: {"max_gap": value["max_gap"], "x": value["x"], "y": value["y"]}
                  for name, value in seen.items()}))
"""


def _compose(demo: Path, *arguments: str, check: bool = True, timeout: float = 900) -> subprocess.CompletedProcess:
    completed = subprocess.run([RUNTIME, "compose", "-f", str(demo / "compose.yaml"), *arguments], cwd=demo,
                               capture_output=True, text=True, check=False, timeout=timeout)
    if check:
        assert completed.returncode == 0, completed.stdout + completed.stderr
    return completed


def _sample(demo: Path, duration: float, profiles: list[str]) -> subprocess.Popen:
    flags = [item for profile in profiles for item in ("--profile", profile)]
    return subprocess.Popen(
        [RUNTIME, "compose", "-f", str(demo / "compose.yaml"), *flags, "exec", "-T", "rmf", "bash", "-lc",
         f"source /opt/ros/jazzy/setup.bash && python3 - {duration} <<'EOF'\n{SAMPLER}\nEOF"],
        cwd=demo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _result(process: subprocess.Popen) -> dict:
    stdout, stderr = process.communicate(timeout=TASK_TIMEOUT_S + 120)
    assert process.returncode == 0, stdout + stderr
    return json.loads(stdout.strip().splitlines()[-1])


def _prepare_images() -> None:
    runtime = DockerRuntime() if RUNTIME == "docker" else PodmanRuntime()
    overrides = {RMF_IMAGE: os.environ.get("DOCTOR_ROS_RMF_IMAGE"), BRIDGE_IMAGE: os.environ.get("DOCTOR_ROS_BRIDGE_IMAGE")}
    for image, prepared in overrides.items():
        if prepared:
            subprocess.run([RUNTIME, "tag", prepared, image], check=True)
    preparers = {NOETIC_IMAGE: noetic_preparer("deploy"), JAZZY_IMAGE: JAZZY_IMAGE_PREPARER,
                 RMF_IMAGE: rmf_demo_preparer(), BRIDGE_IMAGE: ros1_bridge_preparer()}
    for image, preparer in preparers.items():
        diagnostics, operations = [], []
        assert preparer.prepare(runtime, image, RUNTIME, diagnostics, operations), diagnostics


@pytest.fixture
def deployed(tmp_path: Path) -> Path:
    if RUNTIME is None:
        pytest.skip("Docker or Podman is required for the fleet demo")
    if subprocess.run([RUNTIME, "compose", "version"], capture_output=True, check=False).returncode != 0:
        pytest.skip(f"{RUNTIME} compose is required for the fleet demo")
    root = write_fleet_deploy_repo(tmp_path / "repo")
    result = DeployService(FakeGit(root), demo_generator=demo_files).deploy(
        DeployRequest(StageContext(root, "main", "ros2-jazzy", "baseline")))
    assert result.outcome == "success", result.diagnostics
    _prepare_images()
    return root / "migration/deploy/demo"


def test_simulated_fleet_switches_robots_one_at_a_time(deployed: Path):
    phases = json.loads((deployed / "phases.json").read_text(encoding="utf-8"))
    fleet = phases["fleet"]
    targets = {"linen_bot": "east", "meal_bot": "west"}
    try:
        first = phases["phases"][0]
        _compose(deployed, *[item for profile in first["profiles"] for item in ("--profile", profile)], "up", "-d")
        time.sleep(20)
        state = _result(_sample(deployed, 10, first["profiles"]))
        assert set(state) == set(first["stacks"]), state
        for previous, phase in zip(phases["phases"], phases["phases"][1:]):
            robot = phase["switched_robot"]
            sampler = _sample(deployed, 60, phase["profiles"])
            _compose(deployed, "--profile", f"ros1-{robot}", "rm", "-sf", f"{robot}-ros1", f"{robot}-bridge")
            _compose(deployed, *[item for profile in phase["profiles"] for item in ("--profile", profile)], "up", "-d")
            during = _result(sampler)
            assert set(during) == set(phase["stacks"]), during
            for other, entry in during.items():
                if other != robot:
                    assert entry["max_gap"] <= STATE_TIMEOUT_S, (other, entry)
            flags = [item for profile in phase["profiles"] for item in ("--profile", profile)]
            _compose(deployed, *flags, "exec", "-T", "rmf", "bash", "-lc",
                     "source /opt/ros/jazzy/setup.bash && ros2 run rmf_demos_tasks dispatch_go_to_place "
                     f"-F {fleet} -R {robot} -p {targets[robot]}")
            arrived = _result(_sample(deployed, TASK_TIMEOUT_S, phase["profiles"]))
            x, y = WAYPOINTS[targets[robot]]
            assert robot in arrived, arrived
            assert ((arrived[robot]["x"] - x) ** 2 + (arrived[robot]["y"] - y) ** 2) ** 0.5 <= 1.0, arrived[robot]
    finally:
        _compose(deployed, "--profile", "*", "down", "--remove-orphans", check=False)
