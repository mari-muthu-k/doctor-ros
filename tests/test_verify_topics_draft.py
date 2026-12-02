"""Task 2.1: baseline models and the pure topics.yaml draft and merge."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings, strategies as st

from doctor_ros.domain.baseline import (
    BaselineManifest,
    EndpointInfo,
    GoalOutcome,
    InputsSpec,
    RosGraph,
    TopicMapping,
    TopicsSpec,
    Tolerances,
    goals_from_json,
    goals_to_json,
)
from doctor_ros.domain.models import AnalysisRequest, InterfaceEndpoint, RobotInterface, SourceLocation
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.analysis import AnalysisService
from doctor_ros.verification.topics_draft import (
    MOVE_BASE_RULE_ID,
    draft,
    expected_qos,
    merge,
    merge_specs,
    ros1_type,
    ros2_type,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "ros1_noetic"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True).stdout.strip()


def _python_fleet_interface(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    shutil.copytree(FIXTURE_ROOT / "python_fleet_bot", root / "python_fleet_bot")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    _git(root, "branch", "-M", "main")
    result = AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))
    return result


def _graph() -> RosGraph:
    node = "/robot_1/fleet_navigation"
    return RosGraph(
        nodes=frozenset({node, "/rosout"}),
        topics={"/robot_1/status": "python_fleet_bot/DeliveryStatus", "/robot_1/debug": "std_msgs/String",
                "/robot_1/goal": "geometry_msgs/PoseStamped"},
        publishers={"/robot_1/status": (EndpointInfo(node),), "/robot_1/debug": (EndpointInfo(node),)},
        subscribers={"/robot_1/goal": (EndpointInfo(node),)},
    )


def test_draft_from_the_python_fixture_fleet_interface(tmp_path):
    result = _python_fleet_interface(tmp_path)
    assert result.fleet_interface is not None
    robot = result.fleet_interface.robots[0]
    changes = {"changes": [{"rule_id": MOVE_BASE_RULE_ID, "source_path": "x.py"}]}
    spec = draft(robot, changes=changes, ros1_graph=_graph(), analysis=dict(result.data))
    by_name = {item.ros1_name: item for item in spec.topics}
    status = by_name["/robot_1/status"]
    assert status.direction == "output"
    assert status.ros2_type == "python_fleet_bot/msg/DeliveryStatus"
    assert status.expected_qos == {
        "history": "KEEP_LAST", "depth": "10", "durability": "TRANSIENT_LOCAL", "reliability": "RELIABLE",
    }
    assert by_name["/robot_1/debug"].expected_qos["durability"] == "VOLATILE"
    assert by_name["/robot_1/goal"].direction == "input"
    action = by_name["/robot_1/move_base"]
    assert action.kind == "action"
    assert action.ros2_name == "/robot_1/navigate_to_pose"
    assert action.ros2_type == "nav2_msgs/action/NavigateToPose"
    assert action.semantic == "target_pose"
    assert action.field_map == {"goal.target_pose": "pose"}
    assert action.rule_id == MOVE_BASE_RULE_ID
    assert spec.node_map == {"/robot_1/fleet_navigation": "/robot_1/fleet_navigation"}
    assert spec.launch_ros1 and spec.launch_ros1.endswith("fleet_robot.launch")
    assert spec.tolerances == Tolerances()
    # Deterministic and serializable.
    assert draft(robot, changes=changes, ros1_graph=_graph(), analysis=dict(result.data)) == spec
    assert TopicsSpec.from_yaml(spec.to_yaml()) == spec


def test_type_normalization():
    assert ros1_type("std_msgs.msg.String") == "std_msgs/String"
    assert ros1_type("std_msgs/msg/String") == "std_msgs/String"
    assert ros2_type("std_msgs/String") == "std_msgs/msg/String"
    assert ros2_type("String") == "String"
    assert expected_qos({}) == {}


def test_semantic_mapping_across_differing_types_survives_redrafting():
    robot = RobotInterface("r1", endpoints=(
        InterfaceEndpoint("action", "move_base", "MoveBaseAction", {}, "r1", "robot", SourceLocation("a.py", 1, 1)),
    ))
    generated = draft(robot)
    edited = generated.to_dict()
    edited["topics"][0]["field_map"] = {"goal.target_pose.pose": "pose.pose", "goal.target_pose.header": "pose.header"}
    edited["topics"][0]["ros2_name"] = "/r1/navigate_to_pose"
    edited["tolerances"]["path_length_rel"] = 0.1
    again = TopicsSpec.from_dict(merge(edited, draft(robot).to_dict()))
    assert again.topics[0].field_map == {"goal.target_pose.pose": "pose.pose", "goal.target_pose.header": "pose.header"}
    assert again.topics[0].ros2_name == "/r1/navigate_to_pose"
    assert again.topics[0].semantic == "target_pose"
    assert again.tolerances.path_length_rel == 0.1
    assert merge_specs(again, generated) == again


def test_merge_adds_only_missing_entries():
    existing = {"robot_id": "r1", "topics": [{"ros1_name": "/a", "ros2_name": "/a2"}]}
    new = {"robot_id": "other", "odometry_topic": "/odom",
           "topics": [{"ros1_name": "/a", "ros2_name": "/a", "direction": "input"}, {"ros1_name": "/b", "ros2_name": "/b"}]}
    merged = merge(existing, new)
    assert merged["robot_id"] == "r1"
    assert merged["odometry_topic"] == "/odom"
    assert merged["topics"][0] == {"ros1_name": "/a", "ros2_name": "/a2", "direction": "input"}
    assert merged["topics"][1]["ros1_name"] == "/b"


LEAF = st.one_of(st.integers(-5, 5), st.text(max_size=4), st.booleans(), st.none())
TREE = st.recursive(
    LEAF,
    lambda children: st.dictionaries(st.sampled_from(("a", "b", "c", "topics")), children, max_size=3),
    max_leaves=10,
)
TOPIC_LIST = st.lists(
    st.fixed_dictionaries({"ros1_name": st.sampled_from(("/x", "/y", "/z"))}, optional={"ros2_name": st.text(max_size=3)}),
    max_size=3,
    unique_by=lambda item: item["ros1_name"],
)
DOC = st.fixed_dictionaries(
    {"robot_id": st.text(max_size=3), "topics": TOPIC_LIST},
    optional={"tolerances": st.dictionaries(st.sampled_from(("numeric_abs", "count_abs")), st.integers(0, 5)),
              "extra": TREE},
)


def _leaves(data, prefix=()):
    if isinstance(data, dict):
        for key, value in data.items():
            if key == "topics" and isinstance(value, list):
                for item in value:
                    for leaf in _leaves(item, prefix + ("topics", item.get("ros1_name"))):
                        yield leaf
            else:
                yield from _leaves(value, prefix + (key,))
    else:
        yield prefix, data


def _lookup(data, path):
    for key in path:
        if isinstance(data, list):
            data = next(item for item in data if item.get("ros1_name") == key)
        elif key == "topics":
            data = data["topics"]
        else:
            data = data[key]
    return data


# Feature: verify, Property 8: topics.yaml merge preserves edits
@settings(max_examples=200)
@given(DOC, DOC)
def test_property_merge_preserves_existing_fields_and_is_idempotent(existing, new):
    merged = merge(existing, new)
    for path, value in _leaves(existing):
        assert _lookup(merged, path) == value
    assert merge(existing, existing) == existing
    assert merge(merged, new) == merged


def test_models_round_trip():
    graph = _graph()
    assert RosGraph.from_dict(graph.to_dict()) == graph
    goals = (GoalOutcome("g1", 1, True, 3.0, 2.5), GoalOutcome("g2", 2, False))
    assert goals_from_json(goals_to_json(goals)) == goals
    manifest = BaselineManifest("r1", "abc", "scripted", "migration/baseline/r1/baseline.bag", "00")
    assert BaselineManifest.from_yaml(manifest.to_yaml()) == manifest
    inputs = InputsSpec.from_yaml(
        "topics:\n  - name: goal\n    type: geometry_msgs/PoseStamped\n    messages: [{pose: {position: {x: 1}}}]\n"
        "scenario:\n  harmonic_world: worlds/a.sdf\n  goals:\n    - {id: g1, x: 1, y: 2}\n"
    )
    assert inputs.topics[0].name == "/goal"
    assert inputs.scenario is not None and inputs.scenario.goals[0].goal_id == "g1"
    mapping = TopicMapping("a", "b")
    assert mapping.ros1_name == "/a" and mapping.ros2_name == "/b"


def test_invalid_topics_yaml_is_rejected():
    with pytest.raises((ValueError, KeyError, yaml.YAMLError)):
        TopicsSpec.from_yaml("topics: [unclosed")
    with pytest.raises(ValueError):
        TopicsSpec.from_yaml("- a\n- b\n")
    with pytest.raises(ValueError):
        TopicsSpec.from_dict({"robot_id": "r1", "topics": [{"ros1_name": "/a"}, {"ros1_name": "/a"}]})
    with pytest.raises(ValueError):
        Tolerances(numeric_abs=-1)


_LAUNCH_NAMES = st.from_regex(r"[a-z][a-z0-9_]{0,8}", fullmatch=True)


@settings(max_examples=50, deadline=None)
@given(stem=_LAUNCH_NAMES, other=_LAUNCH_NAMES, ros2_name=st.booleans())
def test_property_compose_launch_maps_back_without_a_recorded_rename(stem, other, ros2_name):
    from doctor_ros.services.compose_robots import ComposeLaunch

    # "aaa_" sorts first, so the alphabetical fallback would pick it.
    first, wanted = f"aaa_{other}.launch", f"{stem}.launch"
    inventory = [{"category": "launch", "path": f"pkg/{name}"} for name in (first, wanted)]
    launch_file = wanted + ".xml" if ros2_name else wanted
    service = ComposeLaunch(service="robot_1", package="pkg", launch_file=launch_file, arguments={})
    robot = RobotInterface(robot_id="robot_1", namespace="/robot_1")

    spec = draft(robot, changes={"changes": []}, analysis={"inventory": inventory}, compose_launches=[service])

    assert spec.launch_ros1 == f"pkg/{wanted}"
    assert spec.launch_ros2 == f"pkg/{wanted}.xml"
