"""Task 7.1: DeployService and the deploy stage commit (fake Git, real temporary files)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from doctor_ros.domain.deploy import DeployRequest
from doctor_ros.domain.fleet_profile import provided
from doctor_ros.domain.models import StageContext
from doctor_ros.services.deploy import DeployService
from fakes.deploy import refresh_fleet_status, set_stack, write_deploy_repo
from fakes.verify import FakeGit

DEPLOY = "migration/deploy"
SETTINGS = f"{DEPLOY}/deploy-settings.yaml"
STATUS = f"{DEPLOY}/deploy.json"
STACKS = {"alpha": "ros1_move_base", "bravo": "ros1_move_base", "charlie": "ros1_move_base"}
VERDICTS = {"alpha": "PARTIAL", "bravo": "PASS", "charlie": "PASS"}


def _run(root: Path, target: str = "site", git=None):
    git = git or FakeGit(root)
    result = DeployService(git).deploy(DeployRequest(StageContext(root, "main", "ros2-jazzy", "baseline"), target))
    return result, git


def _files(root: Path) -> set[str]:
    base = root / DEPLOY
    return {path.relative_to(root).as_posix() for path in base.rglob("*") if path.is_file()} if base.exists() else set()


def _codes(result) -> set[str]:
    return {item.code for item in result.diagnostics}


def test_success_writes_the_full_tree_and_commits_once(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", STACKS, VERDICTS)
    result, git = _run(root)
    assert result.outcome == "success", result.diagnostics
    assert git.messages == ["deploy: success"] and result.committed
    expected = {SETTINGS, STATUS, f"{DEPLOY}/rollout.md", f"{DEPLOY}/dds/fleet.env"}
    for robot in STACKS:
        expected |= {f"{DEPLOY}/bridge/{robot}.yaml", f"{DEPLOY}/bridge/{robot}.env", f"{DEPLOY}/qos/{robot}.yaml"}
    assert _files(root) == expected
    assert set(git.staged[0]) == expected
    assert [step.robot_id for step in result.rollout] == ["bravo", "charlie", "alpha"]
    status = json.loads((root / STATUS).read_text(encoding="utf-8"))
    assert status["outcome"] == "success" and set(status["generated"]) == expected - {SETTINGS, STATUS}
    assert status["inputs"]["migration/fleet/fleet-profile.yaml"]


def test_aws_target_writes_and_commits_nothing(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", STACKS, VERDICTS)
    result, git = _run(root, "aws")
    assert result.outcome == "failure" and not result.committed
    assert _codes(result) == {"deploy_target_unsupported"}
    assert "Spec 5" in result.diagnostics[0].message and "F9" in result.diagnostics[0].message
    assert git.messages == [] and git.staged == [] and _files(root) == set()


def test_missing_failed_or_stale_fleet_config_commits_failure_and_keeps_only_settings_and_status(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", STACKS, VERDICTS)
    _run(root)
    assert len(_files(root)) > 2
    profile = root / "migration/fleet/fleet-profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    result, git = _run(root)
    assert result.outcome == "failure" and git.messages == ["deploy: failure"]
    assert _codes(result) == {"fleet_config_stale"}
    assert _files(root) == {SETTINGS, STATUS}
    assert json.loads((root / STATUS).read_text(encoding="utf-8"))["diagnostics"] == ["fleet_config_stale"]

    (root / "migration/fleet/fleet-config.json").unlink()
    result, _ = _run(root)
    assert _codes(result) == {"fleet_config_required"} and _files(root) == {SETTINGS, STATUS}


def test_missing_verification_points_at_verify(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", STACKS, VERDICTS, verification=False)
    result, git = _run(root)
    assert _codes(result) == {"verification_missing"} and git.messages == ["deploy: failure"]


def test_failed_robot_gives_incomplete_with_no_step_and_a_kept_bridge(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", STACKS, {**VERDICTS, "charlie": "FAIL"})
    result, git = _run(root)
    assert result.outcome == "incomplete" and git.messages == ["deploy: incomplete"]
    assert [step.robot_id for step in result.rollout] == ["bravo", "alpha"]
    files = _files(root)
    assert f"{DEPLOY}/bridge/charlie.yaml" in files and f"{DEPLOY}/qos/charlie.yaml" not in files
    assert "charlie (FAIL)" in (root / f"{DEPLOY}/rollout.md").read_text(encoding="utf-8")


def test_no_eligible_robot_is_a_failure(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", {"solo": "ros1_move_base"}, {"solo": "UNRESOLVED"})
    result, _ = _run(root)
    assert result.outcome == "failure" and "no_robot_eligible" in _codes(result)
    assert _files(root) == {SETTINGS, STATUS}


def test_missing_topics_blocks_that_robot(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", STACKS, VERDICTS)
    (root / "migration/baseline/alpha/topics.yaml").unlink()
    result, _ = _run(root)
    gates = {item.robot_id: item for item in result.gates}
    assert result.outcome == "incomplete" and gates["alpha"].reason == "topics_missing"
    assert "topics_missing" in _codes(result)


def test_property_7_rerun_after_a_switch_advances_the_plan(tmp_path):
    """Feature: deploy-demo-report, Property 7"""

    root = write_deploy_repo(tmp_path / "repo", STACKS, VERDICTS)
    first, _ = _run(root)
    old = [step.robot_id for step in first.rollout]
    set_stack(root, old[0], "ros2_nav2")
    refresh_fleet_status(root)
    second, _ = _run(root)
    assert [step.robot_id for step in second.rollout] == old[1:]
    assert f"{DEPLOY}/bridge/{old[0]}.yaml" not in _files(root)
    assert f"{DEPLOY}/bridge/{old[0]}.env" not in _files(root)
    assert f"{DEPLOY}/qos/{old[0]}.yaml" in _files(root)
    assert old[0] in {gate.robot_id for gate in second.gates if not gate.pending}


def test_property_8_deploy_files_are_byte_identical_and_portable(tmp_path):
    """Feature: deploy-demo-report, Property 8 (deploy files)"""

    first = write_deploy_repo(tmp_path / "one", STACKS, VERDICTS)
    second = write_deploy_repo(tmp_path / "two", STACKS, VERDICTS)
    _run(first)
    _run(second)
    contents = {path: (first / path).read_bytes() for path in _files(first)}
    assert contents == {path: (second / path).read_bytes() for path in _files(second)}
    for content in contents.values():
        text = content.decode("utf-8")
        assert str(tmp_path) not in text and str(tmp_path).replace("\\", "/") not in text
    rerun, git = _run(first)
    assert rerun.committed and git.messages == [] and git.staged == []


def test_rerun_keeps_edited_settings(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", STACKS, VERDICTS)
    _run(root)
    settings = yaml.safe_load((root / SETTINGS).read_text(encoding="utf-8"))
    settings["ros_domain_id"] = provided(42, SETTINGS)
    (root / SETTINGS).write_text(yaml.safe_dump(settings), encoding="utf-8")
    result, _ = _run(root)
    assert result.outcome == "success"
    assert yaml.safe_load((root / SETTINGS).read_text(encoding="utf-8"))["ros_domain_id"]["value"] == 42
    assert "ROS_DOMAIN_ID=42" in (root / f"{DEPLOY}/dds/fleet.env").read_text(encoding="utf-8")


def test_invalid_settings_fail_with_the_field_path(tmp_path):
    root = write_deploy_repo(tmp_path / "repo", STACKS, VERDICTS)
    _run(root)
    settings = yaml.safe_load((root / SETTINGS).read_text(encoding="utf-8"))
    settings["ros_domain_id"] = provided(500, SETTINGS)
    (root / SETTINGS).write_text(yaml.safe_dump(settings), encoding="utf-8")
    result, _ = _run(root)
    assert result.outcome == "failure" and {"deploy_settings_invalid", "domain_id_out_of_range"} <= _codes(result)
    assert any(item.configured_value == "ros_domain_id" for item in result.diagnostics)
    assert _files(root) == {SETTINGS, STATUS}
