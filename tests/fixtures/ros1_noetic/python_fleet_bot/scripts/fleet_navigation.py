#!/usr/bin/env python3
"""ROS 1 Noetic node covering the Python migration rule families."""

import actionlib
import rospy
import tf
from geometry_msgs.msg import PoseStamped
from move_base_msgs.msg import MoveBaseAction, MoveBaseGoal
from python_fleet_bot.msg import DeliveryStatus
from python_fleet_bot.srv import Dispatch, DispatchResponse
from std_msgs.msg import String


class FleetNavigation:
    def __init__(self):
        # These parameter names and frames are analysis inputs, not inferred defaults.
        self.robot_id = rospy.get_param("~robot_id", "robot_1")
        self.map_frame = rospy.get_param("~map_frame", "map")
        self.odom_frame = rospy.get_param("~odom_frame", "odom")
        self.base_frame = rospy.get_param("~base_frame", "base_link")
        self.listener = tf.TransformListener()
        self.move_base = actionlib.SimpleActionClient("move_base", MoveBaseAction)
        self.status_pub = rospy.Publisher(
            "status", DeliveryStatus, queue_size=10, latch=True
        )
        self.debug_pub = rospy.Publisher("debug", String, queue_size=5)
        self.goal_sub = rospy.Subscriber("goal", PoseStamped, self.goal_callback, queue_size=3)
        self.dispatch_service = rospy.Service("dispatch", Dispatch, self.dispatch_callback)

    def goal_callback(self, pose):
        goal = MoveBaseGoal()
        goal.target_pose.header.frame_id = self.map_frame
        goal.target_pose.pose = pose.pose
        self.move_base.send_goal(goal)

    def dispatch_callback(self, request):
        rospy.loginfo("Dispatching %s for %s", request.mission_id, self.robot_id)
        return DispatchResponse(True, "accepted")

    def publish_status(self):
        status = DeliveryStatus()
        status.robot_id = self.robot_id
        status.mission_id = rospy.get_param("~mission_id", "deliver_lab_samples")
        status_pub_frame = self.base_frame
        status.state = DeliveryStatus.ACTIVE
        self.status_pub.publish(status)
        self.debug_pub.publish("frame=" + status_pub_frame)


if __name__ == "__main__":
    rospy.init_node("fleet_navigation")
    node = FleetNavigation()
    rospy.spin()
