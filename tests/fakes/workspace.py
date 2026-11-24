"""A migrated workspace with recorded baselines, plus matching fake observations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

import yaml

from doctor_ros.domain.baseline import (
    BaselineManifest,
    EndpointInfo,
    GoalOutcome,
    MessageSample,
    RosGraph,
    TopicMapping,
    TopicsSpec,
    goals_to_json,
)
from doctor_ros.domain.models import FleetInterface, InterfaceEndpoint, RobotInterface, SourceLocation
from doctor_ros.ports.ros import MigratedObservation, VerificationPlan

QOS = {"reliability": "RELIABLE", "durability": "VOLATILE", "history": "KEEP_LAST", "depth": "1"}
INPUTS = """scenario:
  harmonic_world: worlds/clinic.sdf
  robot_model: urdf/robot.urdf.xacro
  goals: [{id: lab, x: 1, y: 2}, {id: ward, x: 3, y: 4}]
"""
GOALS = (GoalOutcome("lab", 1, True, 10.0, 4.0), GoalOutcome("ward", 2, True, 12.0, 5.0))


def robot(robot_id: str) -> RobotInterface:
    location = SourceLocation("battery_monitor.py", 1, 1)
    return RobotInterface(robot_id, endpoints=(
        InterfaceEndpoint("topic", "battery", "sensor_msgs/BatteryState", {"queue_size": "1"}, robot_id, "robot", location),
        InterfaceEndpoint("topic", "low_battery", "std_msgs/Bool", {"queue_size": "1"}, robot_id, "robot", location),
    ))


def spec(robot_id: str) -> TopicsSpec:
    return TopicsSpec(
        robot_id,
        launch_ros1="launch/fleet.launch",
        launch_ros2="launch/fleet.launch",
        node_map={"/battery_monitor": "/battery_monitor"},
        topics=(
            TopicMapping("/battery", "/battery", "sensor_msgs/BatteryState", "sensor_msgs/msg/BatteryState", "input",
                         expected_qos=QOS),
            TopicMapping("/low_battery", "/low_battery", "std_msgs/Bool", "std_msgs/msg/Bool", "output",
                         expected_qos=QOS),
        ),
    )


BASELINE_GRAPH = RosGraph(
    frozenset({"/battery_monitor", "/rosout"}),
    {"/battery": "sensor_msgs/BatteryState", "/low_battery": "std_msgs/Bool"},
    {"/low_battery": (EndpointInfo("/battery_monitor"),)},
    {"/battery": (EndpointInfo("/battery_monitor"),)},
)


def observed_graph(*, publisher_qos=None, drop_node: bool = False) -> RosGraph:
    nodes = frozenset() if drop_node else frozenset({"/battery_monitor", "/consumer"})
    return RosGraph(
        nodes,
        {"/battery": "sensor_msgs/msg/BatteryState", "/low_battery": "std_msgs/msg/Bool"},
        {"/low_battery": (EndpointInfo("/battery_monitor", publisher_qos or QOS),),
         "/battery": (EndpointInfo("/player", QOS),)},
        {"/battery": (EndpointInfo("/battery_monitor", QOS),),
         "/low_battery": (EndpointInfo("/consumer", QOS),)},
    )


def samples(levels: Iterable[float], threshold: float = 0.2) -> dict[str, tuple[MessageSample, ...]]:
    levels = list(levels)
    return {
        "/battery": tuple(MessageSample(i, 1_000 + i * 100, {"percentage": v}) for i, v in enumerate(levels)),
        "/low_battery": tuple(MessageSample(i, 1_010 + i * 100, {"data": v < threshold}) for i, v in enumerate(levels)),
    }


LEVELS = (0.9, 0.5, 0.15, 0.1)


def write_workspace(root: Path, robot_ids=("robot_1",), *, build: str | None = "success") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.xml").write_text("<package><name>fleet_bot</name></package>\n", encoding="utf-8")
    for relative in ("launch/fleet.launch", "worlds/clinic.sdf", "urdf/robot.urdf.xacro"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("x\n", encoding="utf-8")
    fleet = FleetInterface("shared_ros_master", tuple(robot(item) for item in robot_ids))
    (root / "migration/fleet").mkdir(parents=True, exist_ok=True)
    (root / "migration/fleet/fleet-interface.yaml").write_text(yaml.safe_dump(fleet.to_dict()), encoding="utf-8")
    if build is not None:
        (root / "migration/logs").mkdir(parents=True, exist_ok=True)
        (root / "migration/logs/build.json").write_text(json.dumps({"outcome": build}), encoding="utf-8")
    for robot_id in robot_ids:
        directory = root / "migration/baseline" / robot_id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "topics.yaml").write_text(spec(robot_id).to_yaml(), encoding="utf-8")
        (directory / "baseline.bag").write_bytes(b"bag")
        (directory / "graph.json").write_text(json.dumps(BASELINE_GRAPH.to_dict()), encoding="utf-8")
        (directory / "navigation.json").write_text(goals_to_json(GOALS), encoding="utf-8")
        (directory / "inputs.yaml").write_text(INPUTS, encoding="utf-8")
        manifest = BaselineManifest(robot_id, "baseline", "scripted", f"migration/baseline/{robot_id}/baseline.bag",
                                    "00", f"migration/baseline/{robot_id}/graph.json",
                                    f"migration/baseline/{robot_id}/navigation.json")
        (directory / "baseline.yaml").write_text(manifest.to_yaml(), encoding="utf-8")
    return root


def passing_observation(plan: VerificationPlan, **overrides) -> MigratedObservation:
    plan.output_dir.mkdir(parents=True, exist_ok=True)
    (plan.output_dir / "output").mkdir(exist_ok=True)
    values = dict(
        graph=observed_graph(),
        output_bag=plan.output_dir / "output",
        navigation=GOALS,
        loaded_assets=("worlds/clinic.sdf", "urdf/robot.urdf.xacro"),
        log_text="session ok\n",
    )
    values.update(overrides)
    return MigratedObservation(**values)
