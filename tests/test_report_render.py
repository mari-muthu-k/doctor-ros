"""Task 9.1: the pure report collector and renderer."""

from __future__ import annotations

import json
import random
import re

from hypothesis import given, settings, strategies as st

from doctor_ros.report.collect import (
    ANALYSIS_PATH, BUILD_PATH, CHANGES_PATH, DEPLOY_PATH, FLEET_STATUS_PATH, PROFILE_PATH, STATE_PATH,
    VERIFICATION_PATH, collect,
)
from doctor_ros.report.render import MAX_ROWS, render
from fakes.deploy import verification_report

STATE = "schema_version: 1\nsource_branch: main\nmigration_branch: ros2-jazzy\nbaseline_commit: 0123abcd\n"


def _texts(name: str = "r1", *, rule: str = "py.rospy_to_rclpy", extra_todos: int = 0) -> dict[str, str]:
    analysis = {"outcome": "success", "inventory": [{"category": "python", "path": "src/a.py"},
                                                    {"category": "launch", "path": "launch/a.launch"}],
                "fleet_interface": {"topology": "shared_ros_master", "robots": [{"robot_id": name}]},
                "unresolved": []}
    changes = {"outcome": "incomplete",
               "changes": [{"rule_id": rule, "status": "changed", "source_path": "src/a.py"}],
               "todos": [{"rule_id": rule, "source_path": f"src/{index}.py", "reason": f"check {name}"}
                         for index in range(1 + extra_todos)]}
    deploy = {"outcome": "incomplete", "target": "site",
              "gates": [{"robot_id": name, "stack": "ros1_move_base", "verdict": "PASS", "eligible": True}],
              "rollout": [{"index": 1, "robot_id": name, "verdict": "PASS", "rollback_trigger": "any failed check"}],
              "bridges": {name: [{"topic": f"/{name}/odom"}]},
              "unsupported": [{"robot_id": name, "name": f"/{name}/move_base", "reason": "ros1_bridge_actions_unsupported"}]}
    fleet = {"outcome": "success", "counts": {"provided": 2, "inferred": 1, "default": 3},
             "unsupported": [{"area": "access", "description": f"lift for {name}", "reason": "not_in_profile_schema_v1"}]}
    profile = ("robots:\n- id: r1\n  namespace: {value: /r1, provenance: inferred, source: x.yaml}\n"
               "charging:\n  recharge_threshold: {value: 0.2, provenance: default, basis: recharge_threshold}\n")
    return {
        STATE_PATH: STATE,
        ANALYSIS_PATH: json.dumps(analysis),
        CHANGES_PATH: json.dumps(changes),
        BUILD_PATH: json.dumps({"outcome": "success", "automatic_fix_attempts": 1}),
        VERIFICATION_PATH: json.dumps(verification_report({name: "PARTIAL"}).to_dict()),
        FLEET_STATUS_PATH: json.dumps(fleet),
        PROFILE_PATH: profile,
        DEPLOY_PATH: json.dumps(deploy),
    }


def test_all_sections_render_with_their_content():
    html = render(collect(_texts(), stage="deploy", outcome="incomplete"))
    for title in ("Analysis", "Changes", "Build", "Verification", "Fleet assumptions", "Rollout plan"):
        assert f">{title} <span" in html
    assert "Latest stage: <strong>deploy</strong> (incomplete)" in html
    assert "py.rospy_to_rclpy" in html and "recharge_threshold" in html and "ros1_bridge_actions_unsupported" in html
    assert html.startswith("<!DOCTYPE html>\n") and html.endswith("</html>\n") and "\r" not in html


def test_missing_and_broken_artifacts_give_their_states():
    texts = _texts()
    del texts[BUILD_PATH]
    texts[DEPLOY_PATH] = "{not json"
    inputs = collect(texts)
    assert inputs.section("build").state == "not_run"
    assert inputs.section("rollout").state == "unreadable"
    html = render(inputs)
    assert "Not run yet: <code>migration/logs/build.json</code>" in html
    assert "Unreadable: <code>migration/deploy/deploy.json</code>" in html
    empty = render(collect({}))
    assert empty.count('class="state not_run"') == 6


def test_the_only_commit_id_is_the_baseline_commit():
    html = render(collect(_texts()))
    assert "0123abcd" in html
    hexes = set(re.findall(r"\b[0-9a-f]{7,40}\b", html))
    assert hexes == {"0123abcd"}


def test_tables_are_capped():
    html = render(collect(_texts(extra_todos=MAX_ROWS + 5)))
    assert f"{6} more rows are not shown." in html


def _shuffle_json(text: str, seed: int) -> str:
    def shuffle(value):
        if isinstance(value, dict):
            items = list(value.items())
            random.Random(seed).shuffle(items)
            return {key: shuffle(item) for key, item in items}
        if isinstance(value, list):
            return [shuffle(item) for item in value]
        return value

    return json.dumps(shuffle(json.loads(text)))


@settings(max_examples=60, deadline=None)
@given(st.integers(min_value=0, max_value=10_000))
def test_property_8_report_is_byte_identical_across_runs_and_key_orders(seed):
    """Feature: deploy-demo-report, Property 8 (report)"""

    texts = _texts()
    shuffled = {path: (_shuffle_json(text, seed) if path.endswith(".json") else text) for path, text in texts.items()}
    first = render(collect(texts, stage="verify", outcome="failure"))
    assert first == render(collect(shuffled, stage="verify", outcome="failure"))
    assert first == render(collect(texts, stage="verify", outcome="failure"))


HOSTILE = st.text(min_size=1, max_size=30).map(lambda text: text + '<script>alert(1)</script>"javascript:x')


@settings(max_examples=120, deadline=None)
@given(name=HOSTILE.filter(lambda text: "\x00" not in text), rule=HOSTILE)
def test_property_9_report_is_self_contained_for_hostile_strings(name, rule):
    """Feature: deploy-demo-report, Property 9"""

    html = render(collect(_texts(name, rule=rule), stage="deploy", outcome="success"))
    assert "<script" not in html.lower()
    assert not re.search(r"""(?:src|href)\s*=\s*["'](?!#)""", html, re.IGNORECASE)
    assert "javascript:x" not in html.replace("&quot;javascript:x", "")
    assert html.count("<style>") == 1
