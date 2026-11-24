"""Task 11.1: VerifyService, the reports and the verify stage commit (fakes only)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doctor_ros.domain.models import StageContext
from doctor_ros.domain.verification import CHECKS, Unavailable, VerificationReport, VerifyRequest
from doctor_ros.services.verify import VerifyService
from fakes.verify import FakeBagConverter, FakeBagReader, FakeGit, FakeMigratedRunner, RecordingRuntime
from fakes.workspace import LEVELS, observed_graph, passing_observation, samples, write_workspace


def _service(root: Path, observation=passing_observation, *, reader=None, git=None, **kwargs):
    runner = FakeMigratedRunner(observation)
    git = git or FakeGit(root)
    service = VerifyService(
        git,
        runner=runner,
        converter=kwargs.pop("converter", FakeBagConverter()),
        reader=reader or FakeBagReader({"baseline.bag": samples(LEVELS), "output": samples(LEVELS)}),
        container_runtime=kwargs.pop("runtime", RecordingRuntime()),
        **kwargs,
    )
    return service, runner, git


def _request(root: Path, **kwargs) -> VerifyRequest:
    return VerifyRequest(StageContext(root, "main", "ros2-jazzy", "baseline"), **kwargs)


def _report(root: Path) -> VerificationReport:
    return VerificationReport.from_dict(json.loads((root / "migration/verification.json").read_text(encoding="utf-8")))


def test_all_checks_pass_and_are_committed(tmp_path):
    root = write_workspace(tmp_path / "repo")
    service, runner, git = _service(root)
    result = service.verify(_request(root))
    assert result.outcome == "success", result.diagnostics
    assert result.committed and git.messages == ["verify: success"]
    report = result.report
    assert report.overall == "PASS"
    robot = report.robot("robot_1")
    assert [check.verdict for check in robot.checks] == ["PASS"] * 4
    assert robot.attempt == 0 and robot.repair_allowed is False
    for name in CHECKS:
        assert (root / f"migration/verification/robot_1/{name}.json").is_file()
    assert (root / "migration/verification/robot_1/session-log.txt").read_text(encoding="utf-8") == "session ok\n"
    assert _report(root) == report
    assert "| robot_1 | PASS |" in (root / "migration/verification.md").read_text(encoding="utf-8")
    staged = set(git.staged[0])
    assert {"migration/verification.json", "migration/verification.md",
            "migration/verification/robot_1/qos.json"} <= staged
    plan = runner.plans[0]
    assert plan.input_topics == ("/battery",) and plan.output_topics == ("/low_battery",)
    assert plan.launch == "launch/fleet.launch" and plan.scenario is not None
    assert plan.image == "doctor-ros-jazzy-sim:latest"
    assert result.artifact_paths == ("migration/verification.md", "migration/verification.json")


@pytest.mark.parametrize("build", ("failure", "incomplete", None))
def test_unsuccessful_or_missing_build_makes_every_check_unresolved(tmp_path, build):
    root = write_workspace(tmp_path / "repo", ("robot_1", "robot_2"), build=build)
    runtime = RecordingRuntime()
    service, runner, git = _service(root, runtime=runtime)
    result = service.verify(_request(root))
    assert not runner.plans and not runtime.sessions
    for robot in result.report.robots:
        assert [check.verdict for check in robot.checks] == ["UNRESOLVED"] * 4
        assert all(f.evidence_path == "migration/logs/build.json" for c in robot.checks for f in c.failures)
    assert result.outcome == "incomplete"
    assert git.messages == ["verify: incomplete"]
    assert any(d.code == "build_not_successful" for d in result.diagnostics)


@pytest.mark.parametrize(
    "overrides,affected",
    (
        ({"graph": Unavailable("migrated_app", "no nodes")}, {"graph", "qos"}),
        ({"navigation": Unavailable("gazebo", "gz missing")}, {"scenario"}),
        ({"navigation": Unavailable("nav2", "no server")}, {"scenario"}),
        ({"navigation": Unavailable("asset", "worlds/clinic.sdf")}, {"scenario"}),
        ({"output_bag": Unavailable("bag", "not recorded")}, {"replay"}),
    ),
)
def test_each_unavailable_dependency_is_unresolved_never_pass(tmp_path, overrides, affected):
    root = write_workspace(tmp_path / "repo")
    service, _, _ = _service(root, lambda plan: passing_observation(plan, **overrides))
    report = service.verify(_request(root)).report
    robot = report.robot("robot_1")
    for check in robot.checks:
        if check.check in affected:
            assert check.verdict == "UNRESOLVED"
            failure = check.failures[0]
            assert failure.severity == "unresolved"
            assert failure.evidence_path == "migration/verification/robot_1/session-log.txt"
        else:
            assert check.verdict == "PASS"
    assert robot.overall == "UNRESOLVED"


def test_missing_baseline_parts_are_unresolved(tmp_path):
    root = write_workspace(tmp_path / "repo")
    (root / "migration/baseline/robot_1/navigation.json").unlink()
    (root / "migration/baseline/robot_1/baseline.bag").unlink()
    service, runner, _ = _service(root)
    robot = service.verify(_request(root)).report.robot("robot_1")
    assert robot.check("replay").verdict == "UNRESOLVED"
    assert robot.check("scenario").verdict == "UNRESOLVED"
    assert robot.check("graph").verdict == "PASS"
    assert runner.plans[0].scenario is None and runner.plans[0].input_bag is None

    (root / "migration/baseline/robot_1/topics.yaml").unlink()
    robot = service.verify(_request(root)).report.robot("robot_1")
    assert [c.verdict for c in robot.checks] == ["UNRESOLVED"] * 4
    assert robot.checks[0].failures[0].evidence_path == "migration/baseline/robot_1/topics.yaml"


def test_converter_and_image_failures_are_unresolved(tmp_path):
    root = write_workspace(tmp_path / "repo")
    service, _, _ = _service(root, converter=FakeBagConverter(Unavailable("bag", "conversion failed")))
    assert service.verify(_request(root)).report.robot("robot_1").check("replay").verdict == "UNRESOLVED"

    class Broken(RecordingRuntime):
        def build_image(self, dockerfile, image):
            from doctor_ros.ports.process import ProcessResult
            return ProcessResult(self.name, ("build",), 1, stderr="no network")

    service, runner, _ = _service(root, runtime=Broken(image_present=False))
    robot = service.verify(_request(root)).report.robot("robot_1")
    assert not runner.plans
    assert [c.verdict for c in robot.checks] == ["UNRESOLVED"] * 4
    assert "image" in robot.checks[1].failures[0].criterion


def test_one_robot_raising_does_not_affect_another(tmp_path):
    root = write_workspace(tmp_path / "repo", ("robot_1", "robot_2"))

    def observe(plan):
        if plan.robot_id == "robot_2":
            raise RuntimeError("runner crashed")
        return passing_observation(plan)

    service, _, git = _service(root, observe)
    result = service.verify(_request(root))
    assert result.report.robot("robot_1").overall == "PASS"
    assert result.report.robot("robot_2").overall == "UNRESOLVED"
    assert result.report.overall == "UNRESOLVED"
    assert result.report.deciding_robots == ("robot_2",)
    assert git.messages == ["verify: incomplete"]


# Feature: verify, Property 10: fleet of one
def test_property_fleet_of_one_matches_its_entry_in_the_fleet_run(tmp_path):
    fleet_root = write_workspace(tmp_path / "fleet", ("robot_1", "robot_2"))
    single_root = write_workspace(tmp_path / "single", ("robot_1", "robot_2"))
    fleet = _service(fleet_root)[0].verify(_request(fleet_root)).report
    single = _service(single_root)[0].verify(_request(single_root, robot_ids=("robot_1",))).report
    assert single.robot("robot_1") == fleet.robot("robot_1")
    assert single.robot("robot_2") is None
    assert set(single.to_dict()) == set(fleet.to_dict())
    alone_root = write_workspace(tmp_path / "alone", ("robot_1",))
    alone = _service(alone_root)[0].verify(_request(alone_root)).report
    assert alone.robot("robot_1") == fleet.robot("robot_1")
    assert set(alone.to_dict()["robots"]["robot_1"]) == set(fleet.to_dict()["robots"]["robot_1"])


def test_fail_is_committed_with_complete_failure_details(tmp_path):
    root = write_workspace(tmp_path / "repo")
    service, _, git = _service(root, lambda plan: passing_observation(plan, graph=observed_graph(drop_node=True)))
    result = service.verify(_request(root))
    assert result.outcome == "failure" and result.committed
    assert git.messages == ["verify: failure"]
    failure = next(f for f in result.report.failures if f.check == "graph")
    assert failure.robot_id == "robot_1" and failure.expected and failure.observed
    assert failure.severity == "hard"
    assert failure.evidence_path == "migration/verification/robot_1/graph.json"
    data = json.loads((root / "migration/verification.json").read_text(encoding="utf-8"))
    assert data["failures"] and {"check", "robot_id", "expected", "observed", "severity", "evidence_path"} <= set(data["failures"][0])


def test_repair_cycle_counts_attempts_blocks_the_fourth_and_resets_on_pass(tmp_path):
    root = write_workspace(tmp_path / "repo")
    failing = lambda plan: passing_observation(plan, graph=observed_graph(drop_node=True))  # noqa: E731
    service, runner, _ = _service(root, failing)
    attempts = [service.verify(_request(root, repair_cycle=True)).report.robot("robot_1") for _ in range(3)]
    assert [item.attempt for item in attempts] == [1, 2, 3]
    assert [item.repair_allowed for item in attempts] == [True, True, False]
    evidence = (root / "migration/verification/robot_1/graph.json").read_bytes()
    calls = len(runner.plans)

    blocked = service.verify(_request(root, repair_cycle=True))
    robot = blocked.report.robot("robot_1")
    assert len(runner.plans) == calls  # no fourth attempt ran
    assert robot.attempt == 3 and robot.repair_allowed is False and robot.overall == "FAIL"
    assert any(d.code == "repair_attempts_exhausted" for d in blocked.diagnostics)
    assert (root / "migration/verification/robot_1/graph.json").read_bytes() == evidence

    # Without a repair-cycle driver the counter is reported but not incremented.
    plain = service.verify(_request(root)).report.robot("robot_1")
    assert plain.attempt == 3 and plain.overall == "FAIL"

    passing, _, _ = _service(root)
    assert passing.verify(_request(root)).report.robot("robot_1").attempt == 0


def test_rerun_produces_byte_identical_artifacts(tmp_path):
    root = write_workspace(tmp_path / "repo", ("robot_1", "robot_2"))
    service, _, _ = _service(root)
    service.verify(_request(root))
    first = {path: (root / path).read_bytes() for path in ("migration/verification.json", "migration/verification.md",
                                                            "migration/verification/robot_2/replay.json")}
    service.verify(_request(root))
    assert {path: (root / path).read_bytes() for path in first} == first
    assert str(tmp_path) not in first["migration/verification.json"].decode("utf-8")


def test_request_validation_failures(tmp_path):
    root = write_workspace(tmp_path / "repo", ("robot_1", "robot_2"))
    service, runner, git = _service(root)
    unknown = service.verify(_request(root, robot_ids=("robot_9",)))
    assert unknown.outcome == "failure" and unknown.diagnostics[0].code == "unknown_robot"
    bag = tmp_path / "x.bag"
    bag.write_bytes(b"x")
    two = service.verify(_request(root, import_bag=bag))
    assert two.diagnostics[0].code == "import_bag_needs_one_robot"
    (root / "migration/fleet/fleet-interface.yaml").unlink()
    missing = service.verify(_request(root))
    assert missing.diagnostics[0].code == "fleet_interface_missing"
    assert not runner.plans and not git.messages


def test_record_baseline_option_runs_the_baseline_service_first(tmp_path):
    root = write_workspace(tmp_path / "repo")
    calls = []

    class Baseline:
        def record(self, context, robot, **kwargs):
            calls.append((robot.robot_id, kwargs["import_bag"], kwargs["runtime_name"]))
            from doctor_ros.services.baseline import BaselineRecordResult
            from doctor_ros.domain.baseline import BaselineManifest
            from fakes.workspace import spec
            return BaselineRecordResult(robot.robot_id, BaselineManifest(robot.robot_id, "baseline", "scripted"),
                                        spec(robot.robot_id), ("migration/baseline/robot_1/topics.yaml",))

    service, _, git = _service(root, baseline_service=Baseline())
    result = service.verify(_request(root, record_baseline=True, runtime="podman"))
    assert calls == [("robot_1", None, "podman")]
    assert "migration/baseline/robot_1/topics.yaml" in git.staged[0]
    assert result.report.overall == "PASS"
