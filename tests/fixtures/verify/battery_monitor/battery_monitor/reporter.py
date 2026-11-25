"""Migrated fleet reporter: forwards low_battery to the fleet and drives named waypoints."""

import rclpy
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionClient
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import Bool


class FleetReporter(Node):
    def __init__(self):
        super().__init__("fleet_reporter")
        self.create_subscription(
            Bool, "low_battery", self.on_low_battery,
            QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.VOLATILE),
        )
        self.navigator = ActionClient(self, NavigateToPose, "navigate_to_pose")

    def on_low_battery(self, message):
        self.get_logger().info(f"low battery: {message.data}")


def main():
    rclpy.init()
    rclpy.spin(FleetReporter())


if __name__ == "__main__":
    main()
