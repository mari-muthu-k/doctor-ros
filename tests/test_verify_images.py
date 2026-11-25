"""Task 5.1: bundled Noetic and jazzy-sim images and shared image preparation."""

from __future__ import annotations

import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from doctor_ros.ports.containers import DockerRuntime, PodmanRuntime
from doctor_ros.ports.process import ProcessResult
from doctor_ros.resources import (
    read_jazzy_dockerfile,
    read_jazzy_sim_dockerfile,
    read_noetic_dockerfile,
    read_probe,
)
from doctor_ros.services.build import JAZZY_IMAGE_PREPARER
from doctor_ros.services.images import (
    DEFAULT_JAZZY_SIM_IMAGE,
    DEFAULT_NOETIC_IMAGE,
    jazzy_sim_preparer,
    noetic_preparer,
)

ROOT = Path(__file__).parents[1]
DATA_FILES = ("jazzy.Dockerfile", "noetic.Dockerfile", "jazzy-sim.Dockerfile", "ros1_probe.py", "ros2_probe.py")


class RecordingRunner:
    """Process runner that records argv and fails `image inspect` (image missing)."""

    def __init__(self, *, inspect_exit=1, build_exit=0, missing=False):
        self.calls: list[tuple[str, ...]] = []
        self.inspect_exit = inspect_exit
        self.build_exit = build_exit
        self.missing = missing
        self.dockerfiles: list[str] = []

    def run(self, argv, *, cwd=None, env=None, timeout=None):
        argv = tuple(str(item) for item in argv)
        self.calls.append(argv)
        if self.missing:
            return ProcessResult(argv[0], argv[1:], None, missing_executable=True, stderr="not found")
        if argv[1:3] == ("image", "inspect"):
            return ProcessResult(argv[0], argv[1:], self.inspect_exit)
        if argv[1] == "build":
            dockerfile = Path(argv[argv.index("--file") + 1])
            self.dockerfiles.append(dockerfile.read_text(encoding="utf-8"))
            return ProcessResult(argv[0], argv[1:], self.build_exit, stderr="build failed" if self.build_exit else "")
        return ProcessResult(argv[0], argv[1:], 0)


def test_dockerfiles_contain_the_required_packages():
    noetic = read_noetic_dockerfile()
    assert noetic.startswith("FROM ros:noetic")
    for item in ("gazebo-ros-pkgs", "ros-noetic-navigation", "map-server", "xacro", "catkin", "apt-get update", "rosdep update"):
        assert item in noetic
    sim = read_jazzy_sim_dockerfile()
    assert sim.startswith("FROM ros:jazzy")
    for item in ("ros-jazzy-ros-gz", "ros-jazzy-navigation2", "nav2-bringup", "rosbag2-storage-mcap", "colcon", "rosdep update"):
        assert item in sim
    assert "rm -rf /var/lib/apt/lists" not in sim  # rosdep install needs the lists
    assert read_jazzy_dockerfile().startswith("FROM ros:jazzy")
    assert "def _graph" in read_probe("ros1_probe.py")
    assert "get_publishers_info_by_topic" in read_probe("ros2_probe.py")
    with pytest.raises(ValueError):
        read_probe("../secret.py")


def test_resources_load_without_a_checkout_relative_path(tmp_path):
    script = (
        "from doctor_ros.resources import read_noetic_dockerfile, read_jazzy_sim_dockerfile, read_probe\n"
        "assert 'FROM ros:noetic' in read_noetic_dockerfile()\n"
        "assert 'FROM ros:jazzy' in read_jazzy_sim_dockerfile()\n"
        "assert read_probe('ros2_probe.py')\n"
        "print('ok')\n"
    )
    completed = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ok"


@pytest.mark.parametrize("runtime_class", (DockerRuntime, PodmanRuntime))
@pytest.mark.parametrize(
    "preparer,image,dockerfile,first_line",
    (
        (noetic_preparer(), DEFAULT_NOETIC_IMAGE, "noetic.Dockerfile", "FROM ros:noetic"),
        (jazzy_sim_preparer(), DEFAULT_JAZZY_SIM_IMAGE, "jazzy-sim.Dockerfile", "FROM ros:jazzy"),
    ),
)
def test_first_use_builds_default_image_with_selected_runtime(runtime_class, preparer, image, dockerfile, first_line):
    runner = RecordingRunner()
    runtime = runtime_class(runner)
    diagnostics, operations = [], []
    assert preparer.prepare(runtime, image, runtime.name, diagnostics, operations)
    assert not diagnostics
    assert runner.calls[0] == (runtime.name, "image", "inspect", image)
    build = runner.calls[1]
    assert build[:2] == (runtime.name, "build")
    assert Path(build[build.index("--file") + 1]).name == dockerfile
    assert build[build.index("--tag") + 1] == image
    assert runner.dockerfiles[0].startswith(first_line)
    assert [item["operation"] for item in operations] == ["image_inspect", "image_build"]
    assert operations[1]["dockerfile"] == f"doctor_ros/data/{dockerfile}"


def test_present_image_is_not_rebuilt_and_failures_are_diagnosed():
    runner = RecordingRunner(inspect_exit=0)
    assert noetic_preparer().prepare(DockerRuntime(runner), DEFAULT_NOETIC_IMAGE, "docker", [], [])
    assert len(runner.calls) == 1

    diagnostics: list = []
    failing = RecordingRunner(build_exit=1)
    assert not jazzy_sim_preparer().prepare(DockerRuntime(failing), DEFAULT_JAZZY_SIM_IMAGE, "docker", diagnostics, [])
    assert diagnostics[0].code == "image_unavailable"
    assert diagnostics[0].stage == "verify"

    diagnostics = []
    assert not noetic_preparer().prepare(DockerRuntime(RecordingRunner(missing=True)), DEFAULT_NOETIC_IMAGE, "docker",
                                         diagnostics, [])
    assert diagnostics[0].code == "runtime_unavailable"

    diagnostics = []
    custom = RecordingRunner(inspect_exit=1)
    assert noetic_preparer().prepare(DockerRuntime(custom), "my/noetic:1", "docker", diagnostics, []) is True
    assert custom.calls[-1] == ("docker", "pull", "my/noetic:1")


def test_build_service_keeps_using_the_jazzy_dockerfile():
    assert JAZZY_IMAGE_PREPARER.dockerfile_resource == "jazzy.Dockerfile"
    assert JAZZY_IMAGE_PREPARER.stage == "build"


def test_built_distributions_contain_the_verify_data_files():
    wheels = sorted((ROOT / "dist").glob("*.whl"))
    sdists = sorted((ROOT / "dist").glob("*.tar.gz"))
    if not wheels or not sdists:
        pytest.skip("build the distributions before inspecting package data")
    with zipfile.ZipFile(wheels[-1]) as archive:
        names = archive.namelist()
        for name in DATA_FILES:
            assert f"doctor_ros/data/{name}" in names
    with tarfile.open(sdists[-1]) as archive:
        names = archive.getnames()
        for name in DATA_FILES:
            assert any(item.endswith(f"/src/doctor_ros/data/{name}") for item in names)
