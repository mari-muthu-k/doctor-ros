"""Write small ROS 1 and ROS 2 (MCAP) bags with rosbags for tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from rosbags.typesys import Stores, get_typestore


def _message(typestore, msgtype: str, values: Mapping[str, Any]):
    cls = typestore.types[msgtype]
    return cls(**values)


def write_ros1_bag(path: Path, topics: Mapping[str, tuple[str, Sequence[tuple[int, Mapping[str, Any]]]]]) -> Path:
    """``topics`` maps a topic to ``(msgtype, [(time_ns, field values), ...])``."""

    from rosbags.rosbag1 import Writer

    typestore = get_typestore(Stores.ROS1_NOETIC)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with Writer(path) as writer:
        for topic, (msgtype, messages) in topics.items():
            connection = writer.add_connection(topic, msgtype, typestore=typestore)
            for time_ns, values in messages:
                data = typestore.serialize_ros1(_message(typestore, msgtype, values), msgtype)
                writer.write(connection, time_ns, data)
    return path


def write_ros2_bag(path: Path, topics: Mapping[str, tuple[str, Sequence[tuple[int, Mapping[str, Any]]]]]) -> Path:
    from rosbags.rosbag2 import StoragePlugin, Writer

    typestore = get_typestore(Stores.ROS2_JAZZY)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with Writer(path, version=8, storage_plugin=StoragePlugin.MCAP) as writer:
        for topic, (msgtype, messages) in topics.items():
            connection = writer.add_connection(topic, msgtype, typestore=typestore)
            for time_ns, values in messages:
                data = typestore.serialize_cdr(_message(typestore, msgtype, values), msgtype)
                writer.write(connection, time_ns, data)
    return path
