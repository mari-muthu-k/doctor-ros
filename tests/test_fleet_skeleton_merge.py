"""Task 2.1: the skeleton profile from the Fleet Interface and the edit-preserving merge."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.domain.fleet_profile import default, inferred, iter_tagged, provided
from doctor_ros.domain.models import FleetInterface, InterfaceEndpoint, RobotInterface, SourceLocation
from doctor_ros.fleet.merge import merge, unknown_robots
from doctor_ros.fleet.skeleton import skeleton

FI = "migration/fleet/fleet-interface.yaml"


def robot(robot_id: str, namespace: str | None = None) -> RobotInterface:
    location = SourceLocation("src/base.py", 12)
    return RobotInterface(robot_id, namespace=namespace, endpoints=(
        InterfaceEndpoint("topic", "odom", "nav_msgs/Odometry", {}, robot_id, "robot", location),
        InterfaceEndpoint("topic", "battery", "sensor_msgs/BatteryState", {}, robot_id, "robot", location),
        InterfaceEndpoint("topic", "chatter", "std_msgs/String", {}, robot_id, "robot", SourceLocation("unknown")),
    ))


INVENTORY = (
    {"path": "maps/ward.yaml", "category": "map"},
    {"path": "maps/ward.pgm", "category": "map"},
    {"path": "config/missions/round.yaml", "category": "mission"},
    {"path": "config/missions/stations.yaml", "category": "mission"},
)
MISSIONS = {
    "config/missions/round.yaml": {"waypoints": [
        {"name": "dock", "x": 0, "y": 0, "charger": True}, {"name": "ward", "x": 4.5, "y": 1},
        {"name": "bad", "x": "1", "y": 2}]},
    "config/missions/stations.yaml": {"stations": {"kitchen": {"x": 1, "y": 2}}},
}


def test_skeleton_infers_robots_topics_levels_and_waypoints_with_sources():
    profile = skeleton(FleetInterface("shared_ros_master", (robot("r1", "/r1"),)), INVENTORY, MISSIONS)
    assert profile["schema"] == "doctor-ros/fleet-profile" and profile["version"] == 1
    assert profile["robots"] == [{
        "id": "r1",
        "namespace": inferred("/r1", f"{FI}#robots/r1/namespace"),
        "navigation_stack": inferred("ros1_move_base", f"{FI}#robots/r1"),
    }]
    assert profile["state_tracking"]["robots"]["r1"] == {
        "odometry_topic": inferred("odom", "src/base.py:12"),
        "battery_topic": inferred("battery", "src/base.py:12"),
    }
    assert profile["maps"]["levels"] == [inferred(
        {"name": "L1", "map_file": "maps/ward.yaml", "elevation": 0.0}, "maps/ward.yaml")]
    assert profile["traffic"]["waypoints"] == [
        inferred({"name": "dock", "x": 0.0, "y": 0.0, "is_charger": True, "level": "L1"},
                 "config/missions/round.yaml"),
        inferred({"name": "ward", "x": 4.5, "y": 1.0, "level": "L1"}, "config/missions/round.yaml"),
    ]
    for _, node in iter_tagged(profile):
        assert node["provenance"] == "inferred" and node["source"]


def test_mission_files_of_other_shapes_add_no_waypoints():
    profile = skeleton(FleetInterface("shared_ros_master", (robot("r1"),)), INVENTORY,
                       {"config/missions/stations.yaml": MISSIONS["config/missions/stations.yaml"]})
    assert "traffic" not in profile
    assert "namespace" not in profile["robots"][0]


def test_fleet_of_one_uses_the_same_path_and_schema():
    """Feature: fleet-config, Property 11 (skeleton part)."""
    one = skeleton(FleetInterface("shared_ros_master", (robot("r1", "/r1"),)), INVENTORY, MISSIONS)
    two = skeleton(FleetInterface("multiple_ros_masters", (robot("r2", "/r2"), robot("r1", "/r1"))),
                   INVENTORY, MISSIONS)
    assert set(one) == set(two)
    assert [item["id"] for item in two["robots"]] == ["r1", "r2"]
    assert two["robots"][0] == one["robots"][0]
    assert two["state_tracking"]["robots"]["r1"] == one["state_tracking"]["robots"]["r1"]


def test_more_than_one_map_leaves_levels_to_the_operator():
    inventory = INVENTORY + ({"path": "maps/annex.yaml", "category": "map"},)
    profile = skeleton(FleetInterface("shared_ros_master", (robot("r1"),)), inventory, MISSIONS)
    assert "maps" not in profile
    assert all("level" not in item["value"] for item in profile["traffic"]["waypoints"])


def test_merge_keeps_edits_and_adds_new_robots_and_waypoints():
    existing = {
        "schema": "doctor-ros/fleet-profile", "version": 1,
        "robots": [{"id": "r1", "navigation_stack": provided("ros2_nav2", "config/fleet.yaml")}],
        "traffic": {"waypoints": [provided({"name": "dock", "x": 9.0, "y": 9.0, "level": "L1"}, "config/fleet.yaml")]},
        "tasks": {"task_types": provided(["delivery"], "config/fleet.yaml")},
    }
    fresh = skeleton(FleetInterface("shared_ros_master", (robot("r1", "/r1"), robot("r2"))), INVENTORY, MISSIONS)
    merged = merge(existing, fresh)
    r1 = merged["robots"][0]
    assert r1["navigation_stack"] == provided("ros2_nav2", "config/fleet.yaml")
    assert r1["namespace"] == inferred("/r1", f"{FI}#robots/r1/namespace")
    assert [item["id"] for item in merged["robots"]] == ["r1", "r2"]
    names = [item["value"]["name"] for item in merged["traffic"]["waypoints"]]
    assert names == ["dock", "ward"]
    assert merged["traffic"]["waypoints"][0]["value"]["x"] == 9.0
    assert merged["tasks"] == existing["tasks"]


def test_unknown_robots_are_reported():
    profile = {"robots": [{"id": "r1"}, {"id": "retired"}]}
    assert unknown_robots(profile, FleetInterface("shared_ros_master", (robot("r1"),))) == ("retired",)


_names = st.sampled_from(["a", "b", "c", "d"])
_tags = st.sampled_from([
    lambda v: provided(v, "config/fleet.yaml"),
    lambda v: inferred(v, "src/base.py"),
    lambda v: default(v, "task_types"),
])


@st.composite
def _profiles(draw):
    profile = {"schema": "doctor-ros/fleet-profile", "version": 1}
    ids = draw(st.lists(_names, unique=True, max_size=3))
    profile["robots"] = [
        {"id": robot_id, **({"start": draw(_tags)(draw(_names))} if draw(st.booleans()) else {})}
        for robot_id in ids
    ]
    names = draw(st.lists(_names, unique=True, max_size=4))
    if names or draw(st.booleans()):
        profile["traffic"] = {"waypoints": [
            draw(_tags)({"name": name, "x": float(draw(st.integers(-5, 5))), "y": 0.0}) for name in names]}
    if draw(st.booleans()):
        profile["charging"] = {"recharge_threshold": draw(_tags)(draw(st.sampled_from([0.1, 0.2, 0.3])))}
    return profile


@settings(max_examples=150)
@given(_profiles(), _profiles())
def test_merge_preserves_existing_fields_and_is_idempotent(existing, addition):
    """Feature: fleet-config, Property 1."""
    merged = merge(existing, addition)
    before = dict(iter_tagged(existing))
    after = dict(iter_tagged(merged))
    for path, node in before.items():
        assert after[path] == node
    assert merge(existing, existing) == existing
    assert merge(merged, addition) == merged
