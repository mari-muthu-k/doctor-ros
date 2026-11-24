"""Analysis and Fleet Interface behavior for the ROS 1 fixture workspace."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from doctor_ros.domain.models import AnalysisRequest
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.analysis import (
    AnalysisService,
    NamespaceAwareXmlParser,
    PythonAstParser,
    SafeYamlParser,
)


FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "ros1_noetic"


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)
    return result.stdout.strip()


def _fixture_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    shutil.copytree(FIXTURE_ROOT, root / "ros1_noetic")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    _git(root, "branch", "-M", "main")
    return root


def test_parser_adapters_are_deterministic_and_safe():
    python = "import rospy\nvalue = rospy.get_param('~map_frame', 'map')\n"
    assert ast.dump(PythonAstParser().parse(python, path="node.py"), include_attributes=True) == ast.dump(PythonAstParser().parse(python, path="node.py"), include_attributes=True)
    launch = '<launch xmlns="urn:test"><group ns="/robot"><param name="x" value="1"/></group></launch>'
    assert NamespaceAwareXmlParser().parse(launch, path="robot.launch").find("group").tag == "group"
    assert SafeYamlParser().parse("robots:\n  - id: robot_1\n", path="fleet.yaml")["robots"][0]["id"] == "robot_1"


@pytest.mark.parametrize("package", ["python_fleet_bot", "cpp_fleet_bot"])
def test_analysis_inventory_contains_each_fixture_input(tmp_path: Path, package: str):
    root = _fixture_repo(tmp_path)
    result = AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))
    assert result.succeeded
    inventory_paths = {str(item["path"]) for item in result.inventory}
    expected = {
        f"ros1_noetic/{package}/{relative.relative_to(root / 'ros1_noetic' / package).as_posix()}"
        for relative in (root / "ros1_noetic" / package).rglob("*")
        if relative.is_file()
        and relative.suffix.lower() in {".py", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".msg", ".srv", ".action", ".launch", ".yaml", ".yml", ".xml", ".pgm"}
    }
    assert expected <= inventory_paths
    assert result.fleet_interface is not None
    assert result.fleet_interface.is_single_robot
    robot = result.fleet_interface.robots[0]
    assert robot.namespace == "/robot_1"
    assert {"map", "odom", "base_link"} <= set(robot.frames)
    assert any(endpoint.kind == "action" and endpoint.message_type for endpoint in robot.endpoints)
    assert any(endpoint.qos.get("queue_size") == "10" for endpoint in robot.endpoints)
    assert {record.detected_format for record in result.fleet_interface.fleet_configuration} == {"yaml"}


def test_analysis_writes_exact_artifacts_and_protects_source_branch(tmp_path: Path):
    root = _fixture_repo(tmp_path)
    adapter = GitRepositoryAdapter(root)
    source_head = adapter.head_commit("main")
    result = AnalysisService(adapter).analyze(AnalysisRequest(root))
    assert result.succeeded
    assert adapter.active_branch() == "ros2-jazzy"
    assert adapter.is_clean()
    assert _git(root, "log", "-1", "--pretty=%s") == "analyze: success"
    assert {path.relative_to(root).as_posix() for path in (root / "migration").rglob("*") if path.is_file()} == {
        "migration/analysis.md",
        "migration/analysis.json",
        "migration/fleet/fleet-interface.yaml",
        "migration/migration-state.yaml",
    }
    _git(root, "checkout", "-q", "main")
    assert adapter.head_commit() == source_head
    assert not (root / "migration" / "analysis.json").exists()
    assert (root / ".git" / "doctor-ros" / "state.yaml").exists()


def test_partial_analysis_preserves_successes_and_records_unresolved_input(tmp_path: Path):
    root = _fixture_repo(tmp_path)
    broken = root / "ros1_noetic" / "python_fleet_bot" / "config" / "broken_fleet.yaml"
    broken.write_text("fleet: [not: valid", encoding="utf-8")
    _git(root, "add", str(broken.relative_to(root)))
    _git(root, "commit", "-qm", "broken fixture")
    result = AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))
    assert result.outcome == "incomplete"
    assert result.fleet_interface is not None
    assert result.fleet_interface.robots
    records = [record for record in result.fleet_interface.fleet_configuration if record.path.endswith("broken_fleet.yaml")]
    assert len(records) == 1
    assert records[0].detected_format is None
    assert records[0].unresolved_reason
    assert any(item["source_location"]["path"].endswith("broken_fleet.yaml") for item in result.data["unresolved"])
    payload = json.loads((root / "migration" / "analysis.json").read_text(encoding="utf-8"))
    assert payload["outcome"] == "incomplete"
    assert GitRepositoryAdapter(root).is_clean()
