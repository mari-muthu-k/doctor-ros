#!/usr/bin/env python3
"""In-container ROS 1 helper for baseline recording.

Runs inside the Noetic container only. Subcommands:

* ``graph --out FILE``: write the ROS 1 node/topic graph as JSON.
* ``play --inputs FILE``: publish scripted input messages (JSON form of inputs.yaml topics).
* ``navigate --goals FILE --out FILE``: send move_base goals in order and record outcomes.
"""

import argparse
import json
import math
import sys
import time


def _graph(args):
    import rosgraph
    import rosnode

    master = rosgraph.Master("/doctor_ros_probe")
    publishers, subscribers, _services = master.getSystemState()
    types = dict(master.getTopicTypes())
    data = {
        "nodes": sorted(rosnode.get_node_names()),
        "topics": {name: types.get(name, "") for name in sorted(set(types) | {t for t, _ in publishers} | {t for t, _ in subscribers})},
        "publishers": {topic: [{"node": node, "qos": None} for node in sorted(nodes)] for topic, nodes in publishers},
        "subscribers": {topic: [{"node": node, "qos": None} for node in sorted(nodes)] for topic, nodes in subscribers},
    }
    _write(args.out, data)


def _play(args):
    import genpy
    import roslib.message
    import rospy

    with open(args.inputs, encoding="utf-8") as stream:
        topics = json.load(stream)
    rospy.init_node("doctor_ros_probe_play", anonymous=True)
    publishers = []
    for topic in topics:
        message_class = roslib.message.get_message_class(topic["type"])
        if message_class is None:
            sys.stderr.write("unknown message type %s\n" % topic["type"])
            return 2
        publishers.append((topic, message_class, rospy.Publisher(topic["name"], message_class, queue_size=100)))
    rospy.sleep(1.0)
    for topic, message_class, publisher in publishers:
        rate = rospy.Rate(float(topic.get("rate_hz", 1.0)))
        for payload in topic.get("messages", []):
            message = message_class()
            genpy.message.fill_message_args(message, [payload])
            publisher.publish(message)
            rate.sleep()
    rospy.sleep(1.0)
    return 0


def _yaw_quaternion(yaw):
    return math.sin(yaw / 2.0), math.cos(yaw / 2.0)


def _wait_for_pose(args):
    """Block until map -> base frame resolves (or amcl published a pose); give up after the timeout."""
    import rospy
    import tf2_ros
    from geometry_msgs.msg import PoseWithCovarianceStamped

    seen = {"pose": False}

    def on_pose(_message):
        seen["pose"] = True

    rospy.Subscriber(args.pose_topic, PoseWithCovarianceStamped, on_pose, queue_size=1)
    buffer = tf2_ros.Buffer()
    listener = tf2_ros.TransformListener(buffer)  # noqa: F841 (keeps its subscriptions alive)
    deadline = time.monotonic() + args.pose_timeout
    while time.monotonic() < deadline and not rospy.is_shutdown():
        if seen["pose"] or buffer.can_transform(args.frame, args.base_frame, rospy.Time(0)):
            return True
        time.sleep(0.2)
    sys.stderr.write("robot pose %s -> %s not available after %.0f s\n" % (args.frame, args.base_frame, args.pose_timeout))
    return False


def _navigate(args):
    import actionlib
    import rospy
    from actionlib_msgs.msg import GoalStatus
    from move_base_msgs.msg import MoveBaseAction, MoveBaseGoal
    from nav_msgs.msg import Odometry

    with open(args.goals, encoding="utf-8") as stream:
        goals = json.load(stream)
    rospy.init_node("doctor_ros_probe_navigate", anonymous=True)
    travelled = {"length": 0.0, "last": None}

    def on_odom(message):
        position = message.pose.pose.position
        if travelled["last"] is not None:
            travelled["length"] += math.hypot(position.x - travelled["last"][0], position.y - travelled["last"][1])
        travelled["last"] = (position.x, position.y)

    rospy.Subscriber(args.odom, Odometry, on_odom, queue_size=50)
    client = actionlib.SimpleActionClient(args.action, MoveBaseAction)
    outcomes = []
    if not client.wait_for_server(rospy.Duration(args.server_timeout)):
        sys.stderr.write("move_base action server is not available\n")
        return 3
    _wait_for_pose(args)
    for order, goal in enumerate(goals, start=1):
        target = MoveBaseGoal()
        target.target_pose.header.frame_id = args.frame
        target.target_pose.header.stamp = rospy.Time.now()
        target.target_pose.pose.position.x = float(goal["x"])
        target.target_pose.pose.position.y = float(goal["y"])
        z, w = _yaw_quaternion(float(goal.get("yaw", 0.0)))
        target.target_pose.pose.orientation.z = z
        target.target_pose.pose.orientation.w = w
        start_length = travelled["length"]
        start = rospy.Time.now()
        client.send_goal(target)
        finished = client.wait_for_result(rospy.Duration(args.goal_timeout))
        reached = bool(finished and client.get_state() == GoalStatus.SUCCEEDED)
        outcomes.append({
            "goal_id": goal["id"],
            "order": order,
            "reached": reached,
            "time_to_goal_s": (rospy.Time.now() - start).to_sec() if reached else None,
            "path_length_m": travelled["length"] - start_length if reached else None,
        })
        if not finished:
            client.cancel_goal()
    _write(args.out, {"goals": outcomes})
    return 0


def _write(path, data):
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ros1_probe")
    commands = parser.add_subparsers(dest="command", required=True)
    graph = commands.add_parser("graph")
    graph.add_argument("--out", required=True)
    play = commands.add_parser("play")
    play.add_argument("--inputs", required=True)
    navigate = commands.add_parser("navigate")
    navigate.add_argument("--goals", required=True)
    navigate.add_argument("--out", required=True)
    navigate.add_argument("--odom", default="odom")
    navigate.add_argument("--action", default="move_base")
    navigate.add_argument("--frame", default="map")
    navigate.add_argument("--server-timeout", type=float, default=120.0)
    navigate.add_argument("--goal-timeout", type=float, default=300.0)
    navigate.add_argument("--base-frame", default="base_footprint")
    navigate.add_argument("--pose-topic", default="/amcl_pose")
    navigate.add_argument("--pose-timeout", type=float, default=90.0)
    args = parser.parse_args(argv)
    if args.command == "graph":
        return _graph(args) or 0
    if args.command == "play":
        return _play(args)
    return _navigate(args)


if __name__ == "__main__":
    sys.exit(main())
