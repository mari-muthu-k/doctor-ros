"""The one-robot-at-a-time rollout plan with a rollback for every step.

Step *k* switches only robot *r_k* from ROS 1 to ROS 2. Every other robot
keeps its stack; blocked robots stay on ROS 1 behind their bridges. After a
step succeeds the operator marks the robot ``ros2_nav2`` in the fleet
profile and reruns ``fleet_config`` and ``deploy``, so the next robot
becomes step 1 of the new plan.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from doctor_ros.domain.deploy import ROS1_STACK, ROS2_STACK, RobotGate, RolloutStep
from doctor_ros.domain.fleet_profile import PROFILE_PATH
from doctor_ros.domain.models import StageContext

from .settings import value


def order(gates: Sequence[RobotGate], settings: Mapping[str, Any]) -> tuple[RobotGate, ...]:
    """The configured ``rollout_order``, else PASS before PARTIAL, each sorted by robot ID."""

    candidates = {gate.robot_id: gate for gate in gates if gate.eligible and gate.pending}
    configured = value(settings, "rollout_order") or []
    if configured and sorted(configured) == sorted(candidates):
        return tuple(candidates[robot_id] for robot_id in configured)
    return tuple(sorted(candidates.values(), key=lambda gate: (gate.verdict != "PASS", gate.robot_id)))


def _seconds(number: Any) -> str:
    return f"{number:g} s" if isinstance(number, (int, float)) else f"{number} s"


def plan(
    gates: Sequence[RobotGate],
    settings: Mapping[str, Any],
    context: StageContext,
    *,
    verification_sha256: str | None = None,
) -> tuple[RolloutStep, ...]:
    health = _seconds(value(settings, "health_window_s"))
    state_timeout = _seconds(value(settings, "state_timeout_s"))
    task_timeout = _seconds(value(settings, "task_timeout_s"))
    stacks = {gate.robot_id: gate.stack for gate in gates}
    evidence = f"migration/verification.json (sha256 {verification_sha256})" if verification_sha256 \
        else "migration/verification.json"
    steps: list[RolloutStep] = []
    previous: str | None = None
    for index, gate in enumerate(order(gates, settings), start=1):
        robot = gate.robot_id
        stacks = {**stacks, robot: ROS2_STACK}
        preconditions = [
            (f"step {index - 1} ({previous}) finished its {health} health window without a rollback"
             if previous else "fleet_config succeeded for the current migration/fleet/fleet-profile.yaml"),
            f"{robot} has the verdict {gate.verdict} in {evidence}",
            f"{robot}'s bridge is running from migration/deploy/bridge/{robot}.yaml",
            "every other robot reports state to Open-RMF",
        ]
        switch = (
            f"stop {robot}'s bridge and its ROS 1 stack",
            f"start {robot}'s migrated ROS 2 stack from branch {context.migration_branch} with "
            f"migration/deploy/dds/fleet.env and the parameters in migration/deploy/qos/{robot}.yaml",
        )
        checks = [
            f"{robot} appears in the Open-RMF fleet state within {state_timeout}",
            f"no other robot's Open-RMF state pauses for more than {state_timeout}",
            f"one go-to-place task for {robot} finishes within {task_timeout}",
            f"the checks above hold for the whole {health} health window",
        ]
        checks += [f"watch: {item}" for item in gate.watch]
        rollback = (
            f"stop {robot}'s ROS 2 stack",
            f"restore {robot}'s ROS 1 stack from branch {context.source_branch} at baseline commit "
            f"{context.baseline_commit}",
            f"restart {robot}'s bridge from migration/deploy/bridge/{robot}.yaml",
            f"set navigation_stack: {ROS1_STACK} for {robot} in {PROFILE_PATH} and run fleet_config",
        )
        after = (
            f"set navigation_stack: {ROS2_STACK} for {robot} in {PROFILE_PATH}",
            f"run fleet_config, then deploy; the rerun drops {robot}'s bridge and the next robot becomes step 1",
        )
        steps.append(RolloutStep(index, robot, gate.verdict, tuple(preconditions), switch, tuple(checks),
                                 "any failed health check during the step", rollback, dict(stacks),
                                 gate.watch, after))
        previous = robot
    return tuple(steps)


def initial_stacks(gates: Sequence[RobotGate]) -> dict[str, str]:
    return {gate.robot_id: gate.stack for gate in sorted(gates, key=lambda item: item.robot_id)}


__all__ = ["initial_stacks", "order", "plan"]
