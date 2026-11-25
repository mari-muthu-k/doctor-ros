"""Migrated battery monitor: publishes low_battery when the charge drops below the threshold."""

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import Bool, Float32

LOW_BATTERY_THRESHOLD = 0.2


class BatteryMonitor(Node):
    def __init__(self):
        super().__init__("battery_monitor")
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.VOLATILE)
        self.publisher = self.create_publisher(Bool, "low_battery", qos)
        self.create_subscription(
            Float32, "battery", self.on_battery,
            QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.VOLATILE),
        )

    def on_battery(self, message):
        low = Bool()
        low.data = message.data < LOW_BATTERY_THRESHOLD
        self.publisher.publish(low)


def main():
    rclpy.init()
    rclpy.spin(BatteryMonitor())


if __name__ == "__main__":
    main()
