"""Gazebo Classic to Harmonic rules (spec 12-full-convert, requirements 4.1-4.5 and 4.8)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.rules.gazebo_rules import FUEL_MODEL_BASE, convert_gazebo, vendored_world_models

from example_fleet import HOSPITAL_FLEET, needs_hospital_fleet

FLEET = HOSPITAL_FLEET / "src" / "hospital_fleets"
URI_RE = re.compile(r"<uri>\s*([^<]*?)\s*</uri>")
NAME = st.from_regex(r"[a-z][a-z0-9_]{2,10}", fullmatch=True)
COLORS = st.sampled_from(["Blue", "Orange", "Red", "Green", "Grey", "White", "Black", "Yellow", "SkyBlue"])


def _urdf(robot: str, cmd: str, odom: str, scan: str, colors: list[str], drive: bool, laser: bool) -> str:
    parts = [f'<robot name="{robot}">', '  <link name="base_link"/>']
    if drive:
        parts.append(
            f'  <gazebo><plugin name="dd" filename="libgazebo_ros_diff_drive.so">'
            f"<commandTopic>{cmd}</commandTopic><odometryTopic>{odom}</odometryTopic>"
            f"<leftJoint>l</leftJoint><rightJoint>r</rightJoint><wheelSeparation>0.5</wheelSeparation>"
            f"<wheelDiameter>0.12</wheelDiameter></plugin></gazebo>"
        )
    if laser:
        parts.append(
            '  <gazebo reference="base_link"><sensor type="ray" name="lidar"><ray><scan><horizontal>'
            "<samples>10</samples></horizontal></scan></ray>"
            f'<plugin name="laser" filename="libgazebo_ros_laser.so"><topicName>{scan}</topicName>'
            "<frameName>base_link</frameName></plugin></sensor></gazebo>"
        )
    for i, color in enumerate(colors):
        parts.append(f'  <gazebo reference="part{i}"><material>Gazebo/{color}</material></gazebo>')
    parts.append("</robot>")
    return "\n".join(parts) + "\n"


def _world(uris: list[str]) -> str:
    includes = "".join(f"    <include><uri>{u}</uri></include>\n" for u in uris)
    return f'<?xml version="1.0"?>\n<sdf version="1.6">\n  <world name="w">\n{includes}  </world>\n</sdf>\n'


# Feature: 12-full-convert, Property 9: Gazebo Classic elements are removed
@settings(max_examples=100, deadline=None)
@given(robot=NAME, cmd=NAME, odom=NAME, scan=NAME, colors=st.lists(COLORS, max_size=4))
def test_property_9_classic_elements_removed(robot, cmd, odom, scan, colors):
    """**Validates: Requirements 4.1, 4.2**"""
    source = _urdf(robot, cmd, odom, scan, colors, drive=True, laser=True)
    result = convert_gazebo(f"pkg/urdf/{robot}.urdf", source, None)
    assert result.status == "changed"
    for classic in ("libgazebo_ros", "Gazebo/", "<ray>", 'type="ray"', "wheelDiameter"):
        assert classic not in result.content
    ET.fromstring(result.content)
    (path, text), = result.extra_files
    entries = yaml.safe_load(text)
    assert len(entries) == 5
    assert sorted(e["ros_type_name"] for e in entries) == sorted(
        ["geometry_msgs/msg/Twist", "nav_msgs/msg/Odometry", "tf2_msgs/msg/TFMessage",
         "sensor_msgs/msg/LaserScan", "rosgraph_msgs/msg/Clock"]
    )
    assert {e["ros_topic_name"] for e in entries} >= {"/tf", "/clock"}


# Feature: 12-full-convert, Property 9: Gazebo Classic elements are removed (unparsable input)
@settings(max_examples=100, deadline=None)
@given(robot=NAME, junk=st.sampled_from(["<robot", "<robot name='a'><link></robot>", "not xml <", ""]))
def test_property_9_unparsable_input_unchanged(robot, junk):
    """**Validates: Requirements 4.8**"""
    path = f"pkg/urdf/{robot}.urdf"
    result = convert_gazebo(path, junk, None)
    assert result.status == "todo"
    assert result.content == junk
    assert result.extra_files == ()
    assert path in (result.reason or "")


# Feature: 12-full-convert, Property 10: World conversion
@settings(max_examples=100, deadline=None)
@given(
    names=st.lists(NAME.filter(lambda n: n not in {"sun", "ground_plane"}), min_size=1, max_size=8, unique=True),
    provided_mask=st.lists(st.booleans(), min_size=8, max_size=8),
    aws=st.lists(NAME, max_size=3, unique=True),
)
def test_property_10_world_uris(names, provided_mask, aws):
    """**Validates: Requirements 4.3, 4.4, 4.5**

    Fuel publishes the Classic stock models under other names: sun is ``Sun`` and
    ground_plane is ``Ground%20Plane``, so those two are checked by that name.
    """
    provided = {n for n, flag in zip(names, provided_mask) if flag}
    aws_names = [f"aws_robomaker_{a}" for a in aws]
    uris = ["model://sun", "model://ground_plane", *(f"model://{n}" for n in names), *(f"model://{a}" for a in aws_names)]
    ctx = type("Ctx", (), {"provided_models": frozenset(provided)})()
    result = convert_gazebo("pkg/worlds/w.world", _world(uris), "pkg", ctx)
    out = URI_RE.findall(result.content)
    assert len(out) == len(uris)
    assert out[0] == f"{FUEL_MODEL_BASE}/Sun"
    assert out[1] == f"{FUEL_MODEL_BASE}/Ground%20Plane"
    for name, uri in zip(names, out[2:]):
        assert uri == (f"model://{name}" if name in provided else f"{FUEL_MODEL_BASE}/{name}")
    assert out[2 + len(names):] == [f"model://{a}" for a in aws_names]


# --- examples with the real hospital_fleets files (read-only) -------------------------------

def _read(rel: str) -> str:
    return (FLEET / rel).read_text(encoding="utf-8")


@needs_hospital_fleet
def test_medical_bot_xacro_converts_and_stays_xml():
    source = _read("urdf/medical_bot.urdf.xacro")
    result = convert_gazebo("hospital_fleets/urdf/medical_bot.urdf.xacro", source, None)
    assert result.status == "changed"
    code = re.sub(r"<!--.*?-->", "", result.content, flags=re.S)  # prose in comments may name Classic things
    assert "libgazebo_ros" not in code
    assert not re.search(r"<material>\s*Gazebo/", code)
    ET.fromstring(result.content)
    assert 'xmlns:xacro="http://www.ros.org/wiki/xacro"' in result.content
    (path, text), = result.extra_files
    assert path.endswith("config/medical_bot_bridge.yaml")
    entries = yaml.safe_load(text)
    assert len(entries) == 4
    assert "/clock" not in {e["ros_topic_name"] for e in entries}


@needs_hospital_fleet
def test_map_probe_sdf_converts():
    source = _read("urdf/map_probe.sdf")
    result = convert_gazebo("hospital_fleets/urdf/map_probe.sdf", source, None)
    assert result.status == "changed"
    assert "libgazebo_ros" not in result.content
    assert 'type="gpu_lidar"' in result.content
    ET.fromstring(result.content)


@needs_hospital_fleet
def test_hospital_world_uris():
    source = _read("worlds/hospital_fleets.world")
    result = convert_gazebo("hospital_fleets/worlds/hospital_fleets.world", source, None)
    uris = URI_RE.findall(result.content)
    assert f"{FUEL_MODEL_BASE}/Sun" in uris
    assert f"{FUEL_MODEL_BASE}/Ground%20Plane" in uris
    assert "model://aws_robomaker_hospital_floor_01_floor" in uris
    assert f"{FUEL_MODEL_BASE}/Chair" in uris
    assert len(uris) == len(URI_RE.findall(source))
    ET.fromstring(result.content)


@needs_hospital_fleet
def test_second_pass_is_unchanged():
    for rel in ("urdf/medical_bot.urdf.xacro", "urdf/map_probe.sdf", "worlds/hospital_fleets.world"):
        path = f"hospital_fleets/{rel}"
        first = convert_gazebo(path, _read(rel), None)
        second = convert_gazebo(path, first.content, None)
        assert second.content == first.content, rel
        assert second.status == "unchanged", rel


def test_vendored_world_model_stays_model_uri():
    models = vendored_world_models()
    assert models
    name = sorted(models)[0]
    ctx = type("Ctx", (), {"provided_models": models})()
    result = convert_gazebo("pkg/worlds/w.world", _world([f"model://{name}"]), "pkg", ctx)
    assert f"<uri>model://{name}</uri>" in result.content


# --- multi-robot output: relative tf, one /clock, world-frame odometry ---------------------------

@settings(max_examples=50, deadline=None)
@given(robot=NAME, cmd=NAME, odom=NAME, scan=NAME)
def test_relative_bridge_uses_relative_tf_and_no_clock(robot, cmd, odom, scan):
    from doctor_ros.rules.gazebo_rules import bridge_entries

    relative = {e["ros_type_name"]: e for e in bridge_entries(robot, cmd_vel=cmd, odom=odom, scan=scan, relative=True)}
    absolute = {e["ros_type_name"]: e for e in bridge_entries(robot, cmd_vel=cmd, odom=odom, scan=scan)}
    assert relative["tf2_msgs/msg/TFMessage"]["ros_topic_name"] == "tf"
    assert "rosgraph_msgs/msg/Clock" not in relative
    assert absolute["tf2_msgs/msg/TFMessage"]["ros_topic_name"] == "/tf"
    assert absolute["rosgraph_msgs/msg/Clock"]["ros_topic_name"] == "/clock"


def _drive_xacro(source: str) -> str:
    return (
        '<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="r"><link name="base_link"/>'
        f'<gazebo><plugin name="dd" filename="libgazebo_ros_diff_drive.so">{source}'
        "<leftJoint>l</leftJoint><rightJoint>r</rightJoint><wheelSeparation>0.5</wheelSeparation>"
        "<wheelDiameter>0.12</wheelDiameter><odometryFrame>odom</odometryFrame>"
        "<robotBaseFrame>base_footprint</robotBaseFrame></plugin></gazebo></robot>\n"
    )


def _plugins(content: str) -> dict[str, dict[str, str]]:
    root = ET.fromstring(content)
    return {
        plugin.get("filename"): {child.tag: (child.text or "") for child in plugin}
        for plugin in root.iter("plugin")
    }


def test_world_odometry_source_adds_odometry_publisher():
    result = convert_gazebo("pkg/urdf/r.urdf", _drive_xacro("<odometrySource>world</odometrySource>"), None)
    plugins = _plugins(result.content)
    drive, odometry = plugins["gz-sim-diff-drive-system"], plugins["gz-sim-odometry-publisher-system"]
    assert drive["odom_topic"] == "$(arg gz_topic_prefix)/wheel_odom" and drive["tf_topic"] == "$(arg gz_topic_prefix)/wheel_tf"
    assert odometry["dimensions"] == "2"
    assert (odometry["odom_frame"], odometry["robot_base_frame"]) == ("odom", "base_footprint")
    assert odometry["odom_topic"] == "$(arg gz_topic_prefix)/odom" and odometry["tf_topic"] == "$(arg gz_topic_prefix)/tf"


def test_encoder_odometry_source_keeps_diff_drive_odometry():
    result = convert_gazebo("pkg/urdf/r.urdf", _drive_xacro("<odometrySource>encoder</odometrySource>"), None)
    plugins = _plugins(result.content)
    assert "gz-sim-odometry-publisher-system" not in plugins
    assert plugins["gz-sim-diff-drive-system"]["odom_topic"] == "$(arg gz_topic_prefix)/odom"
