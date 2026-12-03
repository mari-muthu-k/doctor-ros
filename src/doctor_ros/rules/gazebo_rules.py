"""Gazebo Classic to Gazebo Harmonic conversion for URDF, xacro and SDF files.

Edits are made on the text of the file so that xacro macros, properties, comments
and the xacro namespace survive. The file is parsed first, and a file that does
not parse is left unchanged with an error that names it (nothing is written).

Harmonic names used here (gz-sim 8, sdformat 14, ros_gz jazzy):

* ``gz-sim-diff-drive-system`` / ``gz::sim::systems::DiffDrive``
* ``gz-sim-joint-state-publisher-system`` / ``gz::sim::systems::JointStatePublisher``
* ``gz-sim-{physics,user-commands,scene-broadcaster,sensors,contact,imu}-system``
* sensor type ``gpu_lidar`` with a ``<lidar>`` block
* in a URDF ``<gazebo reference>`` a colour is a ``<visual><material>`` blob with
  ``<ambient>`` and ``<diffuse>`` (a bare ``<material>`` child is read as a script name)
* ros_gz_bridge YAML entries: ``ros_topic_name``, ``gz_topic_name``, ``ros_type_name``,
  ``gz_type_name``, ``direction``
"""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from importlib.resources import files
from pathlib import PurePosixPath
from typing import Iterable

import yaml

from doctor_ros.domain.models import MigrationChange, TodoMarker

from .engine import RuleSpec, StructuredRuleResult

GAZEBO_RULE_ID = "gazebo.harmonic"
BRIDGE_RULE_ID = "gazebo.bridge_yaml"
# xacro arg of a converted description: the Gazebo topic prefix (the robot namespace) of its plugins.
GZ_TOPIC_PREFIX_ARG = "gz_topic_prefix"
TODO_TEXT = "TODO(doctor-ros)"
SDF_VERSION = "1.10"
FUEL_MODEL_BASE = "https://fuel.gazebosim.org/1.0/OpenRobotics/models"

# Fuel publishes these two stock models under other names than the Classic model directories.
_FUEL_NAMES = {"sun": "Sun", "ground_plane": "Ground%20Plane"}

# Classic gazebo.material colours as (ambient, diffuse) RGBA.
_COLORS: dict[str, tuple[str, str]] = {
    "Black": ("0 0 0 1", "0 0 0 1"),
    "FlatBlack": ("0.1 0.1 0.1 1", "0.1 0.1 0.1 1"),
    "White": ("1 1 1 1", "1 1 1 1"),
    "Grey": ("0.3 0.3 0.3 1", "0.7 0.7 0.7 1"),
    "Gray": ("0.3 0.3 0.3 1", "0.7 0.7 0.7 1"),
    "DarkGrey": ("0.175 0.175 0.175 1", "0.175 0.175 0.175 1"),
    "DarkGray": ("0.175 0.175 0.175 1", "0.175 0.175 0.175 1"),
    "LightGrey": ("0.7 0.7 0.7 1", "0.7 0.7 0.7 1"),
    "Red": ("1 0 0 1", "1 0 0 1"),
    "RedBright": ("0.87 0.26 0.07 1", "0.87 0.26 0.07 1"),
    "Green": ("0 1 0 1", "0 1 0 1"),
    "Blue": ("0 0 1 1", "0 0 1 1"),
    "SkyBlue": ("0.13 0.44 0.7 1", "0.13 0.44 0.7 1"),
    "Yellow": ("1 1 0 1", "1 1 0 1"),
    "ZincYellow": ("0.92 0.78 0.12 1", "0.92 0.78 0.12 1"),
    "Orange": ("1 0.5088 0.0468 1", "1 0.5088 0.0468 1"),
    "Purple": ("1 0 1 1", "1 0 1 1"),
    "Turquoise": ("0 0.8 0.8 1", "0 0.8 0.8 1"),
    "Indigo": ("0.33 0 0.5 1", "0.33 0 0.5 1"),
    "Gold": ("1 0.84 0 1", "1 0.84 0 1"),
    "Pink": ("1 0.08 0.58 1", "1 0.08 0.58 1"),
    "Wood": ("0.48 0.31 0.18 1", "0.48 0.31 0.18 1"),
    "WoodFloor": ("0.48 0.31 0.18 1", "0.48 0.31 0.18 1"),
    "Bricks": ("0.55 0.2 0.15 1", "0.55 0.2 0.15 1"),
}
_COLOR_TABLE_PROPERTY = "doctor_ros_gz_colors"

_DIFF_DRIVE_FILES = {"libgazebo_ros_diff_drive"}
_LASER_FILES = {"libgazebo_ros_laser", "libgazebo_ros_gpu_laser", "libgazebo_ros_ray_sensor", "libgazebo_ros_block_laser"}
_WORLD_SYSTEM_FILES = {
    "libgazebo_ros_init", "libgazebo_ros_factory", "libgazebo_ros_state", "libgazebo_ros_api_plugin",
    "libgazebo_ros_properties", "libgazebo_ros_force_system", "libgazebo_ros_utils",
}

_PLUGIN_RE = re.compile(r"<plugin\b(?P<attrs>[^>]*?)(?:/>|>(?P<body>.*?)</plugin>)", re.S)
_SENSOR_RE = re.compile(r"<sensor\b(?P<attrs>[^>]*)>(?P<body>.*?)</sensor>", re.S)
_MATERIAL_RE = re.compile(r"<material>\s*Gazebo/(?P<name>[^<\s]+)\s*</material>")
_SIMPLE_CHILD_RE = re.compile(r"<(?P<tag>[A-Za-z_][\w.\-]*)>(?P<text>[^<]*)</(?P=tag)>")
_URI_RE = re.compile(r"(?P<open><uri>\s*)(?P<uri>model://[^<]*?)(?P<close>\s*</uri>)")

_HARMONIC_WORLD_SYSTEMS = (
    ("gz-sim-physics-system", "gz::sim::systems::Physics", ""),
    ("gz-sim-user-commands-system", "gz::sim::systems::UserCommands", ""),
    ("gz-sim-scene-broadcaster-system", "gz::sim::systems::SceneBroadcaster", ""),
    ("gz-sim-sensors-system", "gz::sim::systems::Sensors", "<render_engine>ogre2</render_engine>"),
)


# --- pure helpers ---------------------------------------------------------------------------

def rewrite_model_uri(uri: str, provided_models: Iterable[str]) -> str:
    """Keep a ``model://`` URI that something provides, else point it at Gazebo Fuel.

    ``provided_models`` holds the model names a Fleet package or Vendored_Package installs.
    Those resolve through ``GZ_SIM_RESOURCE_PATH``. Any other Classic model URI becomes
    ``https://fuel.gazebosim.org/1.0/OpenRobotics/models/<name>``. A path below the model
    directory follows Fuel's ``tip/files`` layout. A URI that is not ``model://`` is returned as is.
    The Classic stock models ``sun`` and ``ground_plane`` are published on Fuel as ``Sun`` and
    ``Ground Plane``.
    """
    prefix = "model://"
    if not uri.startswith(prefix):
        return uri
    name, _, rest = uri[len(prefix):].partition("/")
    if not name or name in set(provided_models):
        return uri
    base = f"{FUEL_MODEL_BASE}/{_FUEL_NAMES.get(name, name)}"
    return f"{base}/tip/files/{rest}" if rest else base


def bridge_entries(robot: str, *, cmd_vel: str = "cmd_vel", odom: str = "odom", scan: str = "scan", relative: bool = False) -> list[dict[str, str]]:
    """The five ros_gz_bridge entries of one robot (cmd_vel, odom, tf, scan, clock).

    ``robot`` is the Gazebo model name. With ``relative=False`` the Gazebo side topics are
    ``/model/<robot>/...``, which fits a description spawned once under that name.

    With ``relative=True`` (xacro descriptions) the Gazebo side topics are relative. The bridge
    runs with ``expand_gz_topic_names: true`` in the namespace of the spawned robot, so they
    resolve to ``/<namespace>/cmd_vel`` and so on, and the xacro plugin topics are
    ``$(arg gz_topic_prefix)/cmd_vel`` with the launch file passing ``gz_topic_prefix:=/<namespace>``.
    One YAML then serves every robot spawned from the same xacro under a different name.
    """
    def gz(topic: str) -> str:
        return topic.strip("/") if relative else f"/model/{robot}/{topic.strip('/')}"

    entries = [
        {"ros_topic_name": cmd_vel, "gz_topic_name": gz(cmd_vel), "ros_type_name": "geometry_msgs/msg/Twist",
         "gz_type_name": "gz.msgs.Twist", "direction": "ROS_TO_GZ"},
        {"ros_topic_name": odom, "gz_topic_name": gz(odom), "ros_type_name": "nav_msgs/msg/Odometry",
         "gz_type_name": "gz.msgs.Odometry", "direction": "GZ_TO_ROS"},
        {"ros_topic_name": "tf" if relative else "/tf", "gz_topic_name": gz("tf"), "ros_type_name": "tf2_msgs/msg/TFMessage",
         "gz_type_name": "gz.msgs.Pose_V", "direction": "GZ_TO_ROS"},
        {"ros_topic_name": scan, "gz_topic_name": gz(scan), "ros_type_name": "sensor_msgs/msg/LaserScan",
         "gz_type_name": "gz.msgs.LaserScan", "direction": "GZ_TO_ROS"},
    ]
    if not relative:
        # Relative (multi-robot) bridges leave /clock to one separate bridge: several
        # publishers can make sim time jump backwards, which clears the TF buffers.
        entries.append(
            {"ros_topic_name": "/clock", "gz_topic_name": "/clock", "ros_type_name": "rosgraph_msgs/msg/Clock",
             "gz_type_name": "gz.msgs.Clock", "direction": "GZ_TO_ROS"},
        )
    return entries


def bridge_yaml_text(robot: str, entries: list[dict[str, str]]) -> str:
    header = (
        f"# ros_gz_bridge configuration of {robot}, generated by doctor-ros.\n"
        "# Pass it to ros_gz_bridge parameter_bridge as the config_file parameter.\n"
    )
    if any(not entry["gz_topic_name"].startswith("/") for entry in entries):
        header += (
            "# Relative gz topics: run the bridge in the robot's namespace with expand_gz_topic_names:=true,\n"
            "# so one file serves every robot spawned from this description.\n"
        )
    else:
        header += "# YAML has no substitutions, so the topic names carry the robot name literally.\n"
    return header + yaml.safe_dump(entries, sort_keys=False, default_flow_style=False)


def vendored_world_models(package: str = "aws_robomaker_hospital_world") -> frozenset[str]:
    """Fuel models that a vendored world overlay installs (the CMake ``FUEL_MODELS`` list)."""
    try:
        text = files("doctor_ros").joinpath("data", "overlays", package, "CMakeLists.txt").read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    match = re.search(r"set\(\s*FUEL_MODELS\s+(?P<names>[^)]*)\)", text)
    if not match:
        return frozenset()
    return frozenset(re.sub(r"#[^\n]*", "", match.group("names")).split())


def _plugin_stem(filename: str) -> str:
    base = posixpath.basename(filename)
    return base[:-3] if base.endswith(".so") else base


def _children(body: str | None) -> dict[str, str]:
    """Simple ``<tag>text</tag>`` children of a plugin body (first occurrence wins)."""
    result: dict[str, str] = {}
    for match in _SIMPLE_CHILD_RE.finditer(body or ""):
        result.setdefault(match.group("tag"), match.group("text").strip())
    return result


def _filename(attrs: str) -> str:
    match = re.search(r'\bfilename\s*=\s*"([^"]*)"', attrs)
    return match.group(1) if match else ""


def _indent_of(text: str, position: int) -> str:
    line_start = text.rfind("\n", 0, position) + 1
    return re.match(r"[ \t]*", text[line_start:position]).group(0)


def _half(expression: str) -> str | None:
    """Radius from a wheel diameter written as a number or as one ``${...}`` expression."""
    expression = expression.strip()
    try:
        return f"{float(expression) / 2:g}"
    except ValueError:
        pass
    match = re.fullmatch(r"\$\{(?P<inner>[^{}]+)\}", expression)
    return f"${{({match.group('inner')})/2}}" if match else None


def _safe_name(value: str | None, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", value or "")
    return fallback if not value or "$" in value or not cleaned.strip("_") else cleaned


def _stem(path: str) -> str:
    name = PurePosixPath(path).name
    for suffix in (".urdf.xacro", ".xacro", ".urdf", ".sdf", ".world"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return PurePosixPath(path).stem


@dataclass(frozen=True)
class BridgePlan:
    robot: str
    path: str


def _has_classic_drive_or_laser(source: str) -> bool:
    return any(
        _plugin_stem(_filename(m.group("attrs"))) in _DIFF_DRIVE_FILES | _LASER_FILES
        for m in _PLUGIN_RE.finditer(source)
    )


def bridge_plan(source_path: str, source: str, package_root: str | None = None) -> BridgePlan | None:
    """Robot name and bridge YAML path for a URDF/xacro with Classic drive or laser plugins, else None.

    The YAML sits in ``config/`` of the package that holds the description (the parent of its
    ``urdf`` directory when no package root is given).
    """
    if not source_path.endswith((".urdf", ".xacro")) or not _has_classic_drive_or_laser(source):
        return None
    try:
        root = ET.fromstring(source)
    except (ET.ParseError, ValueError):
        return None
    robot = _safe_name(root.get("name"), _stem(source_path))
    base = package_root if package_root is not None else posixpath.dirname(posixpath.dirname(source_path))
    return BridgePlan(robot, posixpath.normpath(posixpath.join(base or ".", "config", f"{robot}_bridge.yaml")))


def _unchanged(source_path: str, source: str, reason: str) -> StructuredRuleResult:
    return StructuredRuleResult(GAZEBO_RULE_ID, source_path, source_path, source, "unchanged", reason)


def _parse_failure(source_path: str, source: str, exc: Exception) -> StructuredRuleResult:
    return StructuredRuleResult(
        GAZEBO_RULE_ID, source_path, source_path, source, "todo",
        f"{source_path} cannot be parsed ({exc}); the file was left unchanged and no output was written",
    )


# --- sensors and plugins shared by URDF/xacro and SDF models --------------------------------

class _Converter:
    def __init__(self, source_path: str, source: str, model_name: str):
        self.source_path = source_path
        # Comments are set aside so that prose that mentions Classic names is neither converted nor flagged.
        self.comments: list[str] = []

        def hide(match: re.Match[str]) -> str:
            self.comments.append(match.group(0))
            return f"\0C{len(self.comments) - 1}\0"

        self.text = re.sub(r"<!--.*?-->", hide, source, flags=re.S)
        self.model = model_name
        # Gazebo topic prefix of the plugins; a xacro uses the gz_topic_prefix arg instead.
        self.topic_prefix = f"/model/{model_name}"
        self.todos: list[str] = []
        self.drive: dict[str, str] | None = None
        self.laser: dict[str, str] | None = None
        self.changed = False
        self.needs_color_table = False

    def preceded_by(self, text: str, position: int, comment: str) -> bool:
        """Whether the comment ``comment`` is the last thing before ``position`` (so a TODO is not added twice)."""
        match = re.search(r"\0C(\d+)\0$", text[:position].rstrip())
        return match is not None and self.comments[int(match.group(1))] == comment

    def final_text(self) -> str:
        return re.sub(r"\0C(\d+)\0", lambda m: self.comments[int(m.group(1))], self.text)

    def convert_sensors(self) -> None:
        def replace(match: re.Match[str]) -> str:
            attrs, body = match.group("attrs"), match.group("body")
            if not re.search(r'\btype\s*=\s*"(?:ray|gpu_ray)"', attrs):
                return match.group(0)
            laser = next(
                (p for p in _PLUGIN_RE.finditer(body) if _plugin_stem(_filename(p.group("attrs"))) in _LASER_FILES),
                None,
            )
            if laser is None:
                return match.group(0)
            config = _children(laser.group("body"))
            before = body[: laser.start()].rstrip(" \t")
            after = body[laser.end():]
            if before.endswith("\n") and after.startswith("\n"):
                after = after[1:]
            body = re.sub(r"<(/?)ray>", r"<\1lidar>", before + after)
            attrs = re.sub(r'(\btype\s*=\s*")(?:ray|gpu_ray)(")', r"\1gpu_lidar\2", attrs)
            topic = config.get("topicName", "scan")
            if self.laser is None:
                self.laser = {"topic": topic}
            indent_match = re.search(r"\n([ \t]*)<", body)
            indent = indent_match.group(1) if indent_match else ""
            extras = [f"<topic>{self.topic_prefix}/{topic.strip('/')}</topic>"]
            if config.get("frameName"):
                extras.append(f"<gz_frame_id>{config['frameName']}</gz_frame_id>")
            if "<always_on>" not in body:
                extras.append("<always_on>1</always_on>")
            if "<visualize>" not in body:
                extras.append("<visualize>false</visualize>")
            self.changed = True
            lead = "".join(f"\n{indent}{line}" for line in extras)
            return f"<sensor{attrs}>{lead}{body}</sensor>"

        self.text = _SENSOR_RE.sub(replace, self.text)

    def diff_drive_xml(self, config: dict[str, str], indent: str) -> str:
        cmd = config.get("commandTopic", "cmd_vel")
        odom = config.get("odometryTopic", "odom")
        if self.drive is None:
            self.drive = {"cmd_vel": cmd, "odom": odom}
        lines: list[str] = []

        def add(tag: str, value: str | None) -> None:
            if value:
                lines.append(f"<{tag}>{value}</{tag}>")

        add("left_joint", config.get("leftJoint"))
        add("right_joint", config.get("rightJoint"))
        add("wheel_separation", config.get("wheelSeparation"))
        if config.get("wheelDiameter"):
            radius = _half(config["wheelDiameter"])
            if radius is None:
                self.todos.append(
                    f"wheelDiameter {config['wheelDiameter']} is neither a number nor one ${{...}} expression; "
                    "set wheel_radius of the DiffDrive plugin by hand"
                )
            else:
                add("wheel_radius", radius)
        add("odom_publish_frequency", config.get("updateRate"))
        lines.append(f"<topic>{self.topic_prefix}/{cmd.strip('/')}</topic>")
        world_odometry = config.get("odometrySource", "").strip().lower() == "world"
        robot_odom = f"{self.topic_prefix}/{odom.strip('/')}"
        robot_tf = f"{self.topic_prefix}/tf"
        if world_odometry:
            # DiffDrive odometry starts at zero at the spawn pose; the ROS 1 plugin reported
            # world-frame odometry. Keep DiffDrive's own odometry on unused topics.
            lines.append(f"<odom_topic>{self.topic_prefix}/wheel_odom</odom_topic>")
            lines.append(f"<tf_topic>{self.topic_prefix}/wheel_tf</tf_topic>")
        else:
            lines.append(f"<odom_topic>{robot_odom}</odom_topic>")
            lines.append(f"<tf_topic>{robot_tf}</tf_topic>")
        add("frame_id", config.get("odometryFrame"))
        add("child_frame_id", config.get("robotBaseFrame"))
        inner = "".join(f"\n{indent}  {line}" for line in lines)
        xml = f'<plugin filename="gz-sim-diff-drive-system" name="gz::sim::systems::DiffDrive">{inner}\n{indent}</plugin>'
        if world_odometry:
            publisher = [
                "<dimensions>2</dimensions>",
                *(f"<{tag}>{value}</{tag}>" for tag, value in (
                    ("odom_frame", config.get("odometryFrame")),
                    ("robot_base_frame", config.get("robotBaseFrame")),
                ) if value),
                f"<odom_topic>{robot_odom}</odom_topic>",
                f"<tf_topic>{robot_tf}</tf_topic>",
            ]
            inner = "".join(f"\n{indent}  {line}" for line in publisher)
            xml += (
                f'\n{indent}<plugin filename="gz-sim-odometry-publisher-system" '
                f'name="gz::sim::systems::OdometryPublisher">{inner}\n{indent}</plugin>'
            )
        if config.get("publishWheelJointState", "").lower() == "true":
            xml += (
                f'\n{indent}<plugin filename="gz-sim-joint-state-publisher-system" '
                f'name="gz::sim::systems::JointStatePublisher"/>'
            )
        return xml

    def convert_plugins(self) -> None:
        def replace(match: re.Match[str]) -> str:
            filename = _filename(match.group("attrs"))
            stem = _plugin_stem(filename)
            indent = _indent_of(match.string, match.start())
            if stem in _DIFF_DRIVE_FILES:
                self.changed = True
                return self.diff_drive_xml(_children(match.group("body")), indent)
            if stem.startswith("libgazebo_"):
                reason = (
                    f"{filename} has no Gazebo Harmonic equivalent in doctor-ros; "
                    "port it to a gz-sim system or a ros_gz bridge by hand"
                )
                comment = f"<!-- {TODO_TEXT}: {reason} -->"
                if self.preceded_by(match.string, match.start(), comment):
                    return match.group(0)
                self.todos.append(reason)
                self.changed = True
                return f"{comment}\n{indent}{match.group(0)}"
            return match.group(0)

        self.text = _PLUGIN_RE.sub(replace, self.text)

    def convert_materials(self, xacro_prefix: str | None) -> None:
        def replace(match: re.Match[str]) -> str:
            name = match.group("name")
            dynamic = re.fullmatch(r"\$\{(?P<expr>[^{}]+)\}", name)
            if name in _COLORS:
                ambient, diffuse = _COLORS[name]
            elif dynamic and xacro_prefix is not None:
                self.needs_color_table = True
                table = f"{_COLOR_TABLE_PROPERTY}[{dynamic.group('expr')}]"
                ambient, diffuse = f"${{{table}[0]}}", f"${{{table}[1]}}"
            elif "$" in name:
                self.todos.append(
                    f"material Gazebo/{name} is built from an expression that doctor-ros cannot map to ambient and diffuse colours"
                )
                return match.group(0)
            else:
                ambient, diffuse = _COLORS["Grey"]
                self.todos.append(f"Gazebo/{name} is not a known Gazebo Classic colour; ambient and diffuse were set to grey")
            self.changed = True
            return f"<visual><material><ambient>{ambient}</ambient><diffuse>{diffuse}</diffuse></material></visual>"

        self.text = _MATERIAL_RE.sub(replace, self.text)

    def add_topic_prefix_arg(self, xacro_prefix: str) -> None:
        if re.search(rf'<{xacro_prefix}:arg\s+name="{GZ_TOPIC_PREFIX_ARG}"', self.text):
            return
        match = re.search(r"<robot\b[^>]*>", self.text)
        assert match is not None
        first = re.search(r"\n([ \t]+)<", self.text[match.end():])
        indent = first.group(1) if first else "  "
        block = (
            f"\n{indent}<!-- Gazebo topic prefix of the drive and lidar plugins: the robot namespace, for example /linen_bot -->"
            f'\n{indent}<{xacro_prefix}:arg name="{GZ_TOPIC_PREFIX_ARG}" default=""/>'
        )
        self.text = self.text[: match.end()] + block + self.text[match.end():]

    def add_color_table(self, xacro_prefix: str) -> None:
        pairs = ", ".join(f"{name}=('{a}', '{d}')" for name, (a, d) in _COLORS.items())
        match = re.search(r"<robot\b[^>]*>", self.text)
        assert match is not None
        first = re.search(r"\n([ \t]+)<", self.text[match.end():])
        indent = first.group(1) if first else "  "
        block = (
            f"\n{indent}<!-- Gazebo Classic colour names as (ambient, diffuse), used by the Harmonic materials below -->"
            f'\n{indent}<{xacro_prefix}:property name="{_COLOR_TABLE_PROPERTY}" value="${{dict({pairs})}}"/>'
        )
        self.text = self.text[: match.end()] + block + self.text[match.end():]


def _bump_sdf_version(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        try:
            current = tuple(int(part) for part in match.group("version").split("."))
        except ValueError:
            return match.group(0)
        return match.group(0) if current >= (1, 10) else f'{match.group("head")}{SDF_VERSION}{match.group("tail")}'

    return re.sub(r'(?P<head><sdf\b[^>]*?\bversion\s*=\s*")(?P<version>[^"]*)(?P<tail>")', replace, text, count=1)


def _markers(converter: _Converter) -> tuple[TodoMarker, ...]:
    return tuple(TodoMarker(GAZEBO_RULE_ID, converter.source_path, reason) for reason in converter.todos)


# --- URDF / xacro ---------------------------------------------------------------------------

def _convert_robot(source_path: str, source: str, root: ET.Element, package_root: str | None) -> StructuredRuleResult:
    if root.tag != "robot":
        return _unchanged(source_path, source, "root element is not <robot>, so there is nothing to convert")
    converter = _Converter(source_path, source, _safe_name(root.get("name"), _stem(source_path)))
    prefix_match = re.search(r'xmlns:(\w+)\s*=\s*"https?://(?:www\.)?ros\.org/wiki/xacro"', source)
    xacro_prefix = prefix_match.group(1) if prefix_match else None
    if xacro_prefix is not None:
        # One xacro can be spawned several times under different names; the launch file passes
        # gz_topic_prefix:=/<robot namespace> so each robot gets its own Gazebo topics.
        converter.topic_prefix = f"$(arg {GZ_TOPIC_PREFIX_ARG})"
    converter.convert_sensors()
    converter.convert_plugins()
    converter.convert_materials(xacro_prefix)
    if converter.needs_color_table and xacro_prefix is not None:
        converter.add_color_table(xacro_prefix)
    if xacro_prefix is not None and (converter.drive or converter.laser):
        converter.add_topic_prefix_arg(xacro_prefix)
    if not converter.changed:
        return _unchanged(source_path, source, "no Gazebo Classic diff drive, laser or Gazebo/<Color> material found")

    extra_files: tuple[tuple[str, str], ...] = ()
    extra_changes: tuple[MigrationChange, ...] = ()
    converter.text = converter.final_text()
    plan = bridge_plan(source_path, source, package_root) if (converter.drive or converter.laser) else None
    if plan is not None:
        drive, laser = converter.drive or {}, converter.laser or {}
        entries = bridge_entries(
            converter.model,
            cmd_vel=drive.get("cmd_vel", "cmd_vel"),
            odom=drive.get("odom", "odom"),
            scan=laser.get("topic", "scan"),
            relative=xacro_prefix is not None,
        )
        extra_files = ((plan.path, bridge_yaml_text(converter.model, entries)),)
        extra_changes = (MigrationChange(BRIDGE_RULE_ID, source_path, plan.path, "changed", None, None),)
    return StructuredRuleResult(
        GAZEBO_RULE_ID, source_path, source_path, converter.text, "changed",
        extra_changes=extra_changes, extra_todos=_markers(converter), extra_files=extra_files,
    )


# --- SDF ------------------------------------------------------------------------------------

def _convert_sdf_model(source_path: str, source: str, root: ET.Element) -> StructuredRuleResult:
    model = root.find("model")
    converter = _Converter(source_path, source, _safe_name(model.get("name") if model is not None else None, _stem(source_path)))
    converter.convert_sensors()
    converter.convert_plugins()
    if not converter.changed:
        return _unchanged(source_path, source, "no Gazebo Classic plugin found in this SDF model")
    converter.text = _bump_sdf_version(converter.text)
    converter.text = converter.final_text()
    return StructuredRuleResult(
        GAZEBO_RULE_ID, source_path, source_path, converter.text, "changed", extra_todos=_markers(converter),
    )


_RESERVED_WORLD_NAME = "world"
_WORLD_NAME_RE = re.compile(r"""(<world\b[^>]*?\bname\s*=\s*)(["'])world\2""")


def renamed_world(source_path: str, source: str) -> str | None:
    """The new name for a world file whose ``<world name="world">`` gz-sim 8 rejects as reserved.

    The name is the world file stem (``world_sim`` when the stem is ``world`` itself). Returns
    ``None`` when the world has another name or the file is not a world.
    """
    if not _WORLD_NAME_RE.search(source):
        return None
    name = _safe_name(_stem(source_path), "world_sim")
    return "world_sim" if name == _RESERVED_WORLD_NAME else name


def _convert_world(source_path: str, source: str, provided: frozenset[str]) -> StructuredRuleResult:
    converter = _Converter(source_path, source, _stem(source_path))
    text = converter.text
    new_world = renamed_world(source_path, source)
    if new_world is not None:
        text = _WORLD_NAME_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}{new_world}{match.group(2)}", text, count=1)

    def drop_or_flag(match: re.Match[str]) -> str:
        filename = _filename(match.group("attrs"))
        stem = _plugin_stem(filename)
        if stem in _WORLD_SYSTEM_FILES:
            return "\0DROP\0"
        if stem.startswith("libgazebo_"):
            reason = (
                f"{filename} has no Gazebo Harmonic equivalent in doctor-ros; "
                "port it to a gz-sim system or a ros_gz bridge by hand"
            )
            comment = f"<!-- {TODO_TEXT}: {reason} -->"
            if converter.preceded_by(match.string, match.start(), comment):
                return match.group(0)
            converter.todos.append(reason)
            return f"{comment}\n{_indent_of(match.string, match.start())}{match.group(0)}"
        return match.group(0)

    text = _PLUGIN_RE.sub(drop_or_flag, text)
    text = re.sub(r"[ \t]*\0DROP\0[ \t]*\n?", "", text).replace("\0DROP\0", "")

    def rewrite(match: re.Match[str]) -> str:
        uri = match.group("uri")
        name = uri[len("model://"):].split("/", 1)[0]
        keep = provided | ({name} if name.startswith("aws_robomaker_") else set())
        return f"{match.group('open')}{rewrite_model_uri(uri, keep)}{match.group('close')}"

    text = _URI_RE.sub(rewrite, text)
    text = _bump_sdf_version(text)

    world_open = re.search(r"<world\b[^>]*>", text)
    assert world_open is not None
    first_child = re.search(r"\n([ \t]+)<", text[world_open.end():])
    indent = first_child.group(1) if first_child else "    "
    wanted = list(_HARMONIC_WORLD_SYSTEMS)
    if re.search(r'<sensor\b[^>]*type\s*=\s*"imu"|<imu>', text):
        wanted.append(("gz-sim-imu-system", "gz::sim::systems::Imu", ""))
    if re.search(r'<sensor\b[^>]*type\s*=\s*"contact"|<contact>', text):
        wanted.append(("gz-sim-contact-system", "gz::sim::systems::Contact", ""))
    lines = []
    for filename, name, inner in wanted:
        if f'filename="{filename}"' in text:
            continue
        if inner:
            lines.append(f'<plugin filename="{filename}" name="{name}">\n{indent}  {inner}\n{indent}</plugin>')
        else:
            lines.append(f'<plugin filename="{filename}" name="{name}"/>')
    if lines:
        block = "".join(f"\n{indent}{line}" for line in lines)
        text = text[: world_open.end()] + block + text[world_open.end():]
    converter.text = text
    text = converter.final_text()
    if text == source:
        return _unchanged(source_path, source, "world already uses Gazebo Harmonic systems and Fuel or provided model URIs")
    return StructuredRuleResult(
        GAZEBO_RULE_ID, source_path, source_path, text, "changed", extra_todos=_markers(converter),
    )


# --- entry point ----------------------------------------------------------------------------

def convert_gazebo(
    source_path: str,
    source: str,
    package_name: str | None = None,
    context: object | None = None,
) -> StructuredRuleResult:
    """Convert one URDF, xacro, SDF model or world file.

    ``context`` is the fleet knowledge shared with the launch converter (``LaunchContext``):
    ``package_roots`` places the bridge YAML and ``provided_models`` lists the models that
    resolve through ``GZ_SIM_RESOURCE_PATH``.
    """
    try:
        root = ET.fromstring(source)
    except (ET.ParseError, ValueError) as exc:
        return _parse_failure(source_path, source, exc)
    package_root = None
    roots = getattr(context, "package_roots", None) or {}
    if package_name and package_name in roots:
        package_root = roots[package_name] or "."
    provided = frozenset(getattr(context, "provided_models", None) or ())
    if source_path.endswith((".urdf", ".xacro")):
        return _convert_robot(source_path, source, root, package_root)
    if root.tag != "sdf":
        return _unchanged(source_path, source, "root element is not <sdf>, so there is nothing to convert")
    if root.find("world") is not None:
        return _convert_world(source_path, source, provided)
    return _convert_sdf_model(source_path, source, root)


def _matches(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in {".urdf", ".xacro", ".sdf", ".world"}


@dataclass(frozen=True)
class GazeboHarmonicRule:
    spec = RuleSpec(
        GAZEBO_RULE_ID,
        "xml-text",
        "Convert Gazebo Classic URDF, xacro and SDF to Gazebo Harmonic",
        True,
        _matches,
        lambda path, source, package_name=None: convert_gazebo(path, source, package_name),
    )


__all__ = [
    "BRIDGE_RULE_ID", "GAZEBO_RULE_ID", "GZ_TOPIC_PREFIX_ARG", "BridgePlan", "GazeboHarmonicRule", "bridge_entries", "bridge_plan",
    "bridge_yaml_text", "convert_gazebo", "renamed_world", "rewrite_model_uri", "vendored_world_models",
]
