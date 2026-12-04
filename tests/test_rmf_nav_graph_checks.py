"""B: Nav graph checks in fleet_config (items 8 and 9)."""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from doctor_ros.domain.fleet_profile import FleetProfile, inferred, provided
from doctor_ros.fleet.defaults import apply_defaults
from doctor_ros.fleet.generate import nav_graph
from doctor_ros.fleet.graph import build_graph
from doctor_ros.fleet.maps import load_map
from doctor_ros.fleet.validate import validate
from fakes.fleet import complete_profile, fixture_map, minimal_profile, pgm, map_yaml, waypoint


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _linear_profile(robot_ids=("r1", "r2")) -> dict[str, Any]:
    """A simple 3-waypoint corridor. r1 charger is at one end, r2 charger at the other."""
    # Use the charger names as endpoints so defaults place each robot at its own end.
    wpts = [
        waypoint("r1_charger", 0.0, 0.0, level="L1"),
        waypoint("mid", 1.0, 0.0, level="L1"),
        waypoint("r2_charger", 2.0, 0.0, level="L1"),
    ]
    profile, issues = apply_defaults(minimal_profile(robot_ids, waypoints=wpts))
    assert issues == (), issues
    return profile


def _map_for_level(profile: dict[str, Any]) -> dict[str, Any]:
    text, image = fixture_map()
    return {"L1": load_map(text, image)}


# ---------------------------------------------------------------------------
# item 8: linear deadlock detection
# ---------------------------------------------------------------------------


def test_linear_graph_with_two_robots_on_opposite_ends_reports_deadlock():
    profile = _linear_profile()
    graphs = build_graph(profile)
    grids = _map_for_level(profile)
    failures = validate(profile, graphs, grids)
    checks = {f.check for f in failures}
    assert "linear_deadlock" in checks, [f.check for f in failures]


def test_linear_deadlock_names_the_endpoints_and_the_robots():
    profile = _linear_profile()
    graphs = build_graph(profile)
    grids = _map_for_level(profile)
    failures = validate(profile, graphs, grids)
    deadlock = next(f for f in failures if f.check == "linear_deadlock")
    assert "r1" in deadlock.detail and "r2" in deadlock.detail
    # Endpoints must be named in the element field
    assert "<->" in deadlock.element


def test_linear_graph_with_one_robot_does_not_report_deadlock():
    wpts = [
        waypoint("A", 0.0, 0.0, level="L1"),
        waypoint("B", 1.0, 0.0, level="L1"),
        waypoint("r1_charger", 0.0, 0.0, level="L1"),
    ]
    profile, issues = apply_defaults(minimal_profile(("r1",), waypoints=wpts))
    assert issues == ()
    graphs = build_graph(profile)
    grids = _map_for_level(profile)
    failures = validate(profile, graphs, grids)
    assert all(f.check != "linear_deadlock" for f in failures)


def test_branched_graph_does_not_report_deadlock():
    """A T-shaped graph has a branch point; robots can step into it."""
    wpts = [
        waypoint("hub", 1.0, 0.0, level="L1"),
        waypoint("north", 1.0, 1.0, level="L1"),
        waypoint("r1_charger", 0.0, 0.0, level="L1"),
        waypoint("r2_charger", 2.0, 0.0, level="L1"),
        waypoint("south", 1.0, -1.0, level="L1"),
    ]
    profile, issues = apply_defaults(minimal_profile(("r1", "r2"), waypoints=wpts))
    assert issues == ()
    graphs = build_graph(profile)
    grids = _map_for_level(profile)
    failures = validate(profile, graphs, grids)
    assert all(f.check != "linear_deadlock" for f in failures)


# ---------------------------------------------------------------------------
# item 9: capacity=1 lane -> mutex group in nav graph
# ---------------------------------------------------------------------------


def _profile_with_capacity_lane() -> dict[str, Any]:
    wpts = [
        waypoint("r1_charger", 0.0, 0.0),
        waypoint("corridor_a", 1.0, 0.0),
        waypoint("corridor_b", 2.0, 0.0),
        waypoint("r2_charger", 3.0, 0.0),
    ]
    profile, issues = apply_defaults(minimal_profile(("r1", "r2"), waypoints=wpts))
    assert issues == ()
    # Add a capacity-1 lane on the corridor segment
    profile["traffic"]["lanes"] = [
        {"value": {"from": "r1_charger", "to": "corridor_a", "bidirectional": True},
         "provenance": "inferred", "source": "config/missions/round.yaml"},
        {"value": {"from": "corridor_a", "to": "corridor_b", "bidirectional": True, "capacity": 1},
         "provenance": "provided", "source": "docs/fleet.xlsx"},
        {"value": {"from": "corridor_b", "to": "r2_charger", "bidirectional": True},
         "provenance": "inferred", "source": "config/missions/round.yaml"},
    ]
    return profile


def test_capacity_1_lane_produces_mutex_param_in_nav_graph():
    profile = _profile_with_capacity_lane()
    graphs = build_graph(profile)
    result = nav_graph(FleetProfile(profile), graphs, {})
    for level_data in result["levels"].values():
        for lane in level_data["lanes"]:
            a_idx, b_idx, params = lane
            verts = level_data["vertices"]
            a_name = verts[a_idx][2]["name"]
            b_name = verts[b_idx][2]["name"]
            if {a_name, b_name} == {"corridor_a", "corridor_b"}:
                assert "mutex" in params, f"capacity-1 lane {a_name}<->{b_name} missing mutex param"
                assert params["mutex"].startswith("mutex_")
                return
    pytest.fail("corridor_a <-> corridor_b lane not found in nav graph")


def test_both_directions_of_capacity_1_lane_share_the_same_mutex_name():
    profile = _profile_with_capacity_lane()
    graphs = build_graph(profile)
    result = nav_graph(FleetProfile(profile), graphs, {})
    mutex_names: list[str] = []
    for level_data in result["levels"].values():
        verts = level_data["vertices"]
        for lane in level_data["lanes"]:
            a_idx, b_idx, params = lane
            a_name = verts[a_idx][2]["name"]
            b_name = verts[b_idx][2]["name"]
            if {a_name, b_name} == {"corridor_a", "corridor_b"}:
                if "mutex" in params:
                    mutex_names.append(params["mutex"])
    assert len(mutex_names) == 2, "both directions must carry a mutex"
    assert mutex_names[0] == mutex_names[1], "both directions must share the same mutex group name"


def test_lane_without_capacity_has_no_mutex_param():
    profile = _profile_with_capacity_lane()
    graphs = build_graph(profile)
    result = nav_graph(FleetProfile(profile), graphs, {})
    for level_data in result["levels"].values():
        verts = level_data["vertices"]
        for lane in level_data["lanes"]:
            a_idx, b_idx, params = lane
            a_name = verts[a_idx][2]["name"]
            b_name = verts[b_idx][2]["name"]
            if {a_name, b_name} == {"r1_charger", "corridor_a"}:
                assert "mutex" not in params


def test_capacity_field_is_accepted_by_schema_validator():
    from doctor_ros.fleet.schema import validate_schema
    profile = _profile_with_capacity_lane()
    issues = validate_schema(profile)
    # capacity is a valid field; no schema errors about it
    capacity_issues = [i for i in issues if "capacity" in i.message.lower() or "unknown_field" == i.code]
    assert capacity_issues == [], capacity_issues
