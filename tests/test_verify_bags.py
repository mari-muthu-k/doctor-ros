"""Task 7.1: rosbags converter and reader adapters."""

from __future__ import annotations

from rosbags.typesys import Stores, get_typestore

from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.bags import RosbagsConverter, RosbagsReader, flatten
from fakes.bags import write_ros1_bag, write_ros2_bag

LEVELS = [(1_000_000_000 + i * 100_000_000, {"data": float(v)}) for i, v in enumerate((50, 40, 30, 15, 10))]
LOW = [(1_050_000_000 + i * 100_000_000, {"data": v < 20}) for i, v in enumerate((50, 40, 30, 15, 10))]


def test_ros1_bag_converts_to_ros2_preserving_topics_counts_and_order(tmp_path):
    bag = write_ros1_bag(tmp_path / "baseline.bag", {
        "/level": ("std_msgs/msg/Float64", LEVELS),
        "/low": ("std_msgs/msg/Bool", LOW),
    })
    converted = RosbagsConverter().to_ros2(bag, tmp_path / "out")
    assert not isinstance(converted, Unavailable), converted
    assert converted.is_dir()
    original = RosbagsReader().read(bag, ["/level", "/low"])
    ros2 = RosbagsReader().read(converted, ["/level", "/low"])
    assert set(original) == set(ros2) == {"/level", "/low"}
    for topic in ("/level", "/low"):
        assert [s.fields for s in ros2[topic]] == [s.fields for s in original[topic]]
        assert [s.time_ns for s in ros2[topic]] == [s.time_ns for s in original[topic]]
        assert [s.index for s in ros2[topic]] == list(range(5))
    assert [s.fields["data"] for s in ros2["/level"]] == [50.0, 40.0, 30.0, 15.0, 10.0]
    assert [s.fields["data"] for s in ros2["/low"]] == [False, False, False, True, True]
    # Converting twice replaces the previous output.
    assert RosbagsConverter().to_ros2(bag, tmp_path / "out") == converted


def test_mcap_reader_flattens_nested_fields_and_filters_topics(tmp_path):
    pose = {
        "header": get_typestore(Stores.ROS2_JAZZY).types["std_msgs/msg/Header"](
            stamp=get_typestore(Stores.ROS2_JAZZY).types["builtin_interfaces/msg/Time"](sec=1, nanosec=2),
            frame_id="map",
        ),
        "pose": get_typestore(Stores.ROS2_JAZZY).types["geometry_msgs/msg/Pose"](
            position=get_typestore(Stores.ROS2_JAZZY).types["geometry_msgs/msg/Point"](x=1.5, y=-2.0, z=0.0),
            orientation=get_typestore(Stores.ROS2_JAZZY).types["geometry_msgs/msg/Quaternion"](x=0.0, y=0.0, z=0.0, w=1.0),
        ),
    }
    bag = write_ros2_bag(tmp_path / "output", {
        "/goal": ("geometry_msgs/msg/PoseStamped", [(5, pose)]),
        "/level": ("std_msgs/msg/Float64", LEVELS[:2]),
    })
    samples = RosbagsReader().read(bag, ["/goal"])
    assert list(samples) == ["/goal"]
    fields = samples["/goal"][0].fields
    assert fields["pose.position.x"] == 1.5
    assert fields["pose.position.y"] == -2.0
    assert fields["header.frame_id"] == "map"
    assert fields["header.stamp.sec"] == 1
    assert samples["/goal"][0].time_ns == 5


def test_flatten_handles_sequences():
    class Plain:
        pass

    assert dict(flatten([1, 2.5, "a"])) == {"0": 1, "1": 2.5, "2": "a"}
    assert dict(flatten(Plain())) == {}


def test_missing_or_corrupt_bags_are_unavailable(tmp_path):
    missing = RosbagsConverter().to_ros2(tmp_path / "nope.bag", tmp_path / "out")
    assert isinstance(missing, Unavailable) and missing.dependency == "bag" and "nope.bag" in missing.detail
    corrupt = tmp_path / "corrupt.bag"
    corrupt.write_bytes(b"not a bag")
    assert isinstance(RosbagsConverter().to_ros2(corrupt, tmp_path / "out"), Unavailable)
    assert isinstance(RosbagsReader().read(corrupt, ["/x"]), Unavailable)
    reading = RosbagsReader().read(tmp_path / "absent", ["/x"])
    assert isinstance(reading, Unavailable) and "absent" in reading.detail
