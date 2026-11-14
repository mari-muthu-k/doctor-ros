from pathlib import Path

import pytest

from doctor_ros.domain.models import (
    BuildConfiguration,
    Diagnostic,
    FleetInterface,
    InterfaceEndpoint,
    MigrationChange,
    RepositorySnapshot,
    RobotInterface,
    ServiceResult,
    SourceLocation,
    StageContext,
    TodoMarker,
    WorkspaceLayout,
)
from doctor_ros.domain.paths import (
    ArtifactPolicy,
    ArtifactPolicyViolation,
    PathContainmentError,
    RepositoryRelativePath,
    normalize_repository_relative_path,
)
from doctor_ros.serialization import to_json


def test_repository_snapshot_reports_complete_sorted_dirty_paths():
    snapshot = RepositorySnapshot(
        root=Path("/repo"),
        active_branch="main",
        local_branches=frozenset({"main"}),
        head_commit="abc123",
        staged_paths=("z.txt", "a.txt"),
        unstaged_paths=("b.txt",),
        untracked_paths=("a.txt", "c.txt"),
    )
    assert snapshot.dirty_paths == ("a.txt", "b.txt", "c.txt", "z.txt")
    assert not snapshot.is_clean
    assert snapshot.to_dict()["staged_paths"] == ["a.txt", "z.txt"]


def test_stage_context_and_result_round_trip_at_serialization_boundary():
    context = StageContext(Path("/repo"), "main", "ros2-jazzy", "abc123")
    result = ServiceResult(
        "incomplete",
        diagnostics=(Diagnostic("unresolved", "Could not determine field", path="src/a.py"),),
        migration_branch=context.migration_branch,
        data={"context": context.to_dict()},
    )
    serialized = to_json(result)
    assert '"outcome": "incomplete"' in serialized
    assert '"migration_branch": "ros2-jazzy"' in serialized


def test_fleet_interface_preserves_robot_and_fleet_scope():
    location = SourceLocation("src/robot.py", line=4, column=2)
    robot_endpoint = InterfaceEndpoint(
        "topic", "/scan", "sensor_msgs/LaserScan", {"depth": "10"}, "r1", "robot", location
    )
    fleet_endpoint = InterfaceEndpoint("service", "/dispatch", "std_srvs/Empty", {}, None, "fleet", location)
    robot = RobotInterface("r1", "/robot1", ("base_link",), {"navigation": ("nav2",)}, (robot_endpoint,), (location,))
    fleet = FleetInterface("shared_ros_master", (robot,), (fleet_endpoint,))
    data = fleet.to_dict()
    assert fleet.is_single_robot
    assert data["robots"][0]["endpoints"][0]["message_type"] == "sensor_msgs/LaserScan"
    assert data["fleet_endpoints"][0]["scope"] == "fleet"


def test_domain_models_reject_invalid_scope_and_status_values():
    location = SourceLocation("src/a.py")
    with pytest.raises(ValueError):
        InterfaceEndpoint("topic", "/x", robot_id=None, scope="robot", source_location=location)
    with pytest.raises(ValueError):
        MigrationChange("rule", "src/a.py", "src/a.py", "changed", reason="why")
    with pytest.raises(ValueError):
        TodoMarker("rule", "src/a.py", "")
    with pytest.raises(ValueError):
        BuildConfiguration("docker", "", Path("/repo"))
    with pytest.raises(ValueError):
        WorkspaceLayout("single_package", None, Path("/repo"), "/ws/src")


def test_repository_relative_paths_normalize_and_reject_escape():
    assert normalize_repository_relative_path(Path("/repo"), Path("/repo/src/../package.xml")) == "package.xml"
    assert str(RepositoryRelativePath("src\\pkg\\node.py")) == "src/pkg/node.py"
    with pytest.raises(PathContainmentError):
        normalize_repository_relative_path(Path("/repo"), Path("/other/file"))
    with pytest.raises(PathContainmentError):
        RepositoryRelativePath("../../outside")


def test_artifact_policy_allows_only_stage_paths_and_in_place_migration_sources():
    policy = ArtifactPolicy()
    assert policy.validate("analyze", "migration\\analysis.json") == "migration/analysis.json"
    assert policy.validate("build", "migration/logs/build.json") == "migration/logs/build.json"
    assert policy.validate("migrate", "src/pkg/node.py", source_path=True) == "src/pkg/node.py"
    for stage, path in (("analyze", "reports/analysis.json"), ("migrate", "migration/log.txt"), ("build", "build/output")):
        with pytest.raises(ArtifactPolicyViolation):
            policy.validate(stage, path)


def test_models_have_no_external_operation_side_effects(tmp_path):
    before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))
    _ = RepositorySnapshot(tmp_path, "main", frozenset({"main"}), "abc")
    _ = Diagnostic("code", "message")
    _ = BuildConfiguration("podman", "ros:jazzy", tmp_path)
    after = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))
    assert before == after
