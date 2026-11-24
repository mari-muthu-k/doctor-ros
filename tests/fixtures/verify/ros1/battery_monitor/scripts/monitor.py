#!/usr/bin/env python3
"""ROS 1 battery monitor: publishes low_battery when the charge drops below the threshold."""

import rospy
from std_msgs.msg import Bool, Float32

LOW_BATTERY_THRESHOLD = 0.2


class BatteryMonitor:
    def __init__(self):
        self.publisher = rospy.Publisher("low_battery", Bool, queue_size=1)
        rospy.Subscriber("battery", Float32, self.on_battery, queue_size=1)

    def on_battery(self, message):
        self.publisher.publish(Bool(message.data < LOW_BATTERY_THRESHOLD))


if __name__ == "__main__":
    rospy.init_node("battery_monitor")
    BatteryMonitor()
    rospy.spin()
