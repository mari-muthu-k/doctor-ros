"""Pure comparison of baseline and migrated navigation scenario outcomes."""

from __future__ import annotations

from typing import Sequence

from doctor_ros.domain.baseline import GoalOutcome, Tolerances
from doctor_ros.domain.verification import CheckResult, Criterion

from .verdicts import make_check


def _within(expected: float, observed: float, relative: float) -> bool:
    return abs(observed - expected) <= relative * abs(expected) + 1e-9


def compare_scenario(
    baseline_goals: Sequence[GoalOutcome],
    observed_goals: Sequence[GoalOutcome],
    tolerances: Tolerances,
    *,
    robot_id: str,
    evidence_path: str,
    assets: Sequence[str] = (),
) -> CheckResult:
    """Reached goals, order and path length are hard; time to goal is soft."""

    baseline = sorted(baseline_goals, key=lambda goal: goal.order)
    observed = {goal.goal_id: goal for goal in observed_goals}
    criteria: list[Criterion] = []
    unreached: list[str] = []
    for goal in baseline:
        seen = observed.get(goal.goal_id)
        reached = bool(seen and seen.reached)
        criteria.append(Criterion(
            f"reached:{goal.goal_id}", True, seen is not None and reached == goal.reached,
            "reached" if goal.reached else "not reached",
            "not sent" if seen is None else ("reached" if reached else "not reached"), evidence_path,
        ))
        if goal.reached and not reached:
            unreached.append(goal.goal_id)
        if goal.reached and reached and seen is not None:
            if goal.path_length_m is None or seen.path_length_m is None:
                path_ok = None
            else:
                path_ok = _within(goal.path_length_m, seen.path_length_m, tolerances.path_length_rel)
            criteria.append(Criterion(
                f"path_length:{goal.goal_id}", True, path_ok,
                f"{goal.path_length_m} m within {tolerances.path_length_rel:.0%}",
                f"{seen.path_length_m} m", evidence_path,
            ))
            if goal.time_to_goal_s is None or seen.time_to_goal_s is None:
                time_ok = None
            else:
                time_ok = _within(goal.time_to_goal_s, seen.time_to_goal_s, tolerances.time_to_goal_rel)
            criteria.append(Criterion(
                f"time_to_goal:{goal.goal_id}", False, time_ok,
                f"{goal.time_to_goal_s} s within {tolerances.time_to_goal_rel:.0%}",
                f"{seen.time_to_goal_s} s", evidence_path,
            ))
    if baseline:
        expected_count = sum(1 for goal in baseline if goal.reached)
        observed_count = sum(1 for goal in baseline if observed.get(goal.goal_id) and observed[goal.goal_id].reached)
        criteria.append(Criterion(
            "reached_count", True, expected_count == observed_count,
            f"{expected_count} goals reached", f"{observed_count} goals reached", evidence_path,
        ))
        expected_order = [goal.goal_id for goal in baseline if goal.reached]
        observed_order = [
            goal.goal_id for goal in sorted(observed_goals, key=lambda item: item.order)
            if goal.reached and goal.goal_id in expected_order
        ]
        criteria.append(Criterion(
            "order", True, observed_order == expected_order,
            " -> ".join(expected_order) or "no goals", " -> ".join(observed_order) or "no goals", evidence_path,
        ))
    return make_check(
        "scenario",
        robot_id,
        criteria,
        default_evidence=evidence_path,
        evidence=(evidence_path, *assets),
        details={
            "unreached_goals": unreached,
            "baseline": [goal.to_dict() for goal in baseline],
            "observed": [goal.to_dict() for goal in sorted(observed_goals, key=lambda item: item.order)],
            "assets": list(assets),
        },
    )


__all__ = ["compare_scenario"]
