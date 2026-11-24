"""Task 6.1: the rollout plan and the deploy renderers."""

from __future__ import annotations

import json
from pathlib import Path

from hypothesis import given, settings as hsettings, strategies as st

from doctor_ros.deploy.bridge import fleet_topics
from doctor_ros.deploy.render import DeployView, render_deploy_json, render_rollout_md
from doctor_ros.deploy.rollout import initial_stacks, order, plan
from doctor_ros.deploy.settings import skeleton
from doctor_ros.domain.deploy import RobotGate
from doctor_ros.domain.fleet_profile import FleetProfile, provided
from doctor_ros.domain.models import StageContext
from fakes.deploy import deploy_profile, topics_spec

GOLDEN = Path(__file__).parent / "fixtures" / "deploy" / "golden"
CONTEXT = StageContext(Path("."), "main", "ros2-jazzy", "baseline0")
GATES = (
    RobotGate("alpha", "PARTIAL", "ros1_move_base", True, None, ("replay: latency_ms",)),
    RobotGate("bravo", "PASS", "ros1_move_base", True),
    RobotGate("charlie", "FAIL", "ros1_move_base", False, "verify_fail: scenario"),
    RobotGate("delta", "PASS", "ros2_nav2", True),
)


def fixture_view() -> DeployView:
    settings = skeleton([gate.robot_id for gate in GATES])
    steps = plan(GATES, settings, CONTEXT, verification_sha256="ab" * 32)
    profile = FleetProfile(deploy_profile({gate.robot_id: gate.stack for gate in GATES}))
    bridges, qos, unsupported = {}, {}, []
    for gate in GATES:
        entries, skipped = fleet_topics(gate.robot_id, topics_spec(gate.robot_id), profile)
        if gate.pending:
            bridges[gate.robot_id] = entries
            unsupported.extend(skipped)
        if gate.eligible:
            qos[gate.robot_id] = tuple(entry for entry in entries if not entry.origin.startswith("default:"))
    return DeployView("incomplete", "site", GATES, steps, bridges, qos, tuple(unsupported), settings,
                      {"migration/verification.json": "ab" * 32}, {"migration/deploy/dds/fleet.env": b"x\n"})


def test_golden_rollout_md_and_deploy_json():
    view = fixture_view()
    assert render_rollout_md(view) == (GOLDEN / "rollout.md").read_text(encoding="utf-8")
    assert render_deploy_json(view) == (GOLDEN / "deploy.json").read_text(encoding="utf-8")
    assert render_rollout_md(view) == render_rollout_md(fixture_view())
    assert render_deploy_json(view) == render_deploy_json(fixture_view())


def test_default_order_is_pass_before_partial_and_skips_blocked_and_switched():
    steps = plan(GATES, skeleton(["alpha"]), CONTEXT)
    assert [step.robot_id for step in steps] == ["bravo", "alpha"]
    assert [step.index for step in steps] == [1, 2]


def test_configured_order_wins():
    settings = skeleton(["alpha", "bravo"])
    settings["rollout_order"] = provided(["alpha", "bravo"], "migration/deploy/deploy-settings.yaml")
    assert [gate.robot_id for gate in order(GATES, settings)] == ["alpha", "bravo"]


def test_partial_watch_items_rollback_and_after_success_appear_in_the_step():
    steps = {step.robot_id: step for step in plan(GATES, skeleton(["alpha"]), CONTEXT)}
    alpha = steps["alpha"]
    assert "watch: replay: latency_ms" in alpha.health_checks and alpha.watch == ("replay: latency_ms",)
    assert any("branch main at baseline commit baseline0" in item for item in alpha.rollback)
    assert any("navigation_stack: ros1_move_base" in item for item in alpha.rollback)
    assert any("navigation_stack: ros2_nav2" in item for item in alpha.after_success)
    assert "600 s health window" in alpha.health_checks[-2] or any("600 s" in item for item in alpha.health_checks)
    assert alpha.preconditions[0].startswith("step 1 (bravo) finished")
    text = render_rollout_md(fixture_view())
    assert "## Blocked robots" in text and "charlie (FAIL)" in text and "delta (PASS)" in text
    assert "`/alpha/low_battery` becomes `/alpha/battery_low`" in text
    assert "ros1_bridge_actions_unsupported" in text


@hsettings(max_examples=150, deadline=None)
@given(st.lists(st.tuples(st.sampled_from(["PASS", "PARTIAL", "FAIL", "UNRESOLVED", "missing"]),
                          st.sampled_from(["ros1_move_base", "ros2_nav2"])), min_size=1, max_size=6))
def test_property_6_one_robot_per_step(spec):
    """Feature: deploy-demo-report, Property 6"""

    gates = tuple(RobotGate(f"r{index}", verdict, stack, verdict in ("PASS", "PARTIAL"))
                  for index, (verdict, stack) in enumerate(spec))
    steps = plan(gates, skeleton([gate.robot_id for gate in gates]), CONTEXT)
    candidates = sorted(gate.robot_id for gate in gates if gate.eligible and gate.pending)
    assert sorted(step.robot_id for step in steps) == candidates
    before = initial_stacks(gates)
    blocked = {gate.robot_id for gate in gates if not gate.eligible}
    for step in steps:
        changed = {robot for robot in before if before[robot] != step.fleet[robot]}
        assert changed == {step.robot_id} and step.fleet[step.robot_id] == "ros2_nav2"
        assert all(step.fleet[robot] == initial_stacks(gates)[robot] for robot in blocked)
        before = dict(step.fleet)


def test_deploy_json_records_qos_sources_and_unsupported():
    data = json.loads(render_deploy_json(fixture_view()))
    assert data["qos"]["alpha"]["/alpha/battery"]["source"] == "topics.yaml#/alpha/battery"
    assert data["qos"]["alpha"]["/alpha/odom"]["source"] == "default:state"
    assert {item["reason"] for item in data["unsupported"]} == {"ros1_bridge_actions_unsupported", "type_mapping_missing"}
    assert "delta" not in data["bridges"] and set(data["bridges"]) == {"alpha", "bravo", "charlie"}
    assert data["generated"] == {"migration/deploy/dds/fleet.env": __import__("hashlib").sha256(b"x\n").hexdigest()}
