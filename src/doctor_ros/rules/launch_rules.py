"""Namespace-aware ROS 1 launch XML to ROS 2 launch XML conversion.

One ``<name>.launch`` becomes one ``<name>.launch.xml`` in the same package.
Syntax follows the ROS 2 XML launch format: ``$(var)``, ``$(find-pkg-share)``,
``$(eval "...")``, ``$(command "...")``, ``<set_parameter>``,
``<push-ros-namespace>`` and ``on_exit="shutdown"``.
"""

from __future__ import annotations

import posixpath
import re
import textwrap
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Callable, Mapping

import yaml

from doctor_ros.domain.models import MigrationChange, TodoMarker

from .engine import RuleSpec, StructuredRuleResult
from .gazebo_rules import GZ_TOPIC_PREFIX_ARG
from .nav2_params import build_nav2_params, flatten_yaml

LAUNCH_RULE_ID = "launch.ros2_xml"
NAV2_RULE_ID = "launch.nav2_params"
TODO_TEXT = "TODO(doctor-ros)"

# Constructs that only exist in converted (ROS 2) launch files. A file that has one is not converted again.
_ROS2_MARKERS = ("$(var ", "find-pkg-share", " exec=", "<push-ros-namespace", "<set_parameter", "<let ")
_ROS2_TAGS = frozenset({"push-ros-namespace", "set_parameter", "let", "set_env", "unset_env"})
_KNOWN_TAGS = frozenset({"launch", "arg", "group", "node", "remap", "param", "rosparam", "include", "env"}) | _ROS2_TAGS
_SUBSTITUTIONS_KEPT = frozenset({
    "optenv", "env", "dirname", "var", "find-pkg-share", "find-pkg-prefix", "command", "find-exec", "exec-in-package",
})
_SPAWN_VALUE_FLAGS = {"-model", "-file", "-param", "-x", "-y", "-z", "-R", "-P", "-Y", "-robot_namespace"}
_SPAWN_FLAG_ONLY = {"-sdf", "-urdf"}
_GAZEBO_ROS_ARGS = {"world_name", "paused", "use_sim_time", "gui", "headless", "debug", "verbose"}
_AMCL_RENAMES = {
    "odom_alpha1": "alpha1", "odom_alpha2": "alpha2", "odom_alpha3": "alpha3", "odom_alpha4": "alpha4",
    "odom_alpha5": "alpha5", "kld_err": "pf_err", "kld_z": "pf_z", "laser_z_hit": "z_hit",
    "laser_z_short": "z_short", "laser_z_max": "z_max", "laser_z_rand": "z_rand",
    "laser_sigma_hit": "sigma_hit", "laser_lambda_short": "lambda_short", "laser_max_beams": "max_beams",
    "initial_pose_x": "initial_pose.x", "initial_pose_y": "initial_pose.y", "initial_pose_a": "initial_pose.yaw",
}
_AMCL_SAME = frozenset({
    "odom_frame_id", "base_frame_id", "global_frame_id", "laser_max_range", "laser_min_range", "laser_model_type",
    "min_particles", "max_particles", "update_min_d", "update_min_a", "transform_tolerance", "resample_interval",
    "recovery_alpha_slow", "recovery_alpha_fast", "save_pose_rate", "tf_broadcast", "do_beamskip",
    "beam_skip_distance", "beam_skip_threshold", "beam_skip_error_threshold", "laser_likelihood_max_dist",
    "first_map_only",
})
_AMCL_MOTION_MODELS = {
    "diff": "nav2_amcl::DifferentialMotionModel",
    "diff-corrected": "nav2_amcl::DifferentialMotionModel",
    "omni": "nav2_amcl::OmniMotionModel",
    "omni-corrected": "nav2_amcl::OmniMotionModel",
}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _is_element(node: ET.Element) -> bool:
    return isinstance(node.tag, str)


def _collapse(value: str) -> str:
    """Join an attribute value that spans several lines into one line."""
    return re.sub(r"\s{2,}", " ", value).strip() if re.search(r"\s{2,}", value) else value


def _comment(text: str) -> ET.Element:
    text = text.replace("--", "-").replace("\n", " ")
    return ET.Comment(f" {TODO_TEXT}: {text} ")


def _serialize(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode", short_empty_elements=True) + "\n"


def _split_substitutions(value: str) -> list[tuple[bool, str]]:
    """Split into literal text and ``$(...)`` bodies, honouring nested parentheses."""
    parts: list[tuple[bool, str]] = []
    buffer: list[str] = []
    index, size = 0, len(value)
    while index < size:
        if value.startswith("$(", index):
            depth, end = 0, index + 1
            while end < size:
                if value[end] == "(":
                    depth += 1
                elif value[end] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                end += 1
            if end >= size:
                buffer.append(value[index:])
                break
            if buffer:
                parts.append((False, "".join(buffer)))
                buffer = []
            parts.append((True, value[index + 2:end]))
            index = end + 1
        else:
            buffer.append(value[index])
            index += 1
    if buffer:
        parts.append((False, "".join(buffer)))
    return parts


def _split_args(text: str) -> list[str]:
    """Split a shell-like argument string on whitespace outside ``$( )``."""
    tokens: list[str] = []
    current: list[str] = []
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if text.startswith("$(", index):
            depth += 1
            current.append("$(")
            index += 2
            continue
        if char == ")" and depth:
            depth -= 1
        if char.isspace() and depth == 0:
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(char)
        index += 1
    if current:
        tokens.append("".join(current))
    return tokens


@dataclass(frozen=True)
class LaunchContext:
    """Fleet knowledge the converter needs beyond the single launch file."""

    read_text: Callable[[str], str] | None = None
    # package name -> workspace-relative package root ("" for the workspace root)
    package_roots: Mapping[str, str] = field(default_factory=dict)
    launch_files: frozenset[str] = frozenset()
    use_sim_time: bool = False
    # Model names that Fleet packages or Vendored_Packages provide (resolved through GZ_SIM_RESOURCE_PATH);
    # used by the Gazebo converter to decide which world model:// URIs stay unchanged.
    provided_models: frozenset[str] = frozenset()
    # Robot description file name (for example medical_bot.urdf.xacro) -> workspace path of its
    # generated ros_gz_bridge YAML. A spawn of that description gets a parameter_bridge node.
    bridge_files: Mapping[str, str] = field(default_factory=dict)
    # Names of the Source_Table packages the Fleet depends on; the Docker converter adds the
    # ``vcs import`` step for ``fleet.repos`` only when there are some.
    vendored_packages: frozenset[str] = frozenset()
    # Some launch file of the package starts move_base inside a namespace, so its Nav2 reads
    # the relative tf topics and the other TF publishers of the package must write them.
    namespaced_nav2: bool = False
    # Package name -> model folders (relative to the package share directory) that the package
    # exports as ``gazebo_model_path``. ROS 1 put them on GAZEBO_MODEL_PATH; gz sim reads
    # GZ_SIM_RESOURCE_PATH, so the Gazebo include of the launch file appends them.
    model_paths: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # Topic ends (``mission/ready``) that a ROS 1 Python publisher of the Fleet latches; the
    # Python converter makes their subscribers TRANSIENT_LOCAL.
    latched_topics: frozenset[str] = frozenset()


_TF_NODES = frozenset({
    ("robot_state_publisher", None), ("nav2_amcl", "amcl"), ("tf2_ros", "static_transform_publisher"),
})


class _Converter:
    def __init__(self, source_path: str, package_name: str | None, context: LaunchContext | None):
        self.source_path = source_path
        self.package_name = package_name
        self.ctx = context
        self.fatal: list[str] = []
        self.todos: list[str] = []
        self.extra_files: dict[str, str] = {}
        self.extra_changes: list[MigrationChange] = []
        self.arg_names: set[str] = set()
        # ROS namespaces of the scope being converted (group ns and node ns values).
        self.scope_namespaces: list[str] = []
        self.needs_sim_time_arg = False
        self.move_base_count = 0
        self.nav2_namespaced = False
        self.source_text = ""
        self.stem = PurePosixPath(source_path).name
        for suffix in (".launch.xml", ".launch"):
            if self.stem.endswith(suffix):
                self.stem = self.stem[: -len(suffix)]
                break

    # --- reporting ------------------------------------------------------
    def unsupported(self, reason: str) -> None:
        if reason not in self.fatal:
            self.fatal.append(reason)

    def todo(self, reason: str) -> ET.Element:
        self.todos.append(reason)
        return _comment(reason)

    # --- substitutions --------------------------------------------------
    def subst(self, value: str) -> str:
        value = _collapse(value)
        parts: list[str] = []
        for is_sub, text in _split_substitutions(value):
            if not is_sub:
                parts.append(text)
                continue
            stripped = text.strip()
            word = stripped.split(None, 1)[0] if stripped else ""
            rest = stripped[len(word):].strip()
            if word == "arg":
                parts.append(f"$(var {rest})")
            elif word == "find":
                parts.append(f"$(find-pkg-share {rest})")
            elif word == "eval":
                parts.append(self.convert_eval(rest))
            elif word in _SUBSTITUTIONS_KEPT:
                parts.append(f"$({text})")
            else:
                self.unsupported(f"unsupported substitution $({word})")
                parts.append(f"$({text})")
        return "".join(parts)

    def convert_eval(self, expression: str) -> str:
        expression = re.sub(r"""\barg\(\s*(['"])([\w.-]+)\1\s*\)""", lambda m: f"'$(var {m.group(2)})'", expression)

        def replace_name(match: re.Match[str]) -> str:
            if match.group("string") is not None:
                return match.group("string")
            name = match.group("name")
            before = expression[: match.start()].rstrip()
            after = expression[match.end():].lstrip()
            if name in self.arg_names and not before.endswith(".") and not after.startswith("("):
                return f"'$(var {name})'"
            return name

        converted = re.sub(
            r"""(?P<string>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")|(?P<name>[A-Za-z_]\w*)""",
            replace_name,
            expression,
        )
        converted = converted.replace('"', "'")
        return f'$(eval "{converted}")'

    def command_value(self, command: str) -> str:
        text = _collapse(command)
        text = re.sub(r"\$\(find\s+xacro\)/xacro\b", "xacro", text)
        text = self.subst(text)
        namespace = "/".join(item.strip("/") for item in self.scope_namespaces if item.strip("/"))
        if (
            namespace
            and self.ctx is not None
            and f"{GZ_TOPIC_PREFIX_ARG}:=" not in text
            and any(name.endswith(".xacro") and name in text for name in self.ctx.bridge_files)
        ):
            # The converted xacro takes its Gazebo plugin topic prefix from the robot namespace,
            # matching the namespaced bridge of this robot.
            text += f" {GZ_TOPIC_PREFIX_ARG}:=/{namespace}"
        if '"' in text:
            self.unsupported("command attribute contains a double quote")
        return f'$(command "{text}")'

    # --- static resolution of files -------------------------------------
    def resolve_file(self, raw: str) -> str | None:
        """Workspace-relative path of a ``$(find pkg)/x`` or relative file, else None."""
        raw = _collapse(raw)
        match = re.fullmatch(r"\$\(find\s+([^)\s]+)\)(/.*)?", raw)
        if match:
            root = (self.ctx.package_roots.get(match.group(1)) if self.ctx else None)
            if root is None:
                return None
            return posixpath.normpath(posixpath.join(root, (match.group(2) or "").lstrip("/")))
        if "$(" in raw:
            return None
        return posixpath.normpath(posixpath.join(posixpath.dirname(self.source_path), raw))

    def load_yaml(self, raw: str) -> tuple[Any, str] | str:
        """Parsed YAML and its path, or an error message."""
        if self.ctx is None or self.ctx.read_text is None:
            return f"{raw}: no file reader is available"
        path = self.resolve_file(raw)
        if path is None:
            return f"{raw}: the path cannot be resolved to a file of the Fleet"
        try:
            text = self.ctx.read_text(path)
        except Exception as exc:
            return f"{path}: the file cannot be read ({exc})"
        try:
            return yaml.safe_load(text), path
        except yaml.YAMLError as exc:
            return f"{path}: the file cannot be parsed ({str(exc).splitlines()[0] if str(exc) else 'YAML error'})"

    # --- param helpers --------------------------------------------------
    @staticmethod
    def value_text(value: Any) -> str | None:
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return repr(value)
        if isinstance(value, str):
            try:
                loaded = yaml.safe_load(value)
            except yaml.YAMLError:
                loaded = value
            if isinstance(loaded, str) or "'" in value:
                return value
            return f"'{value}'"  # keep a string that YAML would read as another type
        if isinstance(value, list) and not any(isinstance(item, dict) for item in value):
            return yaml.safe_dump(value, default_flow_style=True, width=10**6).strip()
        return None

    def param_elements(self, name: str | None, data: Any, source: str) -> list[ET.Element]:
        """``<param>`` elements for parsed rosparam data (dicts become nested params)."""
        if name is None:
            if not isinstance(data, dict):
                return [self.todo(f"rosparam data from {source} is not a mapping and was skipped")]
            elements: list[ET.Element] = []
            for key, value in data.items():
                elements.extend(self.param_elements(str(key), value, source))
            return elements
        if isinstance(data, dict):
            nested = ET.Element("param", {"name": name})
            for key, value in data.items():
                nested.extend(self.param_elements(str(key), value, source))
            return [nested]
        text = self.value_text(data)
        if text is None:
            return [self.todo(f"rosparam value of {name} from {source} has no ROS 2 parameter representation and was skipped")]
        return [ET.Element("param", {"name": name, "value": text})]

    def rosparam_data(self, element: ET.Element) -> tuple[Any, str] | ET.Element | None:
        """Parsed data for one rosparam element, or a TODO comment when it is skipped."""
        command = element.attrib.get("command", "load")
        if command != "load":
            return self.todo(f"rosparam command={command} has no ROS 2 equivalent and was skipped")
        file_attr = element.attrib.get("file")
        if file_attr:
            loaded = self.load_yaml(file_attr)
            if isinstance(loaded, str):
                return self.todo(f"rosparam load skipped, {loaded}")
            return loaded
        text = textwrap.dedent((element.text or "").strip("\n")).strip()
        if not text:
            return self.todo("empty rosparam element was skipped")
        try:
            return yaml.safe_load(text), self.source_path
        except yaml.YAMLError as exc:
            return self.todo(f"inline rosparam cannot be parsed ({str(exc).splitlines()[0]}) and was skipped")

    def convert_rosparam_in_node(self, element: ET.Element) -> list[ET.Element]:
        file_attr = element.attrib.get("file")
        if file_attr and element.attrib.get("command", "load") == "load":
            dynamic = bool(re.search(r"\$\((?!find\s)", file_attr))
            if dynamic or self.ctx is None or self.ctx.read_text is None:
                # The file cannot be read at migration time, so ROS 2 loads it as a parameter file.
                target = self.subst(file_attr)
                note = f"rosparam file {target} cannot be resolved statically; ROS 2 needs the node/ros__parameters format"
                if element.attrib.get("ns"):
                    note += f" and its ns={element.attrib['ns']} must be applied by hand"
                return [ET.Element("param", {"from": target}), self.todo(note)]
        data = self.rosparam_data(element)
        if isinstance(data, ET.Element):
            return [data]
        if data is None:
            return []
        value, source = data
        name = element.attrib.get("param")
        namespace = element.attrib.get("ns", "").strip("/")
        if name is None and namespace:
            name = namespace.replace("/", ".")
        elif name is not None and namespace:
            name = f"{namespace.replace('/', '.')}.{name.lstrip('~').replace('/', '.')}"
        elif name is not None:
            name = name.lstrip("~").replace("/", ".")
        return self.param_elements(name, value, source)

    def convert_rosparam_in_scope(self, element: ET.Element) -> list[ET.Element]:
        """rosparam outside <node> applies to a whole scope, which ROS 2 expresses per node: left to a person."""
        self.unsupported("<rosparam> outside <node> needs a ROS 2 scope decision (set_parameter or a per-node <param from=...>)")
        return []

    def convert_param(self, element: ET.Element, in_node: bool) -> list[ET.Element]:
        name = element.attrib.get("name", "")
        for attribute in element.attrib:
            if attribute not in {"name", "value", "command", "type"}:
                self.unsupported(f"unsupported <param> attribute {attribute}")
                return []
        if "command" in element.attrib:
            value = self.command_value(element.attrib["command"])
        elif "value" in element.attrib:
            value = self.subst(element.attrib["value"])
        else:
            self.unsupported("<param> without value or command")
            return []
        extra: list[ET.Element] = []
        if element.attrib.get("type") == "str" and "$(" not in value:
            try:
                loaded = yaml.safe_load(value)
            except yaml.YAMLError:
                loaded = value
            if not isinstance(loaded, str):
                extra.append(self.todo(f"param {name} has type=str but its value would become a {type(loaded).__name__} in ROS 2"))
        clean = name.lstrip("~/").replace("/", ".")
        attributes = {"name": clean, "value": value}
        if in_node and ("command" in element.attrib or element.attrib.get("type") == "str"):
            # launch_ros would otherwise parse the value as YAML (xacro output is not valid YAML).
            attributes["type"] = "str"
        return [ET.Element("param" if in_node else "set_parameter", attributes), *extra]

    # --- containers -----------------------------------------------------
    def convert_children(self, parent: ET.Element, out: ET.Element, namespaces: list[str]) -> None:
        """Convert the children of a launch or group element into ``out``."""
        outer_namespaces = self.scope_namespaces
        self.scope_namespaces = list(namespaces)
        try:
            self._convert_children(parent, out, namespaces)
        finally:
            self.scope_namespaces = outer_namespaces

    def _convert_children(self, parent: ET.Element, out: ET.Element, namespaces: list[str]) -> None:
        pending_description: list[tuple[str, ET.Element]] = []
        for child in list(parent):
            if not _is_element(child):
                out.append(child)
                continue
            tag = _local(child.tag)
            if tag == "arg":
                out.append(self.convert_arg(child))
            elif tag == "param":
                if child.attrib.get("name") == "robot_description" and "command" in child.attrib:
                    value = self.command_value(child.attrib["command"])
                    marker = ET.Comment(" robot_description is set on the robot_state_publisher node of this scope ")
                    out.append(marker)
                    pending_description.append((value, marker))
                    continue
                out.extend(self.convert_param(child, in_node=False))
            elif tag == "rosparam":
                out.extend(self.convert_rosparam_in_scope(child))
            elif tag == "group":
                out.append(self.convert_group(child, namespaces))
            elif tag == "node":
                out.extend(self.convert_node(child, namespaces))
            elif tag == "include":
                out.extend(self.convert_include(child))
            elif tag == "env":
                converted = ET.Element("set_env", {key: self.subst(val) for key, val in child.attrib.items()})
                out.append(converted)
            elif tag in _ROS2_TAGS or tag in {"remap"}:
                out.append(self.copy_element(child))
            else:
                self.unsupported(f"unsupported launch element <{tag}>")
        for value, marker in pending_description:
            target = next(
                (item for item in out if _is_element(item) and item.tag == "node" and item.attrib.get("pkg") == "robot_state_publisher"),
                None,
            )
            index = list(out).index(marker)
            if target is None:
                out[index] = self.todo("robot_description has no robot_state_publisher node in the same scope; add the parameter to the node that needs it")
            else:
                out.remove(marker)
                target.append(ET.Element("param", {"name": "robot_description", "value": value, "type": "str"}))

    def copy_element(self, element: ET.Element) -> ET.Element:
        copy = ET.Element(_local(element.tag), {key: self.subst(val) for key, val in element.attrib.items()})
        copy.text = element.text
        for child in element:
            copy.append(self.copy_element(child) if _is_element(child) else child)
        return copy

    def convert_arg(self, element: ET.Element) -> ET.Element:
        attributes = {key: self.subst(value) for key, value in element.attrib.items()}
        if "value" in attributes:
            # ROS 1 <arg value> is a constant, which ROS 2 spells <let>.
            return ET.Element("let", {"name": attributes["name"], "value": attributes["value"]})
        return ET.Element("arg", attributes)

    def convert_group(self, element: ET.Element, namespaces: list[str]) -> ET.Element:
        group = ET.Element("group")
        stack = list(namespaces)
        for key, value in element.attrib.items():
            if key == "ns":
                namespace = self.subst(value)
                group.insert(0, ET.Element("push-ros-namespace", {"namespace": namespace}))
                stack.append(namespace)
            elif key in {"if", "unless"}:
                group.attrib[key] = self.subst(value)
            elif key == "clear_params":
                continue  # ROS 2 has no parameter server to clear
            else:
                self.unsupported(f"unsupported <group> attribute {key}")
        self.convert_children(element, group, stack)
        return group

    # --- nodes ----------------------------------------------------------
    def node_attributes(self, element: ET.Element, pkg: str, executable: str) -> dict[str, str]:
        attributes: dict[str, str] = {"pkg": pkg, "exec": executable}
        for key, value in element.attrib.items():
            if key in {"pkg", "type", "exec"}:
                continue
            if key == "ns":
                attributes["namespace"] = self.subst(value)
            elif key == "required":
                if value.strip().lower() == "true":
                    attributes["on_exit"] = "shutdown"
                elif value.strip().lower() != "false":
                    self.unsupported("node attribute required must be a literal true or false")
            elif key == "clear_params":
                continue
            elif key in {"name", "args", "output", "respawn", "respawn_delay", "launch-prefix", "if", "unless", "on_exit", "namespace"}:
                attributes[key] = self.subst(value)
            else:
                self.unsupported(f"unsupported <node> attribute {key}")
        return attributes

    def convert_node_children(self, element: ET.Element, node: ET.Element) -> None:
        for child in element:
            if not _is_element(child):
                node.append(child)
                continue
            tag = _local(child.tag)
            if tag == "param":
                node.extend(self.convert_param(child, in_node=True))
            elif tag == "rosparam":
                node.extend(self.convert_rosparam_in_node(child))
            elif tag in {"remap", "env"}:
                node.append(self.copy_element(child))
            else:
                self.unsupported(f"unsupported <node> child <{tag}>")

    def convert_node(self, element: ET.Element, namespaces: list[str]) -> list[ET.Element]:
        pkg = element.attrib.get("pkg")
        executable = element.attrib.get("type", element.attrib.get("exec"))
        if not pkg or not executable:
            self.unsupported("node without statically declared pkg and type/exec")
            return []
        key = (pkg, executable)
        if key == ("gazebo_ros", "spawn_model"):
            return self.convert_spawn(element)
        if key == ("map_server", "map_server"):
            return self.convert_map_server(element)
        if key == ("amcl", "amcl"):
            return self.convert_amcl(element)
        if key == ("move_base", "move_base"):
            return self.convert_move_base(element, namespaces)
        node = ET.Element("node", self.node_attributes(element, pkg, executable))
        outer_namespaces = self.scope_namespaces
        if element.attrib.get("ns"):
            self.scope_namespaces = [*outer_namespaces, self.subst(element.attrib["ns"])]
        try:
            self.convert_node_children(element, node)
        finally:
            self.scope_namespaces = outer_namespaces
        return [node]

    def convert_spawn(self, element: ET.Element) -> list[ET.Element]:
        tokens = _split_args(self.subst(element.attrib.get("args", "")))
        mapped: list[str] = []
        notes: list[ET.Element] = []
        has_name = has_source = False
        index = 0
        while index < len(tokens):
            flag = tokens[index]
            if flag in _SPAWN_FLAG_ONLY:
                index += 1
            elif flag in _SPAWN_VALUE_FLAGS and index + 1 < len(tokens):
                value = tokens[index + 1]
                index += 2
                if flag == "-model":
                    mapped += ["-name", value]
                    has_name = True
                elif flag == "-file":
                    mapped += ["-file", value]
                    has_source = True
                elif flag == "-param":
                    if value == "robot_description":
                        mapped += ["-topic", "robot_description"]
                        has_source = True
                    else:
                        notes.append(self.todo(f"spawn_model -param {value} has no ros_gz_sim create equivalent and was omitted"))
                elif flag == "-robot_namespace":
                    continue  # the enclosing namespace of the ROS 2 node replaces it
                else:
                    mapped += [flag, value]
            else:
                notes.append(self.todo(f"spawn_model flag {flag} has no ros_gz_sim create equivalent and was omitted"))
                index += 1
        if not has_name or not has_source:
            self.unsupported("spawn_model without -model and a model source (-file or -param robot_description)")
            return []
        attributes = self.node_attributes(element, "ros_gz_sim", "create")
        attributes["args"] = " ".join(mapped)
        node = ET.Element("node", attributes)
        self.convert_node_children(element, node)
        return [node, *self.bridge_nodes(element, attributes), *notes]

    def bridge_nodes(self, spawn: ET.Element, spawn_attributes: dict[str, str]) -> list[ET.Element]:
        """A ros_gz_bridge node per generated bridge YAML whose robot description this launch file uses."""
        if self.ctx is None or not self.ctx.bridge_files:
            return []
        nodes: list[ET.Element] = []
        for description, config in sorted(self.ctx.bridge_files.items()):
            if description not in self.source_text:
                continue
            attributes = {"pkg": "ros_gz_bridge", "exec": "parameter_bridge"}
            base = spawn_attributes.get("name") or f"{self.stem}_{PurePosixPath(config).stem}"
            attributes["name"] = f"{base}_bridge" if "name" in spawn_attributes else base
            for key in ("namespace", "if", "unless"):
                if key in spawn_attributes:
                    attributes[key] = spawn_attributes[key]
            bridge = ET.Element("node", attributes)
            bridge.append(ET.Element("param", {"name": "config_file", "value": self.params_file_reference(config)}))
            # Relative gz topics in the YAML resolve in this node's namespace (the robot's).
            bridge.append(ET.Element("param", {"name": "expand_gz_topic_names", "value": "true"}))
            nodes.append(bridge)
        return nodes

    def lifecycle_manager(self, element: ET.Element, node_name: str) -> ET.Element:
        attributes = {"pkg": "nav2_lifecycle_manager", "exec": "lifecycle_manager", "name": f"lifecycle_manager_{node_name}"}
        for key in ("if", "unless", "ns"):
            if key in element.attrib:
                attributes["namespace" if key == "ns" else key] = self.subst(element.attrib[key])
        manager = ET.Element("node", attributes)
        manager.append(ET.Element("param", {"name": "autostart", "value": "true"}))
        manager.append(ET.Element("param", {"name": "node_names", "value": f"[{node_name}]"}))
        # Item 14: bond_timeout 0.0 turns off the lifecycle bond on all managers, including AMCL.
        # Nav2's lifecycle manager aborts the whole bringup when a node's bond is slower than 4 s
        # (a busy or emulated host), so we disable it uniformly.
        manager.append(ET.Element("param", {"name": "bond_timeout", "value": "0.0"}))
        return manager

    def convert_map_server(self, element: ET.Element) -> list[ET.Element]:
        tokens = _split_args(self.subst(element.attrib.get("args", "")))
        notes: list[ET.Element] = []
        attributes = self.node_attributes(element, "nav2_map_server", "map_server")
        attributes.pop("args", None)
        node = ET.Element("node", attributes)
        if tokens:
            node.append(ET.Element("param", {"name": "yaml_filename", "value": tokens[0]}))
            for extra in tokens[1:]:
                notes.append(self.todo(f"map_server argument {extra} has no nav2_map_server equivalent and was omitted"))
        else:
            notes.append(self.todo("map_server has no map YAML argument; set the yaml_filename parameter"))
        self.convert_node_children(element, node)
        return [node, self.lifecycle_manager(element, attributes.get("name", "map_server")), *notes]

    def convert_amcl(self, element: ET.Element) -> list[ET.Element]:
        attributes = self.node_attributes(element, "nav2_amcl", "amcl")
        node = ET.Element("node", attributes)
        notes: list[ET.Element] = []
        names: set[str] = set()
        for child in element:
            if not _is_element(child):
                node.append(child)
                continue
            tag = _local(child.tag)
            if tag == "param":
                for attribute in child.attrib:
                    if attribute not in {"name", "value", "type"}:
                        self.unsupported(f"unsupported <param> attribute {attribute}")
                name = child.attrib.get("name", "").lstrip("~")
                value = self.subst(child.attrib.get("value", ""))
                if name == "odom_model_type":
                    model = _AMCL_MOTION_MODELS.get(value)
                    if model is None:
                        notes.append(self.todo(f"amcl odom_model_type {value} has no nav2_amcl motion model and was omitted"))
                    else:
                        node.append(ET.Element("param", {"name": "robot_model_type", "value": model}))
                        names.add("robot_model_type")
                elif name in _AMCL_SAME or name in _AMCL_RENAMES:
                    new_name = _AMCL_RENAMES.get(name, name)
                    node.append(ET.Element("param", {"name": new_name, "value": value}))
                    names.add(new_name)
                else:
                    notes.append(self.todo(f"amcl parameter {name} has no nav2_amcl equivalent and was omitted"))
            elif tag in {"remap", "env"}:
                node.append(self.copy_element(child))
            elif tag == "rosparam":
                node.extend(self.convert_rosparam_in_node(child))
                notes.append(self.todo("rosparam inside amcl keeps ROS 1 parameter names; rename them to the nav2_amcl names"))
            else:
                self.unsupported(f"unsupported <node> child <{tag}>")
        if "robot_model_type" not in names:
            node.append(ET.Element("param", {"name": "robot_model_type", "value": _AMCL_MOTION_MODELS["diff"]}))
        if "scan_topic" not in names:
            node.append(ET.Element("param", {"name": "scan_topic", "value": "scan"}))
        if any(name.startswith("initial_pose.") for name in names):
            node.append(ET.Element("param", {"name": "set_initial_pose", "value": "true"}))
        # Item 13: first_map_only true prevents AMCL reinitialising on a re-delivered latched map.
        if "first_map_only" not in names:
            node.append(ET.Element("param", {"name": "first_map_only", "value": "true"}))
        # Item 12: transform_tolerance safe for a multi-machine run, if not carried from ROS 1.
        if "transform_tolerance" not in names:
            node.append(ET.Element("param", {"name": "transform_tolerance", "value": "2.0"}))
        return [node, self.lifecycle_manager(element, attributes.get("name", "amcl")), *notes]

    def params_file_reference(self, destination: str) -> str:
        root = self.ctx.package_roots.get(self.package_name or "") if self.ctx else None
        if self.package_name and root is not None:
            relative = posixpath.relpath(destination, root or ".")
            if not relative.startswith(".."):
                return f"$(find-pkg-share {self.package_name})/{relative}"
        return f"$(dirname)/{posixpath.relpath(destination, posixpath.dirname(self.source_path) or '.')}"

    def convert_move_base(self, element: ET.Element, namespaces: list[str]) -> list[ET.Element]:
        entries: list = []
        notes: list[ET.Element] = []
        first_yaml: str | None = None
        for child in element:
            if not _is_element(child):
                continue
            tag = _local(child.tag)
            if tag == "param":
                name = child.attrib.get("name", "").strip("~/")
                value = child.attrib.get("value")
                if value is None:
                    self.unsupported("move_base <param> without a value")
                    continue
                converted = self.subst(value)
                try:
                    typed = yaml.safe_load(converted) if "$(" not in converted else converted
                except yaml.YAMLError:
                    typed = converted
                entries.append((tuple(name.split("/")), typed, self.source_path))
            elif tag == "rosparam":
                data = self.rosparam_data(child)
                if isinstance(data, ET.Element):
                    notes.append(data)
                    continue
                if data is None:
                    continue
                value, source = data
                if child.attrib.get("file") and first_yaml is None:
                    first_yaml = source
                prefix = [part for part in (child.attrib.get("ns", "") + "/" + child.attrib.get("param", "")).split("/") if part]
                entries.extend(flatten_yaml(value, prefix, source))
            elif tag == "remap":
                notes.append(self.todo(f"move_base remap {child.attrib.get('from')} -> {child.attrib.get('to')} has no navigation_launch.py equivalent and was omitted"))
            else:
                self.unsupported(f"unsupported <node> child <{tag}>")
        namespace_parts = [*namespaces]
        if "ns" in element.attrib:
            namespace_parts.append(self.subst(element.attrib["ns"]))
        namespace = "/".join(part.strip("/") for part in namespace_parts if part.strip("/"))
        if namespace:
            self.nav2_namespaced = True
        header = (
            f"Generated by doctor-ros from the move_base configuration of {self.source_path}.\n"
            "Pass this file as params_file to nav2_bringup navigation_launch.py.\n"
            "Per-robot values are launch substitutions that navigation_launch.py resolves\n"
            "(it loads this file with ParameterFile allow_substs), so keep comments free of dollar-paren text."
        )
        built = build_nav2_params(entries, header=header)
        self.move_base_count += 1
        file_name = f"{self.stem}_nav2_params.yaml" if self.move_base_count == 1 else f"{self.stem}_{element.attrib.get('name', 'move_base')}_nav2_params.yaml"
        directory = posixpath.dirname(first_yaml) if first_yaml else posixpath.dirname(self.source_path)
        destination = posixpath.normpath(posixpath.join(directory, file_name))
        self.extra_files[destination] = built.text
        self.extra_changes.append(MigrationChange(NAV2_RULE_ID, self.source_path, destination, "changed", None, None))
        for key, source in built.unmapped:
            notes.append(self.todo(f"move_base key {key} from {source} has no Nav2 mapping and was omitted from {destination}"))
        include_attributes = {"file": "$(find-pkg-share nav2_bringup)/launch/navigation_launch.py"}
        for key in ("if", "unless"):
            if key in element.attrib:
                include_attributes[key] = self.subst(element.attrib[key])
        include = ET.Element("include", include_attributes)
        include.append(ET.Element("arg", {"name": "namespace", "value": namespace}))
        include.append(ET.Element("arg", {"name": "params_file", "value": self.params_file_reference(destination)}))
        include.append(ET.Element("arg", {"name": "use_sim_time", "value": "$(var use_sim_time)"}))
        self.needs_sim_time_arg = True
        # ROS 1 move_base had no bond heartbeat. Nav2's lifecycle manager aborts the whole bringup
        # when a node's bond is slower than 4 s (a busy or emulated host), and navigation_launch.py
        # does not read bond_timeout from params_file, so it is set here (0.0 turns the bond off).
        bond_note = ET.Comment(" doctor-ros: ROS 1 move_base had no bond heartbeat, 0.0 turns off the Nav2 bond timeout ")
        bond = ET.Element("set_parameter", {"name": "bond_timeout", "value": "0.0"})
        return [bond_note, bond, include, *notes]

    # --- includes -------------------------------------------------------
    def is_own_package(self, package: str) -> bool:
        return package == self.package_name or bool(self.ctx and package in self.ctx.package_roots)

    def convert_include(self, element: ET.Element) -> list[ET.Element]:
        raw = _collapse(element.attrib.get("file", ""))
        for attribute in element.attrib:
            if attribute not in {"file", "ns", "if", "unless"}:
                self.unsupported(f"unsupported <include> attribute {attribute}")
                return []
        arguments: dict[str, str] = {}
        for child in element:
            if not _is_element(child):
                continue
            if _local(child.tag) != "arg" or "name" not in child.attrib or "value" not in child.attrib:
                self.unsupported(f"unsupported <include> child <{_local(child.tag)}>")
                return []
            arguments[child.attrib["name"]] = self.subst(child.attrib["value"])
        match = re.fullmatch(r"\$\(find\s+([^)\s]+)\)(/.*)?", raw)
        package = match.group(1) if match else None
        if package == "gazebo_ros" and raw.endswith("/launch/empty_world.launch"):
            produced = self.convert_gazebo_include(element, arguments)
        else:
            target = self.subst(raw)
            is_ros1_name = raw.endswith(".launch")
            own = (package is not None and self.is_own_package(package)) or raw.startswith("$(dirname)")
            if is_ros1_name:
                if not own:
                    self.unsupported(f"include of {raw} refers to a launch file outside the Fleet")
                    return []
                target += ".xml"
            attributes = {"file": target}
            for key in ("if", "unless"):
                if key in element.attrib:
                    attributes[key] = self.subst(element.attrib[key])
            include = ET.Element("include", attributes)
            for name, value in arguments.items():
                include.append(ET.Element("arg", {"name": name, "value": value}))
            produced = [include]
        if "ns" in element.attrib:
            wrapper = ET.Element("group")
            wrapper.append(ET.Element("push-ros-namespace", {"namespace": self.subst(element.attrib["ns"])}))
            wrapper.extend(produced)
            return [wrapper]
        return produced

    @staticmethod
    def _is_literal(value: str) -> bool:
        return "$(" not in value

    def _flag(self, value: str, when_true: str, when_false: str) -> str:
        """Text for a boolean ROS 1 argument, static for a literal, ``$(eval)`` otherwise."""
        if self._is_literal(value):
            return when_true if value.strip().lower() == "true" else when_false
        return f'$(eval "\'{when_true}\' if \'{value}\'.lower() == \'true\' else \'{when_false}\'")'

    def convert_gazebo_include(self, element: ET.Element, args: dict[str, str]) -> list[ET.Element]:
        produced: list[ET.Element] = []
        for name in args:
            if name not in _GAZEBO_ROS_ARGS:
                produced.append(self.todo(f"gazebo_ros empty_world argument {name} has no ros_gz_sim gz_sim.launch.py equivalent and was omitted"))
        paused = args.get("paused", "false")
        gui = args.get("gui", "true")
        headless = args.get("headless", "false")
        verbose = args.get("verbose", "false")
        debug = args.get("debug", "false")
        if not self._is_literal(debug) or debug.strip().lower() == "true":
            produced.append(self.todo("gazebo_ros empty_world debug is not supported by ros_gz_sim and was omitted"))
        pieces = [self._flag(paused, "", "-r")]
        if self._is_literal(gui) and self._is_literal(headless):
            server_only = gui.strip().lower() != "true" or headless.strip().lower() == "true"
            pieces.append("-s" if server_only else "")
        else:
            gui_expr = f"'{gui}'.lower() != 'true'"
            headless_expr = f"'{headless}'.lower() == 'true'"
            pieces.append(f'$(eval "\'-s\' if ({gui_expr} or {headless_expr}) else \'\'")')
        pieces.append(self._flag(verbose, "-v 4", ""))
        pieces.append(args.get("world_name", "empty.sdf"))
        gz_args = " ".join(piece for piece in pieces if piece)
        if "use_sim_time" in args:
            produced.insert(0, ET.Element("set_parameter", {"name": "use_sim_time", "value": args["use_sim_time"]}))
        # gz_sim reads its model:// folders from GZ_SIM_RESOURCE_PATH when it starts, so the
        # variable is extended before the include.
        model_paths = self.ctx.model_paths if self.ctx is not None else {}
        for package in sorted(model_paths):
            for folder in model_paths[package]:
                suffix = f"/{folder}" if folder not in ("", ".") else ""
                produced.append(ET.Element("append_env", {
                    "name": "GZ_SIM_RESOURCE_PATH",
                    "value": f"$(find-pkg-share {package}){suffix}",
                }))
        include = ET.Element("include", {"file": "$(find-pkg-share ros_gz_sim)/launch/gz_sim.launch.py"})
        include.append(ET.Element("arg", {"name": "gz_args", "value": gz_args}))
        produced.append(include)
        # One /clock publisher per fleet. Relative bridges (xacro descriptions) leave /clock out,
        # because several publishers can make sim time jump backwards, so the world bridges it.
        # A non-relative bridge already carries /clock, and a second publisher would duplicate it.
        bridges = self.ctx.bridge_files if self.ctx is not None else {}
        if bridges and all(name.endswith(".xacro") for name in bridges):
            clock = ET.Element("node", {"pkg": "ros_gz_bridge", "exec": "parameter_bridge", "name": "clock_bridge"})
            clock.append(ET.Element("param", {"name": "use_sim_time", "value": "true"}))
            clock.set("args", "/clock@rosgraph_msgs/msg/Clock[gz.msgs.Clock")
            produced.append(clock)
        return produced

    def add_tf_remaps(self, element: ET.Element, in_namespace: bool = False) -> None:
        """Make the TF publishers of a namespaced robot write the relative tf topics Nav2 reads.

        Jazzy ``navigation_launch.py`` remaps ``/tf`` to ``tf``, so Nav2 of a namespaced robot
        listens on ``/<robot>/tf``.
        """
        if element.tag == "group" and any(
            _is_element(child) and child.tag == "push-ros-namespace" for child in element
        ):
            in_namespace = True
        if element.tag == "node":
            in_namespace = in_namespace or bool(element.attrib.get("namespace"))
            pkg, executable = element.attrib.get("pkg"), element.attrib.get("exec")
            if in_namespace and ((pkg, executable) in _TF_NODES or (pkg, None) in _TF_NODES):
                present = {child.attrib.get("from") for child in element if _is_element(child) and child.tag == "remap"}
                for topic in ("/tf", "/tf_static"):
                    if topic not in present:
                        element.append(ET.Element("remap", {"from": topic, "to": topic.lstrip("/")}))
        for child in list(element):
            if _is_element(child):
                self.add_tf_remaps(child, in_namespace)


def _already_ros2(source_path: str, source: str) -> bool:
    return source_path.endswith(".launch.xml") and any(marker in source for marker in _ROS2_MARKERS)


def _todo_result(source_path: str, source: str, reason: str) -> StructuredRuleResult:
    return StructuredRuleResult(LAUNCH_RULE_ID, source_path, source_path, source, "todo", reason)


def _output_path(source_path: str) -> str:
    return source_path + ".xml" if source_path.endswith(".launch") else source_path


def _convert(
    source_path: str,
    source: str,
    package_name: str | None = None,
    context: LaunchContext | None = None,
) -> StructuredRuleResult:
    if _already_ros2(source_path, source):
        return StructuredRuleResult(LAUNCH_RULE_ID, source_path, source_path, source, "unchanged", "input already uses the ROS 2 launch representation")
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        root = ET.fromstring(source, parser=parser)
    except ET.ParseError as exc:
        return _todo_result(source_path, source, f"launch XML parser failure: {exc}")
    for element in root.iter():
        if _is_element(element) and "}" in element.tag:
            element.tag = _local(element.tag)
    if root.tag != "launch":
        return _todo_result(source_path, source, "launch root is not <launch>")

    converter = _Converter(source_path, package_name, context)
    converter.source_text = source
    # Arguments given to an <include> belong to the included file, so only direct declarations count.
    declared = {arg.attrib["name"] for arg in _declared_args(root) if "name" in arg.attrib}
    converter.arg_names = set(declared)

    output = ET.Element("launch", {key: converter.subst(value) for key, value in root.attrib.items()})
    converter.convert_children(root, output, [])
    if converter.needs_sim_time_arg and "use_sim_time" not in declared:
        default = "true" if context is not None and context.use_sim_time else "false"
        output.insert(0, ET.Element("arg", {"name": "use_sim_time", "default": default}))
    if converter.nav2_namespaced or (context is not None and context.namespaced_nav2):
        converter.add_tf_remaps(output)
    if converter.fatal:
        return _todo_result(source_path, source, "; ".join(sorted(set(converter.fatal))))

    prefix = _leading_comments(source)
    text = prefix + _serialize(output)
    target = _output_path(source_path)
    todo_markers = tuple(TodoMarker(LAUNCH_RULE_ID, target, reason) for reason in converter.todos)
    extra_changes = tuple(converter.extra_changes)
    if text == source and target == source_path:
        return StructuredRuleResult(LAUNCH_RULE_ID, source_path, source_path, source, "unchanged", "input already uses the ROS 2 launch representation")
    return StructuredRuleResult(
        LAUNCH_RULE_ID, source_path, target, text, "changed",
        extra_changes=extra_changes,
        extra_todos=todo_markers,
        rename=target != source_path,
        extra_files=tuple(converter.extra_files.items()),
    )


def _declared_args(root: ET.Element):
    stack = [root]
    while stack:
        current = stack.pop()
        for child in current:
            if not _is_element(child):
                continue
            if child.tag == "arg":
                yield child
            elif child.tag == "group":
                stack.append(child)


def _leading_comments(source: str) -> str:
    match = re.search(r"<launch[\s>/]", source)
    if not match:
        return ""
    comments = re.findall(r"<!--.*?-->", source[: match.start()], re.S)
    return "".join(f"{comment}\n" for comment in comments)


def convert_launch_xml(
    source: str,
    *,
    source_path: str = "launch.launch",
    package_name: str | None = None,
    context: LaunchContext | None = None,
) -> StructuredRuleResult:
    return _convert(source_path, source, package_name, context)


@dataclass(frozen=True)
class LaunchXmlRule:
    spec = RuleSpec(
        LAUNCH_RULE_ID,
        "namespace-aware-xml",
        "Convert ROS 1 launch XML to ROS 2 launch XML",
        True,
        lambda path: PurePosixPath(path).suffix.lower() in {".launch", ".xml"} and (
            PurePosixPath(path).name.endswith(".launch") or PurePosixPath(path).name.endswith(".launch.xml")
        ),
        lambda path, source, package_name=None: _convert(path, source, package_name),
    )


__all__ = [
    "LAUNCH_RULE_ID", "NAV2_RULE_ID", "LaunchContext", "LaunchXmlRule", "convert_launch_xml",
]
