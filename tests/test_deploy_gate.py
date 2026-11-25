"""Task 3.1: the deploy gate over fleet_config freshness and per-robot verdicts."""

from __future__ import annotations

import hashlib

from hypothesis import given, settings, strategies as st

from doctor_ros.deploy.gate import gate
from doctor_ros.domain.fleet_profile import FleetProfile, dump_profile
from fakes.deploy import deploy_profile, verification_report

VERDICTS = ("PASS", "PARTIAL", "FAIL", "UNRESOLVED")


def _inputs(stacks, verdicts):
    profile = deploy_profile(stacks)
    text = dump_profile(profile).encode("utf-8")
    status = {"outcome": "success", "profile_sha256": hashlib.sha256(text).hexdigest()}
    return status, text, verification_report(verdicts).to_dict(), FleetProfile(profile)


@settings(max_examples=120, deadline=None)
@given(st.lists(st.sampled_from(VERDICTS), min_size=1, max_size=5))
def test_property_1_eligibility_and_outcome(verdicts):
    """Feature: deploy-demo-report, Property 1"""

    robots = {f"r{index}": verdict for index, verdict in enumerate(verdicts)}
    result = gate(*_inputs({robot: "ros1_move_base" for robot in robots}, robots))
    assert [item.robot_id for item in result.gates] == sorted(robots)
    for item in result.gates:
        assert item.eligible == (robots[item.robot_id] in ("PASS", "PARTIAL"))
        assert item.verdict == robots[item.robot_id]
    eligible = sum(item.eligible for item in result.gates)
    expected = "success" if eligible == len(robots) else "failure" if eligible == 0 else "incomplete"
    assert result.outcome == expected
    assert (result.blocking != ()) == (expected == "failure")


@settings(max_examples=100, deadline=None)
@given(st.binary(min_size=1, max_size=40))
def test_property_2_any_profile_change_after_fleet_config_is_stale(extra):
    """Feature: deploy-demo-report, Property 2 (gate level)"""

    status, text, report, profile = _inputs({"r1": "ros1_move_base"}, {"r1": "PASS"})
    result = gate(status, text + extra, report, profile)
    assert result.outcome == "failure" and result.gates == ()
    assert [item.code for item in result.blocking] == ["fleet_config_stale"]


def test_missing_or_failed_fleet_config_and_missing_verification_stop_the_gate():
    status, text, report, profile = _inputs({"r1": "ros1_move_base"}, {"r1": "PASS"})
    for bad_status in (None, {"outcome": "failure", "profile_sha256": status["profile_sha256"]}, "x"):
        assert [d.code for d in gate(bad_status, text, report, profile).blocking] == ["fleet_config_required"]
    assert [d.code for d in gate(status, None, report, profile).blocking] == ["fleet_config_required"]
    for bad_report in (None, {"robots": "broken"}, []):
        result = gate(status, text, bad_report, profile)
        assert [d.code for d in result.blocking] == ["verification_missing"] and result.gates == ()


def test_robot_missing_from_verification_is_blocked_and_partial_lists_watch_items():
    status, text, _, profile = _inputs(
        {"a": "ros1_move_base", "b": "ros2_nav2", "c": "ros1_move_base"}, {"a": "PARTIAL", "b": "PASS"})
    report = verification_report({"a": "PARTIAL", "b": "PASS"}).to_dict()
    result = gate(status, text, report, profile)
    gates = {item.robot_id: item for item in result.gates}
    assert gates["c"].verdict == "missing" and gates["c"].reason == "robot_not_verified" and not gates["c"].eligible
    assert gates["a"].watch == ("replay: latency_ms",) and gates["a"].eligible
    assert gates["b"].stack == "ros2_nav2" and not gates["b"].pending
    assert result.outcome == "incomplete"


def test_failed_robot_reason_names_the_deciding_check():
    result = gate(*_inputs({"a": "ros1_move_base"}, {"a": "FAIL"}))
    assert result.gates[0].reason == "verify_fail: scenario"
    assert [d.code for d in result.blocking] == ["no_robot_eligible"]


def test_fleet_of_one_has_the_same_result_shape_as_three_robots():
    one = gate(*_inputs({"solo": "ros1_move_base"}, {"solo": "PASS"}))
    three = gate(*_inputs({k: "ros1_move_base" for k in ("solo", "b", "c")}, {k: "PASS" for k in ("solo", "b", "c")}))
    assert one.outcome == three.outcome == "success"
    assert one.gates[0].to_dict() == next(item for item in three.gates if item.robot_id == "solo").to_dict()
