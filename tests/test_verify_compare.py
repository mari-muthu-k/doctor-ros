"""Task 4.1: pure replay and scenario comparisons."""

from __future__ import annotations

from hypothesis import assume, given, settings, strategies as st

from doctor_ros.domain.baseline import GoalOutcome, MessageSample, TopicMapping, TopicsSpec, Tolerances
from doctor_ros.verification.replay_compare import compare_replay, map_field
from doctor_ros.verification.scenario_compare import compare_scenario

EVIDENCE = "migration/verification/r1/replay.json"


def _spec(**tolerances) -> TopicsSpec:
    return TopicsSpec("r1", topics=(
        TopicMapping("/battery", "/battery", "sensor_msgs/BatteryState", "sensor_msgs/msg/BatteryState", "input"),
        TopicMapping("/low", "/low_battery", "std_msgs/Bool", "std_msgs/msg/Bool", "output"),
        TopicMapping("/level", "/level", "std_msgs/Float64", "std_msgs/msg/Float64", "output"),
    ), tolerances=Tolerances(**tolerances))


def _samples(values, field="data", start=1_000_000_000, step=100_000_000):
    return tuple(MessageSample(i, start + i * step, {field: v, "header.stamp": i}) for i, v in enumerate(values))


def _baseline(levels):
    return {
        "/battery": _samples([0.0] * max(1, len(levels)), field="percentage", start=900_000_000),
        "/low": _samples([v < 20 for v in levels]),
        "/level": _samples(levels),
    }


def _observed(levels, start=1_000_000_000):
    return {
        "/battery": _samples([0.0] * max(1, len(levels)), field="percentage", start=start - 100_000_000),
        "/low_battery": _samples([v < 20 for v in levels], start=start),
        "/level": _samples(levels, start=start),
    }


LEVELS = st.lists(st.integers(0, 20).map(lambda v: float(v * 5)), min_size=2, max_size=8, unique=True)


# Feature: verify, Property 6: replay
@settings(max_examples=150)
@given(LEVELS)
def test_property_identical_samples_pass(levels):
    result = compare_replay(_spec(), _baseline(levels), _observed(levels), evidence_path=EVIDENCE)
    assert result.verdict == "PASS", result.failures


@settings(max_examples=150)
@given(LEVELS, st.data())
def test_property_perturbation_beyond_tolerance_fails_naming_the_field(levels, data):
    index = data.draw(st.integers(0, len(levels) - 1))
    changed = list(levels)
    changed[index] += 2.0  # values are multiples of 5, so this matches no other sample
    result = compare_replay(_spec(), _baseline(levels), _observed(changed), evidence_path=EVIDENCE)
    assert result.verdict == "FAIL"
    failure = next(f for f in result.failures if f.criterion == "values:/level")
    assert f"index {index} field data" in failure.observed


def test_tolerance_boundary():
    levels = [10.0, 20.0]
    within = compare_replay(_spec(numeric_abs=0.5, numeric_rel=0.0), _baseline(levels), _observed([10.5, 20.0]),
                            evidence_path=EVIDENCE)
    beyond = compare_replay(_spec(numeric_abs=0.5, numeric_rel=0.0), _baseline(levels), _observed([10.51, 20.0]),
                            evidence_path=EVIDENCE)
    assert within.verdict == "PASS"
    assert beyond.verdict == "FAIL"


@settings(max_examples=150)
@given(LEVELS, st.integers(1, 3))
def test_property_count_difference_is_reported_per_topic(levels, extra):
    observed = _observed(levels + [999.0 + i for i in range(extra)])
    result = compare_replay(_spec(), _baseline(levels), observed, evidence_path=EVIDENCE)
    count = next(f for f in result.failures if f.criterion == "count:/level")
    assert f"difference +{extra}" in count.observed
    allowed = compare_replay(_spec(count_abs=extra), _baseline(levels), observed, evidence_path=EVIDENCE)
    assert all(not f.criterion.startswith("count:/level") for f in allowed.failures)


@settings(max_examples=150)
@given(LEVELS, st.data())
def test_property_swapping_two_samples_is_an_ordering_violation(levels, data):
    i, j = data.draw(st.lists(st.integers(0, len(levels) - 1), min_size=2, max_size=2, unique=True))
    swapped = list(levels)
    swapped[i], swapped[j] = swapped[j], swapped[i]
    result = compare_replay(_spec(), _baseline(levels), _observed(swapped), evidence_path=EVIDENCE)
    assert result.verdict == "FAIL"
    assert any(f.criterion == "order:/level" for f in result.failures)
    assert not any(f.criterion == "values:/level" for f in result.failures)
    violations = result.details["topics"]["/level"]["ordering_violations"]
    assert sorted(item["index"] for item in violations) == sorted((i, j))


def test_coverage_unexpected_and_latency():
    levels = [10.0, 30.0]
    observed = _observed(levels)
    del observed["/low_battery"]
    observed["/extra"] = _samples([1])
    result = compare_replay(_spec(), _baseline(levels), observed, evidence_path=EVIDENCE)
    assert result.details["missing_outputs"] == ["/low_battery"]
    assert result.details["unexpected_outputs"] == ["/extra"]
    assert {"coverage:/low_battery", "unexpected:/extra"} <= {f.criterion for f in result.failures}

    late = _observed(levels, start=1_000_000_000)
    late["/battery"] = _samples([0.0, 0.0], field="percentage", start=500_000_000)  # 500 ms delay vs 100 ms baseline
    partial = compare_replay(_spec(latency_ms=200), _baseline(levels), late, evidence_path=EVIDENCE)
    assert partial.verdict == "PARTIAL"
    assert all(f.severity == "soft" for f in partial.failures)


def test_field_map_and_ignored_fields():
    assert map_field("goal.target_pose.pose.x", {"goal.target_pose": "pose"}) == "pose.pose.x"
    spec = TopicsSpec("r1", topics=(TopicMapping("/g", "/g2", direction="output", field_map={"goal.target_pose": "pose"}),))
    base = {"/g": (MessageSample(0, 1, {"goal.target_pose.x": 1.0, "header.seq": 4}),)}
    seen = {"/g2": (MessageSample(0, 1, {"pose.x": 1.0, "header.seq": 9}),)}
    assert compare_replay(spec, base, seen, evidence_path=EVIDENCE).verdict == "PASS"
    unmapped = {"/g2": (MessageSample(0, 1, {"other": 1.0}),)}
    assert compare_replay(spec, base, unmapped, evidence_path=EVIDENCE).verdict == "UNRESOLVED"


def test_no_outputs_is_unresolved():
    assert compare_replay(TopicsSpec("r1"), {}, {}, evidence_path=EVIDENCE).verdict == "UNRESOLVED"


GOALS = st.lists(
    st.tuples(st.booleans(), st.floats(1, 100), st.floats(1, 100)),
    min_size=1, max_size=5,
).map(lambda items: tuple(
    GoalOutcome(f"g{i}", i, reached, time if reached else None, length if reached else None)
    for i, (reached, time, length) in enumerate(items, start=1)
))


# Feature: verify, Property 7: scenario
@settings(max_examples=150)
@given(GOALS)
def test_property_identical_outcomes_pass(goals):
    result = compare_scenario(goals, goals, Tolerances(), robot_id="r1", evidence_path=EVIDENCE)
    assert result.verdict == "PASS"


@settings(max_examples=150)
@given(GOALS, st.data())
def test_property_unreached_goal_fails_and_is_listed(goals, data):
    reached = [g for g in goals if g.reached]
    assume(reached)
    target = data.draw(st.sampled_from(reached))
    observed = tuple(GoalOutcome(g.goal_id, g.order, False) if g == target else g for g in goals)
    result = compare_scenario(goals, observed, Tolerances(), robot_id="r1", evidence_path=EVIDENCE)
    assert result.verdict == "FAIL"
    assert target.goal_id in result.details["unreached_goals"]


@settings(max_examples=150)
@given(GOALS)
def test_property_time_only_deviation_is_partial(goals):
    assume(any(g.reached for g in goals))
    slow = tuple(
        GoalOutcome(g.goal_id, g.order, g.reached, g.time_to_goal_s * 3 if g.reached else None, g.path_length_m)
        for g in goals
    )
    result = compare_scenario(goals, slow, Tolerances(), robot_id="r1", evidence_path=EVIDENCE)
    assert result.verdict == "PARTIAL"


def test_path_length_order_assets_and_empty_baseline():
    goals = (GoalOutcome("a", 1, True, 10, 5.0), GoalOutcome("b", 2, True, 10, 5.0))
    longer = (GoalOutcome("a", 1, True, 10, 7.0), GoalOutcome("b", 2, True, 10, 5.0))
    assert compare_scenario(goals, longer, Tolerances(), robot_id="r1", evidence_path=EVIDENCE).verdict == "FAIL"
    swapped = (GoalOutcome("b", 1, True, 10, 5.0), GoalOutcome("a", 2, True, 10, 5.0))
    result = compare_scenario(goals, swapped, Tolerances(), robot_id="r1", evidence_path=EVIDENCE)
    assert any(f.criterion == "order" for f in result.failures)
    with_assets = compare_scenario(goals, goals, Tolerances(), robot_id="r1", evidence_path=EVIDENCE,
                                   assets=("worlds/clinic.sdf", "maps/clinic.yaml"))
    assert with_assets.evidence == (EVIDENCE, "worlds/clinic.sdf", "maps/clinic.yaml")
    assert compare_scenario((), (), Tolerances(), robot_id="r1", evidence_path=EVIDENCE).verdict == "UNRESOLVED"


def test_missing_mapped_numeric_field_fails_replay():
    spec = TopicsSpec("r1", topics=(TopicMapping("/g", "/g2", direction="output"),))
    baseline = {"/g": (MessageSample(0, 1, {"temperature": 20.0, "pressure": 1.0}),)}
    observed = {"/g2": (MessageSample(0, 1, {"temperature": 20.0}),)}

    result = compare_replay(spec, baseline, observed, evidence_path=EVIDENCE)

    assert result.verdict == "FAIL"
    failure = next(item for item in result.failures if item.criterion == "values:/g2")
    assert "field pressure" in failure.observed
