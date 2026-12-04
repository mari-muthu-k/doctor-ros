"""Task 7.1: the deterministic Open-RMF generator."""

from __future__ import annotations

import copy
import os
import random

import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.fleet.defaults import apply_defaults
from doctor_ros.fleet.graph import build_graph
from doctor_ros.fleet.maps import load_map
from doctor_ros.fleet.validate import validate
from doctor_ros.fleet.generate import generate
from fakes.fleet import FIXTURE, fixture_map, fixture_profile

GOLDEN = FIXTURE / "golden"
EXPECTED_FILES = [
    "dispatch.py", "docker-compose.rmf.yml", "fleet_adapter.yaml", "fleet_manager.py", "lane_closures.yaml",
    "maps/L1.pgm", "nav_graphs/ward_fleet.yaml", "ward_fleet.building.yaml",
]


def _inputs(profile=None):
    filled, issues = apply_defaults(profile or fixture_profile())
    assert issues == ()
    text, image = fixture_map()
    grid = load_map(text, image, map_file="maps/ward.yaml")
    return filled, {"L1": grid}, {"L1": image}


def _load(files, name):
    return yaml.safe_load(files[name].decode("utf-8"))


def test_fixture_profile_validates_and_generates_the_expected_files():
    profile, grids, images = _inputs()
    assert validate(profile, build_graph(profile), grids) == ()
    files = generate(profile, grids, images)
    assert list(files) == EXPECTED_FILES
    assert files["maps/L1.pgm"] == images["L1"]


def test_generated_files_match_the_golden_files():
    files = generate(*_inputs())
    if os.environ.get("DOCTOR_ROS_UPDATE_GOLDEN") == "1":
        for name, content in files.items():
            if name.endswith(".yaml"):
                (GOLDEN / name).parent.mkdir(parents=True, exist_ok=True)
                (GOLDEN / name).write_bytes(content)
    for name, content in files.items():
        if name.endswith(".yaml"):
            assert (GOLDEN / name).read_bytes() == content, name


def test_fleet_adapter_keeps_each_robot_stack_and_capabilities():
    adapter = _load(generate(*_inputs()), "fleet_adapter.yaml")
    fleet = adapter["rmf_fleet"]
    assert fleet["name"] == "ward_fleet"
    assert fleet["limits"]["linear"] == [0.7, 0.5] and fleet["limits"]["angular"] == [0.6, 2.0]
    assert fleet["task_capabilities"] == {"loop": True, "delivery": True}
    assert fleet["recharge_threshold"] == 0.2 and fleet["recharge_soc"] == 1.0
    robots = fleet["robots"]
    assert robots["meal_bot"]["charger"] == "meal_bot_charger"
    assert robots["meal_bot"]["doctor_ros"]["navigation_stack"] == "ros2_nav2"
    assert robots["linen_bot"]["doctor_ros"]["navigation_stack"] == "ros1_move_base"
    assert robots["linen_bot"]["doctor_ros"]["odometry_topic"] == "/linen_bot/odom"
    assert robots["linen_bot"]["doctor_ros"]["emergency_stop"] == "pause"
    assert adapter["reference_coordinates"]["L1"]["rmf"] == adapter["reference_coordinates"]["L1"]["robot"]


def test_nav_graph_and_building_use_map_frame_metres_and_doors():
    files = generate(*_inputs())
    graph = _load(files, "nav_graphs/ward_fleet.yaml")
    level = graph["levels"]["L1"]
    names = [vertex[2]["name"] for vertex in level["vertices"]]
    assert names == sorted(names)
    hall = level["vertices"][names.index("hall")]
    assert hall[:2] == [5.0, 1.0] and hall[2]["is_charger"] is False
    assert level["vertices"][names.index("meal_bot_charger")][2]["is_charger"] is True
    i, j = names.index("hall"), names.index("linen_bot_charger")
    doors = {(a, b): params.get("door_name") for a, b, params in level["lanes"]}
    assert doors[(i, j)] == doors[(j, i)] == "ward_door"
    speeds = {(a, b): params["speed_limit"] for a, b, params in level["lanes"]}
    assert speeds[(names.index("meal_bot_charger"), i)] == 0.5
    assert graph["doors"]["ward_door"]["endpoints"] == [[7.0, 1.5], [7.0, 0.5]]
    building = _load(files, "ward_fleet.building.yaml")
    assert building["coordinate_system"] == "cartesian_meters"
    assert building["levels"]["L1"]["drawing"]["filename"] == "maps/L1.pgm"
    vertex = building["levels"]["L1"]["vertices"][names.index("hall")]
    assert vertex[:4] == [5.0, 1.0, 0.0, "hall"]
    assert len(building["levels"]["L1"]["lanes"]) == 5 and len(building["levels"]["L1"]["doors"]) == 1


def test_closed_lane_stays_in_the_graph_and_is_listed_for_closure():
    files = generate(*_inputs())
    level = _load(files, "nav_graphs/ward_fleet.yaml")["levels"]["L1"]
    names = [vertex[2]["name"] for vertex in level["vertices"]]
    closures = _load(files, "lane_closures.yaml")
    assert closures["fleet_name"] == "ward_fleet"
    assert closures["closed_lanes"] == [{"level": "L1", "from": "west", "to": "hall", "lane_index": 6}]
    lane = level["lanes"][6]
    assert (names[lane[0]], names[lane[1]]) == ("west", "hall")


def test_unsupported_rules_never_reach_a_generated_file():
    files = generate(*_inputs())
    text = b"".join(content for name, content in files.items() if name.endswith(".yaml")).decode("utf-8")
    assert "22:00" not in text and "service lift" not in text and "unsupported" not in text


def _permute(profile, rng):
    result = copy.deepcopy(profile)
    for container, key in ((result, "robots"), (result["traffic"], "waypoints"), (result["traffic"], "lanes"),
                           (result, "unsupported_rules")):
        rng.shuffle(container[key])

    def keys(value):
        if isinstance(value, dict):
            items = list(value.items())
            rng.shuffle(items)
            return {key: keys(item) for key, item in items}
        if isinstance(value, list):
            return [keys(item) for item in value]
        return value

    return keys(result)


@settings(max_examples=60, deadline=None)
@given(st.integers(0, 1_000_000))
def test_generation_is_byte_identical_across_input_order(seed):
    """Feature: fleet-config, Property 5."""
    profile, grids, images = _inputs()
    shuffled = _permute(profile, random.Random(seed))
    assert generate(profile, grids, images) == generate(shuffled, grids, images)
    assert generate(profile, grids, images) == generate(copy.deepcopy(profile), grids, images)
