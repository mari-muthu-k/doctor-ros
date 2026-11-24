"""ROS 1 to ROS 2 message type names for the bridge.

The prebuilt ros1_bridge pairs the common interface packages by name, so a
ROS 1 ``pkg/Type`` of these packages is ``pkg/msg/Type`` in ROS 2. Any other
package needs a ``ros2_type`` recorded in ``topics.yaml`` and a bridge built
from source with that package.
"""

from __future__ import annotations

STANDARD_PACKAGES = frozenset({
    "actionlib_msgs", "diagnostic_msgs", "geometry_msgs", "nav_msgs", "sensor_msgs", "std_msgs", "tf2_msgs",
})


def _split(name: str) -> tuple[str, str, str] | None:
    parts = [part for part in str(name or "").strip().split("/") if part]
    if len(parts) == 2:
        return parts[0], "msg", parts[1]
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    return None


def ros2_type(ros1_type: str, recorded: str = "") -> str | None:
    """Return the ROS 2 message type, or None when it is not known."""

    if recorded:
        parts = _split(recorded)
        return f"{parts[0]}/{parts[1]}/{parts[2]}" if parts and parts[1] == "msg" else None
    parts = _split(ros1_type)
    if parts is None or parts[1] != "msg" or parts[0] not in STANDARD_PACKAGES:
        return None
    return f"{parts[0]}/msg/{parts[2]}"


def package(message_type: str) -> str:
    parts = _split(message_type)
    return parts[0] if parts else ""


def is_standard(message_type: str) -> bool:
    return package(message_type) in STANDARD_PACKAGES


__all__ = ["STANDARD_PACKAGES", "is_standard", "package", "ros2_type"]
