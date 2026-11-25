"""Task 1.1: deploy and report models and their stage boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest

from doctor_ros.domain.deploy import (
    BridgeEntry,
    DemoPhase,
    DeployRequest,
    DeployResult,
    QosChoice,
    RobotGate,
    RolloutStep,
    UnsupportedEntry,
)
from doctor_ros.domain.models import StageContext
from doctor_ros.domain.paths import ArtifactPolicy
from doctor_ros.services.staging import StageCommitter
from fakes.verify import FakeGit

QOS = QosChoice("reliable", "volatile", "keep_last", 10, "default:state")


def _context(root: Path) -> StageContext:
    return StageContext(root, "main", "ros2-jazzy", "baseline")


@pytest.mark.parametrize("item", (
    RobotGate("r1", "PARTIAL", "ros1_move_base", True, None, ("latency_ms",)),
    RobotGate("r2", "missing", "ros1_move_base", False, "robot_not_verified"),
    QOS,
    BridgeEntry("/r1/odom", "nav_msgs/Odometry", "nav_msgs/msg/Odometry", "1_to_2", QOS, "profile", "/r1/odometry"),
    UnsupportedEntry("r1", "/r1/move_base", "action", "ros1_bridge_actions_unsupported", "NavigateToPose"),
    RolloutStep(1, "r1", "PASS", ("a",), ("b",), ("c",), "d", ("e",), {"r2": "ros1_move_base", "r1": "ros2_nav2"},
                ("w",), ("f",)),
    DemoPhase(0, None, {"r2": "ros1_move_base", "r1": "ros1_move_base"}, ("ros1-r2", "ros1-r1")),
))
def test_models_round_trip_through_plain_data(item):
    assert type(item).from_dict(item.to_dict()) == item


def test_models_reject_unknown_enums():
    with pytest.raises(ValueError):
        QosChoice("sometimes", "volatile", "keep_last", 1, "x")
    with pytest.raises(ValueError):
        QosChoice("reliable", "volatile", "keep_last", 0, "x")
    with pytest.raises(ValueError):
        RobotGate("r1", "MAYBE", "ros1_move_base", False)
    with pytest.raises(ValueError):
        BridgeEntry("/t", "a/B", "a/msg/B", "both", QOS, "x")
    with pytest.raises(ValueError):
        DeployRequest(_context(Path(".")), "cloud")


def test_ordered_fields_are_sorted_and_results_carry_defaults(tmp_path):
    step = RolloutStep(1, "r1", "PASS", (), (), (), "", (), {"z": "ros1_move_base", "a": "ros2_nav2"})
    assert list(step.fleet) == ["a", "z"]
    phase = DemoPhase(1, "r1", {}, ("ros2-r1", "ros1-b"))
    assert phase.profiles == ("ros1-b", "ros2-r1")
    result = DeployResult("failure")
    assert result.artifact_paths == ("migration/deploy/deploy-settings.yaml", "migration/deploy/deploy.json")
    assert DeployRequest(_context(tmp_path)).target == "site"


@pytest.mark.parametrize("path", (
    "migration/deploy/deploy.json",
    "migration/deploy/bridge/r1.yaml",
    "migration/deploy/demo/scripts/demo_robot.py",
    "migration/report.html",
))
def test_deploy_stage_allows_only_its_directory_and_the_report(path):
    assert ArtifactPolicy().is_allowed("deploy", path)


@pytest.mark.parametrize("path", (
    "migration/fleet/rmf/fleet_adapter.yaml",
    "migration/fleet/fleet-profile.yaml",
    "migration/verification.json",
    "migration/deploy",
    "src/robot.py",
    "../migration/deploy/x",
))
def test_deploy_stage_rejects_everything_else(path):
    assert not ArtifactPolicy().is_allowed("deploy", path)


def test_report_stage_allows_only_the_report_file():
    policy = ArtifactPolicy()
    assert policy.allowed_paths("report") == frozenset({"migration/report.html"})
    assert policy.is_allowed("report", "migration/report.html")
    for path in ("migration/report.md", "migration/deploy/deploy.json", "migration/analysis.json", "report.html"):
        assert not policy.is_allowed("report", path)
    assert not policy.is_allowed("migrate", "migration/report.html", source_path=True)
    for stage in ("analyze", "migrate", "build", "verify", "fleet_config", "deploy"):
        assert policy.is_allowed(stage, "migration/report.html")


def test_deploy_commit_is_bounded_and_keeps_existing_messages(tmp_path):
    git = FakeGit(tmp_path)
    committer = StageCommitter(git)
    result = committer.commit_deploy(_context(tmp_path), "incomplete", ["migration/deploy/deploy.json"])
    assert result.committed and git.messages == ["deploy: incomplete"]
    assert git.staged == [("migration/deploy/deploy.json",)]

    git.dirty = {"migration/deploy/rollout.md", "migration/report.html"}
    assert committer.commit(_context(tmp_path), "deploy", "success").committed
    assert git.staged[-1] == ("migration/deploy/rollout.md", "migration/report.html")

    git.dirty = {"migration/fleet/fleet-profile.yaml"}
    rejected = committer.commit(_context(tmp_path), "deploy", "success")
    assert not rejected.committed and rejected.diagnostics[0].code == "artifact_policy_violation"

    assert committer.commit_fleet_config(_context(tmp_path), "success", ["migration/fleet/fleet-config.json"]).committed
    assert committer.commit_verify(_context(tmp_path), "failure", ["migration/verification.json"]).committed
    assert git.messages[-2:] == ["fleet_config: success", "verify: failure"]
    with pytest.raises(ValueError):
        committer.commit(_context(tmp_path), "report", "success", ["migration/report.html"])
