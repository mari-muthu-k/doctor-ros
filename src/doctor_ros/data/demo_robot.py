"""A simulated robot for the Doctor ROS fleet demo, for ROS 1 (rospy) or ROS 2 (rclpy).

It drives in a straight line towards its latest goal at the fleet's linear
speed limit, publishes odometry and battery state at 10 Hz under the robot
namespace, and takes goals on ``move_base_simple/goal`` (ROS 1, as
``move_base`` does) or ``goal_pose`` (ROS 2, as Nav2 does). The kinematics
in :func:`step` are pure so they are tested without ROS installed. This file
is standalone: it is copied into ``migration/deploy/demo/scripts/`` and run
inside the demo containers.
"""

from __future__ import annotations

import argparse
import math
from typing import NamedTuple, Optional, Tuple

RATE_HZ = 10.0
BATTERY_DRAIN_PER_METRE = 0.002


class State(NamedTuple):
    x: float
    y: float
    yaw: float
    battery: float


def step(state: State, goal: Optional[Tuple[float, float]], linear_speed: float, dt: float) -> State:
    """Advance one tick towards ``goal``; arrive exactly instead of overshooting."""

    if goal is None or linear_speed <= 0 or dt <= 0:
        return state
    dx, dy = goal[0] - state.x, goal[1] - state.y
    distance = math.hypot(dx, dy)
    if distance == 0:
        return state
    travel = min(distance, linear_speed * dt)
    yaw = math.atan2(dy, dx)
    battery = max(0.0, state.battery - travel * BATTERY_DRAIN_PER_METRE)
    if travel == distance:
        return State(goal[0], goal[1], yaw, battery)
    return State(state.x + travel * math.cos(yaw), state.y + travel * math.sin(yaw), yaw, battery)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Doctor ROS demo robot")
    parser.add_argument("--ros", choices=("1", "2"), required=True)
    parser.add_argument("--robot", required=True)
    parser.add_argument("--namespace", default="")
    parser.add_argument("--odom-topic", required=True)
    parser.add_argument("--battery-topic", required=True)
    parser.add_argument("--start", default="0,0", help="x,y in the level's map frame")
    parser.add_argument("--linear", type=float, default=0.5)
    return parser.parse_args(argv)


def _goal_topic(namespace: str, ros: str) -> str:
    base = namespace.rstrip("/")
    return f"{base}/move_base_simple/goal" if ros == "1" else f"{base}/goal_pose"


def _quaternion(yaw: float) -> Tuple[float, float]:
    return math.sin(yaw / 2.0), math.cos(yaw / 2.0)


def _fill_odometry(message, state: State, frame: str) -> None:
    message.header.frame_id = frame
    message.pose.pose.position.x = state.x
    message.pose.pose.position.y = state.y
    message.pose.pose.orientation.z, message.pose.pose.orientation.w = _quaternion(state.yaw)


def run_ros1(args: argparse.Namespace, start: State) -> None:  # pragma: no cover - runs in a container
    import rospy
    from geometry_msgs.msg import PoseStamped
    from nav_msgs.msg import Odometry
    from sensor_msgs.msg import BatteryState

    rospy.init_node(f"{args.robot}_demo_robot")
    odom = rospy.Publisher(args.odom_topic, Odometry, queue_size=10)
    battery = rospy.Publisher(args.battery_topic, BatteryState, queue_size=10)
    box = {"state": start, "goal": None}
    rospy.Subscriber(_goal_topic(args.namespace, "1"), PoseStamped,
                     lambda message: box.update(goal=(message.pose.position.x, message.pose.position.y)))
    rate = rospy.Rate(RATE_HZ)
    while not rospy.is_shutdown():
        box["state"] = step(box["state"], box["goal"], args.linear, 1.0 / RATE_HZ)
        message = Odometry()
        message.header.stamp = rospy.Time.now()
        _fill_odometry(message, box["state"], "map")
        odom.publish(message)
        level = BatteryState()
        level.percentage = box["state"].battery
        battery.publish(level)
        rate.sleep()


def run_ros2(args: argparse.Namespace, start: State) -> None:  # pragma: no cover - runs in a container
    import rclpy
    from geometry_msgs.msg import PoseStamped
    from nav_msgs.msg import Odometry
    from sensor_msgs.msg import BatteryState

    rclpy.init()
    node = rclpy.create_node(f"{args.robot}_demo_robot")
    odom = node.create_publisher(Odometry, args.odom_topic, 10)
    battery = node.create_publisher(BatteryState, args.battery_topic, 10)
    box = {"state": start, "goal": None}
    node.create_subscription(PoseStamped, _goal_topic(args.namespace, "2"),
                             lambda message: box.update(goal=(message.pose.position.x, message.pose.position.y)), 10)

    def tick() -> None:
        box["state"] = step(box["state"], box["goal"], args.linear, 1.0 / RATE_HZ)
        message = Odometry()
        message.header.stamp = node.get_clock().now().to_msg()
        _fill_odometry(message, box["state"], "map")
        odom.publish(message)
        level = BatteryState()
        level.percentage = box["state"].battery
        battery.publish(level)

    node.create_timer(1.0 / RATE_HZ, tick)
    rclpy.spin(node)


def main(argv=None) -> None:  # pragma: no cover - runs in a container
    args = parse_args(argv)
    x, y = (float(item) for item in args.start.split(","))
    start = State(x, y, 0.0, 1.0)
    (run_ros1 if args.ros == "1" else run_ros2)(args, start)


if __name__ == "__main__":  # pragma: no cover
    main()
