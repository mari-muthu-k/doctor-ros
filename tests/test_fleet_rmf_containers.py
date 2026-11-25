"""Opt-in Open-RMF check of the generated fleet config: ``uv run pytest -m rmf_containers``.

The test generates the fixture fleet config, mounts it into a ROS 2 Jazzy
container with Docker or Podman, installs the Open-RMF building map tools
and the fleet adapter Python bindings, then loads the building map, the nav
graph and the fleet adapter config with them. It is deselected from the
default suite by the ``addopts`` in pyproject.toml. Set
``DOCTOR_ROS_RMF_IMAGE`` to use a prepared image.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from doctor_ros.fleet.defaults import apply_defaults
from doctor_ros.fleet.generate import generate
from doctor_ros.fleet.maps import load_map
from fakes.fleet import fixture_map, fixture_profile

pytestmark = pytest.mark.rmf_containers

RUNTIME = next((name for name in ("docker", "podman") if shutil.which(name)), None)
IMAGE = os.environ.get("DOCTOR_ROS_RMF_IMAGE", "ros:jazzy")
SCRIPT = r"""
set -e
if ! python3 -c 'import rmf_adapter' 2>/dev/null; then
  apt-get update -qq
  apt-get install -y -qq ros-jazzy-rmf-building-map-tools ros-jazzy-rmf-fleet-adapter-python >/dev/null
fi
source /opt/ros/jazzy/setup.bash
ros2 run rmf_building_map_tools building_map_generator nav /work/ward_fleet.building.yaml /tmp/nav
ls /tmp/nav/*.yaml
python3 - <<'EOF'
import rmf_adapter.easy_full_control as efc
config = efc.FleetConfiguration.from_config_files(
    "/work/fleet_adapter.yaml", "/work/nav_graphs/ward_fleet.yaml")
assert config is not None, "fleet adapter config did not load"
print("fleet adapter config loaded:", config.fleet_name)
EOF
"""


@pytest.fixture
def generated(tmp_path: Path) -> Path:
    if RUNTIME is None:
        pytest.skip("Docker or Podman is required for the Open-RMF container check")
    profile, issues = apply_defaults(fixture_profile())
    assert issues == ()
    text, image = fixture_map()
    for name, content in generate(profile, {"L1": load_map(text, image)}, {"L1": image}).items():
        target = tmp_path / "rmf" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return tmp_path / "rmf"


def test_open_rmf_loads_the_generated_building_map_nav_graph_and_fleet_config(generated: Path):
    completed = subprocess.run(
        [RUNTIME, "run", "--rm", "--mount", f"type=bind,source={generated},target=/work,readonly",
         IMAGE, "bash", "-lc", SCRIPT],
        capture_output=True, text=True, check=False, timeout=1800,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "fleet adapter config loaded: ward_fleet" in completed.stdout
