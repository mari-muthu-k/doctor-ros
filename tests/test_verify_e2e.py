"""Task 14.1: end-to-end checkpoint analyze -> migrate -> build -> verify through the CLI (fakes only)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from doctor_ros.cli import ServiceContainer, main
from doctor_ros.domain.baseline import EndpointInfo, RosGraph, TopicsSpec
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.ports.ros import BaselineObservation, MigratedObservation
from doctor_ros.services.analysis import AnalysisService
from doctor_ros.services.baseline import BaselineService
from doctor_ros.services.build import BuildService
from doctor_ros.services.migration import MigrationService
from doctor_ros.services.scope import ScopeStatusProvider
from doctor_ros.services.verify import VerifyService
from fakes.verify import FakeBagConverter, FakeBagReader, FakeBaselineRecorder, FakeMigratedRunner, RecordingRuntime
from test_fixture_migration_e2e import FakeJazzyRuntime, _fixture_repository, _git

NODE = "/robot_1/fleet_navigation"
QOS = {"reliability": "RELIABLE", "durability": "TRANSIENT_LOCAL", "history": "KEEP_LAST", "depth": "10"}


def _graph(topics, qos=None) -> RosGraph:
    """One application node publishing every given topic (with per-topic QoS when known)."""
    return RosGraph(
        frozenset({NODE, "/rosout"}),
        {topic: "std_msgs/String" for topic in topics},
        {topic: (EndpointInfo(NODE, (qos or {}).get(topic)),) for topic in topics},
        {},
    )


def _factory(recorder: FakeBaselineRecorder, runner: FakeMigratedRunner):
    def factory(root: Path) -> ServiceContainer:
        git = GitRepositoryAdapter(root)
        runtime = RecordingRuntime()
        baseline = BaselineService(git, recorder=recorder, container_runtime=runtime)
        return ServiceContainer(
            AnalysisService(git),
            MigrationService(git),
            BuildService(git, container_runtime=FakeJazzyRuntime()),
            ScopeStatusProvider(),
            VerifyService(git, baseline_service=baseline, runner=runner, converter=FakeBagConverter(),
                          reader=FakeBagReader(), container_runtime=runtime),
        )

    return factory


def _run(root: Path, factory, capsys, *arguments: str) -> tuple[int, dict]:
    code = main([*arguments, "--repository", str(root), "--json"], service_factory=factory)
    return code, json.loads(capsys.readouterr().out)


def test_analyze_migrate_build_then_verify_on_the_migration_branch(tmp_path, capsys):
    root = _fixture_repository(tmp_path)
    source_head = _git(root, "rev-parse", "main")
    recorder = FakeBaselineRecorder(lambda plan: BaselineObservation(
        _graph(plan.record_topics), None, Unavailable("baseline", "inputs.yaml has no scenario"), log_text="recorded\n"))

    def migrated(plan):
        # The migrated nodes declare exactly the profiles drafted from queue_size/latch.
        spec = TopicsSpec.from_yaml((plan.workspace / "migration/baseline/robot_1/topics.yaml").read_text(encoding="utf-8"))
        expected = {item.ros2_name: dict(item.expected_qos) or QOS for item in spec.topic_mappings()}
        return MigratedObservation(_graph(tuple(expected), expected), Unavailable("baseline", "no baseline bag to replay"),
                                   Unavailable("baseline", "no scenario"), log_text="ran\n")

    runner = FakeMigratedRunner(migrated)
    factory = _factory(recorder, runner)

    assert _run(root, factory, capsys, "analyze")[1]["outcome"] == "success"
    assert _run(root, factory, capsys, "migrate")[1]["outcome"] in {"success", "incomplete"}
    assert _run(root, factory, capsys, "build")[1]["outcome"] == "success"

    _git(root, "checkout", "-q", "main")
    code, recorded = _run(root, factory, capsys, "verify", "--record-baseline")
    assert code == 1  # replay and scenario have no inputs: UNRESOLVED, never PASS
    assert recorded["verification"]["overall"] == "UNRESOLVED", recorded["verification"]["robots"]
    checks = recorded["verification"]["robots"]["robot_1"]["checks"]
    assert checks["replay"] == "UNRESOLVED" and checks["scenario"] == "UNRESOLVED"
    assert checks["graph"] == "PASS"
    assert recorded["migration_branch"] == "ros2-jazzy" and recorded["committed"] is True
    assert _git(root, "log", "-1", "--pretty=%s") == "verify: incomplete"
    assert _git(root, "status", "--porcelain") == ""
    assert len(_git(root, "worktree", "list").splitlines()) == 1
    # The recorder saw the ROS 1 code at the baseline commit, not the migrated tree.
    worktree_source = recorder.plans[0]
    assert worktree_source.layout is not None and worktree_source.layout.kind == "catkin_workspace"

    for path in (
        "migration/baseline/robot_1/topics.yaml",
        "migration/baseline/robot_1/baseline.yaml",
        "migration/baseline/robot_1/graph.json",
        "migration/verification.json",
        "migration/verification.md",
        "migration/verification/robot_1/graph.json",
        "migration/verification/robot_1/session-log.txt",
    ):
        assert (root / path).is_file(), path
        assert _git(root, "ls-files", path) == path

    code, again = _run(root, factory, capsys, "verify")
    assert code == 1
    assert again["verification"] == recorded["verification"]
    assert _git(root, "status", "--porcelain") == ""

    # Deploy no longer reports a scope status; aws is rejected and the source branch is untouched.
    assert main(["deploy", "--repository", str(root), "--target", "aws", "--json"]) == 1
    rejected = json.loads(capsys.readouterr().out)
    assert "scope_status" not in rejected and rejected["diagnostics"][0]["code"] == "deploy_target_unsupported"
    assert _git(root, "status", "--porcelain") == ""
    _git(root, "checkout", "-q", "main")
    assert _git(root, "rev-parse", "HEAD") == source_head
    assert not (root / "migration").exists()


def _collect(*arguments: str) -> list[str]:
    # Collection only: nothing is executed, so no container is ever started here.
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *arguments],
        cwd=Path(__file__).parents[1], capture_output=True, text=True, check=False,
    )
    return [line.replace("\\", "/") for line in completed.stdout.splitlines() if "::" in line]


def test_default_suite_deselects_the_opt_in_real_container_tests():
    assert _collect("tests/test_verify_ros_containers.py") == []
    selected = _collect("-m", "ros_containers", "tests/test_verify_ros_containers.py", "tests/test_verify_service.py")
    assert selected and all(line.startswith("tests/test_verify_ros_containers.py::") for line in selected)
