"""Task 11.1: the fleet fixture and the end-to-end checkpoint analyze -> fleet-config through the CLI."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from doctor_ros.cli import main
from doctor_ros.domain.fleet_profile import FleetConfigRequest
from doctor_ros.domain.models import StageContext
from doctor_ros.services.fleet_config import FleetConfigService
from fakes.fleet import FIXTURE, write_fleet_repo
from fakes.verify import FakeGit

PROFILE = "migration/fleet/fleet-profile.yaml"
RMF = "migration/fleet/rmf"


def _digest(directory: Path) -> dict[str, str]:
    return {path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(directory.rglob("*")) if path.is_file()}


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(("git", *arguments), cwd=root, text=True, capture_output=True, check=True).stdout.strip()


def _repository(tmp_path: Path) -> Path:
    root = tmp_path / "fleet-repository"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    write_fleet_repo(root, profile=None, analysis=False)
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "ROS 1 fleet with a ward map")
    _git(root, "branch", "-M", "main")
    return root


def _run(root: Path, capsys, *arguments: str) -> tuple[int, dict]:
    code = main([*arguments, "--repository", str(root), "--json"])
    return code, json.loads(capsys.readouterr().out)


def _codes(payload: dict) -> set[str]:
    return {item["code"] for item in payload["diagnostics"]}


def test_analyze_then_fleet_config_skeleton_fill_success_and_failure(tmp_path, capsys):
    fixture_before = _digest(FIXTURE)
    root = _repository(tmp_path)
    source_head = _git(root, "rev-parse", "main")

    code, analysis = _run(root, capsys, "analyze")
    assert analysis["outcome"] in {"success", "incomplete"}, analysis["diagnostics"]
    assert sorted(robot["robot_id"] for robot in analysis["fleet_interface"]["robots"]) == ["linen_bot", "meal_bot"]

    # 1. No profile yet: the skeleton is written and committed, nothing is generated.
    code, first = _run(root, capsys, "fleet-config", "--config", "docs/fleet.xlsx")
    assert code == 1 and first["outcome"] == "failure"
    assert "fleet_profile_missing" in _codes(first)
    assert _git(root, "log", "-1", "--pretty=%s") == "fleet_config: failure"
    assert _git(root, "ls-files", PROFILE) == PROFILE
    assert not (root / RMF).exists()
    assert _git(root, "status", "--porcelain") == ""

    # 2. An external agent fills the profile from the spreadsheet; the run succeeds and commits Open-RMF files.
    shutil.copyfile(FIXTURE / "profiles/complete.yaml", root / PROFILE)
    code, second = _run(root, capsys, "fleet-config", "--config", "docs/fleet.xlsx")
    assert code == 0 and second["outcome"] == "success", second["diagnostics"]
    generated = second["fleet_config"]["generated"]
    assert f"{RMF}/fleet_adapter.yaml" in generated and f"{RMF}/nav_graphs/ward_fleet.yaml" in generated
    assert _git(root, "log", "-1", "--pretty=%s") == "fleet_config: success"
    assert set(_git(root, "ls-files", RMF).splitlines()) == set(generated)
    assert second["fleet_config"]["counts"]["default"] > 0 and len(second["fleet_config"]["unsupported"]) == 2
    assert _git(root, "status", "--porcelain") == ""

    # 3. A rerun without --config is a byte-identical no-op.
    code, again = _run(root, capsys, "fleet-config")
    assert code == 0 and again["fleet_config"] == second["fleet_config"]
    assert _git(root, "log", "-1", "--pretty=%s") == "fleet_config: success"
    assert _git(root, "status", "--porcelain") == ""

    # 4. A lane through the wall fails validation and removes the generated files in the same commit.
    shutil.copyfile(FIXTURE / "profiles/wall_crossing.yaml", root / PROFILE)
    code, broken = _run(root, capsys, "fleet-config")
    assert code == 1 and "fleet_validation_failed" in _codes(broken)
    failure = broken["fleet_config"]["validation"][0]
    assert failure["check"] == "lane_crosses_occupied" and failure["element"] == "lane west->east"
    assert _git(root, "log", "-1", "--pretty=%s") == "fleet_config: failure"
    assert _git(root, "ls-files", RMF) == "" and not any((root / RMF).rglob("*.yaml"))
    assert _git(root, "status", "--porcelain") == ""
    assumptions = (root / "migration/fleet/assumptions.md").read_text(encoding="utf-8")
    assert "lane_crosses_occupied" in assumptions and "Outcome: **failure**" in assumptions

    # Deploy no longer reports a scope status; aws is rejected and the source branch and the fixture are untouched.
    rejected = _run(root, capsys, "deploy", "--target", "aws")[1]
    assert "scope_status" not in rejected and rejected["diagnostics"][0]["code"] == "deploy_target_unsupported"
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD") == "ros2-jazzy"
    _git(root, "checkout", "-q", "main")
    assert _git(root, "rev-parse", "HEAD") == source_head
    assert not (root / "migration").exists()
    assert _digest(FIXTURE) == fixture_before


def _collect(*arguments: str) -> list[str]:
    # Collection only: nothing is executed, so no container is ever started here.
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *arguments],
        cwd=Path(__file__).parents[1], capture_output=True, text=True, check=False,
    )
    return [line.replace("\\", "/") for line in completed.stdout.splitlines() if "::" in line]


def test_default_suite_deselects_the_opt_in_open_rmf_container_test():
    assert _collect("tests/test_fleet_rmf_containers.py") == []
    selected = _collect("-m", "rmf_containers", "tests/test_fleet_rmf_containers.py", "tests/test_fleet_service.py")
    assert selected and all(line.startswith("tests/test_fleet_rmf_containers.py::") for line in selected)
    assert not any("test_fleet_rmf_containers" in line for line in _collect("-m", "ros_containers", "tests"))


@pytest.mark.parametrize("profile,outcome,code", [
    ("complete", "success", None),
    ("minimal", "success", None),
    ("provenance_broken", "failure", "profile_provenance_invalid"),
    ("disconnected", "failure", "fleet_validation_failed"),
    ("wall_crossing", "failure", "fleet_validation_failed"),
    ("unsupported_task", "failure", "fleet_validation_failed"),
])
def test_each_fixture_profile_gives_its_named_outcome(tmp_path, profile, outcome, code):
    fixture_before = _digest(FIXTURE)
    root = write_fleet_repo(tmp_path / "repo", profile=profile)
    result = FleetConfigService(FakeGit(root)).fleet_config(
        FleetConfigRequest(StageContext(root, "main", "ros2-jazzy", "baseline"), ("docs/fleet.xlsx",)))
    assert result.outcome == outcome, result.diagnostics
    if code is not None:
        assert code in {item.code for item in result.diagnostics}
    assert _digest(FIXTURE) == fixture_before
