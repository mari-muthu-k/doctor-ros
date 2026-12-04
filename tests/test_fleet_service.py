"""Task 9.1: FleetConfigService and the fleet_config stage commit (fake Git, real temporary files)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from doctor_ros.domain.fleet_profile import FleetConfigRequest
from doctor_ros.domain.models import StageContext
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.services.fleet_config import FleetConfigService
from fakes.fleet import FIXTURE, write_fleet_repo
from fakes.verify import FakeGit

RMF = "migration/fleet/rmf"
PROFILE = "migration/fleet/fleet-profile.yaml"
GENERATED = {
    f"{RMF}/dispatch.py", f"{RMF}/docker-compose.rmf.yml", f"{RMF}/fleet_adapter.yaml",
    f"{RMF}/fleet_manager.py", f"{RMF}/lane_closures.yaml", f"{RMF}/maps/L1.pgm",
    f"{RMF}/nav_graphs/ward_fleet.yaml", f"{RMF}/ward_fleet.building.yaml",
}


def _run(root: Path, *, config=("docs/fleet.xlsx",), git=None, filesystem=None):
    git = git or FakeGit(root)
    service = FleetConfigService(git, filesystem)
    result = service.fleet_config(FleetConfigRequest(StageContext(root, "main", "ros2-jazzy", "baseline"), config))
    return result, git


def _rmf_files(root: Path) -> set[str]:
    base = root / RMF
    return {path.relative_to(root).as_posix() for path in base.rglob("*") if path.is_file()} if base.exists() else set()


def _codes(result) -> set[str]:
    return {item.code for item in result.diagnostics}


def test_complete_profile_generates_open_rmf_files_and_commits_once(tmp_path):
    root = write_fleet_repo(tmp_path / "repo")
    result, git = _run(root)
    assert result.outcome == "success", result.diagnostics
    assert result.committed and git.messages == ["fleet_config: success"]
    assert set(result.generated) == GENERATED == _rmf_files(root)
    staged = set(git.staged[0])
    assert GENERATED | {PROFILE, "migration/fleet/assumptions.md", "migration/fleet/fleet-config.json"} <= staged
    profile = yaml.safe_load((root / PROFILE).read_text(encoding="utf-8"))
    assert profile["charging"]["recharge_threshold"] == {"value": 0.2, "provenance": "default",
                                                         "basis": "recharge_threshold"}
    assert profile["robots"][0]["navigation_stack"]["value"] == "ros2_nav2"
    status = json.loads((root / "migration/fleet/fleet-config.json").read_text(encoding="utf-8"))
    assert status["outcome"] == "success" and set(status["maps"]) == {"maps/ward.yaml", "maps/ward.pgm"}
    assert status["config_inputs"] == ["config/fleet.yaml", "docs/fleet.xlsx"]
    assert result.counts == status["counts"] and len(result.unsupported) == 2
    assert "Outcome: **success**" in (root / "migration/fleet/assumptions.md").read_text(encoding="utf-8")


def test_rerun_keeps_edits_and_is_byte_identical_without_repeating_config(tmp_path):
    root = write_fleet_repo(tmp_path / "repo")
    _run(root)
    profile = yaml.safe_load((root / PROFILE).read_text(encoding="utf-8"))
    profile["charging"]["recharge_threshold"] = {"value": 0.3, "provenance": "provided", "source": "docs/fleet.xlsx"}
    (root / PROFILE).write_text(yaml.safe_dump(profile), encoding="utf-8")
    first, _ = _run(root, config=())
    snapshot = {path: (root / path).read_bytes() for path in _rmf_files(root) | {
        PROFILE, "migration/fleet/assumptions.md", "migration/fleet/fleet-config.json"}}
    second, git = _run(root, config=())
    assert first.outcome == second.outcome == "success", second.diagnostics
    assert {path: (root / path).read_bytes() for path in snapshot} == snapshot
    assert second.committed and git.staged == [] and git.messages == []  # a clean, idempotent no-op
    kept = yaml.safe_load((root / PROFILE).read_text(encoding="utf-8"))
    assert kept["charging"]["recharge_threshold"]["value"] == 0.3
    adapter = yaml.safe_load((root / f"{RMF}/fleet_adapter.yaml").read_text(encoding="utf-8"))
    assert adapter["rmf_fleet"]["recharge_threshold"] == 0.3


def test_missing_analysis_commits_a_failure_pointing_at_analyze(tmp_path):
    root = write_fleet_repo(tmp_path / "repo", analysis=False)
    result, git = _run(root)
    assert result.outcome == "failure" and result.committed
    assert git.messages == ["fleet_config: failure"]
    assert "fleet_interface_missing" in _codes(result)
    assumptions = (root / "migration/fleet/assumptions.md").read_text(encoding="utf-8")
    assert "run analyze first" in assumptions and _rmf_files(root) == set()


@pytest.mark.parametrize("analysis", (None, {"outcome": "failure"}))
def test_fleet_interface_requires_a_completed_analysis_record(tmp_path, analysis):
    root = write_fleet_repo(tmp_path / "repo")
    analysis_path = root / "migration/analysis.json"
    if analysis is None:
        analysis_path.unlink()
    else:
        analysis_path.write_text(json.dumps(analysis), encoding="utf-8")
    before = (root / PROFILE).read_bytes()

    result, git = _run(root)

    assert result.outcome == "failure" and result.committed
    assert git.messages == ["fleet_config: failure"]
    assert "fleet_analysis_incomplete" in _codes(result)
    assert (root / PROFILE).read_bytes() == before
    assert _rmf_files(root) == set()
    assert "run analyze first" in (root / "migration/fleet/assumptions.md").read_text(encoding="utf-8")


def test_missing_profile_writes_the_skeleton_and_generates_nothing(tmp_path):
    root = write_fleet_repo(tmp_path / "repo", profile=None)
    result, git = _run(root)
    assert result.outcome == "failure" and git.messages == ["fleet_config: failure"]
    assert "fleet_profile_missing" in _codes(result) and _rmf_files(root) == set()
    skeleton = yaml.safe_load((root / PROFILE).read_text(encoding="utf-8"))
    assert [robot["id"] for robot in skeleton["robots"]] == ["linen_bot", "meal_bot"]
    assert len(skeleton["traffic"]["waypoints"]) == 5
    assert PROFILE in git.staged[0]


def test_skeleton_then_defaults_succeed_on_the_next_run(tmp_path):
    root = write_fleet_repo(tmp_path / "repo", profile=None)
    _run(root)
    result, _ = _run(root)
    assert result.outcome == "success", result.diagnostics
    assert set(result.generated) == GENERATED - {f"{RMF}/ward_fleet.building.yaml", f"{RMF}/nav_graphs/ward_fleet.yaml"} | {
        f"{RMF}/fleet.building.yaml", f"{RMF}/nav_graphs/fleet.yaml"}


def test_provenance_error_commits_the_failure_and_leaves_the_profile_untouched(tmp_path):
    root = write_fleet_repo(tmp_path / "repo", profile="provenance_broken")
    before = (root / PROFILE).read_bytes()
    result, git = _run(root)
    assert result.outcome == "failure" and git.messages == ["fleet_config: failure"]
    by_field = {item.configured_value: item.code for item in result.diagnostics}
    assert by_field["traffic.waypoints[east]"] == "inferred_source_not_found"
    assert by_field["robots[linen_bot].navigation_stack"] == "inferred_source_missing"
    assert "profile_provenance_invalid" in _codes(result)
    assert (root / PROFILE).read_bytes() == before
    assert "inferred_source_not_found" in (root / "migration/fleet/assumptions.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("profile,check", [
    ("disconnected", "disconnected"),
    ("wall_crossing", "lane_crosses_occupied"),
    ("unsupported_task", "unsupported_task_type"),
])
def test_validation_failure_removes_previous_generated_files(tmp_path, profile, check):
    """Feature: fleet-config, Property 9."""
    root = write_fleet_repo(tmp_path / "repo")
    assert _run(root)[0].outcome == "success"
    assert _rmf_files(root) == GENERATED
    shutil.copyfile(FIXTURE / "profiles" / f"{profile}.yaml", root / PROFILE)
    result, git = _run(root)
    assert result.outcome == "failure" and git.messages == ["fleet_config: failure"]
    assert _rmf_files(root) == set() and result.generated == ()
    assert "fleet_validation_failed" in _codes(result)
    assert {failure.check for failure in result.validation} == {check}
    status = json.loads((root / "migration/fleet/fleet-config.json").read_text(encoding="utf-8"))
    assert status["generated"] == {} and status["validation"][0]["check"] == check


def test_config_paths_outside_the_repository_or_missing_are_rejected(tmp_path):
    root = write_fleet_repo(tmp_path / "repo")
    outside = tmp_path / "elsewhere.xlsx"
    outside.write_bytes(b"x")
    result, git = _run(root, config=(str(outside), "docs/absent.xlsx"))
    assert result.outcome == "failure" and git.messages == ["fleet_config: failure"]
    assert {"config_path_outside_repository", "config_path_missing"} <= _codes(result)
    assert str(outside) not in (root / "migration/fleet/fleet-config.json").read_text(encoding="utf-8")


def test_the_source_documents_behind_config_are_never_read(tmp_path):
    root = write_fleet_repo(tmp_path / "repo")
    reads: list[str] = []

    class SpyFileSystem(FileSystemAdapter):
        def read_text(self, path, encoding="utf-8"):
            reads.append(Path(path).as_posix())
            return super().read_text(path, encoding)

        def read_bytes(self, path):
            reads.append(Path(path).as_posix())
            return super().read_bytes(path)

    result, _ = _run(root, filesystem=SpyFileSystem(root))
    assert result.outcome == "success"
    assert "docs/fleet.xlsx" not in reads and "config/fleet.yaml" not in reads


def test_fleet_of_one_uses_the_same_files_and_robot_entries(tmp_path):
    """Feature: fleet-config, Property 11."""
    two = write_fleet_repo(tmp_path / "two")
    assert _run(two)[0].outcome == "success"
    one = write_fleet_repo(tmp_path / "one")
    interface = yaml.safe_load((one / "migration/fleet/fleet-interface.yaml").read_text(encoding="utf-8"))
    interface["robots"] = [robot for robot in interface["robots"] if robot["robot_id"] == "meal_bot"]
    (one / "migration/fleet/fleet-interface.yaml").write_text(yaml.safe_dump(interface), encoding="utf-8")
    profile = yaml.safe_load((one / PROFILE).read_text(encoding="utf-8"))
    profile["robots"] = [robot for robot in profile["robots"] if robot["id"] == "meal_bot"]
    del profile["state_tracking"]["robots"]["linen_bot"]
    (one / PROFILE).write_text(yaml.safe_dump(profile), encoding="utf-8")
    result, _ = _run(one)
    assert result.outcome == "success", result.diagnostics
    assert _rmf_files(one) == _rmf_files(two)
    load = lambda root: yaml.safe_load((root / f"{RMF}/fleet_adapter.yaml").read_text(encoding="utf-8"))  # noqa: E731
    single, fleet = load(one), load(two)
    assert single["rmf_fleet"]["robots"]["meal_bot"] == fleet["rmf_fleet"]["robots"]["meal_bot"]
    assert set(single) == set(fleet) and set(single["rmf_fleet"]) == set(fleet["rmf_fleet"])
    assert single["reference_coordinates"] == fleet["reference_coordinates"]
    assert (one / RMF / "lane_closures.yaml").read_bytes() == (two / RMF / "lane_closures.yaml").read_bytes()
