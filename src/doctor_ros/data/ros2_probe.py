#!/usr/bin/env python3
"""In-container ROS 2 helper for verification.

Runs inside the jazzy-sim container only. Subcommands:

* ``graph --out FILE``: write the node/topic graph with per-endpoint QoS as JSON.
* ``navigate --goals FILE --out FILE``: send NavigateToPose goals in order and record outcomes.
"""

import argparse
import json
import math
import sys
import time

# The probe's own nodes; verification excludes them from the graph.
PROBE_NODE = "doctor_ros_probe"


def _qos(info):
    profile = info.qos_profile
    return {
        "reliability": profile.reliability.name,
        "durability": profile.durability.name,
        "history": profile.history.name,
        "depth": str(profile.depth),
    }


def _full_name(namespace, name):
    namespace = namespace.rstrip("/")
    return "%s/%s" % (namespace, name) if namespace else "/" + name


def _graph(args):
    import rclpy

    rclpy.init()
    node = rclpy.create_node(PROBE_NODE)
    deadline = time.monotonic() + args.discovery
    while time.monotonic() < deadline:
        rclpy.spin_once(node, timeout_sec=0.1)
    nodes = sorted(
        _full_name(namespace, name)
        for name, namespace in node.get_node_names_and_namespaces()
        if not name.startswith(PROBE_NODE)
    )
    topics, publishers, subscribers = {}, {}, {}
    for name, types in sorted(node.get_topic_names_and_types()):
        topics[name] = types[0] if types else ""
        publishers[name] = [
            {"node": _full_name(item.node_namespace, item.node_name), "qos": _qos(item)}
            for item in node.get_publishers_info_by_topic(name)
            if not item.node_name.startswith(PROBE_NODE)
        ]
        subscribers[name] = [
            {"node": _full_name(item.node_namespace, item.node_name), "qos": _qos(item)}
            for item in node.get_subscriptions_info_by_topic(name)
            if not item.node_name.startswith(PROBE_NODE)
        ]
    _write(args.out, {"nodes": nodes, "topics": topics, "publishers": publishers, "subscribers": subscribers})
    node.destroy_node()
    rclpy.shutdown()
    return 0


def _wait_for_pose(node, args):
    """Block until map -> base frame resolves (or amcl published a pose); give up after the timeout.

    bt_navigator aborts goals sent before the robot pose is known, so the first goal waits for it.
    """
    import rclpy
    from geometry_msgs.msg import PoseWithCovarianceStamped
    from rclpy.duration import Duration
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
    from rclpy.time import Time
    from tf2_ros import Buffer, TransformListener

    seen = {"pose": False}

    def on_pose(_message):
        seen["pose"] = True

    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(PoseWithCovarianceStamped, args.pose_topic, on_pose, qos)
    buffer = Buffer()
    listener = TransformListener(buffer, node)  # noqa: F841 (keeps its subscriptions alive)
    deadline = time.monotonic() + args.pose_timeout
    while time.monotonic() < deadline:
        rclpy.spin_once(node, timeout_sec=0.2)
        if seen["pose"] or buffer.can_transform(args.frame, args.base_frame, Time(), Duration(seconds=0.0)):
            return True
    sys.stderr.write("robot pose %s -> %s not available after %.0f s\n" % (args.frame, args.base_frame, args.pose_timeout))
    return False


def _navigate(args):
    import rclpy
    from action_msgs.msg import GoalStatus
    from nav2_msgs.action import NavigateToPose
    from nav_msgs.msg import Odometry
    from rclpy.action import ActionClient
    from rclpy.parameter import Parameter

    with open(args.goals, encoding="utf-8") as stream:
        goals = json.load(stream)
    rclpy.init()
    node = rclpy.create_node(PROBE_NODE + "_navigate", parameter_overrides=[
        Parameter("use_sim_time", Parameter.Type.BOOL, True),
    ])
    travelled = {"length": 0.0, "last": None}

    def on_odom(message):
        position = message.pose.pose.position
        if travelled["last"] is not None:
            travelled["length"] += math.hypot(position.x - travelled["last"][0], position.y - travelled["last"][1])
        travelled["last"] = (position.x, position.y)

    node.create_subscription(Odometry, args.odom, on_odom, 50)
    client = ActionClient(node, NavigateToPose, args.action)
    if not client.wait_for_server(timeout_sec=args.server_timeout):
        sys.stderr.write("NavigateToPose action server is not available\n")
        return 3
    _wait_for_pose(node, args)
    outcomes = []
    for order, goal in enumerate(goals, start=1):
        request = NavigateToPose.Goal()
        request.pose.header.frame_id = args.frame
        request.pose.header.stamp = node.get_clock().now().to_msg()
        request.pose.pose.position.x = float(goal["x"])
        request.pose.pose.position.y = float(goal["y"])
        yaw = float(goal.get("yaw", 0.0))
        request.pose.pose.orientation.z = math.sin(yaw / 2.0)
        request.pose.pose.orientation.w = math.cos(yaw / 2.0)
        start_length = travelled["length"]
        start = node.get_clock().now()
        sent = client.send_goal_async(request)
        rclpy.spin_until_future_complete(node, sent, timeout_sec=30.0)
        handle = sent.result()
        reached = False
        if handle is not None and handle.accepted:
            result = handle.get_result_async()
            rclpy.spin_until_future_complete(node, result, timeout_sec=args.goal_timeout)
            if result.done():
                reached = result.result().status == GoalStatus.STATUS_SUCCEEDED
            else:
                handle.cancel_goal_async()
        elapsed = (node.get_clock().now() - start).nanoseconds / 1e9
        outcomes.append({
            "goal_id": goal["id"],
            "order": order,
            "reached": reached,
            "time_to_goal_s": elapsed if reached else None,
            "path_length_m": travelled["length"] - start_length if reached else None,
        })
    _write(args.out, {"goals": outcomes})
    node.destroy_node()
    rclpy.shutdown()
    return 0


def _write(path, data):
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ros2_probe")
    commands = parser.add_subparsers(dest="command", required=True)
    graph = commands.add_parser("graph")
    graph.add_argument("--out", required=True)
    graph.add_argument("--discovery", type=float, default=3.0)
    navigate = commands.add_parser("navigate")
    navigate.add_argument("--goals", required=True)
    navigate.add_argument("--out", required=True)
    navigate.add_argument("--odom", default="odom")
    navigate.add_argument("--action", default="navigate_to_pose")
    navigate.add_argument("--frame", default="map")
    navigate.add_argument("--server-timeout", type=float, default=120.0)
    navigate.add_argument("--goal-timeout", type=float, default=300.0)
    navigate.add_argument("--base-frame", default="base_footprint")
    navigate.add_argument("--pose-topic", default="/amcl_pose")
    navigate.add_argument("--pose-timeout", type=float, default=90.0)
    args = parser.parse_args(argv)
    if args.command == "graph":
        return _graph(args)
    return _navigate(args)


if __name__ == "__main__":
    sys.exit(main())
