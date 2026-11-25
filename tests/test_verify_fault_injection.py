"""Task 13.1: the verify fixture and fault-injection tests.

Every fault is injected into a ``tmp_path`` copy of the migrated fixture; the
fixture itself is never modified.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from doctor_ros.domain.models import StageContext
from doctor_ros.domain.verification import VerifyRequest
from doctor_ros.ports.bags import RosbagsConverter, RosbagsReader
from doctor_ros.services.verify import VerifyService
from fakes.fixture_runner import FIXTURE_ROOT, FixtureRunner, build_fixture_repo
from fakes.verify import FakeGit, RecordingRuntime


def _fingerprint() -> dict[str, str]:
    return {
        path.relative_to(FIXTURE_ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(FIXTURE_ROOT.rglob("*")) if path.is_file()
    }


@pytest.fixture
def original_fixture():
    before = _fingerprint()
    yield before
    assert _fingerprint() == before, "a test modified the shared verify fixture"


def _verify(root: Path):
    git = FakeGit(root)
    service = VerifyService(
        git,
        runner=FixtureRunner(root),
        converter=RosbagsConverter(),
        reader=RosbagsReader(),
        container_runtime=RecordingRuntime(),
    )
    result = service.verify(VerifyRequest(StageContext(root, "main", "ros2-jazzy", "baseline")))
    return result, git


def _inject(root: Path, relative: str, old: str, new: str) -> None:
    path = root / relative
    text = path.read_text(encoding="utf-8")
    assert old in text, f"fault anchor missing in {relative}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_unmodified_copy_passes_every_check(tmp_path, original_fixture):
    root = build_fixture_repo(tmp_path / "repo")
    result, git = _verify(root)
    robot = result.report.robot("robot_1")
    assert {check.check: check.verdict for check in robot.checks} == {
        "replay": "PASS", "graph": "PASS", "qos": "PASS", "scenario": "PASS",
    }, [f.to_dict() for f in result.report.failures]
    assert result.outcome == "success" and git.messages == ["verify: success"]
    assert robot.check("scenario").evidence[1:] == ("worlds/clinic.sdf", "urdf/robot.urdf.xacro")


FAULTS = (
    ("wrong waypoint", "config/waypoints.yaml", "lab: {x: 2.0, y: 0.0}", "lab: {x: 6.0, y: 0.0}", "scenario"),
    ("inverted threshold", "battery_monitor/monitor.py",
     "message.data < LOW_BATTERY_THRESHOLD", "message.data > LOW_BATTERY_THRESHOLD", "replay"),
    ("wrong QoS", "battery_monitor/monitor.py",
     "qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE",
     "qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT", "qos"),
)


@pytest.mark.parametrize("name,relative,old,new,check", FAULTS, ids=[item[0] for item in FAULTS])
def test_injected_fault_gives_fail_with_complete_details(tmp_path, original_fixture, name, relative, old, new, check):
    root = build_fixture_repo(tmp_path / "repo")
    _inject(root, relative, old, new)
    result, git = _verify(root)
    robot = result.report.robot("robot_1")
    assert robot.check(check).verdict == "FAIL", name
    assert robot.overall == "FAIL" and result.report.overall == "FAIL"
    assert result.outcome == "failure" and git.messages == ["verify: failure"]
    failures = [f for f in robot.check(check).failures if f.severity == "hard"]
    assert failures
    for failure in failures:
        assert failure.check == check and failure.robot_id == "robot_1"
        assert failure.expected and failure.observed
        assert failure.evidence_path == f"migration/verification/robot_1/{check}.json"
        assert (root / failure.evidence_path).is_file()
    # The other checks are unaffected by this fault.
    others = {c.check: c.verdict for c in robot.checks if c.check != check}
    assert set(others.values()) == {"PASS"}, others


def test_wrong_qos_failure_names_the_pair_and_settings(tmp_path, original_fixture):
    root = build_fixture_repo(tmp_path / "repo")
    _inject(root, *FAULTS[2][1:4])
    result, _ = _verify(root)
    pair = next(f for f in result.report.failures if f.criterion.startswith("reliability:/battery_monitor->/fleet_reporter"))
    assert "publisher BEST_EFFORT" in pair.observed and "subscriber RELIABLE" in pair.observed


def test_inverted_threshold_failure_names_the_field(tmp_path, original_fixture):
    root = build_fixture_repo(tmp_path / "repo")
    _inject(root, *FAULTS[1][1:4])
    result, _ = _verify(root)
    # Inverted booleans are also a permutation of the baseline, so the
    # mismatch may be reported as a value or an ordering failure; both name the field.
    failure = next(f for f in result.report.failures if f.criterion in ("values:/low_battery", "order:/low_battery"))
    assert "field data" in failure.observed and failure.severity == "hard"
