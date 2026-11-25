"""Task 4.1: the ros1_bridge parameter_bridge mapping for pending robots."""

from __future__ import annotations

from pathlib import Path

import yaml
from hypothesis import given, settings, strategies as st

from doctor_ros.deploy.bridge import bridge_document, custom_packages, fleet_topics, renamed, resolve
from doctor_ros.deploy.types import ros2_type
from doctor_ros.domain.baseline import TopicMapping, TopicsSpec
from doctor_ros.domain.fleet_profile import FleetProfile
from doctor_ros.fleet.emit import dump_yaml
from fakes.deploy import deploy_profile, topics_spec

GOLDEN = Path(__file__).parent / "fixtures" / "deploy" / "golden" / "bridge_r1.yaml"


def _profile():
    return FleetProfile(deploy_profile({"r1": "ros1_move_base"}))


def test_golden_bridge_file_for_the_fixture_robot():
    entries, _ = fleet_topics("r1", topics_spec("r1"), _profile())
    assert dump_yaml(bridge_document(entries)) == GOLDEN.read_text(encoding="utf-8")


def test_entries_cover_topics_profile_state_and_the_goal_topic():
    entries, unsupported = fleet_topics("r1", topics_spec("r1"), _profile())
    by_topic = {entry.topic: entry for entry in entries}
    assert sorted(by_topic) == [
        "/r1/battery", "/r1/low_battery", "/r1/move_base_simple/goal", "/r1/odom", "/r1/scan",
    ]
    assert by_topic["/r1/battery"].origin == "topics.yaml" and by_topic["/r1/battery"].direction == "1_to_2"
    assert by_topic["/r1/odom"].origin == "profile:state_tracking.odometry_topic"
    assert by_topic["/r1/odom"].ros2_type == "nav_msgs/msg/Odometry"
    goal = by_topic["/r1/move_base_simple/goal"]
    assert goal.direction == "2_to_1" and goal.ros2_type == "geometry_msgs/msg/PoseStamped"
    assert goal.origin == "default:move_base_simple_goal"
    reasons = {(item.name, item.reason) for item in unsupported}
    assert reasons == {
        ("/r1/move_base", "ros1_bridge_actions_unsupported"),
        ("/r1/cmd", "type_mapping_missing"),
        ("/fleet/manual_mode", "type_mapping_missing"),
    }


def test_the_move_base_action_is_unsupported_and_absent_from_the_bridge_file():
    entries, unsupported = fleet_topics("r1", topics_spec("r1"), _profile())
    document = bridge_document(entries)
    assert all("move_base" != item["topic"].rsplit("/", 1)[-1] for item in document["topics"])
    assert any(item.kind == "action" and item.name == "/r1/move_base" for item in unsupported)


def test_renamed_topic_is_bridged_under_the_ros1_name_and_listed():
    entries, _ = fleet_topics("r1", topics_spec("r1"), _profile())
    [entry] = renamed(entries)
    assert entry.topic == "/r1/low_battery" and entry.renamed_to == "/r1/battery_low"
    assert "/r1/battery_low" not in {item["topic"] for item in bridge_document(entries)["topics"]}


def test_known_types_resolve_profile_topics_and_custom_types_are_reported():
    spec = TopicsSpec("r1", topics=(TopicMapping("/r1/cmd", "/r1/cmd", "fleet_msgs/Command", "fleet_msgs/msg/Command",
                                                 "input"),))
    entries, unsupported = fleet_topics("r1", spec, _profile(), known_types={"/fleet/manual_mode": "std_msgs/Bool"})
    by_topic = {entry.topic: entry for entry in entries}
    assert by_topic["/fleet/manual_mode"].direction == "2_to_1" and by_topic["/r1/cmd"].direction == "2_to_1"
    assert custom_packages(entries) == ("fleet_msgs",) and unsupported == ()


def test_names_resolve_against_the_namespace_and_types_map_by_package():
    assert resolve("odom", "/r1") == "/r1/odom" and resolve("odom", None) == "/odom"
    assert resolve("/abs", "/r1") == "/abs" and resolve("odom", "/r1/") == "/r1/odom"
    assert ros2_type("nav_msgs/Odometry") == "nav_msgs/msg/Odometry"
    assert ros2_type("fleet_msgs/Command") is None
    assert ros2_type("x", "fleet_msgs/msg/Command") == "fleet_msgs/msg/Command"
    assert ros2_type("x", "nav2_msgs/action/NavigateToPose") is None


def test_bridge_file_uses_the_documented_parameter_bridge_keys():
    entries, _ = fleet_topics("r1", topics_spec("r1"), _profile())
    document = yaml.safe_load(dump_yaml(bridge_document(entries)))
    assert list(document) == ["topics"]
    for item in document["topics"]:
        assert set(item) == {"topic", "type", "queue_size", "qos"}
        assert set(item["qos"]) == {"history", "depth", "reliability", "durability"}
        assert "/msg/" in item["type"]


_TYPES = st.sampled_from(["std_msgs/Bool", "nav_msgs/Odometry", "fleet_msgs/Thing", "", "sensor_msgs/LaserScan"])


@st.composite
def _mappings(draw):
    count = draw(st.integers(min_value=0, max_value=8))
    items = []
    for index in range(count):
        kind = draw(st.sampled_from(["topic", "action"]))
        items.append(TopicMapping(f"/r1/t{index}", f"/r1/t{index}{draw(st.sampled_from(['', '_v2']))}",
                                  draw(_TYPES), draw(st.sampled_from(["", "fleet_msgs/msg/Thing"])),
                                  draw(st.sampled_from(["input", "output"])), kind))
    return TopicsSpec("r1", topics=tuple(items))


@settings(max_examples=150, deadline=None)
@given(_mappings())
def test_property_3_each_topic_mapping_is_bridged_or_unsupported_never_both(spec):
    """Feature: deploy-demo-report, Property 3"""

    entries, unsupported = fleet_topics("r1", spec, _profile())
    bridged = {entry.topic for entry in entries}
    skipped = {item.name for item in unsupported}
    for mapping in spec.topics:
        assert (mapping.ros1_name in bridged) != (mapping.ros1_name in skipped)
        if mapping.kind == "action":
            assert mapping.ros1_name in skipped
    actions = {mapping.ros1_name for mapping in spec.topics if mapping.kind == "action"}
    assert not actions & {item["topic"] for item in bridge_document(entries)["topics"]}
