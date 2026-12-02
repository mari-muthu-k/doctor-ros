"""End to end: analyze and migrate a copy of examples/hospital_fleets (spec 12-full-convert, task 9.2).

The build step uses the fake container runtime of the fixture e2e test. A real Docker
build only runs with ``DOCTOR_ROS_E2E_DOCKER=1`` and an available ``docker`` command.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest

from doctor_ros.cli import ServiceContainer, main
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.analysis import AnalysisService
from doctor_ros.services.build import BuildService
from doctor_ros.services.migration import MigrationService
from doctor_ros.services.scope import ScopeStatusProvider

from test_fixture_migration_e2e import FakeJazzyRuntime

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "hospital_fleets"
PACKAGE = "src/hospital_fleets"
TODO_FILES = {
    f"{PACKAGE}/move_base_hospital.launch.xml",
    f"{PACKAGE}/scripts/build_map.py",
    f"{PACKAGE}/scripts/corridor_watch.py",
}
ROS1_USE = re.compile(r"^\s*(?:import\s+(?:rospy|actionlib|tf)\b|from\s+(?:rospy|actionlib|tf|move_base_msgs|actionlib_msgs|gazebo_msgs)\b)|\b(?:rospy|actionlib)\.")

pytestmark = pytest.mark.skipif(not EXAMPLE.is_dir(), reason="examples/hospital_fleets is missing")


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(("git", *arguments), cwd=root, text=True, capture_output=True, check=True).stdout.strip()


def _tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _factory(runtime_factory):
    def factory(root: Path) -> ServiceContainer:
        git = GitRepositoryAdapter(root)
        return ServiceContainer(
            AnalysisService(git), MigrationService(git), BuildService(git, container_runtime=runtime_factory()),
            ScopeStatusProvider(),
        )

    return factory


def _run(root: Path, command: str, factory, capsys, codes=(0, 1)) -> dict:
    code = main([command, "--repository", str(root), "--json"], service_factory=factory)
    payload = json.loads(capsys.readouterr().out)
    assert code in codes, payload
    return payload


@pytest.fixture(scope="module")
def migrated(tmp_path_factory):
    root = tmp_path_factory.mktemp("hospital") / "fleet"
    before = _tree(EXAMPLE)
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "ROS 1 hospital fleets")
    _git(root, "branch", "-M", "main")
    return root, before


def test_analyze_migrate_and_build_hospital_fleets(migrated, capsys):
    root, original = migrated
    runtimes: list[FakeJazzyRuntime] = []

    def runtime() -> FakeJazzyRuntime:
        runtimes.append(FakeJazzyRuntime())
        return runtimes[-1]

    factory = _factory(runtime)

    analysis = _run(root, "analyze", factory, capsys, codes=(0,))
    assert analysis["outcome"] == "success"
    assert json.loads((root / "migration/analysis.json").read_text(encoding="utf-8"))["unresolved"] == []

    result = _run(root, "migrate", factory, capsys)
    assert result["outcome"] in {"success", "incomplete"}
    todos = result["data"]["todos"]
    assert len(todos) <= 13
    todo_paths = {todo["source_path"] for todo in todos}
    assert todo_paths <= TODO_FILES
    assert f"{PACKAGE}/move_base_hospital.launch.xml" in todo_paths
    assert todo_paths & {f"{PACKAGE}/scripts/build_map.py", f"{PACKAGE}/scripts/corridor_watch.py"}
    nav2 = [todo for todo in todos if todo["source_path"].endswith("move_base_hospital.launch.xml")]
    assert len(nav2) <= 5
    assert _git(root, "status", "--porcelain") == ""

    # Pinned vendored source.
    repos = (root / "fleet.repos").read_text(encoding="utf-8")
    assert re.search(r"version:\s*[0-9a-f]{40}\b", repos), repos

    # Every migrated Python file compiles; every launch file parses; no old launch names remain.
    for script in sorted(root.rglob("*.py")):
        if "migration" in script.relative_to(root).parts:
            continue
        py_compile.compile(str(script), cfile=str(root.parent / "pyc" / script.name), doraise=True)
    launch_files = sorted(root.rglob("*.launch.xml"))
    assert launch_files
    for launch in launch_files:
        ET.parse(launch)
    assert not list(root.rglob("*.launch"))
    old_launch_names = sorted(Path(name).name for name in original if name.endswith(".launch"))
    assert old_launch_names
    for path in root.rglob("*"):
        if path.is_file() and ".git" not in path.parts and "migration" not in path.relative_to(root).parts:
            if path.suffix in {".py", ".xml", ".yaml", ".yml", ".md", ".sh", ".world", ".xacro", ""}:
                text = path.read_text(encoding="utf-8", errors="ignore")
                for old in old_launch_names:
                    assert not re.search(rf"(?<![\w\-]){re.escape(old)}(?![.\w])", text) or path.name == "README.md", (path, old)

    # No rospy, actionlib or tf usage outside the TODO items.
    for script in sorted((root / PACKAGE).rglob("*.py")):
        relative = script.relative_to(root).as_posix()
        lines = script.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if ROS1_USE.search(line):
                assert relative in TODO_FILES and any("TODO(doctor-ros)" in item for item in lines[max(index - 3, 0): index + 2]), f"{relative}:{index + 1}: {line}"

    # Exec dependencies of the converted launch and Python files are declared.
    manifest = (root / PACKAGE / "package.xml").read_text(encoding="utf-8")
    for dependency in ("nav2_lifecycle_manager", "nav2_bringup", "ros_gz_sim", "ros_gz_bridge", "robot_state_publisher"):
        assert f"<exec_depend>{dependency}</exec_depend>" in manifest or f"<depend>{dependency}</depend>" in manifest, dependency

    build = _run(root, "build", factory, capsys, codes=(0,))
    assert build["outcome"] == "success"

    # The source examples are untouched.
    assert _tree(EXAMPLE) == original


@pytest.mark.skipif(
    os.environ.get("DOCTOR_ROS_E2E_DOCKER") != "1" or shutil.which("docker") is None,
    reason="set DOCTOR_ROS_E2E_DOCKER=1 with docker available to run the real Jazzy build",
)
def test_hospital_fleets_builds_in_the_real_jazzy_container(tmp_path, capsys):
    root = tmp_path / "fleet"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "ROS 1 hospital fleets")
    _git(root, "branch", "-M", "main")

    def factory(repository: Path) -> ServiceContainer:
        git = GitRepositoryAdapter(repository)
        return ServiceContainer(AnalysisService(git), MigrationService(git), BuildService(git), ScopeStatusProvider())

    assert _run(root, "analyze", factory, capsys, codes=(0,))["outcome"] == "success"
    _run(root, "migrate", factory, capsys)
    assert _run(root, "build", factory, capsys, codes=(0,))["outcome"] == "success"
