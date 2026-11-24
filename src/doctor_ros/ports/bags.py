"""Bag conversion and reading through the pure-Python ``rosbags`` library.

ROS 1 bags embed their message definitions and Jazzy MCAP bags embed their
schemas, so custom message types deserialize without a ROS installation.
"""

from __future__ import annotations

import shutil
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from doctor_ros.domain.baseline import MessageSample
from doctor_ros.domain.verification import Unavailable

ROS2_BAG_NAME = "baseline_ros2"


def _typestore(name: str):
    from rosbags.typesys import Stores, get_typestore

    return get_typestore(getattr(Stores, name))


def flatten(message: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Yield dotted field paths and scalar values of a deserialized message."""

    if is_dataclass(message):
        for item in fields(message):
            if item.name.startswith("__"):
                continue
            yield from flatten(getattr(message, item.name), f"{prefix}{item.name}.")
        return
    tolist = getattr(message, "tolist", None)
    if callable(tolist) and not isinstance(message, (str, bytes)):
        message = tolist()
    if isinstance(message, (list, tuple)):
        for index, value in enumerate(message):
            yield from flatten(value, f"{prefix}{index}.")
        return
    if isinstance(message, bytes):
        message = message.hex()
    if isinstance(message, (bool, int, float, str)) or message is None:
        yield prefix.rstrip("."), message


class RosbagsConverter:
    """Convert a ROS 1 bag to a ROS 2 MCAP bag directory."""

    def to_ros2(self, ros1_bag: Path, out_dir: Path):
        ros1_bag = Path(ros1_bag)
        if not ros1_bag.is_file():
            return Unavailable("bag", f"baseline bag not found: {ros1_bag.name}", None)
        destination = Path(out_dir) / ROS2_BAG_NAME
        if destination.exists():
            shutil.rmtree(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            from rosbags.convert.converter import convert

            convert(
                srcs=[ros1_bag],
                dst=destination,
                dst_storage="mcap",
                dst_version=8,
                compress=None,
                compress_mode="file",
                default_typestore=_typestore("ROS1_NOETIC"),
                typestore=None,
                exclude_topics=(),
                include_topics=(),
                exclude_msgtypes=(),
                include_msgtypes=(),
            )
        except Exception as exc:  # rosbags raises its own error types
            return Unavailable("bag", f"ROS 1 to ROS 2 bag conversion failed: {exc}", None)
        return destination


class RosbagsReader:
    """Read ROS 1 (.bag) or ROS 2 (directory) bags into ``MessageSample`` lists."""

    def read(self, bag: Path, topics: Sequence[str]):
        bag = Path(bag)
        if not bag.exists():
            return Unavailable("bag", f"bag not found: {bag.name}", None)
        wanted = set(topics)
        result: dict[str, list[MessageSample]] = {}
        try:
            from rosbags.highlevel import AnyReader

            with AnyReader([bag], default_typestore=_typestore("ROS2_JAZZY")) as reader:
                connections = [item for item in reader.connections if not wanted or item.topic in wanted]
                for connection, timestamp, raw in reader.messages(connections=connections):
                    message = reader.deserialize(raw, connection.msgtype)
                    samples = result.setdefault(connection.topic, [])
                    samples.append(MessageSample(len(samples), int(timestamp), dict(flatten(message))))
        except Exception as exc:
            return Unavailable("bag", f"bag could not be read: {exc}", None)
        return {topic: tuple(items) for topic, items in sorted(result.items())}


def samples_to_dict(samples: Mapping[str, Sequence[MessageSample]]) -> dict[str, list[dict[str, Any]]]:
    return {topic: [item.to_dict() for item in items] for topic, items in sorted(samples.items())}


__all__ = ["RosbagsConverter", "RosbagsReader", "flatten", "samples_to_dict"]
