"""Launch converter tests for 12-full-convert, task 5.2 (Requirements 3.1-3.15)."""

from __future__ import annotations

import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings, strategies as st

from doctor_ros.domain.models import MigrationRequest, StageContext
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.rules.launch_rules import LaunchContext, convert_launch_xml
from doctor_ros.rules.nav2_params import build_nav2_params
from doctor_ros.services.migration import MigrationService

from example_fleet import HOSPITAL_FLEET as FLEET, needs_hospital_fleet as needs_fleet

PKG_DIR = "src/hospital_fleets"

IDENT = st.from_regex(r"[a-z][a-z0-9_]{0,7}", fullmatch=True)
VALUE = st.from_regex(r"[A-Za-z0-9_.]{1,8}", fullmatch=True)


class _Git:
    def __init__(self, root: Path):
        self.root = root

    def active_branch(self):
        return "ros2-jazzy"

    def local_branches(self):
        return frozenset({"main", "ros2-jazzy"})

    def dirty_paths(self):
        return ()

    def stage(self, paths):
        pass

    def commit(self, message):
        return "commit"

    def is_clean(self):
        return True


def _migrate(root: Path):
    context = StageContext(root, "main", "ros2-jazzy", "baseline")
    return MigrationService(_Git(root), FileSystemAdapter(root)).migrate(MigrationRequest(context, robot_id="robot_1"))


# --- Property 5 ---------------------------------------------------------------

@settings(max_examples=100, deadline=None)
@given(
    args=st.lists(st.tuples(IDENT.map(lambda n: "a_" + n), VALUE), max_size=4, unique_by=lambda item: item[0]),
    params=st.lists(st.tuples(IDENT.map(lambda n: "p_" + n), VALUE), max_size=4, unique_by=lambda item: item[0]),
    rosparams=st.lists(st.tuples(IDENT.map(lambda n: "r_" + n), st.integers(-1000, 1000)), max_size=3, unique_by=lambda item: item[0]),
    include_arg=st.tuples(IDENT.map(lambda n: "i_" + n), VALUE),
    namespace=st.one_of(st.none(), IDENT),
    required=st.sampled_from([None, "true", "false"]),
)
def test_property_5_launch_conversion_round_trip(args, params, rosparams, include_arg, namespace, required):
    # Feature: 12-full-convert, Property 5: Launch conversion round trip
    arg_xml = "".join(f'<arg name="{n}" default="{v}"/>' for n, v in args)
    param_xml = "".join(f'<param name="{n}" value="{v}"/>' for n, v in params)
    rosparam_xml = "<rosparam>\n" + "\n".join(f"{n}: {v}" for n, v in rosparams) + "\n</rosparam>" if rosparams else ""
    required_attr = f' required="{required}"' if required else ""
    node = f'<node pkg="p" type="t" name="n"{required_attr}>{param_xml}{rosparam_xml}</node>'
    body = f"<group ns=\"{namespace}\">{node}</group>" if namespace else node
    source = (
        f'<launch>{arg_xml}<include file="$(find pkg)/launch/other.launch">'
        f'<arg name="{include_arg[0]}" value="{include_arg[1]}"/></include>{body}</launch>'
    )
    context = LaunchContext(package_roots={"pkg": "pkg"})

    first = convert_launch_xml(source, source_path="pkg/launch/main.launch", package_name="pkg", context=context)

    assert first.status == "changed"
    assert first.output_path == "pkg/launch/main.launch.xml"
    root = ET.fromstring(first.content)
    assert root.tag == "launch"
    assert {a.get("name"): a.get("default") for a in root.findall("arg")} == dict(args)
    include = root.find("include")
    assert include.get("file") == "$(find-pkg-share pkg)/launch/other.launch.xml"
    assert [(a.get("name"), a.get("value")) for a in include.findall("arg")] == [include_arg]
    scope = root.find("group") if namespace else root
    if namespace:
        assert scope.find("push-ros-namespace").get("namespace") == namespace
    out_node = scope.find("node")
    assert {p.get("name"): p.get("value") for p in out_node.findall("param")} == {
        **dict(params), **{n: str(v) for n, v in rosparams},
    }
    assert out_node.get("on_exit") == ("shutdown" if required == "true" else None)

    second = convert_launch_xml(first.content, source_path=first.output_path, package_name="pkg", context=context)
    assert second.status == "unchanged"
    assert second.content == first.content


# --- Property 6 ---------------------------------------------------------------

_GOOD = '<launch><arg name="a" default="1"/><node pkg="p" type="t" name="n"/></launch>\n'
_BAD = '<launch><node pkg="p" type="t"\n'


@settings(max_examples=100, deadline=None)
@given(st.lists(st.tuples(IDENT.map(lambda n: "l_" + n), st.booleans()), min_size=1, max_size=5, unique_by=lambda item: item[0]))
def test_property_6_launch_failures_are_isolated(files):
    # Feature: 12-full-convert, Property 6: Launch failures are isolated
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for stem, bad in files:
            (root / f"{stem}.launch").write_text(_BAD if bad else _GOOD, encoding="utf-8")

        result = _migrate(root)

        todo_paths = {item["source_path"] for item in result.data["todos"]}
        for stem, bad in files:
            old, new = root / f"{stem}.launch", root / f"{stem}.launch.xml"
            if bad:
                assert old.read_text(encoding="utf-8") == _BAD
                assert not new.exists()
                assert f"{stem}.launch" in todo_paths
            else:
                assert not old.exists()
                ET.fromstring(new.read_text(encoding="utf-8"))
                assert f"{stem}.launch" not in todo_paths


# --- Property 7 ---------------------------------------------------------------

_CS = ("controller_server", "ros__parameters")
_MAPPED = {
    ("controller_frequency",): (*_CS, "controller_frequency"),
    ("oscillation_timeout",): (*_CS, "progress_checker", "movement_time_allowance"),
    ("planner_frequency",): ("planner_server", "ros__parameters", "expected_planner_frequency"),
    ("NavfnROS", "default_tolerance"): ("planner_server", "ros__parameters", "GridBased", "tolerance"),
    ("DWAPlannerROS", "max_vel_x"): (*_CS, "FollowPath", "max_vel_x"),
    ("DWAPlannerROS", "max_vel_trans"): (*_CS, "FollowPath", "max_speed_xy"),
    ("DWAPlannerROS", "xy_goal_tolerance"): (*_CS, "general_goal_checker", "xy_goal_tolerance"),
    ("local_costmap", "update_frequency"): ("local_costmap", "local_costmap", "ros__parameters", "update_frequency"),
    ("global_costmap", "resolution"): ("global_costmap", "global_costmap", "ros__parameters", "resolution"),
}
_UNMAPPED = [
    ("DWAPlannerROS", "holonomic_robot"),
    ("planner_patience",),
    ("recovery_behavior_enabled",),
    ("NavfnROS", "visualize_potential"),
    ("local_costmap", "zz_custom"),
]
_SCALAR = st.one_of(st.floats(0.01, 100, allow_nan=False), st.integers(0, 1000), st.booleans())


def _tree_keys(node) -> set[str]:
    if not isinstance(node, dict):
        return set()
    return set(node) | {key for child in node.values() for key in _tree_keys(child)}


@settings(max_examples=100, deadline=None)
@given(st.dictionaries(
    st.sampled_from([*_MAPPED, *_UNMAPPED]),
    st.tuples(_SCALAR, st.sampled_from(["a.yaml", "b.yaml", "c.yaml"])),
))
def test_property_7_nav2_parameter_mapping(config):
    # Feature: 12-full-convert, Property 7: Nav2 parameter mapping
    built = build_nav2_params([(path, value, source) for path, (value, source) in config.items()])

    assert yaml.safe_load(built.text) == (built.tree or {})
    reported = [key for key, _ in built.unmapped]
    for path, (value, source) in config.items():
        if path in _MAPPED:
            node = built.tree
            for part in _MAPPED[path]:
                node = node[part]
            assert node == value and type(node) is type(value)
            assert "/".join(path) not in reported
        else:
            assert reported.count("/".join(path)) == 1
            assert ("/".join(path), source) in built.unmapped
            assert path[-1] not in _tree_keys(built.tree)
    assert len(built.unmapped) == sum(1 for path in config if path not in _MAPPED)


# --- Property 8 ---------------------------------------------------------------

@settings(max_examples=100, deadline=None)
@given(st.lists(IDENT.map(lambda n: "l_" + n), min_size=1, max_size=4, unique=True))
def test_property_8_rename_leaves_no_stale_references(stems):
    # Feature: 12-full-convert, Property 8: Rename leaves no stale references
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for index, stem in enumerate(stems):
            nxt = stems[(index + 1) % len(stems)]
            (root / f"{stem}.launch").write_text(
                f'<launch><include file="$(dirname)/{nxt}.launch"/><node pkg="p" type="t"/></launch>\n', encoding="utf-8")
        (root / "README.md").write_text("".join(f"roslaunch pkg {s}.launch\n" for s in stems), encoding="utf-8")
        (root / "run.sh").write_text("".join(f"roslaunch pkg {s}.launch && true\n" for s in stems), encoding="utf-8")

        _migrate(root)

        for path in root.rglob("*"):
            if not path.is_file() or "migration" in path.relative_to(root).parts:
                continue
            text = path.read_text(encoding="utf-8")
            for stem in stems:
                assert not re.search(rf"(?<![\w.-]){re.escape(stem)}\.launch(?!\.xml)(?![\w-])", text), path.name
        for stem in stems:
            assert not (root / f"{stem}.launch").exists()
            assert (root / f"{stem}.launch.xml").is_file()
        assert f"roslaunch pkg {stems[0]}.launch.xml" in (root / "README.md").read_text(encoding="utf-8")


# --- Example tests from examples/hospital_fleets ----------------------------------



def _hospital(name: str, read_text=None):
    context = LaunchContext(read_text or (lambda p: (FLEET / p).read_text(encoding="utf-8")), {"hospital_fleets": PKG_DIR})
    path = f"{PKG_DIR}/{name}.launch"
    return convert_launch_xml(
        (FLEET / path).read_text(encoding="utf-8"), source_path=path, package_name="hospital_fleets", context=context,
    )


@needs_fleet
def test_move_base_hospital_converts_amcl_and_move_base():
    result = _hospital("move_base_hospital")
    root = ET.fromstring(result.content)
    group = root.find("group")
    assert group.find("push-ros-namespace").get("namespace") == "$(var robot_name)"
    amcl = next(n for n in group.findall("node") if n.get("exec") == "amcl")
    assert amcl.get("pkg") == "nav2_amcl"
    values = {p.get("name"): p.get("value") for p in amcl.findall("param")}
    assert values["initial_pose.x"] == "$(var initial_x)"
    assert values["robot_model_type"] == "nav2_amcl::DifferentialMotionModel"
    assert "odom_model_type" not in values
    assert "$(eval" in amcl.get("if") and "$(var localization)" in amcl.get("if")
    assert any(n.get("exec") == "lifecycle_manager" for n in group.findall("node"))
    nav = group.find("include")
    assert nav.get("file") == "$(find-pkg-share nav2_bringup)/launch/navigation_launch.py"
    assert {a.get("name"): a.get("value") for a in nav.findall("arg")} == {
        "namespace": "$(var robot_name)",
        "params_file": "$(find-pkg-share hospital_fleets)/config/move_base_hospital_nav2_params.yaml",
        "use_sim_time": "$(var use_sim_time)",
    }
    assert root.find("arg[@name='use_sim_time']") is not None


@needs_fleet
def test_move_base_hospital_nav2_params_and_todos():
    result = _hospital("move_base_hospital")
    (path, text), = result.extra_files
    assert path == f"{PKG_DIR}/config/move_base_hospital_nav2_params.yaml"
    params = yaml.safe_load(text)
    follow = params["controller_server"]["ros__parameters"]["FollowPath"]
    assert follow["plugin"] == "dwb_core::DWBLocalPlanner" and follow["max_speed_xy"] == 0.5
    local = params["local_costmap"]["local_costmap"]["ros__parameters"]
    assert local["robot_base_frame"] == "$(var robot_name)/base_footprint"
    reasons = [todo.reason for todo in result.extra_todos]
    assert any("DWAPlannerROS/holonomic_robot" in r and "base_local_planner_params.yaml" in r for r in reasons)
    assert all("holonomic_robot" not in text for _ in [0])


@needs_fleet
def test_nav2_params_work_with_rewritten_yaml_and_parameter_file_substitution():
    # navigation_launch.py (Jazzy) runs the file through RewrittenYaml (yaml.dump) and then
    # ParameterFile(allow_substs=True), which substitutes the raw text before YAML is parsed.
    (_, text), = _hospital("move_base_hospital").extra_files
    assert "$(" not in "".join(line for line in text.splitlines() if line.lstrip().startswith("#"))
    redumped = yaml.dump(yaml.safe_load(text))
    substituted = (
        redumped.replace("$(var footprint)", "[[0.5,0.3],[0.5,-0.3],[-0.5,-0.3],[-0.5,0.3]]")
        .replace("$(var robot_name)", "linen_bot")
    )
    assert "$(" not in substituted
    loaded = yaml.safe_load(substituted)
    for name in ("local_costmap", "global_costmap"):
        footprint = loaded[name][name]["ros__parameters"]["footprint"]
        assert isinstance(footprint, str)
        assert footprint.replace(" ", "") == "[[0.5,0.3],[0.5,-0.3],[-0.5,-0.3],[-0.5,0.3]]"
    assert loaded["bt_navigator"]["ros__parameters"]["robot_base_frame"] == "linen_bot/base_footprint"


@needs_fleet
def test_robot_launch_spawn_include_sim_time_and_robot_description():
    root = ET.fromstring(_hospital("robot").content)
    assert root.find("set_parameter[@name='use_sim_time']").get("value") == "true"
    group = root.find("group")
    spawn = next(n for n in group.findall("node") if n.get("name") == "spawn_urdf")
    assert (spawn.get("pkg"), spawn.get("exec")) == ("ros_gz_sim", "create")
    assert "-name $(var name)" in spawn.get("args") and "-topic robot_description" in spawn.get("args")
    assert "-urdf" not in spawn.get("args") and "-param" not in spawn.get("args")
    rsp = next(n for n in group.findall("node") if n.get("exec") == "robot_state_publisher")
    description = rsp.find("param[@name='robot_description']").get("value")
    assert description.startswith('$(command "xacro ')
    assert rsp.find("param[@name='robot_description']").get("type") == "str"
    include = root.find("include")
    assert include.get("file") == "$(find-pkg-share hospital_fleets)/move_base_hospital.launch.xml"


@needs_fleet
def test_hospital_sim_empty_world_include_and_map_server():
    root = ET.fromstring(_hospital("hospital_sim").content)
    gz = root.find("include")
    assert gz.get("file") == "$(find-pkg-share ros_gz_sim)/launch/gz_sim.launch.py"
    gz_args = gz.find("arg").get("value")
    assert gz_args.startswith("-r ") and gz_args.endswith("worlds/hospital_fleets.world")
    server = next(n for n in root.findall("node") if n.get("exec") == "map_server")
    assert server.get("pkg") == "nav2_map_server"
    assert server.find("param[@name='yaml_filename']").get("value") == "$(find-pkg-share hospital_fleets)/maps/hospital.yaml"
    manager = next(n for n in root.findall("node") if n.get("exec") == "lifecycle_manager")
    assert manager.find("param[@name='node_names']").get("value") == "[map_server]"


def test_rosparam_load_of_missing_file_is_skipped_with_todo():
    def missing(path):
        raise FileNotFoundError(path)

    source = (
        '<launch><node pkg="p" type="t" name="n">'
        '<rosparam file="$(find pkg)/config/nope.yaml" command="load"/></node></launch>'
    )
    context = LaunchContext(missing, {"pkg": "pkg"})
    result = convert_launch_xml(source, source_path="pkg/n.launch", package_name="pkg", context=context)
    assert result.status == "changed"
    node = ET.fromstring(result.content).find("node")
    assert node.find("param") is None
    assert any("rosparam load skipped" in todo.reason and "config/nope.yaml" in todo.reason for todo in result.extra_todos)


def test_required_node_becomes_on_exit_shutdown():
    result = convert_launch_xml('<launch><node pkg="p" type="t" required="true"/></launch>', source_path="n.launch")
    node = ET.fromstring(result.content).find("node")
    assert node.get("on_exit") == "shutdown" and node.get("required") is None


def test_nav2_params_substitution_footprint_stays_a_quoted_string():
    built = build_nav2_params([(("local_costmap", "footprint"), "$(var footprint)", "x.launch")], header="no subst here")
    redumped = yaml.dump(yaml.safe_load(built.text))
    loaded = yaml.safe_load(redumped.replace("$(var footprint)", "[[1,2],[3,4],[5,6]]"))
    assert loaded["local_costmap"]["local_costmap"]["ros__parameters"]["footprint"].replace(" ", "") == "[[1,2],[3,4],[5,6]]"


# --- Jazzy multi-robot output: relative tf, one /clock, extra Nav2 nodes -------------------------

_TF_LAUNCH = (
    '<launch><group ns="{ns}">'
    '<node pkg="robot_state_publisher" type="robot_state_publisher" name="rsp"/>'
    '<node pkg="tf2_ros" type="static_transform_publisher" name="s" args="0 0 0 0 0 0 map odom"/>'
    '<node pkg="amcl" type="amcl" name="amcl"/>'
    '<node pkg="other" type="thing" name="thing"/>'
    "{nav}</group>"
    '<node pkg="robot_state_publisher" type="robot_state_publisher" name="global_rsp"/></launch>'
)
_MOVE_BASE = '<node pkg="move_base" type="move_base" name="move_base"/>'


def _remaps(node):
    return {(r.get("from"), r.get("to")) for r in node.findall("remap")}


@settings(max_examples=30, deadline=None)
@given(ns=IDENT)
def test_tf_remaps_for_namespaced_nav2(ns):
    result = convert_launch_xml(_TF_LAUNCH.format(ns=ns, nav=_MOVE_BASE), source_path="pkg/r.launch", package_name="pkg")
    root = ET.fromstring(result.content)
    group = root.find("group")
    wanted = {("/tf", "tf"), ("/tf_static", "tf_static")}
    for node in group.findall("node"):
        if node.get("pkg") in {"robot_state_publisher", "nav2_amcl", "tf2_ros"}:
            assert _remaps(node) == wanted
        elif node.get("pkg") == "other":
            assert _remaps(node) == set()
    assert _remaps(root.find("node")) == set()  # outside the pushed namespace


def test_no_tf_remaps_without_nav2():
    result = convert_launch_xml(_TF_LAUNCH.format(ns="r1", nav=""), source_path="pkg/r.launch", package_name="pkg")
    assert all(not node.findall("remap") for node in ET.fromstring(result.content).iter("node"))


def test_tf_remaps_from_package_context_when_nav2_is_in_another_file():
    context = LaunchContext(namespaced_nav2=True)
    result = convert_launch_xml(
        _TF_LAUNCH.format(ns="r1", nav=""), source_path="pkg/r.launch", package_name="pkg", context=context,
    )
    rsp = ET.fromstring(result.content).find("group").find("node")
    assert _remaps(rsp) == {("/tf", "tf"), ("/tf_static", "tf_static")}


def _clock_bridges(bridge_files):
    source = '<launch><include file="$(find gazebo_ros)/launch/empty_world.launch"/></launch>'
    context = LaunchContext(bridge_files=bridge_files)
    result = convert_launch_xml(source, source_path="pkg/sim.launch", package_name="pkg", context=context)
    root = ET.fromstring(result.content)
    assert root.find("include").get("file").endswith("gz_sim.launch.py")
    return [(n.get("pkg"), n.get("args")) for n in root.findall("node") if n.get("exec") == "parameter_bridge"]


def test_empty_world_adds_the_clock_bridge_when_robot_bridges_are_relative():
    assert _clock_bridges({"bot.urdf.xacro": "pkg/config/bot_bridge.yaml"}) == [
        ("ros_gz_bridge", "/clock@rosgraph_msgs/msg/Clock[gz.msgs.Clock")
    ]


def test_empty_world_leaves_clock_to_non_relative_robot_bridges():
    assert _clock_bridges({"bot.urdf": "pkg/config/bot_bridge.yaml"}) == []

def _nav2_entries(**extra):
    base = {
        ("local_costmap", "robot_base_frame"): "r/base_footprint",
        ("local_costmap", "global_frame"): "r/odom",
        ("local_costmap", "plugins"): [{"name": "obstacle_layer", "type": "costmap_2d::ObstacleLayer"}],
        ("local_costmap", "obstacle_layer", "observation_sources"): "laser",
        ("local_costmap", "obstacle_layer", "laser", "topic"): "scan",
        ("DWAPlannerROS", "max_vel_x"): 0.5, ("DWAPlannerROS", "max_vel_theta"): 1.5,
        ("DWAPlannerROS", "acc_lim_x"): 2.0, ("DWAPlannerROS", "acc_lim_theta"): 3.0,
    }
    base.update(extra)
    return [(path, value, "p.yaml") for path, value in base.items()]


def test_nav2_params_velocity_smoother_collision_monitor_and_docking_server():
    tree = build_nav2_params(_nav2_entries()).tree
    smoother = tree["velocity_smoother"]["ros__parameters"]
    assert smoother["max_velocity"] == [0.5, 0.0, 1.5]
    assert smoother["min_velocity"] == [-0.5, 0.0, -1.5]
    assert smoother["max_accel"] == [2.0, 0.0, 3.0] and smoother["max_decel"] == [-2.0, 0.0, -3.0]
    assert smoother["odom_topic"] == "odom" and smoother["feedback"] == "OPEN_LOOP"
    monitor = tree["collision_monitor"]["ros__parameters"]
    assert (monitor["base_frame_id"], monitor["odom_frame_id"]) == ("r/base_footprint", "r/odom")
    assert (monitor["cmd_vel_in_topic"], monitor["cmd_vel_out_topic"]) == ("cmd_vel_smoothed", "cmd_vel")
    assert monitor["polygons"] == ["FootprintApproach"]
    assert monitor["FootprintApproach"]["footprint_topic"] == "local_costmap/published_footprint"
    assert monitor["FootprintApproach"]["enabled"] is False
    assert monitor["observation_sources"] == ["scan"] and monitor["scan"]["topic"] == "scan"
    docking = tree["docking_server"]["ros__parameters"]
    assert (docking["base_frame"], docking["fixed_frame"]) == ("r/base_footprint", "r/odom")
    assert docking["dock_plugins"] == ["simple_charging_dock"]
    assert docking["simple_charging_dock"]["plugin"] == "opennav_docking::SimpleChargingDock"


def test_collision_monitor_falls_back_to_scan_without_an_obstacle_layer_topic():
    entries = [(path, value, "p.yaml") for path, value, _ in _nav2_entries()
               if path[1:2] != ("obstacle_layer",)]
    monitor = build_nav2_params(entries).tree["collision_monitor"]["ros__parameters"]
    assert monitor["observation_sources"] == ["scan"]
    assert monitor["scan"] == {"type": "scan", "topic": "scan"}


@settings(max_examples=50, deadline=None)
@given(vx=st.floats(0.1, 2.0), vth=st.floats(0.1, 3.0), ax=st.floats(0.1, 5.0), ath=st.floats(0.1, 5.0))
def test_property_velocity_smoother_min_is_negative_max(vx, vth, ax, ath):
    tree = build_nav2_params([
        (("DWAPlannerROS", "max_vel_x"), vx, "p"), (("DWAPlannerROS", "max_vel_theta"), vth, "p"),
        (("DWAPlannerROS", "acc_lim_x"), ax, "p"), (("DWAPlannerROS", "acc_lim_theta"), ath, "p"),
        (("local_costmap", "robot_base_frame"), "base", "p"),
    ]).tree
    smoother = tree["velocity_smoother"]["ros__parameters"]
    assert smoother["min_velocity"][0] == -smoother["max_velocity"][0]
    assert smoother["min_velocity"][2] == -smoother["max_velocity"][2]
    assert smoother["max_decel"][0] == -smoother["max_accel"][0]
