"""Task 4.1: schema validation of the fleet profile after defaults."""

from __future__ import annotations

import pytest

from doctor_ros.domain.fleet_profile import inferred
from doctor_ros.fleet.defaults import apply_defaults
from doctor_ros.fleet.schema import validate_schema
from fakes.fleet import complete_profile, given, minimal_profile, waypoint, with_value


def _codes(profile):
    return {(issue.code, issue.path) for issue in validate_schema(profile)}


def test_minimal_profile_is_valid_only_after_defaults():
    minimal = minimal_profile(("r1", "r2"))
    before = _codes(minimal)
    assert ("field_missing", "charging.robots.r1.charger") in before
    filled, issues = apply_defaults(minimal)
    assert issues == ()
    assert validate_schema(filled) == ()


@pytest.mark.parametrize("dotted,node,expected", [
    ("fleet.name", given("bad name"), ("field_invalid", "fleet.name")),
    ("fleet.footprint", given(-1.0), ("field_invalid", "fleet.footprint")),
    ("fleet.limits.linear", given([0.5]), ("field_invalid", "fleet.limits.linear")),
    ("fleet.reversible", True, ("untagged_value", "fleet.reversible")),
    ("fleet.colour", given("red"), ("unknown_field", "fleet.colour")),
    ("charging.recharge_threshold", given(0.0), ("field_invalid", "charging.recharge_threshold")),
    ("charging.recharge_soc", given(1.5), ("field_invalid", "charging.recharge_soc")),
    ("charging.robots.r1.charger", given("nowhere"), ("reference_invalid", "charging.robots.r1.charger")),
    ("charging.robots.ghost", {"charger": given("ward")}, ("reference_invalid", "charging.robots.ghost")),
    ("maps.robots.r1.level", given("L9"), ("reference_invalid", "maps.robots.r1.level")),
    ("maps.robots.r1.transform", given({"tx": 0, "ty": 0, "yaw": 0, "scale": 0}),
     ("field_invalid", "maps.robots.r1.transform.scale")),
    ("state_tracking.robots.r1.odometry_topic", None, ("field_missing", "state_tracking.robots.r1.odometry_topic")),
    ("tasks.task_types", given([]), ("field_invalid", "tasks.task_types")),
    ("tasks.task_types", given(["patrol", "patrol"]), ("duplicate", "tasks.task_types")),
    ("access.emergency_stop", given("ignore"), ("field_invalid", "access.emergency_stop")),
    ("access.doors", given([{"name": "d1", "lane": ["ward", "x"], "type": "hinged", "width": 1.0}]),
     ("reference_invalid", "access.doors[d1].lane")),
    ("access.doors", given([{"name": "d1", "lane": ["r1_charger", "ward"], "type": "revolving", "width": 1.0}]),
     ("field_invalid", "access.doors[d1].type")),
    ("schema", "something-else", ("schema_mismatch", "schema")),
    ("extra", 1, ("unknown_field", "extra")),
])
def test_each_error_kind_reports_its_field_path(dotted, node, expected):
    profile = with_value(complete_profile(), dotted, node)
    assert expected in _codes(profile)


def test_waypoint_lane_level_and_robot_errors():
    profile = complete_profile()
    profile["traffic"]["waypoints"].append(waypoint("ward", 5.0, 5.0))
    profile["traffic"]["waypoints"].append(waypoint("annex", 5.0, 5.0, level="L2"))
    profile["traffic"]["lanes"].extend([
        given({"from": "ward", "to": "ward", "bidirectional": True}),
        given({"from": "ward", "to": "gone", "bidirectional": True}),
        given({"from": "ward", "to": "annex", "bidirectional": True}),
        given({"from": "r1_charger", "to": "ward", "bidirectional": "yes"}),
        given({"from": "r1_charger", "to": "annex", "bidirectional": True, "speed_limit": 0}),
    ])
    profile["maps"]["levels"].append(inferred({"name": "L1", "map_file": "maps/b.yaml", "elevation": 0}, "maps/b.yaml"))
    profile["robots"].append({"id": "r1"})
    profile["robots"][0]["start"] = given("gone")
    codes = _codes(profile)
    assert {
        ("duplicate", "traffic.waypoints[ward]"),
        ("reference_invalid", "traffic.waypoints[annex].level"),
        ("field_invalid", "traffic.lanes[ward->ward]"),
        ("reference_invalid", "traffic.lanes[ward->gone].to"),
        ("field_invalid", "traffic.lanes[r1_charger->ward].bidirectional"),
        ("field_invalid", "traffic.lanes[r1_charger->annex].speed_limit"),
        ("duplicate", "maps.levels[L1]"),
        ("duplicate", "robots[r1]"),
        ("reference_invalid", "robots[r1].start"),
    } <= codes


def test_unsupported_rules_need_an_area_and_reason():
    profile = complete_profile()
    profile["unsupported_rules"] = [
        given({"area": "access", "description": "lift to L2", "reason": "not_in_profile_schema_v1"}),
        given({"area": "kitchen", "description": "x", "reason": "because"}),
    ]
    codes = _codes(profile)
    assert ("field_invalid", "unsupported_rules[kitchen:x].area") in codes
    assert ("field_invalid", "unsupported_rules[kitchen:x].reason") in codes
    assert not any(path.startswith("unsupported_rules[access:") for _, path in codes)


def test_recharge_threshold_must_not_exceed_recharge_soc():
    profile = with_value(complete_profile(), "charging.recharge_soc", given(0.5))
    profile = with_value(profile, "charging.recharge_threshold", given(0.9))
    assert ("field_invalid", "charging.recharge_threshold") in _codes(profile)


def test_missing_robots_and_levels_are_reported():
    codes = _codes({"schema": "doctor-ros/fleet-profile", "version": 1})
    assert ("field_missing", "robots") in codes and ("field_missing", "maps.levels") in codes
