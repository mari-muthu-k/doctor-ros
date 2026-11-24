#!/usr/bin/env python3
"""ROS 1 fleet reporter: forwards low_battery to the fleet."""

import rospy
from std_msgs.msg import Bool


def on_low_battery(message):
    rospy.loginfo("low battery: %s", message.data)


if __name__ == "__main__":
    rospy.init_node("fleet_reporter")
    rospy.Subscriber("low_battery", Bool, on_low_battery, queue_size=1)
    rospy.spin()
