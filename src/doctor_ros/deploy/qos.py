"""QoS choice per fleet-facing topic and the ROS 2 ``qos_overrides`` parameter documents.

The first match wins: ``expected_qos`` in ``topics.yaml``; the publisher QoS
of a compatible pair in the robot's verify QoS evidence; the documented
default for the message type. The bridge and the QoS files take their values
from the same :class:`QosChoice`, so they cannot disagree.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from doctor_ros.domain.deploy import BridgeEntry, QosChoice
from doctor_ros.verification.qos import normalize

SENSOR_STREAMS = frozenset({"LaserScan", "Image", "CompressedImage", "PointCloud", "PointCloud2"})
# basis key -> ((reliability, durability, history, depth), explanation)
QOS_DEFAULTS: dict[str, tuple[tuple[str, str, str, int], str]] = {
    "sensor_data": (("best_effort", "volatile", "keep_last", 5), "sensor streams: best effort, keep last 5"),
    "map": (("reliable", "transient_local", "keep_last", 1), "maps are latched: transient local, keep last 1"),
    "state": (("reliable", "volatile", "keep_last", 10), "state and commands: reliable, keep last 10"),
}


def _type_name(message_type: str) -> tuple[str, str]:
    parts = [part for part in str(message_type or "").split("/") if part]
    return (parts[0], parts[-1]) if len(parts) >= 2 else ("", parts[-1] if parts else "")


def default_basis(message_type: str) -> str:
    package, name = _type_name(message_type)
    if package == "sensor_msgs" and name in SENSOR_STREAMS:
        return "sensor_data"
    if package == "nav_msgs" and name == "OccupancyGrid":
        return "map"
    return "state"


def default_qos(message_type: str) -> QosChoice:
    basis = default_basis(message_type)
    reliability, durability, history, depth = QOS_DEFAULTS[basis][0]
    return QosChoice(reliability, durability, history, depth, f"default:{basis}")


def _lower(value: Any) -> str | None:
    canonical = normalize(value)
    return canonical.lower() if canonical else None


def _depth(value: Any) -> int | None:
    try:
        depth = int(str(value))
    except (TypeError, ValueError):
        return None
    return depth if depth >= 1 else None


def _from_policies(policies: Mapping[str, Any], fallback: QosChoice, source: str) -> QosChoice | None:
    reliability = _lower(policies.get("reliability"))
    durability = _lower(policies.get("durability"))
    history = _lower(policies.get("history"))
    if not (reliability or durability or history):
        return None
    depth = _depth(policies.get("depth")) or fallback.depth
    return QosChoice(reliability or fallback.reliability, durability or fallback.durability,
                     history or fallback.history, depth, source)


def parse_qos_text(text: Any) -> dict[str, str]:
    """Parse the ``key=value, ...`` QoS text that verify stores for each pair."""

    result: dict[str, str] = {}
    for item in str(text or "").split(","):
        key, separator, value = item.strip().partition("=")
        if separator and key.strip():
            result[key.strip()] = value.strip()
    return result


def choose_qos(
    *,
    message_type: str,
    expected: Mapping[str, Any] | None = None,
    expected_source: str = "",
    pairs: Sequence[Mapping[str, Any]] = (),
    ros2_topic: str = "",
    pairs_source: str = "",
) -> QosChoice:
    fallback = default_qos(message_type)
    if expected:
        chosen = _from_policies(expected, fallback, expected_source)
        if chosen is not None:
            return chosen
    candidates = sorted(
        (pair for pair in pairs if pair.get("compatible") is True and pair.get("topic") == ros2_topic),
        key=lambda pair: (str(pair.get("publisher")), str(pair.get("subscriber"))),
    )
    for pair in candidates:
        chosen = _from_policies(parse_qos_text(pair.get("publisher_qos")), fallback, pairs_source)
        if chosen is not None:
            return chosen
    return fallback


def overrides_document(entries: Iterable[BridgeEntry]) -> dict[str, Any]:
    """``/**: ros__parameters: qos_overrides`` for the robot's own migrated nodes."""

    overrides: dict[str, Any] = {}
    for entry in entries:
        role = "publisher" if entry.direction == "1_to_2" else "subscription"
        topic = entry.renamed_to or entry.topic
        overrides.setdefault(topic, {})[role] = entry.qos.policies()
    return {"/**": {"ros__parameters": {"qos_overrides": overrides}}}


__all__ = ["QOS_DEFAULTS", "choose_qos", "default_basis", "default_qos", "overrides_document", "parse_qos_text"]
