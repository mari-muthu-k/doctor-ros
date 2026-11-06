#!/usr/bin/env python3
"""Autonomous mission loop for one hospital service robot.

Reads a mission file (config/missions/<robot>.yaml), then drives a route of stations
with move_base. At each stop it physically picks up / drops off items (Gazebo models
defined in config/items.yaml, see hospital_logistics.py) and waits out the task time.

Publishes (in the robot's namespace):
  mission/status  std_msgs/String  human-readable state, e.g. "[3/6] -> East ward clean-room"
  mission/cargo   std_msgs/String  what the robot is carrying, e.g. "2x clean linen bin"
"""
import math
import os
import sys

import actionlib
import rospy
import yaml
from actionlib_msgs.msg import GoalStatus
from geometry_msgs.msg import Twist
from move_base_msgs.msg import MoveBaseAction, MoveBaseGoal
from std_msgs.msg import String
from std_srvs.srv import Empty

# catkin runs this file through a relay script; make sibling modules importable
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from hospital_logistics import Logistics  # noqa: E402


class MissionRunner:
    def __init__(self):
        with open(rospy.get_param("~mission_file")) as f:
            self.cfg = yaml.safe_load(f)
        with open(rospy.get_param("~items_file")) as f:
            self.items = yaml.safe_load(f)
        self.robot = rospy.get_namespace().strip("/")
        self.stations = self.cfg["stations"]
        self.route = self.cfg["route"]
        self.loop = self.cfg.get("loop", True)
        self.goal_timeout = float(self.cfg.get("goal_timeout", 240))
        self.retries = int(self.cfg.get("retries", 2))
        self._validate()

        self.status_pub = rospy.Publisher("mission/status", String, queue_size=1, latch=True)
        self.cargo_pub = rospy.Publisher("mission/cargo", String, queue_size=1, latch=True)

        self.client = actionlib.SimpleActionClient("move_base", MoveBaseAction)
        self.clear_costmaps = rospy.ServiceProxy("move_base/clear_costmaps", Empty)
        self.cmd_vel = rospy.Publisher("cmd_vel", Twist, queue_size=1)
        self.backoff_dist = float(self.cfg.get("backoff_distance", 0.3))
        self.cargo = None

    def _validate(self):
        kinds = set(self.items)
        for name, st in self.stations.items():
            used = list(st.get("supplies", {})) + list(st.get("consumes", {})) + \
                list(st.get("transforms", {})) + [v[0] for v in st.get("transforms", {}).values()]
            for k in used:
                if k not in kinds:
                    raise ValueError("station '%s' uses unknown item '%s'" % (name, k))
        for step in self.route:
            if step["station"] not in self.stations:
                raise ValueError("route uses unknown station '%s'" % step["station"])
            for k in list(step.get("pickup", {})) + list(step.get("dropoff", {})):
                if k not in kinds:
                    raise ValueError("route step uses unknown item '%s'" % k)

    # ------------------------------------------------------------------
    def status(self, text):
        rospy.loginfo("[%s] %s", self.cfg["mission"], text)
        self.status_pub.publish(text)

    def publish_cargo(self):
        self.cargo = self.logistics.cargo_text()
        self.cargo_pub.publish(self.cargo)

    def back_off(self):
        """Creep backwards to escape a wedge (e.g. a cart corner touching a wall).
        move_base cannot do this itself: once the footprint touches an obstacle every
        trajectory is in collision, so the DWA planner and rotate-recovery both fail."""
        speed = 0.08
        end = rospy.Time.now() + rospy.Duration(self.backoff_dist / speed)
        cmd = Twist()
        cmd.linear.x = -speed
        rate = rospy.Rate(10)
        while rospy.Time.now() < end and not rospy.is_shutdown():
            self.cmd_vel.publish(cmd)
            rate.sleep()
        self.cmd_vel.publish(Twist())

    def goto(self, station):
        s = self.stations[station]
        goal = MoveBaseGoal()
        goal.target_pose.header.frame_id = "map"
        goal.target_pose.pose.position.x = s["x"]
        goal.target_pose.pose.position.y = s["y"]
        yaw = math.radians(s.get("yaw", 0.0))
        goal.target_pose.pose.orientation.z = math.sin(yaw / 2)
        goal.target_pose.pose.orientation.w = math.cos(yaw / 2)

        for attempt in range(1 + self.retries):
            goal.target_pose.header.stamp = rospy.Time.now()
            self.client.send_goal(goal)
            done = self.client.wait_for_result(rospy.Duration(self.goal_timeout))
            if done and self.client.get_state() == GoalStatus.SUCCEEDED:
                return True
            if rospy.is_shutdown():  # container stopping mid-leg: not a navigation failure
                return False
            if not done:
                self.client.cancel_goal()
            reason = "timeout" if not done else self.client.get_goal_status_text() or "aborted"
            rospy.logwarn("%s: attempt %d to reach '%s' failed (%s); backing off and clearing costmaps",
                          self.cfg["mission"], attempt + 1, station, reason)
            self.back_off()
            try:
                self.clear_costmaps()
            except rospy.ServiceException:
                pass
            rospy.sleep(3.0)
        return False

    def do_task(self, step, prefix):
        """Physical work at a station: drop off first, then pick up, then the remaining dwell."""
        start = rospy.get_time()
        st = step["station"]
        if step.get("dropoff"):
            n = self.logistics.dropoff(st, step["dropoff"])
            self.publish_cargo()
            if n == 0:
                rospy.logwarn("%s: had nothing to drop off at %s", self.robot, st)
        if step.get("pickup"):
            n = self.logistics.pickup(st, step["pickup"], float(step.get("max_wait", 60)),
                                      status=lambda t: self.status("%s %s" % (prefix, t)))
            self.publish_cargo()
            if n < sum(step["pickup"].values()):
                rospy.logwarn("%s: picked up %d of %d items at %s", self.robot, n,
                              sum(step["pickup"].values()), st)
        rest = float(step.get("dwell", 5)) - (rospy.get_time() - start)
        if rest > 0:
            rospy.sleep(rest)

    # ------------------------------------------------------------------
    def run(self):
        self.status("waiting for Gazebo and the map")
        self.logistics = Logistics(self.robot, self.cfg, self.items)
        self.publish_cargo()
        self.status("waiting for move_base")
        self.client.wait_for_server()
        rospy.sleep(float(self.cfg.get("start_delay", 0)))

        cycle = 0
        while not rospy.is_shutdown():
            cycle += 1
            self.status("cycle %d started" % cycle)
            for i, step in enumerate(self.route, 1):
                if rospy.is_shutdown():
                    return
                prefix = "[%d/%d]" % (i, len(self.route))
                name = self.stations[step["station"]]["label"]
                self.status("%s -> %s (carrying: %s)" % (prefix, name, self.cargo))
                if not self.goto(step["station"]):
                    if rospy.is_shutdown():
                        return
                    self.status("%s could not reach %s, skipping" % (prefix, name))
                    continue
                self.status("%s @ %s: %s" % (prefix, name, step["task"]))
                self.do_task(step, prefix)
            self.status("cycle %d complete" % cycle)
            if not self.loop:
                return
            rospy.sleep(float(self.cfg.get("cycle_pause", 10)))


if __name__ == "__main__":
    rospy.init_node("mission_runner")
    try:
        MissionRunner().run()
    except rospy.ROSInterruptException:
        pass  # container stopping (e.g. mid-animation): exit quietly
