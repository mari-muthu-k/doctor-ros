"""Deterministic ROS 1 workspace analysis and Fleet Interface recording."""

from __future__ import annotations

import ast
import json
import posixpath
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from doctor_ros.domain.models import (
    AnalysisRequest,
    AnalysisResult,
    Diagnostic,
    FleetConfigRecord,
    FleetInterface,
    InterfaceEndpoint,
    RobotInterface,
    SourceLocation,
    StageContext,
    SetupRequest,
)
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository
from doctor_ros.ports.state_store import LEGACY_STATE_PATH, StateStore, state_store_for
from .compose_robots import ComposeLaunch, ComposeRobotReader
from doctor_ros.resources import JazzySnapshotError, load_jazzy_snapshot
from .jazzy_dependencies import DEPENDENCY_CLASSES, DependencyManifestError, build_dependency_table
from .map_images import MapImageError, read_pgm_header
from .outcome import outcome as stage_outcome, scan_todo_markers
from .rospy_calls import (
    ROSPY_SIGNATURES,
    bind_call,
    literal_scalar,
    literal_string,
    name_parameter,
    parent_map,
    qos_keys,
    scope_names,
    topic_template,
    discovered_topic_template,
)
from .setup import SetupService
from .staging import StageCommitter, StageContextError, StageContextLoader


_ANALYSIS_ARTIFACTS = (
    "migration/analysis.md",
    "migration/analysis.json",
    "migration/fleet/fleet-interface.yaml",
)
_SOURCE_SUFFIXES = {".py", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".msg", ".srv", ".action"}
_LAUNCH_SUFFIXES = {".launch", ".launch.xml"}
_YAML_SUFFIXES = {".yaml", ".yml"}
_MAP_SUFFIXES = {".pgm", ".png", ".jpg", ".jpeg", ".pbm"}


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value)


def _expr_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _expr_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_argument(call: ast.Call, index: int, name: str | None = None) -> ast.AST | None:
    if name is not None:
        for keyword in call.keywords:
            if keyword.arg == name:
                return keyword.value
    return call.args[index] if len(call.args) > index else None


class PythonAstParser:
    """Small AST adapter. It returns the standard-library tree unchanged."""

    def parse(self, source: str, *, path: str = "") -> ast.AST:
        return ast.parse(source, filename=path)


class CppTreeSitterParser:
    """Use tree-sitter-cpp when installed, with a conservative fallback.

    The fallback only validates that the input is text. It deliberately does not
    pretend to be a C++ grammar; the analysis service then uses declarations from
    fleet configuration or records only source inventory data.
    """

    def __init__(self) -> None:
        self.available = False
        self._parser: Any = None
        try:
            from tree_sitter import Language, Parser  # type: ignore
            import tree_sitter_cpp  # type: ignore

            language = tree_sitter_cpp.language()
            try:
                language = Language(language)
            except TypeError:
                pass
            parser = Parser()
            try:
                parser.language = language
            except AttributeError:
                parser.set_language(language)
            self._parser = parser
            self.available = True
        except (ImportError, RuntimeError, TypeError, AttributeError):
            self._parser = None

    def parse(self, source: str, *, path: str = "") -> Any:
        if self._parser is None:
            return None
        tree = self._parser.parse(source.encode("utf-8"))
        if getattr(tree.root_node, "has_error", False):
            raise SyntaxError(f"tree-sitter reported a syntax error in {path}")
        return tree


class NamespaceAwareXmlParser:
    def parse(self, source: str, *, path: str = "") -> ET.Element:
        root = ET.fromstring(source)
        for element in root.iter():
            if "}" in element.tag:
                element.tag = element.tag.rsplit("}", 1)[1]
        return root


class SafeYamlParser:
    def parse(self, source: str, *, path: str = "") -> Any:
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise RuntimeError("PyYAML is unavailable for safe YAML parsing") from exc
        return yaml.safe_load(source)


_COMPOSE_NAME = re.compile(r"(?:docker-)?compose(?:\.[^.]+)*\.ya?ml")


@dataclass
class _LaunchInfo:
    """What a launch file says about robots: group namespace arguments and node scripts."""

    path: str
    namespace_args: dict[str, bool] = field(default_factory=dict)  # argument -> has a default
    scripts: set[str] = field(default_factory=set)
    defaults: dict[str, str] = field(default_factory=dict)  # argument -> default text (may hold $(arg x))


@dataclass
class _AnalysisState:
    inventory: list[dict[str, Any]]
    unresolved: list[dict[str, Any]]
    diagnostics: list[Diagnostic]
    endpoints: list[InterfaceEndpoint]
    frames: set[str]
    namespaces: set[str]
    capabilities: dict[str, set[str]]
    robot_id: str | None = None
    topology: str | None = None
    fleet_endpoints: list[InterfaceEndpoint] | None = None
    fleet_configuration: list[FleetConfigRecord] | None = None
    robot_ids: set[str] = field(default_factory=set)
    robot_namespaces: dict[str, str] = field(default_factory=dict)
    robot_frames: dict[str, set[str]] = field(default_factory=dict)
    robot_capabilities: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    compose_launches: list[tuple[str, ComposeLaunch]] = field(default_factory=list)
    launch_infos: dict[str, _LaunchInfo] = field(default_factory=dict)
    pending_namespaces: list[tuple[str, str, str]] = field(default_factory=list)  # path, argument, text
    robot_sources: dict[str, tuple[SourceLocation, ...]] = field(default_factory=dict)
    # (including launch name, included launch name, <arg> values set on the include)
    include_edges: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    # Topic name templates such as /{cart}/amcl_pose, one entry per distinct template.
    templates: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.fleet_endpoints is None:
            self.fleet_endpoints = []
        if self.fleet_configuration is None:
            self.fleet_configuration = []


class AnalysisService:
    """Analyze a workspace without changing ROS 1 source files."""

    def __init__(
        self,
        git: GitRepository,
        filesystem: FileSystem | None = None,
        setup_service: SetupService | None = None,
        stage_committer: StageCommitter | None = None,
        *,
        python_parser: PythonAstParser | None = None,
        cpp_parser: CppTreeSitterParser | None = None,
        xml_parser: NamespaceAwareXmlParser | None = None,
        yaml_parser: SafeYamlParser | None = None,
    ) -> None:
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)
        self.setup_service = setup_service or SetupService(git, self.filesystem)
        self.stage_committer = stage_committer or StageCommitter(git)
        self.python_parser = python_parser or PythonAstParser()
        self.cpp_parser = cpp_parser or CppTreeSitterParser()
        self.xml_parser = xml_parser or NamespaceAwareXmlParser()
        self.yaml_parser = yaml_parser or SafeYamlParser()

    @staticmethod
    def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
        return Diagnostic(code=code, message=message, stage="analyze", **kwargs)

    def _state_store(self) -> StateStore:
        store = getattr(self.setup_service, "state_store", None)
        return store if store is not None else state_store_for(self.git, self.filesystem)

    def _context(self, request: AnalysisRequest) -> tuple[StageContext | None, tuple[Diagnostic, ...], bool, Any]:
        """Return (context, diagnostics, available, confirmation_data)."""
        try:
            state = self.setup_service.load_state()
        except Exception as exc:
            return None, (self._diagnostic("invalid_state_file", "the authoritative migration state is invalid.", path=self._state_display_path(), cause=str(exc)),), False, None
        # A record whose migration branch was deleted goes through setup, which
        # moves the record aside and starts fresh.
        try:
            stale = state is not None and state.migration_branch not in self.git.local_branches()
        except Exception:  # unreadable branches: keep the existing path, which reports it
            stale = False
        if state is None or stale:
            setup = self.setup_service.prepare(
                SetupRequest(
                    request.repository_root,
                    request.branch or "ros2-jazzy",
                    confirm_subfolder=request.confirm_subfolder,
                )
            )
            if not setup.succeeded or setup.context is None:
                return None, setup.diagnostics, False, setup
            return setup.context, (), True, setup
        try:
            return StageContextLoader(self.filesystem, self._state_store()).load(request.repository_root), (), True, None
        except StageContextError as exc:
            return None, (self._diagnostic("invalid_stage_context", str(exc), path=self._state_display_path()),), False, None

    def _state_display_path(self) -> str:
        try:
            return self._state_store().display_path
        except Exception:
            return LEGACY_STATE_PATH

    @staticmethod
    def _category(relative: str) -> str | None:
        path = Path(relative)
        name = path.name.lower()
        suffix = path.suffix.lower()
        parts = {part.lower() for part in path.parts}
        if suffix in _LAUNCH_SUFFIXES or name.endswith(".launch.xml"):
            return "launch"
        if _COMPOSE_NAME.fullmatch(name):
            return "compose"
        if "maps" in parts and suffix in _MAP_SUFFIXES | _YAML_SUFFIXES:
            return "map"
        if "missions" in parts and suffix in _YAML_SUFFIXES | {".json"}:
            return "mission"
        if "fleet" in name and ("config" in parts or suffix in _YAML_SUFFIXES | {".json", ".toml", ".xml"}):
            return "fleet_configuration"
        if suffix in _SOURCE_SUFFIXES:
            return "source"
        if suffix in _YAML_SUFFIXES and ("config" in parts or "params" in name):
            return "parameter"
        if name in {"package.xml", "cmakelists.txt", "setup.py"}:
            return "source"
        return None

    def _record_unresolved(self, state: _AnalysisState, path: str, field: str, reason: str, line: int | None = None) -> None:
        location: dict[str, Any] = {"path": path}
        if line is not None:
            location["line"] = line
        state.unresolved.append({"source_location": location, "field": field, "reason": reason})
        state.diagnostics.append(self._diagnostic("unresolved_field", f"could not determine {field}: {reason}", path=path, cause=reason))

    def _inventory(self, state: _AnalysisState, path: str, category: str, *, parser: str | None = None, line: int | None = None, name: str | None = None) -> None:
        item: dict[str, Any] = {"path": path, "category": category, "source_location": SourceLocation(path, line).to_dict()}
        if name:
            item["name"] = name
        if parser:
            item["parser"] = parser
        state.inventory.append(item)

    @staticmethod
    def _endpoint_from_config(kind: str, value: Any, robot_id: str | None, path: str, scope: str = "robot") -> InterfaceEndpoint | None:
        if not isinstance(value, Mapping):
            return None
        name = value.get("name")
        if not name:
            return None
        message_type = value.get("type", value.get("message_type"))
        qos: dict[str, str] = {}
        for key, item in value.items():
            if key in {"queue_size", "latch", "depth", "durability", "reliability", "history"}:
                qos[str(key)] = _scalar(item)
        return InterfaceEndpoint(
            kind=kind, name=str(name), message_type=str(message_type) if message_type is not None else None,
            qos=qos, robot_id=robot_id if scope == "robot" else None, scope=scope,
            source_location=SourceLocation(path),
        )

    def _config_data(self, state: _AnalysisState, path: str, data: Any) -> None:
        if not isinstance(data, Mapping):
            self._record_unresolved(state, path, "fleet configuration", "top-level value is not a mapping")
            return
        fleet = data.get("fleet", data)
        config = fleet if isinstance(fleet, Mapping) else data
        if isinstance(config, Mapping):
            topology = config.get("ros_master_topology", config.get("topology"))
            if topology is not None:
                normalized = str(topology).lower().replace("-", "_")
                if normalized in {"shared", "shared_master", "shared_ros_master"}:
                    state.topology = "shared_ros_master"
                elif normalized in {"multiple", "multiple_masters", "multiple_ros_masters"}:
                    state.topology = "multiple_ros_masters"
                else:
                    state.topology = "unresolved"
            for location in config.get("source_locations", ()) or ():
                if isinstance(location, Mapping) and location.get("path"):
                    state.inventory.append({"path": str(location["path"]), "category": "declaration", "source_location": {"path": str(location["path"])}, "declared_by": path})
        robots = config.get("robots", ()) if isinstance(config, Mapping) else ()
        if isinstance(robots, Mapping):
            robots = [dict(value, id=key) if isinstance(value, Mapping) else {"id": key} for key, value in robots.items()]
        if robots is None:
            robots = []
        if not isinstance(robots, Sequence) or isinstance(robots, (str, bytes)):
            self._record_unresolved(state, path, "robots", "robots is not a list")
            robots = []
        for robot in robots:
            if not isinstance(robot, Mapping):
                self._record_unresolved(state, path, "robot", "robot declaration is not a mapping")
                continue
            robot_id = str(robot.get("id", robot.get("robot_id", "robot_1")))
            state.robot_id = state.robot_id or robot_id
            state.robot_ids.add(robot_id)
            state.robot_frames.setdefault(robot_id, set())
            state.robot_capabilities.setdefault(robot_id, {})
            namespace = robot.get("namespace")
            if namespace:
                namespace_value = str(namespace)
                state.namespaces.add(namespace_value)
                state.robot_namespaces[robot_id] = namespace_value
            frames = robot.get("frames", ())
            if isinstance(frames, Mapping):
                frames = frames.values()
            if isinstance(frames, Sequence) and not isinstance(frames, (str, bytes)):
                values = {str(frame) for frame in frames if frame}
                state.frames.update(values)
                state.robot_frames[robot_id].update(values)
            capabilities = robot.get("capabilities", ())
            capability_map = state.robot_capabilities[robot_id]
            if isinstance(capabilities, Mapping):
                for capability, values in capabilities.items():
                    if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
                        normalized_values = {str(value) for value in values}
                    else:
                        normalized_values = {_scalar(values)}
                    capability_map.setdefault(str(capability), set()).update(normalized_values)
                    state.capabilities.setdefault(str(capability), set()).update(normalized_values)
            elif isinstance(capabilities, Sequence) and not isinstance(capabilities, (str, bytes)):
                values = {str(value) for value in capabilities}
                capability_map.setdefault("declared", set()).update(values)
                state.capabilities.setdefault("declared", set()).update(values)
            for kind, key in (("topic", "topics"), ("service", "services"), ("action", "actions")):
                values = robot.get(key, {})
                if isinstance(values, Mapping):
                    values = values.values()
                if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
                    values = ()
                for declaration in values:
                        endpoint = self._endpoint_from_config(kind, declaration, robot_id, path)
                        if endpoint:
                            state.endpoints.append(endpoint)
                            state.inventory.append({"path": path, "category": kind, "source_location": endpoint.source_location.to_dict(), "name": endpoint.name, "message_type": endpoint.message_type, "robot_id": robot_id})
                            for qos_name, qos_value in endpoint.qos.items():
                                state.inventory.append({"path": path, "category": "qos", "source_location": endpoint.source_location.to_dict(), "name": qos_name, "value": qos_value, "robot_id": robot_id})
                        else:
                            self._record_unresolved(state, path, f"{kind} declaration", "name or mapping is missing")
        for kind, key in (("topic", "topics"), ("service", "services"), ("action", "actions")):
            values = config.get(key, {}) if isinstance(config, Mapping) else {}
            if isinstance(values, Mapping):
                values = values.values()
            if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
                values = ()
            for declaration in values:
                    endpoint = self._endpoint_from_config(kind, declaration, None, path, "fleet")
                    if endpoint:
                        state.fleet_endpoints.append(endpoint)
                    else:
                        self._record_unresolved(state, path, f"fleet {kind} declaration", "name or mapping is missing")

    def _analyze_python(self, state: _AnalysisState, path: str, source: str) -> None:
        tree = self.python_parser.parse(source, path=path)
        parents = parent_map(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                function = _expr_name(node.func) or ""
                kind: str | None = None
                if function.endswith("Publisher"):
                    kind = "topic"
                elif function.endswith("Subscriber"):
                    kind = "topic"
                elif function.endswith("Service"):
                    kind = "service"
                elif function.endswith("SimpleActionClient"):
                    kind = "action"
                if kind:
                    call_type = next(t for t in ROSPY_SIGNATURES if function.endswith(t))
                    bound = bind_call(call_type, node)
                    name = literal_string(bound.get(name_parameter(call_type)))
                    type_parameter = ROSPY_SIGNATURES[call_type][0][1]
                    message_type = _expr_name(bound.get(type_parameter))
                    template = None if name else topic_template(bound.get(name_parameter(call_type)), scope_names(node, parents))
                    if template is None and not name:
                        template = discovered_topic_template(bound.get(name_parameter(call_type)), node, parents)
                    if template is not None:
                        text, variables = template
                        if text not in state.templates:
                            state.templates[text] = {"template": text, "variables": variables}
                            state.inventory.append({"path": path, "category": "topic_template", "source_location": SourceLocation(path, node.lineno, node.col_offset + 1).to_dict(), "name": text, "variables": variables})
                    elif not name:
                        self._record_unresolved(state, path, f"{kind} name", "name is not a string literal", getattr(node, "lineno", None))
                    else:
                        qos: dict[str, str] = {}
                        for qos_name in qos_keys(call_type):
                            value = bound.get(qos_name)
                            if value is not None:
                                qos[qos_name] = literal_scalar(value)
                        robot_id = state.robot_id or "robot_1"
                        endpoint = InterfaceEndpoint(kind, name, message_type, qos, robot_id, "robot", SourceLocation(path, node.lineno, node.col_offset + 1))
                        state.endpoints.append(endpoint)
                        state.inventory.append({"path": path, "category": kind, "source_location": endpoint.source_location.to_dict(), "name": name, "message_type": message_type, "robot_id": robot_id})
                        for qos_name, qos_value in qos.items():
                            state.inventory.append({"path": path, "category": "qos", "source_location": endpoint.source_location.to_dict(), "name": qos_name, "value": qos_value, "robot_id": robot_id})
                if function.endswith("get_param") and len(node.args) > 1:
                    default = node.args[1]
                    value = getattr(default, "value", None)
                    if isinstance(value, str) and ("frame" in value or "frame" in str(getattr(node.args[0], "value", "")).lower()):
                        state.frames.add(value)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in {"map", "odom", "base_link", "world"}:
                state.frames.add(node.value)

    def _analyze_cpp(self, state: _AnalysisState, path: str, source: str) -> None:
        self.cpp_parser.parse(source, path=path)
        robot_id = state.robot_id or "robot_1"
        # These conservative declarations supplement configuration data. The
        # parser itself is tree-sitter-cpp when that optional package is present.
        patterns = (
            ("topic", r"(?:(?:advertise|subscribe)\s*(?:<\s*(?P<message_type>[^>]+)\s*>)?)\s*\(\s*[\"'](?P<name>[^\"']+)[\"'](?:\s*,\s*(?P<queue_size>\d+))?"),
            ("service", r"advertiseService\s*\(\s*[\"'](?P<name>[^\"']+)[\"']"),
        )
        for kind, pattern in patterns:
            for match in re.finditer(pattern, source):
                message_type = match.groupdict().get("message_type")
                qos = {"queue_size": match.group("queue_size")} if kind == "topic" and match.groupdict().get("queue_size") else {}
                line = source.count("\n", 0, match.start()) + 1
                endpoint = InterfaceEndpoint(kind, match.group("name"), message_type, qos, robot_id, "robot", SourceLocation(path, line, 1))
                state.endpoints.append(endpoint)
                state.inventory.append({"path": path, "category": kind, "source_location": endpoint.source_location.to_dict(), "name": endpoint.name, "message_type": message_type, "robot_id": robot_id})
        state.frames.update(re.findall(r"(?:map|odom|base)_frame[_\w]*\s*[^=]*=\s*[\"']([^\"']+)[\"']", source))

    def _analyze_launch(self, state: _AnalysisState, path: str, source: str) -> None:
        root = self.xml_parser.parse(source, path=path)
        launch_args: dict[str, str] = {}
        info = _LaunchInfo(path)
        state.launch_infos.setdefault(Path(path).name, info)
        include_children: set[int] = set()
        for element in root.iter():
            if element.tag == "include" and element.attrib.get("file"):
                edge_args: dict[str, str] = {}
                for child in element:
                    if child.tag == "arg" and child.attrib.get("name") and child.attrib.get("value") is not None:
                        edge_args[child.attrib["name"]] = child.attrib["value"]
                    include_children.add(id(child))
                included = element.attrib["file"].replace("\\", "/").rsplit("/", 1)[-1]
                state.include_edges.append((Path(path).name, included, edge_args))
        for element in root.iter():
            if element.tag == "node" and element.attrib.get("type"):
                info.scripts.add(element.attrib["type"])
            if element.tag == "arg":
                self._inventory(state, path, "launch_argument", line=None, name=element.attrib.get("name"))
                name = element.attrib.get("name")
                value = element.attrib.get("default", element.attrib.get("value"))
                if name and value is not None:
                    launch_args[name] = value
                if name and "default" in element.attrib and id(element) not in include_children:
                    info.defaults[name] = element.attrib["default"]
            elif element.tag in {"param", "rosparam"}:
                self._inventory(state, path, "parameter", line=None, name=element.attrib.get("name"))
            elif element.tag == "remap":
                remap_name = element.attrib.get("from")
                if remap_name and element.attrib.get("to"):
                    remap_name = f"{remap_name} -> {element.attrib['to']}"
                self._inventory(state, path, "remap", line=None, name=remap_name)
            elif element.tag == "group" and element.attrib.get("ns"):
                namespace = element.attrib["ns"]
                match = re.fullmatch(r"\$\(arg\s+([^ )]+)\)", namespace)
                if match:
                    info.namespace_args[match.group(1)] = match.group(1) in launch_args
                    namespace = launch_args.get(match.group(1), namespace)
                if "$(" in namespace:
                    # Never write a raw substitution as a namespace; report it as unresolved.
                    argument = match.group(1) if match else ""
                    state.pending_namespaces.append((path, argument, namespace))
                else:
                    state.namespaces.add(namespace)

    def _read_and_parse(self, state: _AnalysisState, path: str, category: str) -> None:
        # Inventory the detected input before reading it so an unreadable file
        # remains visible in the report together with its unresolved field.
        suffix = Path(path).suffix.lower()
        if category == "source":
            if Path(path).name.lower() == "package.xml":
                parser_name = "namespace-aware-xml"
            else:
                parser_name = "ast" if suffix == ".py" else "tree-sitter-cpp" if suffix in {".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh"} else "structured-text"
        elif category == "launch":
            parser_name = "namespace-aware-xml"
        else:
            parser_name = "safe-yaml" if suffix in _YAML_SUFFIXES else "structured-text"
        is_image = category == "map" and suffix in _MAP_SUFFIXES
        self._inventory(state, path, category, parser="pgm-header" if is_image else parser_name)
        if is_image:
            self._read_map_image(state, path, suffix)
            return
        try:
            source = self.filesystem.read_text(path)
        except Exception as exc:
            self._record_unresolved(state, path, category, f"input could not be read: {exc}")
            state.diagnostics.append(self._diagnostic("unreadable_input", "analysis input could not be read.", path=path, cause=str(exc)))
            return
        try:
            if category == "source":
                if suffix == ".py":
                    self._analyze_python(state, path, source)
                elif suffix in {".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh"}:
                    self._analyze_cpp(state, path, source)
                elif Path(path).name.lower() == "package.xml":
                    self.xml_parser.parse(source, path=path)
            elif category == "launch":
                self._analyze_launch(state, path, source)
            elif category == "compose":
                data = self.yaml_parser.parse(source, path=path)
                state.compose_launches.extend((path, launch) for launch in ComposeRobotReader().read(data, path))
            elif category in {"parameter", "map", "mission", "fleet_configuration"}:
                if category == "fleet_configuration":
                    try:
                        self._config_data(state, path, self.yaml_parser.parse(source, path=path))
                    except Exception as exc:
                        record = FleetConfigRecord(path, unresolved_reason=f"format could not be determined: {exc}", source_location=SourceLocation(path))
                        state.fleet_configuration.append(record)
                        self._record_unresolved(state, path, "fleet configuration format", str(exc))
                elif category in {"parameter", "mission", "map"} and suffix in _YAML_SUFFIXES:
                    try:
                        self.yaml_parser.parse(source, path=path)
                    except Exception as exc:
                        self._record_unresolved(state, path, category, f"safe YAML parsing failed: {exc}")
        except Exception as exc:
            self._record_unresolved(state, path, category, f"parser failed: {exc}")
            state.diagnostics.append(self._diagnostic("parser_failure", "analysis parser failed.", path=path, cause=str(exc)))

    def _read_map_image(self, state: _AnalysisState, path: str, suffix: str) -> None:
        """Read a map image as bytes and record its header; never abort the analysis."""
        item = state.inventory[-1]
        try:
            data = self.filesystem.read_bytes(path)
        except Exception as exc:
            self._record_unresolved(state, path, "map", f"input could not be read: {exc}")
            state.diagnostics.append(self._diagnostic("unreadable_input", "analysis input could not be read.", path=path, cause=str(exc)))
            return
        try:
            if suffix != ".pgm":
                raise MapImageError(f"unsupported map image format {suffix}; only PGM headers are read")
            header = read_pgm_header(data)
        except MapImageError as exc:
            self._record_unresolved(state, path, "map image", str(exc))
            state.diagnostics.append(self._diagnostic("unsupported_map_image", "map image could not be read.", path=path, cause=str(exc)))
            return
        item["width"] = header.width
        item["height"] = header.height
        item["max_value"] = header.max_value

    def _apply_map_yaml(self, state: _AnalysisState) -> None:
        """Copy resolution and origin from each map YAML onto the image it references."""
        images = {str(item["path"]): item for item in state.inventory if item.get("category") == "map" and "width" in item}
        if not images:
            return
        for entry in list(state.inventory):
            path = str(entry.get("path", ""))
            if entry.get("category") != "map" or Path(path).suffix.lower() not in _YAML_SUFFIXES:
                continue
            try:
                data = self.yaml_parser.parse(self.filesystem.read_text(path), path=path)
            except Exception:
                continue  # already reported while parsing the YAML
            if not isinstance(data, Mapping) or not isinstance(data.get("image"), str):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path.replace("\\", "/")), data["image"].replace("\\", "/")))
            image = images.get(target)
            if image is None:
                continue
            resolution = data.get("resolution")
            if isinstance(resolution, (int, float)) and not isinstance(resolution, bool):
                image["resolution"] = float(resolution)
            origin = data.get("origin")
            if isinstance(origin, (list, tuple)) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in origin):
                image["origin"] = [float(v) for v in origin]

    def _fleet_config_record(self, state: _AnalysisState, path: str) -> None:
        try:
            source = self.filesystem.read_text(path)
            suffix = Path(path).suffix.lower()
            if suffix in _YAML_SUFFIXES:
                self.yaml_parser.parse(source, path=path)
                detected = "yaml"
            elif suffix == ".json":
                json.loads(source)
                detected = "json"
            elif suffix == ".toml":
                try:
                    import tomllib
                except ImportError:  # Python 3.10: the tomli backport is a dependency there.
                    import tomli as tomllib  # type: ignore[no-redef]
                tomllib.loads(source)
                detected = "toml"
            elif suffix == ".xml":
                self.xml_parser.parse(source, path=path)
                detected = "xml"
            else:
                detected = None
            if detected:
                state.fleet_configuration.append(FleetConfigRecord(path, detected_format=detected, source_location=SourceLocation(path)))
            else:
                raise ValueError("extension does not identify a supported configuration format")
        except Exception as exc:
            state.fleet_configuration.append(FleetConfigRecord(path, unresolved_reason=f"format could not be determined: {exc}", source_location=SourceLocation(path)))
            self._record_unresolved(state, path, "fleet configuration format", str(exc))

    def _apply_compose_robots(self, state: _AnalysisState) -> None:
        """Turn compose services that start one launch file into one robot each.

        Applies only when two or more services start the same launch file; a launch
        started once keeps the single-robot result.
        """
        groups: dict[str, list[tuple[str, ComposeLaunch]]] = {}
        for compose_path, launch in state.compose_launches:
            groups.setdefault(Path(launch.launch_file).name, []).append((compose_path, launch))
        handled: set[str] = set()
        fallback = state.robot_id or "robot_1"
        source_fallback = fallback not in state.robot_ids
        converted: list[InterfaceEndpoint] = []
        masters: list[str | None] = []
        for launch_name, members in sorted(groups.items()):
            info = state.launch_infos.get(launch_name)
            if len(members) < 2 or info is None or not info.namespace_args:
                continue
            for compose_path, launch in members:
                robot_name = self._compose_robot_name(state, compose_path, launch, info)
                if robot_name is None:
                    continue
                handled.add(launch_name)
                namespace = "/" + robot_name.strip("/")
                robot_id = robot_name.strip("/")
                state.robot_ids.add(robot_id)
                state.robot_namespaces[robot_id] = namespace
                state.namespaces.add(namespace)
                state.robot_frames.setdefault(robot_id, set()).update(state.frames)
                capabilities = state.robot_capabilities.setdefault(robot_id, {})
                for key, values in state.capabilities.items():
                    capabilities.setdefault(key, set()).update(values)
                others = sorted({
                    str(item["path"])
                    for item in state.inventory
                    if item.get("category") in {"source", "launch", "fleet_configuration"}
                })
                state.robot_sources[robot_id] = (SourceLocation(compose_path),) + tuple(
                    SourceLocation(path) for path in others
                )
                masters.append(launch.ros_master_uri)
                if source_fallback:
                    for endpoint in state.endpoints:
                        if self._is_source_endpoint(endpoint, fallback) and Path(endpoint.source_location.path).name in info.scripts:
                            converted.append(InterfaceEndpoint(
                                endpoint.kind, endpoint.name, endpoint.message_type, dict(endpoint.qos),
                                robot_id, "robot", endpoint.source_location,
                            ))
        if handled:
            kept: list[InterfaceEndpoint] = []
            known = {(item.kind, item.name) for item in state.fleet_endpoints}
            launched = {script for name in handled for script in state.launch_infos[name].scripts}
            for endpoint in state.endpoints:
                if source_fallback and self._is_source_endpoint(endpoint, fallback):
                    # Not started per robot: report it once at fleet scope, not as a phantom robot.
                    if Path(endpoint.source_location.path).name not in launched:
                        if (endpoint.kind, endpoint.name) not in known:
                            known.add((endpoint.kind, endpoint.name))
                            state.fleet_endpoints.append(InterfaceEndpoint(
                                endpoint.kind, endpoint.name, endpoint.message_type, dict(endpoint.qos),
                                None, "fleet", endpoint.source_location,
                            ))
                    continue
                kept.append(endpoint)
            state.endpoints[:] = kept + converted
            if state.topology is None and masters and all(masters):
                state.topology = "shared_ros_master" if len(set(masters)) == 1 else "multiple_ros_masters"
        environments = [
            {Path(launch.launch_file).name: dict(launch.arguments)}
            for name in sorted(handled)
            for _, launch in groups[name]
        ] or [{}]
        for path, argument, text in state.pending_namespaces:
            if Path(path).name in handled:
                continue
            if argument and self._resolve_include_namespace(state, path, argument, environments, bool(handled)):
                continue
            reason = f"launch argument {argument} is not set" if argument else f"{text} cannot be resolved"
            self._record_unresolved(state, path, "robot namespace", reason)
        state.pending_namespaces.clear()

    def _resolve_include_namespace(
        self,
        state: _AnalysisState,
        path: str,
        argument: str,
        environments: list[dict[str, dict[str, str | None]]],
        from_compose: bool,
    ) -> bool:
        """Resolve a launch argument that an including launch passes through <include>.

        Returns True when every environment (one per compose-started robot, or the
        defaults alone) gives a value. A launch that nobody includes is not resolved here.
        """
        name = Path(path).name
        if not any(included == name for _, included, _ in state.include_edges):
            return False
        values = [self._resolve_argument(state, name, argument, env, frozenset()) for env in environments]
        if not values or any(not value for value in values):
            return False
        if not from_compose:
            state.namespaces.update(str(value) for value in values)
        return True

    def _resolve_argument(
        self,
        state: _AnalysisState,
        launch_name: str,
        argument: str,
        env: dict[str, dict[str, str | None]],
        visited: frozenset[tuple[str, str]],
    ) -> str | None:
        key = (launch_name, argument)
        if key in visited:
            return None  # include cycle
        visited = visited | {key}
        if argument in env.get(launch_name, {}):
            return env[launch_name][argument] or None
        for including, included, args in state.include_edges:
            if included == launch_name and argument in args:
                value = self._evaluate(state, including, args[argument], env, visited)
                if value:
                    return value
        info = state.launch_infos.get(launch_name)
        if info is not None and argument in info.defaults:
            return self._evaluate(state, launch_name, info.defaults[argument], env, visited)
        return None

    def _evaluate(
        self,
        state: _AnalysisState,
        launch_name: str,
        text: str,
        env: dict[str, dict[str, str | None]],
        visited: frozenset[tuple[str, str]],
    ) -> str | None:
        match = re.fullmatch(r"\$\(arg\s+([^ )]+)\)", text.strip())
        if match:
            return self._resolve_argument(state, launch_name, match.group(1), env, visited)
        return None if "$(" in text else text

    @staticmethod
    def _is_source_endpoint(endpoint: InterfaceEndpoint, fallback: str) -> bool:
        return (
            endpoint.scope == "robot"
            and endpoint.robot_id == fallback
            and Path(endpoint.source_location.path).suffix.lower() in _SOURCE_SUFFIXES
        )

    def _compose_robot_name(
        self, state: _AnalysisState, compose_path: str, launch: ComposeLaunch, info: _LaunchInfo
    ) -> str | None:
        for argument, has_default in info.namespace_args.items():
            if argument in launch.arguments:
                value = launch.arguments[argument]
                if value:
                    return value
                reason = f"launch argument {argument} of service {launch.service} is not set in its environment"
            elif has_default:
                continue
            else:
                reason = f"launch argument {argument} is not passed to service {launch.service}"
            self._record_unresolved(state, compose_path, "robot namespace", reason)
            return None
        return None

    def _build_fleet(self, state: _AnalysisState, request: AnalysisRequest) -> FleetInterface:
        robot_ids = set(state.robot_ids)
        if not robot_ids:
            robot_ids.add(state.robot_id or request.robot_id or "robot_1")

        by_robot: dict[str, dict[tuple[str, str], InterfaceEndpoint]] = {
            robot_id: {} for robot_id in robot_ids
        }
        for endpoint in state.endpoints:
            robot_id = endpoint.robot_id or state.robot_id or request.robot_id or "robot_1"
            robot_ids.add(robot_id)
            by_robot.setdefault(robot_id, {})
            key = (endpoint.kind, endpoint.name)
            existing = by_robot[robot_id].get(key)
            if existing is None:
                by_robot[robot_id][key] = endpoint
            else:
                # Configuration and source parsers can describe the same
                # endpoint. Keep all known fields instead of allowing the
                # first parser's incomplete record to discard them.
                message_type = existing.message_type or endpoint.message_type
                qos = dict(existing.qos)
                qos.update(endpoint.qos)
                by_robot[robot_id][key] = InterfaceEndpoint(
                    existing.kind,
                    existing.name,
                    message_type,
                    qos,
                    robot_id,
                    "robot",
                    existing.source_location,
                )

        source_locations = tuple(
            SourceLocation(path)
            for path in sorted({
                str(record["path"])
                for record in state.inventory
                if record.get("category") in {"source", "launch", "fleet_configuration"}
            })
        )
        robots: list[RobotInterface] = []
        for robot_id in sorted(robot_ids):
            frames = state.robot_frames.get(robot_id, set())
            if len(robot_ids) == 1 and not frames:
                frames = set(state.frames)
            capabilities = state.robot_capabilities.get(robot_id, {})
            if len(robot_ids) == 1 and not capabilities:
                capabilities = state.capabilities
            namespace = state.robot_namespaces.get(robot_id)
            if namespace is None and len(robot_ids) == 1 and state.namespaces:
                namespace = sorted(state.namespaces)[0]
            robots.append(RobotInterface(
                robot_id=robot_id,
                namespace=namespace,
                frames=tuple(sorted(frames)),
                capabilities={key: tuple(sorted(values)) for key, values in sorted(capabilities.items())},
                endpoints=tuple(sorted(by_robot.get(robot_id, {}).values(), key=lambda item: (item.kind, item.name))),
                source_locations=state.robot_sources.get(robot_id, source_locations),
            ))

        topology = state.topology or "unresolved"
        return FleetInterface(
            topology=topology,
            robots=tuple(robots),
            fleet_endpoints=tuple(sorted(state.fleet_endpoints, key=lambda item: (item.kind, item.name))),
            fleet_configuration=tuple(sorted(state.fleet_configuration, key=lambda item: item.path)),
        )

    @staticmethod
    def _yaml(data: Mapping[str, Any]) -> str:
        try:
            import yaml  # type: ignore
            return yaml.safe_dump(dict(data), sort_keys=False, allow_unicode=True)
        except ImportError:
            # This fallback is intentionally JSON-compatible YAML and keeps the
            # artifact usable in minimal Python installations.
            return json.dumps(data, indent=2, sort_keys=True) + "\n"

    @staticmethod
    def _markdown(result: Mapping[str, Any]) -> str:
        fleet = result.get("fleet_interface", {})
        lines = ["# Doctor ROS Analysis", "", f"Outcome: **{result.get('outcome', 'unknown')}**", "", "## Inventory", "", "| Path | Category | Count | Items |", "| --- | --- | --- | --- |"]
        groups: dict[tuple[str, str], list[Any]] = {}
        for item in result.get("inventory", []):
            groups.setdefault((item.get("path", ""), item.get("category", "")), []).append(item.get("name"))
        for (group_path, group_category), names in groups.items():
            distinct = sorted({str(name) for name in names if name})
            shown = [f"`{name.replace('|', chr(92) + '|')}`" for name in distinct[:8]]
            if len(distinct) > 8:
                shown.append(f"+{len(distinct) - 8} more")
            lines.append(f"| `{group_path}` | `{group_category}` | {len(names)} | {', '.join(shown)} |")
        lines.extend(["", "## Fleet Interface", "", f"Topology: `{fleet.get('topology', 'unresolved')}`", ""])
        for robot in fleet.get("robots", []):
            lines.append(f"### Robot `{robot.get('robot_id')}`")
            lines.append(f"Namespace: `{robot.get('namespace') or ''}`")
            lines.append(f"Frames: {', '.join(robot.get('frames', [])) or 'none'}")
            for endpoint in robot.get("endpoints", []):
                lines.append(f"- {endpoint['kind']}: `{endpoint['name']}` ({endpoint.get('message_type') or 'unresolved'})")
        if fleet.get("fleet_endpoints"):
            lines.extend(["", "### Fleet scope"])
            for endpoint in fleet["fleet_endpoints"]:
                lines.append(f"- {endpoint['kind']}: `{endpoint['name']}`")
        lines.extend(["", "## Fleet configuration files", ""])
        if not fleet.get("fleet_configuration"):
            lines.append("No fleet configuration files were found.")
        for record in fleet.get("fleet_configuration", []):
            status = record.get("detected_format") or f"unresolved: {record.get('unresolved_reason')}"
            lines.append(f"- `{record['path']}`: {status}")
        jazzy = result.get("jazzy_dependencies")
        if jazzy is not None:
            counts = jazzy["counts"]
            lines.extend(["", "## Jazzy dependencies", "", f"Snapshot date: {jazzy['snapshot_date']}", ""])
            lines.append("Counts: " + ", ".join(f"{name}: {counts.get(name, 0)}" for name in DEPENDENCY_CLASSES))
            lines.extend(["", "| Package | Dependency | Class | ROS 2 target | Robots |", "| --- | --- | --- | --- | --- |"])
            for row in jazzy["rows"]:
                cells = (
                    row["package"], row["dependency"], row["class"],
                    row["ros2_target"] or "", ", ".join(row["robots"]),
                )
                lines.append("| " + " | ".join(str(cell).replace("|", "\\|") for cell in cells) + " |")
        templates = result.get("topic_templates") or []
        if templates:
            lines.extend(["", "## Topic templates", ""])
            for item in templates:
                lines.append(f"- `{item['template']}` (variables: {', '.join(item['variables'])})")
        lines.extend(["", "## Unresolved", ""])
        if result.get("unresolved"):
            lines.extend([f"Unresolved names: {len(result['unresolved'])}", ""])
        for item in result.get("unresolved", []):
            lines.append(f"- `{item['source_location']['path']}`: `{item['field']}`. {item['reason']}")
        return "\n".join(lines) + "\n"

    def analyze(self, request: AnalysisRequest) -> AnalysisResult:
        if Path(request.repository_root).resolve() != self.git.root.resolve():
            return AnalysisResult("failure", (self._diagnostic("repository_mismatch", "analysis request does not identify the injected repository root.", configured_value=str(request.repository_root)),))
        context, context_diagnostics, available, setup_result = self._context(request)
        if setup_result is not None and not available:
            # Carries the confirmation payload or the branch owner without touching the tree.
            outcome = (
                "subfolder_confirmation_required"
                if setup_result.outcome == "subfolder_confirmation_required"
                else "failure"
            )
            return AnalysisResult(
                outcome,
                context_diagnostics,
                migration_branch=None,
                committed=False,
                data=setup_result.data,
            )
        if not available or context is None:
            return AnalysisResult("failure", context_diagnostics, migration_branch=None, committed=False)
        state = _AnalysisState([], [], list(context_diagnostics), [], set(), set(), {})
        # Rescan first, so a TODO resolved since the last stage is not reported open.
        try:
            open_todos = scan_todo_markers(self.filesystem)
        except Exception:
            open_todos = []
        branch_failure = self._ensure_branch(context)
        if branch_failure is not None:
            return AnalysisResult(
                "failure",
                tuple(state.diagnostics) + tuple(branch_failure.diagnostics),
                context.migration_branch,
                False,
            )
        try:
            paths = [
                path.as_posix()
                for path in self.filesystem.walk(".")
                if ".git" not in path.parts and not (path.parts and path.parts[0] == "migration")
            ]
        except Exception as exc:
            state.diagnostics.append(self._diagnostic("workspace_walk_failed", "the workspace could not be walked.", cause=str(exc)))
            paths = []
        for relative in sorted(paths):
            category = self._category(relative)
            if not category:
                continue
            if category == "fleet_configuration":
                self._inventory(
                    state,
                    relative,
                    category,
                    parser="safe-yaml" if Path(relative).suffix.lower() in _YAML_SUFFIXES else "structured",
                )
                try:
                    source = self.filesystem.read_text(relative)
                except Exception as exc:
                    state.fleet_configuration.append(FleetConfigRecord(
                        relative,
                        unresolved_reason=f"format could not be determined: {exc}",
                        source_location=SourceLocation(relative),
                    ))
                    self._record_unresolved(state, relative, "fleet configuration format", str(exc))
                else:
                    suffix = Path(relative).suffix.lower()
                    if suffix in _YAML_SUFFIXES:
                        try:
                            data = self.yaml_parser.parse(source, path=relative)
                            self._config_data(state, relative, data)
                            state.fleet_configuration.append(FleetConfigRecord(
                                relative, detected_format="yaml", source_location=SourceLocation(relative)
                            ))
                        except Exception as exc:
                            state.fleet_configuration.append(FleetConfigRecord(
                                relative,
                                unresolved_reason=f"format could not be determined: {exc}",
                                source_location=SourceLocation(relative),
                            ))
                            self._record_unresolved(state, relative, "fleet configuration format", str(exc))
                    else:
                        self._fleet_config_record(state, relative)
            else:
                self._read_and_parse(state, relative, category)
        self._apply_compose_robots(state)
        self._apply_map_yaml(state)
        fleet = self._build_fleet(state, request)
        outcome = stage_outcome(len(state.unresolved))
        payload: dict[str, Any] = {
            "schema_version": 1,
            "outcome": outcome,
            "unresolved_count": len(state.unresolved),
            "topic_templates": sorted(state.templates.values(), key=lambda item: item["template"]),
            "open_todos": [item.to_dict() for item in open_todos],
            "migration_branch": context.migration_branch,
            "inventory": sorted(state.inventory, key=lambda item: (str(item.get("path", "")), str(item.get("category", "")), str(item.get("name", "")))),
            "fleet_interface": fleet.to_dict(),
            "unresolved": sorted(state.unresolved, key=lambda item: (item["source_location"]["path"], item["field"], item["reason"])),
            "diagnostics": [diagnostic.to_dict() for diagnostic in state.diagnostics],
        }
        table, table_failure = self._dependency_table(state, paths, payload)
        if table is not None:
            payload["jazzy_dependencies"] = table.to_dict()
        if table_failure is not None:
            state.diagnostics.append(table_failure)
            outcome = "failure"
            payload["outcome"] = outcome
            payload["diagnostics"] = [diagnostic.to_dict() for diagnostic in state.diagnostics]
        try:
            if table_failure is None:
                self.filesystem.write_text_atomic("migration/analysis.json", json.dumps(payload, indent=2, sort_keys=True) + "\n")
                self.filesystem.write_text_atomic("migration/analysis.md", self._markdown(payload))
                self.filesystem.write_text_atomic("migration/fleet/fleet-interface.yaml", self._yaml(fleet.to_dict()))
        except Exception as exc:
            state.diagnostics.append(self._diagnostic("artifact_write_failed", "analysis artifacts could not be written.", cause=str(exc)))
            outcome = "failure"
            payload["outcome"] = outcome
            payload["diagnostics"] = [diagnostic.to_dict() for diagnostic in state.diagnostics]
            # A write failure may have left one or more artifacts; StageCommitter
            # is still invoked so existing artifacts and pending fixes are kept.
        commit = self.stage_committer.commit(context, "analyze", outcome, _ANALYSIS_ARTIFACTS)
        # Reported in the result only; analysis.json is already written.
        stale_note = (getattr(setup_result, "data", None) or {}).get("stale_record_moved")
        if stale_note:
            payload["stale_record_moved"] = stale_note
        diagnostics = tuple(state.diagnostics) + tuple(commit.diagnostics)
        if not commit.committed:
            return AnalysisResult("failure", diagnostics, context.migration_branch, False, payload, fleet, tuple(payload["inventory"]))
        return AnalysisResult(outcome, diagnostics, context.migration_branch, True, payload, fleet, tuple(payload["inventory"]))

    def _dependency_table(self, state: _AnalysisState, paths: Sequence[str], payload: Mapping[str, Any]):
        """Return (table, None) or (None, error diagnostic) when the snapshot or a manifest fails."""
        try:
            snapshot = load_jazzy_snapshot()
        except JazzySnapshotError as exc:
            return None, self._diagnostic("jazzy_snapshot_unavailable", f"the Jazzy snapshot could not be loaded: {exc}", cause=str(exc))
        manifests = sorted(path for path in paths if Path(path).name.lower() == "package.xml" and "migration" not in Path(path).parts[:1])
        texts: dict[str, str] = {}
        for path in manifests:
            try:
                texts[path] = self.filesystem.read_text(path)
            except Exception as exc:
                return None, self._diagnostic("package_xml_unreadable", f"{path} could not be read for the Jazzy dependencies table.", path=path, cause=str(exc))
        from doctor_ros.chart.packages import PackageIndex, robot_packages  # local: avoids an import cycle

        try:
            robots = robot_packages(payload, PackageIndex(manifests, texts))
            return build_dependency_table(texts, snapshot, robots), None
        except DependencyManifestError as exc:
            return None, self._diagnostic("package_xml_unparsable", f"{exc.path} could not be parsed for the Jazzy dependencies table.", path=exc.path, cause=exc.cause)

    def _ensure_branch(self, context: StageContext):
        ensure = getattr(self.stage_committer, "_ensure_migration_branch", None)
        if ensure is not None:
            return ensure(context, "analyze")
        if self.git.active_branch() != context.migration_branch:
            dirty = self.git.dirty_paths()
            if dirty:
                return self.stage_committer._failure("analyze", "dirty_working_tree", "cannot switch to the recorded migration branch with affected paths.", path=dirty[0])
            try:
                self.git.checkout(context.migration_branch)
            except Exception as exc:
                return self.stage_committer._failure("analyze", "migration_branch_checkout_failed", "the recorded migration branch could not be checked out.", cause=str(exc))
        return None


__all__ = [
    "AnalysisService",
    "CppTreeSitterParser",
    "NamespaceAwareXmlParser",
    "PythonAstParser",
    "SafeYamlParser",
]
