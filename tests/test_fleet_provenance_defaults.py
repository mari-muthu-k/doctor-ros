"""Task 3.1: provenance checks and documented defaults."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.domain.fleet_profile import FleetProfile, default, inferred, iter_tagged, provided
from doctor_ros.fleet.defaults import BASES, apply_defaults
from doctor_ros.fleet.provenance import check_provenance, source_path

REPO = frozenset({"config/missions/round.yaml", "src/base.py", "maps/ward.yaml",
                  "migration/fleet/fleet-interface.yaml", "migration/fleet/fleet-profile.yaml"})
CONFIG = frozenset({"docs/fleet.xlsx"})


def _waypoint(name, x=0.0, source="config/missions/round.yaml", **extra):
    return inferred({"name": name, "x": x, "y": 0.0, "level": "L1", **extra}, source)


def _profile(*waypoints, robots=("r1",)):
    return {
        "schema": "doctor-ros/fleet-profile", "version": 1,
        "robots": [{"id": robot_id} for robot_id in robots],
        "maps": {"levels": [inferred({"name": "L1", "map_file": "maps/ward.yaml", "elevation": 0.0},
                                     "maps/ward.yaml")]},
        "traffic": {"waypoints": list(waypoints)},
    }


def test_source_path_strips_fragments_and_line_numbers():
    assert source_path("src/base.py:12") == "src/base.py"
    assert source_path("src/base.py:12:3") == "src/base.py"
    assert source_path("migration/fleet/fleet-interface.yaml#robots/r1") == "migration/fleet/fleet-interface.yaml"
    assert source_path("../outside.yaml") is None
    assert source_path("C:/abs.yaml") is None


def test_values_written_by_an_agent_from_a_spreadsheet_are_accepted_by_tag_only():
    profile = _profile(provided({"name": "ward", "x": 1.0, "y": 2.0, "level": "L1"}, "docs/fleet.xlsx"))
    profile["tasks"] = {"task_types": provided(["delivery"], "docs/fleet.xlsx")}
    assert check_provenance(profile, REPO, CONFIG) == ()


def test_each_invalid_provenance_is_rejected_with_its_field():
    """Feature: fleet-config, Property 3 (examples)."""
    profile = _profile(
        {"value": {"name": "a", "x": 0.0, "y": 0.0}, "provenance": "inferred"},
        inferred({"name": "b", "x": 0.0, "y": 0.0}, "src/missing.py"),
        inferred({"name": "c", "x": 0.0, "y": 0.0}, "migration/fleet/fleet-profile.yaml"),
        provided({"name": "d", "x": 0.0, "y": 0.0}, "docs/other.xlsx"),
    )
    profile["charging"] = {"recharge_threshold": default(0.3, "recharge_threshold"),
                           "recharge_soc": default(1.0, "made_up")}
    profile["fleet"] = {"name": {"value": "f", "provenance": "guessed"}}
    codes = {(issue.code, issue.path) for issue in check_provenance(profile, REPO, CONFIG)}
    assert codes == {
        ("inferred_source_missing", "traffic.waypoints[a]"),
        ("inferred_source_not_found", "traffic.waypoints[b]"),
        ("inferred_source_not_found", "traffic.waypoints[c]"),
        ("provided_source_invalid", "traffic.waypoints[d]"),
        ("default_value_modified", "charging.recharge_threshold"),
        ("default_basis_unknown", "charging.recharge_soc"),
        ("provenance_invalid", "fleet.name"),
    }


def test_defaults_fill_documented_values():
    profile, issues = apply_defaults(_profile(_waypoint("r1_charger"), _waypoint("ward", 3.0)))
    assert issues == ()
    view = FleetProfile(profile)
    assert view.value("tasks.task_types") == ["patrol", "go-to-place"]
    assert view.value("charging.recharge_threshold") == 0.2
    assert view.value("access.doors") == [] and view.value("access.emergency_stop") == "pause"
    assert view.section_robot_value("charging", "r1", "charger") == "r1_charger"
    assert view.robot_value("r1", "start") == "r1_charger"
    assert view.section_robot_value("maps", "r1", "level") == "L1"
    assert view.section_robot_value("maps", "r1", "transform") == {"tx": 0.0, "ty": 0.0, "yaw": 0.0, "scale": 1.0}
    assert view.section_robot_value("state_tracking", "r1", "odometry_topic") is None
    assert view.lanes() == [{"from": "r1_charger", "to": "ward", "bidirectional": True}]
    assert check_provenance(profile, REPO, CONFIG) == ()


def test_single_robot_uses_the_only_flagged_charger_and_many_robots_need_names():
    profile, issues = apply_defaults(_profile(_waypoint("dock", is_charger=True), _waypoint("ward", 2.0)))
    assert issues == () and FleetProfile(profile).section_robot_value("charging", "r1", "charger") == "dock"
    _, issues = apply_defaults(_profile(_waypoint("dock", is_charger=True), robots=("r1", "r2")))
    assert {(issue.code, issue.path) for issue in issues} == {
        ("charger_missing", "charging.robots.r1.charger"), ("charger_missing", "charging.robots.r2.charger")}


def test_no_waypoints_fails_instead_of_inventing_them():
    """Feature: fleet-config, Property 4 (empty case)."""
    profile, issues = apply_defaults(_profile())
    assert [issue.code for issue in issues] == ["waypoints_missing"]
    assert FleetProfile(profile).waypoints() == [] and FleetProfile(profile).lanes() == []


def test_default_lanes_follow_each_mission_sequence_then_the_profile_order():
    profile, _ = apply_defaults(_profile(
        _waypoint("a"), _waypoint("b", 1.0), _waypoint("c", 2.0, source="config/missions/other.yaml"),
        _waypoint("d", 3.0, source="config/missions/other.yaml"),
        provided({"name": "e", "x": 4.0, "y": 0.0, "level": "L1"}, "docs/fleet.xlsx"),
        provided({"name": "f", "x": 5.0, "y": 0.0, "level": "L1"}, "docs/fleet.xlsx"),
    ))
    assert [(lane["from"], lane["to"]) for lane in FleetProfile(profile).lanes()] == [
        ("a", "b"), ("c", "d"), ("e", "f")]


_tag = st.sampled_from(("provided", "inferred", "default", None))


@st.composite
def _partial_profiles(draw):
    names = draw(st.lists(st.sampled_from(["a", "b", "c", "r1_charger"]), unique=True, max_size=4))
    profile = _profile(*[_waypoint(name, float(i)) for i, name in enumerate(names)],
                       robots=tuple(draw(st.lists(st.sampled_from(["r1", "r2"]), unique=True, min_size=1))))
    for path, value in (("charging.recharge_threshold", 0.35), ("tasks.task_types", ["delivery"]),
                        ("access.emergency_stop", "pause"), ("fleet.name", "ward")):
        tag = draw(_tag)
        if tag is None:
            continue
        section, key = path.split(".")
        node = provided(value, "docs/fleet.xlsx") if tag == "provided" else (
            inferred(value, "src/base.py") if tag == "inferred" else None)
        if node is not None:
            profile.setdefault(section, {})[key] = node
    if draw(st.booleans()) and len(names) >= 2:
        profile["traffic"]["lanes"] = [provided({"from": names[0], "to": names[1], "bidirectional": False},
                                                "docs/fleet.xlsx")]
    return profile


@settings(max_examples=150)
@given(_partial_profiles())
def test_defaults_only_fill_gaps_and_are_idempotent(profile):
    """Feature: fleet-config, Property 2."""
    filled, _ = apply_defaults(profile)
    before = dict(iter_tagged(profile))
    after = dict(iter_tagged(filled))
    for path, node in before.items():
        assert after[path] == node
    for path, node in after.items():
        if path not in before:
            assert node["provenance"] == "default" and node["basis"] in BASES
    assert apply_defaults(filled)[0] == filled


@settings(max_examples=150)
@given(_partial_profiles())
def test_defaults_never_invent_waypoints_or_coordinates(profile):
    """Feature: fleet-config, Property 4."""
    filled, issues = apply_defaults(profile)
    names = {value["name"] for value in FleetProfile(profile).waypoints()}
    assert FleetProfile(filled).waypoints() == FleetProfile(profile).waypoints()
    for lane in FleetProfile(filled).lanes():
        assert lane["from"] in names and lane["to"] in names
    if not names:
        assert "waypoints_missing" in {issue.code for issue in issues}


@settings(max_examples=100)
@given(st.sampled_from(["src/gone.py", "", None, "../x.py", "migration/fleet/fleet-profile.yaml"]),
       st.sampled_from(["docs/nope.xlsx", "", None]))
def test_invalid_sources_are_always_rejected(inferred_source, provided_source):
    """Feature: fleet-config, Property 3."""
    profile = {"fleet": {
        "name": {"value": "f", "provenance": "inferred", **({"source": inferred_source} if inferred_source is not None else {})},
        "footprint": {"value": 0.3, "provenance": "provided", **({"source": provided_source} if provided_source is not None else {})},
    }}
    issues = {issue.path for issue in check_provenance(profile, REPO, CONFIG)}
    assert issues == {"fleet.name", "fleet.footprint"}
