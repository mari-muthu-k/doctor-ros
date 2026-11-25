"""A demo Open-RMF fleet adapter over the Doctor ROS ``doctor_ros`` block (easy full control).

It loads the generated ``fleet_adapter.yaml`` and nav graph with
``rmf_adapter.easy_full_control``, follows each robot's odometry and battery
topics from its ``doctor_ros`` block, sends navigation as goal poses on both
``move_base_simple/goal`` (ROS 1 robots, through their bridge) and
``goal_pose`` (ROS 2 robots), and reports arrival once the robot is within
the fleet vicinity of the destination. It is the reference consumer of the
``doctor_ros`` block for the simulated fleet demo; it is not a production
fleet adapter. This file is standalone and runs inside the demo ``rmf``
container.
"""

from __future__ import annotations

import argparse
import math
from typing import Any, Mapping


def robot_blocks(config: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Return ``robot_id -> doctor_ros block`` from a parsed fleet adapter config."""

    robots = (config.get("rmf_fleet") or {}).get("robots") or {}
    return {str(name): dict((robot or {}).get("doctor_ros") or {}) for name, robot in sorted(robots.items())}


def goal_topics(namespace: str | None) -> tuple[str, str]:
    base = (namespace or "").rstrip("/")
    return f"{base}/move_base_simple/goal", f"{base}/goal_pose"


def arrived(position: tuple[float, float], target: tuple[float, float], vicinity: float) -> bool:
    return math.hypot(position[0] - target[0], position[1] - target[1]) <= vicinity


def main(argv=None) -> None:  # pragma: no cover - runs in the Open-RMF container
    import rclpy
    import rmf_adapter
    import rmf_adapter.easy_full_control as rmf_easy
    import yaml
    from geometry_msgs.msg import PoseStamped
    from nav_msgs.msg import Odometry
    from sensor_msgs.msg import BatteryState

    parser = argparse.ArgumentParser(description="Doctor ROS demo fleet adapter")
    parser.add_argument("--config", required=True)
    parser.add_argument("--nav-graph", required=True)
    parser.add_argument("--level", default="L1")
    args = parser.parse_args(argv)

    with open(args.config, encoding="utf-8") as stream:
        config = yaml.safe_load(stream)
    vicinity = float(((config.get("rmf_fleet") or {}).get("profile") or {}).get("vicinity") or 0.5)
    rclpy.init()
    rmf_adapter.init_rclcpp()
    node = rclpy.create_node("doctor_ros_demo_adapter")
    fleet_config = rmf_easy.FleetConfiguration.from_config_files(args.config, args.nav_graph)
    adapter = rmf_adapter.Adapter.make("doctor_ros_demo_fleet_adapter")
    fleet = adapter.add_easy_fleet(fleet_config)
    robots: dict[str, dict[str, Any]] = {}

    for robot_id, block in robot_blocks(config).items():
        entry: dict[str, Any] = {"pose": None, "battery": 1.0, "handle": None, "target": None, "execution": None}
        robots[robot_id] = entry
        publishers = [node.create_publisher(PoseStamped, topic, 10) for topic in goal_topics(block.get("namespace"))]

        def on_odometry(message, entry=entry):
            position = message.pose.pose.position
            q = message.pose.pose.orientation
            entry["pose"] = [position.x, position.y, 2.0 * math.atan2(q.z, q.w)]

        def on_battery(message, entry=entry):
            entry["battery"] = max(0.0, min(1.0, float(message.percentage)))

        node.create_subscription(Odometry, block["odometry_topic"], on_odometry, 10)
        if block.get("battery_topic"):
            node.create_subscription(BatteryState, block["battery_topic"], on_battery, 10)

        def navigate(destination, execution, entry=entry, publishers=publishers):
            goal = PoseStamped()
            goal.header.frame_id = "map"
            goal.pose.position.x, goal.pose.position.y = destination.position[0], destination.position[1]
            goal.pose.orientation.z = math.sin(destination.position[2] / 2.0)
            goal.pose.orientation.w = math.cos(destination.position[2] / 2.0)
            for publisher in publishers:
                publisher.publish(goal)
            entry["target"] = (destination.position[0], destination.position[1])
            entry["execution"] = execution

        def stop(activity, entry=entry):
            entry["target"], entry["execution"] = None, None

        def action(category, description, execution):
            execution.finished()

        entry["callbacks"] = rmf_easy.RobotCallbacks(navigate, stop, action)

    def tick():
        for robot_id, entry in robots.items():
            if entry["pose"] is None:
                continue
            state = rmf_easy.RobotState(args.level, entry["pose"], entry["battery"])
            if entry["handle"] is None:
                robot_config = fleet_config.get_known_robot_configuration(robot_id)
                entry["handle"] = fleet.add_robot(robot_id, state, robot_config, entry["callbacks"])
                continue
            activity = entry["execution"].identifier if entry["execution"] is not None else None
            entry["handle"].update(state, activity)
            if entry["target"] is not None and arrived(tuple(entry["pose"][:2]), entry["target"], vicinity):
                entry["execution"].finished()
                entry["target"], entry["execution"] = None, None

    node.create_timer(0.5, tick)
    adapter.start()
    rclpy.spin(node)


if __name__ == "__main__":  # pragma: no cover
    main()
