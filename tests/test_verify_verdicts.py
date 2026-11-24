"""Task 1.1: verification models, verdict functions and the verify stage boundary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from doctor_ros.domain.models import StageContext
from doctor_ros.domain.paths import ArtifactPolicy, ArtifactPolicyViolation
from doctor_ros.domain.verification import (
    CHECKS,
    CheckResult,
    Criterion,
    Failure,
    RobotVerification,
    Unavailable,
    VerificationReport,
    VerifyRequest,
    VerifyResult,
)
from doctor_ros.services.staging import StageCommitter
from doctor_ros.verification.verdicts import (
    BUILD_LOG_PATH,
    PRECEDENCE,
    build_gate,
    check_verdict,
    make_check,
    next_attempt,
    overall,
    unresolved_check,
)

VERDICT = st.sampled_from(("PASS", "PARTIAL", "FAIL", "UNRESOLVED"))
CRITERION = st.builds(
    Criterion,
    name=st.text(min_size=1, max_size=8),
    hard=st.booleans(),
    passed=st.sampled_from((True, False, None)),
    expected=st.text(max_size=8),
    observed=st.text(max_size=8),
    evidence_path=st.sampled_from((None, "migration/verification/r1/graph.json")),
)


# Feature: verify, Property 1: precedence
@settings(max_examples=200)
@given(st.dictionaries(st.sampled_from(CHECKS), VERDICT, min_size=1))
def test_property_overall_uses_fail_unresolved_partial_pass_precedence(verdicts):
    verdict, deciding = overall(verdicts)
    first = next(item for item in PRECEDENCE if item in verdicts.values())
    assert verdict == first
    assert set(deciding) == {name for name, value in verdicts.items() if value == first}


def test_overall_of_nothing_is_unresolved():
    assert overall({}) == ("UNRESOLVED", ())


# Feature: verify, Property 2: never PASS when unevaluated
@settings(max_examples=300)
@given(st.lists(CRITERION, max_size=6))
def test_property_check_verdict_is_never_pass_when_unevaluated(criteria):
    verdict = check_verdict(criteria)
    if not criteria:
        assert verdict == "UNRESOLVED"
    elif any(c.hard and c.passed is False for c in criteria):
        assert verdict == "FAIL"
    elif any(c.passed is None for c in criteria):
        assert verdict == "UNRESOLVED"
    elif any(c.passed is False for c in criteria):
        assert verdict == "PARTIAL"
    else:
        assert verdict == "PASS"
    if verdict == "PASS":
        assert criteria and all(c.passed is True for c in criteria)


# Feature: verify, Property 11: failure completeness
@settings(max_examples=200)
@given(st.sampled_from(CHECKS), st.lists(CRITERION, max_size=6))
def test_property_every_non_pass_check_has_complete_failures(check, criteria):
    result = make_check(check, "robot_1", criteria, default_evidence="migration/verification/robot_1/x.json")
    if result.verdict != "PASS":
        assert result.failures
    for failure in result.failures:
        assert failure.check == check
        assert failure.robot_id == "robot_1"
        assert failure.severity in ("hard", "soft", "unresolved")
        assert failure.evidence_path
    not_passed = sum(1 for c in criteria if c.passed is not True)
    if result.verdict == "PASS":
        assert not result.failures
    else:
        assert len(result.failures) == max(1, not_passed)


# Feature: verify, Property 3: build gate
@settings(max_examples=150)
@given(st.one_of(
    st.none(),
    st.text(max_size=20),
    st.builds(lambda outcome: json.dumps({"outcome": outcome}), st.sampled_from(("failure", "incomplete", None, "SUCCESS"))),
))
def test_property_build_gate_blocks_every_non_success_log(text):
    gate = build_gate(text)
    assert gate is not None
    assert gate.dependency == "build"
    assert gate.evidence_path == BUILD_LOG_PATH
    check = unresolved_check("replay", "r1", gate, "migration/verification/r1/replay.json")
    assert check.verdict == "UNRESOLVED"
    assert check.failures[0].evidence_path == BUILD_LOG_PATH


def test_build_gate_accepts_success():
    assert build_gate(json.dumps({"outcome": "success", "schema_version": 1})) is None


# Feature: verify, Property 9: attempts
@settings(max_examples=200)
@given(st.lists(st.tuples(st.booleans(), VERDICT), max_size=10))
def test_property_attempt_counter_is_bounded_and_resets_on_pass(sequence):
    stored = 0
    for repair_cycle, verdict in sequence:
        attempt, allowed, run = next_attempt(stored, repair_cycle, verdict)
        assert 0 <= attempt <= 3
        if repair_cycle and stored >= 3:
            assert run is False and allowed is False and attempt == stored
            continue
        assert run is True
        if verdict == "PASS":
            assert attempt == 0 and allowed is False
        else:
            assert attempt == (stored + 1 if repair_cycle else stored)
            assert allowed == (attempt < 3)
        stored = attempt


def _check(name: str, verdict: str = "PASS") -> CheckResult:
    criteria = (Criterion("x", True, verdict == "PASS", "e", "o", "migration/verification/r1/x.json"),)
    return make_check(name, "r1", criteria, default_evidence="migration/verification/r1/x.json")


def test_models_round_trip_through_dicts():
    robot = RobotVerification("r1", tuple(_check(name) for name in CHECKS), "PASS", ("replay",), 0, False)
    report = VerificationReport("abc", "ros2-jazzy", {"path": BUILD_LOG_PATH, "outcome": "success"}, "PASS", (robot,))
    data = json.loads(json.dumps(report.to_dict()))
    assert VerificationReport.from_dict(data) == report
    assert Failure.from_dict(Failure("qos", "r1", "e", "o", "hard", "p").to_dict()).check == "qos"
    assert Unavailable("gazebo", "missing").to_dict()["dependency"] == "gazebo"


def test_models_reject_invalid_values():
    with pytest.raises(ValueError):
        Unavailable("weather", "x")
    with pytest.raises(ValueError):
        Failure("qos", "r1", "e", "o", "hard", "")
    with pytest.raises(ValueError):
        RobotVerification("r1", (_check("graph"),), "PASS")
    with pytest.raises(ValueError):
        RobotVerification("r1", tuple(_check(name) for name in CHECKS), "PASS", attempt=4)


def test_verify_request_and_result_shape(tmp_path):
    context = StageContext(tmp_path, "main", "ros2-jazzy", "abc")
    request = VerifyRequest(context, ("r2", "r1", "r1"))
    assert request.robot_ids == ("r1", "r2")
    result = VerifyResult("success")
    assert result.to_dict()["artifact_paths"] == ["migration/verification.md", "migration/verification.json"]


def test_artifact_policy_verify_stage():
    policy = ArtifactPolicy()
    for path in (
        "migration/verification.md",
        "migration/verification.json",
        "migration/baseline/r1/topics.yaml",
        "migration/verification/r1/graph.json",
    ):
        assert policy.validate("verify", path) == path
    for path in (
        "migration/analysis.json",
        "migration/baseline",
        "migration/logs/build.json",
        "src/node.py",
        "../migration/verification.md",
    ):
        assert not policy.is_allowed("verify", path)
    assert not policy.is_allowed("verify", "migration/baseline/r1/x", source_path=True)
    with pytest.raises(ArtifactPolicyViolation):
        policy.validate("verify", "verification.json")
    assert not policy.is_allowed("build", "migration/verification.json")


class _Git:
    def __init__(self, root: Path):
        self.root = root
        self.messages: list[str] = []
        self.staged: list[tuple[str, ...]] = []

    def local_branches(self):
        return frozenset({"main", "ros2-jazzy"})

    def active_branch(self):
        return "ros2-jazzy"

    def dirty_paths(self):
        return ()

    def stage(self, paths):
        self.staged.append(tuple(paths))

    def commit(self, message):
        self.messages.append(message)
        return f"c{len(self.messages)}"

    def is_clean(self):
        return True


@pytest.mark.parametrize("outcome", ("success", "failure", "incomplete"))
def test_stage_committer_commits_verify_outcomes(tmp_path, outcome):
    git = _Git(tmp_path)
    context = StageContext(tmp_path, "main", "ros2-jazzy", "abc")
    result = StageCommitter(git).commit_verify(
        context, outcome, ("migration/verification.json", "migration/verification/r1/qos.json")
    )
    assert result.committed
    assert git.messages == [f"verify: {outcome}"]
    assert git.staged == [("migration/verification.json", "migration/verification/r1/qos.json")]


def test_stage_committer_rejects_verify_paths_outside_policy(tmp_path):
    git = _Git(tmp_path)
    context = StageContext(tmp_path, "main", "ros2-jazzy", "abc")
    result = StageCommitter(git).commit_verify(context, "success", ("migration/analysis.json",))
    assert not result.committed
    assert result.diagnostics[0].code == "artifact_policy_violation"
