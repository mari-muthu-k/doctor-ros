"""Tests for the gaps found converting examples/hospital_fleets (spec 12-full-convert, task 9.2)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

import pytest
import yaml

from doctor_ros.mcp_server import dispatch_tool
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.rules import migrate_python
from doctor_ros.rules.gazebo_rules import GZ_TOPIC_PREFIX_ARG, bridge_entries, bridge_yaml_text, convert_gazebo
from doctor_ros.rules.launch_rules import LaunchContext, convert_launch_xml
from doctor_ros.rules.rclpy_support import PIECES
from doctor_ros.services.migration import _ported_config_names
from doctor_ros.services.rospy_calls import discovered_topic_template, parent_map


def _git(root: Path, *args: str) -> str:
    return subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True).stdout.strip()


def _py(source: str) -> str:
    return migrate_python(source, source_path="scripts/node.py", robot_id="robot_1").output


# --- analysis: topic discovery loop -------------------------------------------------------------

_DISCOVERY = (
    "import rospy\nfrom std_msgs.msg import String\n"
    "rospy.init_node('watch')\n"
    "for topic, _ in rospy.get_published_topics():\n"
    "    if topic.endswith('/status'):\n"
    "        rospy.Subscriber(topic, String, lambda m: None)\n"
)


def _call_in(source: str) -> tuple[ast.Call, dict]:
    tree = ast.parse(source)
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "Subscriber")
    return call, parent_map(tree)


def test_discovery_loop_variable_is_a_topic_template():
    call, parents = _call_in(_DISCOVERY)
    assert discovered_topic_template(call.args[0], call, parents) == ("{topic}", ["topic"])


def test_plain_loop_variable_is_not_a_discovered_template():
    call, parents = _call_in(_DISCOVERY.replace("rospy.get_published_topics()", "['a', 'b']"))
    assert discovered_topic_template(call.args[0], call, parents) is None


def test_analysis_resolves_a_discovery_loop_subscriber(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "watch.py").write_text(_DISCOVERY, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "d@example.test")
    _git(root, "config", "user.name", "D")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    payload = dispatch_tool("analyze", {"repository": str(root)})
    assert payload["outcome"] == "success"
    data = json.loads((root / "migration" / "analysis.json").read_text(encoding="utf-8"))
    assert data["unresolved"] == []


# --- git: rerun with nothing to commit ----------------------------------------------------------


def test_commit_with_nothing_to_commit_returns_head(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "d@example.test")
    _git(root, "config", "user.name", "D")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    adapter = GitRepositoryAdapter(root)
    adapter.stage(["a.txt"])
    first = adapter.commit("first")
    assert adapter.commit("again") == first
    assert _git(root, "rev-list", "--count", "HEAD") == "1"


# --- migration: ported dependency TODOs ---------------------------------------------------------


def test_ported_config_names_from_converted_files():
    texts = {
        "p/launch/a.launch.xml": '<node pkg="nav2_amcl" exec="amcl"/><include file="$(find-pkg-share nav2_bringup)/x.py"/>'
        '<node pkg="ros_gz_sim" exec="create"/>',
        "p/config/n.yaml": "plugin: dwb_core::DWBLocalPlanner\nother: nav2_navfn_planner::NavfnPlanner\n",
        "p/urdf/r.urdf": "<robot/>",
    }
    ported = _ported_config_names(texts)
    assert {"amcl", "move_base", "dwa_local_planner", "base_local_planner", "navfn", "global_planner",
            "gazebo_ros", "gazebo_plugins", "gazebo_msgs"} <= ported


def test_ported_config_is_kept_when_ros1_use_remains():
    texts = {
        "p/a.launch": '<node pkg="move_base" type="move_base"/><node pkg="amcl" type="amcl"/><node pkg="gazebo_ros" type="spawn_model"/>',
        "p/a.launch.xml": '<node pkg="nav2_amcl" exec="amcl"/><include file="$(find-pkg-share nav2_bringup)/x.py"/><node pkg="ros_gz_sim"/>',
        "p/config/n.yaml": "plugin: dwb_core::DWBLocalPlanner\n",
        "p/urdf/r.urdf": '<plugin filename="libgazebo_ros_diff_drive.so"/>',
        "p/src/a.cpp": "#include <gazebo_msgs/ModelStates.h>",
    }
    ported = _ported_config_names(texts)
    assert ported.isdisjoint({"amcl", "move_base", "dwa_local_planner", "gazebo_ros", "gazebo_plugins", "gazebo_msgs"})


# --- python rules -------------------------------------------------------------------------------


def test_log_outside_a_node_uses_a_named_rclpy_logger():
    output = _py("import rospy\n\ndef helper():\n    rospy.loginfo('hi %s', 1)\n")
    assert "rospy" not in output
    assert "_doctor_ros_get_logger('node')" in output
    assert "from rclpy.logging import get_logger as _doctor_ros_get_logger" in output
    ast.parse(output)


def test_on_shutdown_uses_the_default_context():
    output = _py("import rospy\nrospy.init_node('n')\nrospy.on_shutdown(lambda: None)\n")
    assert "rclpy.get_default_context().on_shutdown(lambda: None)" in output


def test_rospkg_get_path_maps_to_ament_index():
    output = _py("import rospkg\nbase = rospkg.RosPack().get_path('my_pkg')\n")
    assert "from ament_index_python.packages import get_package_share_directory" in output
    assert "base = get_package_share_directory('my_pkg')" in output
    assert "rospkg" not in output


def test_other_rospkg_use_is_not_rewritten():
    output = _py("import rospkg\nbase = rospkg.RosPack().get_path('my_pkg')\nrospkg.get_ros_root()\n")
    assert "get_package_share_directory" not in output


def test_dict_default_parameter_uses_the_helper():
    output = _py("import rospy\nrospy.init_node('n')\ncfg = rospy.get_param('~cfg', {'a': 1})\n")
    assert "_doctor_ros_dict_parameter(" in output
    assert "def _doctor_ros_dict_parameter(node, name, default):" in output
    ast.parse(output)


class _StubParameter:
    def __init__(self, value):
        self.value = value


class _StubNode:
    def __init__(self, overrides):
        self._parameter_overrides = overrides
        self.declared: dict[str, object] = {}

    def has_parameter(self, key):
        return key in self.declared

    def declare_parameter(self, key):
        self.declared[key] = self._parameter_overrides[key]
        return _StubParameter(self.declared[key])

    def get_parameter(self, key):
        return _StubParameter(self.declared[key])


def _helper(name: str):
    namespace: dict = {}
    exec(PIECES[name].code, namespace)  # the inlined helper source, as a migrated script runs it
    return namespace[PIECES[name].defines[0]]


def test_dict_parameter_helper_merges_launch_values_over_the_default():
    helper = _helper("dict_parameter")
    node = _StubNode({"cfg.a": 5, "cfg.b": 7, "other.c": 1})
    assert helper(node, "cfg", {"a": 1, "z": 9}) == {"a": 5, "b": 7, "z": 9}
    assert helper(node, "cfg", {}) == {"a": 5, "b": 7}  # second call reads the declared ones
    assert helper(_StubNode({}), "cfg", {"a": 1}) == {"a": 1}


class _Msg:
    @staticmethod
    def get_fields_and_field_types():
        return {"data": "string", "extra": "int"}

    def __init__(self, **fields):
        self.fields = fields


def test_message_helper_wraps_plain_values_and_keeps_messages():
    helper = _helper("message")
    built = _Msg(data="x")
    assert helper(_Msg, built) is built
    assert helper(_Msg, "hello").fields == {"data": "hello"}
    assert helper(_Msg, "hello", 3).fields == {"data": "hello", "extra": 3}


_PUBLISH = "import rospy\nfrom std_msgs.msg import String\nrospy.init_node('n')\npub = rospy.Publisher('t', String, queue_size=1)\n"


def test_publish_of_a_plain_value_is_wrapped():
    output = _py(_PUBLISH + "pub.publish('hello')\n")
    assert "pub.publish(_doctor_ros_message(String, 'hello'))" in output
    assert "def _doctor_ros_message(msg_type, *args):" in output


def test_publish_of_a_message_built_with_the_type_is_not_wrapped():
    built = _py(_PUBLISH + "pub.publish(String(data='hello'))\n")
    named = _py(_PUBLISH + "msg = String()\nmsg.data = 'x'\npub.publish(msg)\n")
    assert "_doctor_ros_message" not in built
    assert "_doctor_ros_message" not in named


# --- gazebo and launch: gz_topic_prefix ---------------------------------------------------------

_XACRO = (
    '<robot name="bot" xmlns:xacro="http://www.ros.org/wiki/xacro">\n'
    '  <link name="base_link"/>\n'
    '  <gazebo><plugin name="dd" filename="libgazebo_ros_diff_drive.so">'
    "<commandTopic>cmd_vel</commandTopic><odometryTopic>odom</odometryTopic>"
    "<leftJoint>l</leftJoint><rightJoint>r</rightJoint><wheelSeparation>0.5</wheelSeparation>"
    "<wheelDiameter>0.12</wheelDiameter></plugin></gazebo>\n"
    "</robot>\n"
)


def test_xacro_gets_a_gz_topic_prefix_arg_and_relative_bridge_yaml():
    result = convert_gazebo("pkg/urdf/bot.urdf.xacro", _XACRO, "pkg")
    assert f'<xacro:arg name="{GZ_TOPIC_PREFIX_ARG}" default=""/>' in result.content
    assert f"<topic>$(arg {GZ_TOPIC_PREFIX_ARG})/cmd_vel</topic>" in result.content
    assert "/model/bot" not in result.content
    (path, text), = result.extra_files
    entries = yaml.safe_load(text)
    assert all(not entry["gz_topic_name"].startswith("/model/") for entry in entries)
    by_ros = {entry["ros_topic_name"]: entry["gz_topic_name"] for entry in entries}
    assert by_ros["cmd_vel"] == "cmd_vel"
    assert "expand_gz_topic_names" in text


def test_plain_urdf_keeps_absolute_model_topics():
    result = convert_gazebo("pkg/urdf/bot.urdf", _XACRO.replace(' xmlns:xacro="http://www.ros.org/wiki/xacro"', ""), "pkg")
    assert GZ_TOPIC_PREFIX_ARG not in result.content
    assert "<topic>/model/bot/cmd_vel</topic>" in result.content
    (_, text), = result.extra_files
    by_ros = {entry["ros_topic_name"]: entry["gz_topic_name"] for entry in yaml.safe_load(text)}
    assert by_ros["cmd_vel"] == "/model/bot/cmd_vel"


def test_bridge_entries_relative_and_absolute():
    relative = bridge_entries("r", relative=True)
    absolute = bridge_entries("r")
    assert {e["gz_topic_name"] for e in relative if e["ros_topic_name"] == "cmd_vel"} == {"cmd_vel"}
    assert {e["gz_topic_name"] for e in absolute if e["ros_topic_name"] == "cmd_vel"} == {"/model/r/cmd_vel"}
    assert "expand_gz_topic_names" in bridge_yaml_text("r", relative)
    assert "expand_gz_topic_names" not in bridge_yaml_text("r", absolute)


_LAUNCH = """<launch>
  <arg name="name"/>
  <group ns="$(arg name)">
    <param name="robot_description"
           command="$(find xacro)/xacro '$(find pkg)/urdf/bot.urdf.xacro' prefix:=$(arg name)"/>
    <node name="spawn_urdf" pkg="gazebo_ros" type="spawn_model"
          args="-urdf -model $(arg name) -robot_namespace $(arg name) -x 0 -y 0 -z 0.05 -param robot_description"/>
    <node name="robot_state_publisher" pkg="robot_state_publisher" type="robot_state_publisher"/>
  </group>
</launch>
"""


def _convert_launch(bridge_files):
    context = LaunchContext(lambda path: "", {"pkg": "pkg"}, bridge_files=bridge_files)
    return convert_launch_xml(_LAUNCH, source_path="pkg/launch/robot.launch", package_name="pkg", context=context)


def test_launch_bridge_expands_gz_names_and_xacro_gets_the_namespace_prefix():
    result = _convert_launch({"bot.urdf.xacro": "pkg/config/bot_bridge.yaml"})
    root = ET.fromstring(result.content)
    bridge = next(n for n in root.iter("node") if n.get("pkg") == "ros_gz_bridge")
    params = {p.get("name"): p.get("value") for p in bridge.findall("param")}
    assert params["expand_gz_topic_names"] == "true"
    assert params["config_file"].endswith("config/bot_bridge.yaml")
    assert f"{GZ_TOPIC_PREFIX_ARG}:=/$(var name)" in result.content


def test_launch_without_a_bridge_description_adds_no_prefix_or_bridge():
    result = _convert_launch({})
    assert GZ_TOPIC_PREFIX_ARG not in result.content
    assert "ros_gz_bridge" not in result.content
    assert re.search(r"<launch", result.content)
