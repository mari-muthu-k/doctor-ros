"""Task 5.1: DDS environment files and QoS profiles."""

from __future__ import annotations

import yaml
from hypothesis import given, settings as hsettings, strategies as st

from doctor_ros.deploy.bridge import bridge_document, fleet_topics
from doctor_ros.deploy.dds import bridge_env, fleet_env, parse_env
from doctor_ros.deploy.qos import choose_qos, default_qos, overrides_document
from doctor_ros.deploy.settings import skeleton
from doctor_ros.domain.baseline import TopicMapping, TopicsSpec
from doctor_ros.domain.fleet_profile import FleetProfile, provided
from doctor_ros.fleet.emit import dump_yaml
from fakes.deploy import deploy_profile, topics_spec

SOURCE = "migration/deploy/deploy-settings.yaml"
PAIR = {"topic": "/r1/odom", "publisher": "/odom_node", "subscriber": "/adapter", "compatible": True,
        "publisher_qos": "depth=3, durability=TRANSIENT_LOCAL, history=KEEP_LAST, reliability=BEST_EFFORT",
        "subscriber_qos": "depth=3, durability=VOLATILE, history=KEEP_LAST, reliability=BEST_EFFORT"}


def test_fleet_env_has_the_four_variables_and_no_localhost_only():
    data = skeleton(("r1",))
    data["static_peers"] = provided(["10.0.0.4", "gateway.local"], SOURCE)
    data["ros_domain_id"] = provided(42, SOURCE)
    text = fleet_env(data)
    assert text.endswith("\n") and "ROS_LOCALHOST_ONLY" not in text
    assert parse_env(text) == {
        "RMW_IMPLEMENTATION": "rmw_fastrtps_cpp", "ROS_AUTOMATIC_DISCOVERY_RANGE": "SUBNET",
        "ROS_DOMAIN_ID": "42", "ROS_STATIC_PEERS": "10.0.0.4;gateway.local",
    }
    assert list(parse_env(text)) == sorted(parse_env(text))


def test_bridge_env_is_fleet_env_plus_the_robot_master():
    data = skeleton(("r1", "r2"))
    data["robots"]["r2"]["ros_master_uri"] = provided("http://r2.local:11311", SOURCE)
    assert parse_env(bridge_env(data, "r2")) == {**parse_env(fleet_env(data)), "ROS_MASTER_URI": "http://r2.local:11311"}


def test_each_precedence_level_is_chosen_when_higher_ones_are_absent():
    expected = {"reliability": "BEST_EFFORT", "depth": "7"}
    first = choose_qos(message_type="nav_msgs/msg/Odometry", expected=expected, expected_source="topics.yaml#/r1/odom",
                       pairs=[PAIR], ros2_topic="/r1/odom", pairs_source="verification")
    assert (first.reliability, first.durability, first.depth, first.source) == (
        "best_effort", "volatile", 7, "topics.yaml#/r1/odom")
    second = choose_qos(message_type="nav_msgs/msg/Odometry", pairs=[PAIR], ros2_topic="/r1/odom",
                        pairs_source="verification")
    assert (second.reliability, second.durability, second.depth, second.source) == (
        "best_effort", "transient_local", 3, "verification")
    third = choose_qos(message_type="nav_msgs/msg/Odometry", pairs=[PAIR], ros2_topic="/r1/other")
    assert third == default_qos("nav_msgs/msg/Odometry") and third.source == "default:state"


def test_an_incompatible_verification_pair_is_never_a_source():
    pair = dict(PAIR, compatible=False)
    chosen = choose_qos(message_type="nav_msgs/msg/Odometry", pairs=[pair], ros2_topic="/r1/odom")
    assert chosen.source == "default:state"


def test_message_type_defaults():
    assert default_qos("sensor_msgs/msg/LaserScan").to_dict() == {
        "reliability": "best_effort", "durability": "volatile", "history": "keep_last", "depth": 5,
        "source": "default:sensor_data"}
    assert default_qos("nav_msgs/msg/OccupancyGrid").durability == "transient_local"
    assert default_qos("std_msgs/msg/Bool").depth == 10


def test_qos_overrides_document_uses_ros2_names_and_roles():
    entries, _ = fleet_topics("r1", topics_spec("r1"), FleetProfile(deploy_profile({"r1": "ros1_move_base"})))
    document = yaml.safe_load(dump_yaml(overrides_document(entries)))
    overrides = document["/**"]["ros__parameters"]["qos_overrides"]
    assert overrides["/r1/battery_low"]["publisher"]["reliability"] == "reliable"
    assert "subscription" in overrides["/r1/move_base_simple/goal"]
    assert overrides["/r1/scan"]["publisher"] == {"reliability": "best_effort", "durability": "volatile",
                                                   "history": "keep_last", "depth": 5}


@hsettings(max_examples=150, deadline=None)
@given(
    expected=st.fixed_dictionaries({}, optional={
        "reliability": st.sampled_from(["RELIABLE", "BEST_EFFORT"]),
        "durability": st.sampled_from(["VOLATILE", "TRANSIENT_LOCAL"]),
        "history": st.sampled_from(["KEEP_LAST", "KEEP_ALL"]),
        "depth": st.integers(min_value=1, max_value=50).map(str),
    }),
    compatible=st.booleans(),
    message_type=st.sampled_from(["std_msgs/Bool", "sensor_msgs/LaserScan", "nav_msgs/OccupancyGrid"]),
)
def test_property_5_bridge_and_qos_files_agree_and_follow_precedence(expected, compatible, message_type):
    """Feature: deploy-demo-report, Property 5"""

    spec = TopicsSpec("r1", topics=(TopicMapping("/r1/t", "/r1/t", message_type, "", "output", expected_qos=expected),))
    pairs = [dict(PAIR, topic="/r1/t", compatible=compatible)]
    entries, _ = fleet_topics("r1", spec, FleetProfile(deploy_profile({"r1": "ros1_move_base"})), pairs=pairs)
    bridge = {item["topic"]: item for item in bridge_document(entries)["topics"]}
    overrides = overrides_document(entries)["/**"]["ros__parameters"]["qos_overrides"]
    for topic, item in bridge.items():
        policies = next(iter(overrides[topic].values()))
        assert item["qos"] == policies and item["queue_size"] == policies["depth"]
    chosen = next(entry for entry in entries if entry.topic == "/r1/t").qos
    if expected.get("reliability") or expected.get("durability") or expected.get("history"):
        assert chosen.source == "topics.yaml#/r1/t"
    elif compatible:
        assert chosen.source == "verification.json#robots/r1/checks/qos"
    else:
        assert chosen.source.startswith("default:")
