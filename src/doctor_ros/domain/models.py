"""Side-effect-free domain models shared by all Doctor ROS adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Mapping

from .paths import normalize_repository_relative_path

Outcome = Literal["success", "failure", "incomplete", "subfolder_confirmation_required"]
Topology = Literal["shared_ros_master", "multiple_ros_masters", "unresolved"]
EndpointKind = Literal["topic", "service", "action"]
Scope = Literal["robot", "fleet"]
ChangeStatus = Literal["changed", "unchanged", "todo"]
RuntimeName = Literal["docker", "podman"]
OutputMode = Literal["external_volume", "gitignored_paths"]
WorkspaceKind = Literal["catkin_workspace", "single_package"]


def _non_empty(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _tuple_strings(values: tuple[str, ...] | list[str] | None, name: str) -> tuple[str, ...]:
    result = tuple(values or ())
    if any(not isinstance(value, str) or not value for value in result):
        raise ValueError(f"{name} must contain non-empty strings")
    return result


@dataclass(frozen=True)
class SourceLocation:
    path: str
    line: int | None = None
    column: int | None = None

    def __post_init__(self) -> None:
        _non_empty(self.path, "path")
        if self.line is not None and self.line < 1:
            raise ValueError("line must be one-based")
        if self.column is not None and self.column < 1:
            raise ValueError("column must be one-based")

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "line": self.line, "column": self.column}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourceLocation":
        return cls(str(data["path"]), data.get("line"), data.get("column"))


@dataclass(frozen=True)
class RepositorySnapshot:
    root: Path
    active_branch: str
    local_branches: frozenset[str]
    head_commit: str
    staged_paths: tuple[str, ...] = ()
    unstaged_paths: tuple[str, ...] = ()
    untracked_paths: tuple[str, ...] = ()
    tracked_file_hashes: Mapping[str, str] = field(default_factory=dict)
    branch_heads: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _non_empty(self.active_branch, "active_branch")
        _non_empty(self.head_commit, "head_commit")
        object.__setattr__(self, "local_branches", frozenset(self.local_branches))
        for name in ("staged_paths", "unstaged_paths", "untracked_paths"):
            object.__setattr__(self, name, tuple(sorted(_tuple_strings(getattr(self, name), name))))
        object.__setattr__(self, "tracked_file_hashes", dict(self.tracked_file_hashes))
        object.__setattr__(self, "branch_heads", dict(self.branch_heads))

    @property
    def dirty_paths(self) -> tuple[str, ...]:
        return tuple(
            sorted(set(self.staged_paths) | set(self.unstaged_paths) | set(self.untracked_paths))
        )

    @property
    def is_clean(self) -> bool:
        return not self.dirty_paths

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "active_branch": self.active_branch,
            "local_branches": sorted(self.local_branches),
            "head_commit": self.head_commit,
            "staged_paths": list(self.staged_paths),
            "unstaged_paths": list(self.unstaged_paths),
            "untracked_paths": list(self.untracked_paths),
            "tracked_file_hashes": dict(self.tracked_file_hashes),
            "branch_heads": dict(self.branch_heads),
        }


@dataclass(frozen=True)
class StageContext:
    repository_root: Path
    source_branch: str
    migration_branch: str
    baseline_commit: str

    def __post_init__(self) -> None:
        _non_empty(self.source_branch, "source_branch")
        _non_empty(self.migration_branch, "migration_branch")
        _non_empty(self.baseline_commit, "baseline_commit")
        if self.source_branch == self.migration_branch:
            raise ValueError("source_branch and migration_branch must differ")

    def to_dict(self) -> dict[str, Any]:
        return {
            "repository_root": str(self.repository_root),
            "source_branch": self.source_branch,
            "migration_branch": self.migration_branch,
            "baseline_commit": self.baseline_commit,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "StageContext":
        return cls(
            Path(str(data["repository_root"])),
            str(data["source_branch"]),
            str(data["migration_branch"]),
            str(data["baseline_commit"]),
        )

    @classmethod
    def from_setup_state(cls, repository_root: Path, state: "SetupState") -> "StageContext":
        """Build a later-stage context from the authoritative setup facts."""
        if not state.clean_working_tree:
            raise ValueError("setup state must record a clean working tree")
        if state.setup_outcome != "success":
            raise ValueError("setup state must record successful setup")
        return cls(
            repository_root=repository_root,
            source_branch=state.source_branch,
            migration_branch=state.migration_branch,
            baseline_commit=state.baseline_commit,
        )


def _no_object_repr(value: Any) -> Any:
    """Replace a Python object repr such as ``<ast.Name object at 0x..>`` with ``unresolved``."""
    if isinstance(value, str) and value.startswith("<") and " object at 0x" in value:
        return "unresolved"
    return value


@dataclass(frozen=True)
class InterfaceEndpoint:
    kind: EndpointKind
    name: str
    message_type: str | None = None
    qos: Mapping[str, str] = field(default_factory=dict)
    robot_id: str | None = None
    scope: Scope = "robot"
    source_location: SourceLocation = field(default_factory=lambda: SourceLocation("unknown"))

    def __post_init__(self) -> None:
        if self.kind not in ("topic", "service", "action"):
            raise ValueError(f"unsupported endpoint kind: {self.kind}")
        _non_empty(self.name, "name")
        if self.scope not in ("robot", "fleet"):
            raise ValueError(f"unsupported endpoint scope: {self.scope}")
        if self.scope == "robot" and not self.robot_id:
            raise ValueError("robot-scoped endpoint requires robot_id")
        if self.scope == "fleet" and self.robot_id is not None:
            raise ValueError("fleet-scoped endpoint cannot have robot_id")
        object.__setattr__(self, "qos", {str(k): _no_object_repr(v) for k, v in dict(self.qos).items()})

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "message_type": self.message_type,
            "qos": dict(self.qos),
            "robot_id": self.robot_id,
            "scope": self.scope,
            "source_location": self.source_location.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "InterfaceEndpoint":
        return cls(
            kind=data["kind"],
            name=str(data["name"]),
            message_type=data.get("message_type"),
            qos=data.get("qos", {}),
            robot_id=data.get("robot_id"),
            scope=data.get("scope", "robot"),
            source_location=SourceLocation.from_dict(data["source_location"]),
        )


@dataclass(frozen=True)
class RobotInterface:
    robot_id: str
    namespace: str | None = None
    frames: tuple[str, ...] = ()
    capabilities: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    endpoints: tuple[InterfaceEndpoint, ...] = ()
    source_locations: tuple[SourceLocation, ...] = ()

    def __post_init__(self) -> None:
        _non_empty(self.robot_id, "robot_id")
        object.__setattr__(self, "frames", _tuple_strings(self.frames, "frames"))
        object.__setattr__(self, "endpoints", tuple(self.endpoints))
        object.__setattr__(self, "source_locations", tuple(self.source_locations))
        object.__setattr__(
            self,
            "capabilities",
            {str(key): tuple(values) for key, values in self.capabilities.items()},
        )
        if any(endpoint.scope != "robot" or endpoint.robot_id != self.robot_id for endpoint in self.endpoints):
            raise ValueError("robot endpoints must belong to this robot")

    def to_dict(self) -> dict[str, Any]:
        return {
            "robot_id": self.robot_id,
            "namespace": self.namespace,
            "frames": list(self.frames),
            "capabilities": {key: list(value) for key, value in self.capabilities.items()},
            "endpoints": [endpoint.to_dict() for endpoint in self.endpoints],
            "source_locations": [location.to_dict() for location in self.source_locations],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RobotInterface":
        return cls(
            robot_id=str(data["robot_id"]),
            namespace=data.get("namespace"),
            frames=tuple(data.get("frames", ())),
            capabilities={key: tuple(value) for key, value in data.get("capabilities", {}).items()},
            endpoints=tuple(InterfaceEndpoint.from_dict(item) for item in data.get("endpoints", ())),
            source_locations=tuple(
                SourceLocation.from_dict(item) for item in data.get("source_locations", ())
            ),
        )


@dataclass(frozen=True)
class FleetConfigRecord:
    path: str
    detected_format: str | None = None
    unresolved_reason: str | None = None
    source_location: SourceLocation | None = None

    def __post_init__(self) -> None:
        _non_empty(self.path, "path")
        if not self.detected_format and not self.unresolved_reason:
            raise ValueError("fleet configuration needs a format or unresolved reason")
        if self.detected_format and self.unresolved_reason:
            raise ValueError("fleet configuration cannot be both resolved and unresolved")

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "detected_format": self.detected_format,
            "unresolved_reason": self.unresolved_reason,
            "source_location": self.source_location.to_dict() if self.source_location else None,
        }


@dataclass(frozen=True)
class FleetInterface:
    topology: Topology
    robots: tuple[RobotInterface, ...] = ()
    fleet_endpoints: tuple[InterfaceEndpoint, ...] = ()
    fleet_configuration: tuple[FleetConfigRecord, ...] = ()

    def __post_init__(self) -> None:
        if self.topology not in ("shared_ros_master", "multiple_ros_masters", "unresolved"):
            raise ValueError(f"unsupported topology: {self.topology}")
        object.__setattr__(self, "robots", tuple(self.robots))
        object.__setattr__(self, "fleet_endpoints", tuple(self.fleet_endpoints))
        object.__setattr__(self, "fleet_configuration", tuple(self.fleet_configuration))
        if any(endpoint.scope != "fleet" or endpoint.robot_id is not None for endpoint in self.fleet_endpoints):
            raise ValueError("fleet_endpoints must be fleet-scoped")
        robot_ids = [robot.robot_id for robot in self.robots]
        if len(robot_ids) != len(set(robot_ids)):
            raise ValueError("robot_id values must be unique")

    @property
    def is_single_robot(self) -> bool:
        return len(self.robots) == 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "topology": self.topology,
            "robots": [robot.to_dict() for robot in self.robots],
            "fleet_endpoints": [endpoint.to_dict() for endpoint in self.fleet_endpoints],
            "fleet_configuration": [record.to_dict() for record in self.fleet_configuration],
        }


@dataclass(frozen=True)
class MigrationChange:
    rule_id: str
    source_path: str
    output_path: str
    status: ChangeStatus
    reason: str | None = None
    robot_id: str | None = None

    def __post_init__(self) -> None:
        _non_empty(self.rule_id, "rule_id")
        _non_empty(self.source_path, "source_path")
        _non_empty(self.output_path, "output_path")
        if self.status not in ("changed", "unchanged", "todo"):
            raise ValueError(f"unsupported migration status: {self.status}")
        if self.status == "changed" and self.reason is not None:
            raise ValueError("changed migration entries cannot have a reason")
        if self.status != "changed" and not self.reason:
            raise ValueError("unchanged and todo entries require a reason")

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class TodoMarker:
    rule_id: str
    source_path: str
    reason: str
    robot_id: str | None = None
    # Dependency rename markers also carry these as separate fields, so
    # changes.json stays machine readable. They are omitted when unset.
    ros1_name: str | None = None
    ros2_target: str | None = None
    doc_url: str | None = None

    def __post_init__(self) -> None:
        _non_empty(self.rule_id, "rule_id")
        _non_empty(self.source_path, "source_path")
        _non_empty(self.reason, "reason")

    def to_dict(self) -> dict[str, Any]:
        data = self.__dict__.copy()
        for key in ("ros1_name", "ros2_target", "doc_url"):
            if data[key] is None:
                del data[key]
        return data


@dataclass(frozen=True)
class WorkspaceLayout:
    kind: WorkspaceKind
    package_name: str | None
    source_root: Path
    container_source_path: str

    def __post_init__(self) -> None:
        if self.kind not in ("catkin_workspace", "single_package"):
            raise ValueError(f"unsupported workspace kind: {self.kind}")
        if self.kind == "single_package" and not self.package_name:
            raise ValueError("single package layout requires package_name")
        if not self.container_source_path.startswith("/"):
            raise ValueError("container_source_path must be absolute")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "package_name": self.package_name,
            "source_root": str(self.source_root),
            "container_source_path": self.container_source_path,
        }


@dataclass(frozen=True)
class BuildConfiguration:
    runtime: RuntimeName
    image: str
    workspace_mount: Path
    environment: Mapping[str, str] = field(default_factory=dict)
    output_mode: OutputMode = "external_volume"
    workspace_layout: Literal["auto", "catkin_workspace", "single_package"] = "auto"
    package_name: str | None = None

    def __post_init__(self) -> None:
        if self.runtime not in ("docker", "podman"):
            raise ValueError(f"runtime must be docker or podman, got {self.runtime}")
        _non_empty(self.image, "image")
        if self.output_mode not in ("external_volume", "gitignored_paths"):
            raise ValueError(f"unsupported output_mode: {self.output_mode}")
        if self.workspace_layout not in ("auto", "catkin_workspace", "single_package"):
            raise ValueError(f"unsupported workspace_layout: {self.workspace_layout}")
        object.__setattr__(self, "environment", dict(self.environment))

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime": self.runtime,
            "image": self.image,
            "workspace_mount": str(self.workspace_mount),
            "environment": dict(self.environment),
            "output_mode": self.output_mode,
            "workspace_layout": self.workspace_layout,
            "package_name": self.package_name,
        }


@dataclass(frozen=True)
class SetupRequest:
    repository_root: Path
    branch: str = "ros2-jazzy"
    confirm_subfolder: bool = False


@dataclass(frozen=True)
class AnalysisRequest:
    repository_root: Path
    branch: str | None = None
    robot_id: str | None = None
    confirm_subfolder: bool = False


@dataclass(frozen=True)
class MigrationRequest:
    context: StageContext
    robot_id: str | None = None
    fleet_interface: FleetInterface | None = None


@dataclass(frozen=True)
class BuildRequest:
    context: StageContext
    configuration: BuildConfiguration


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    path: str | None = None
    configured_value: str | None = None
    stage: str | None = None
    cause: str | None = None

    def __post_init__(self) -> None:
        _non_empty(self.code, "code")
        _non_empty(self.message, "message")

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class ScopeStatus:
    status: str = "out_of_scope_for_current_spec"
    message: str = "Feature behavior is outside the current foundation scope."

    def __post_init__(self) -> None:
        _non_empty(self.status, "status")
        _non_empty(self.message, "message")

    def to_dict(self) -> dict[str, str]:
        return {"status": self.status, "message": self.message}


@dataclass(frozen=True)
class ServiceResult:
    outcome: Outcome
    diagnostics: tuple[Diagnostic, ...] = ()
    migration_branch: str | None = None
    committed: bool = False
    data: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.outcome not in ("success", "failure", "incomplete", "subfolder_confirmation_required"):
            raise ValueError(f"unsupported outcome: {self.outcome}")
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        object.__setattr__(self, "data", dict(self.data))

    @property
    def succeeded(self) -> bool:
        return self.outcome == "success"

    @property
    def process_success(self) -> bool:
        return self.outcome == "success"

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "diagnostics": [diagnostic.to_dict() for diagnostic in self.diagnostics],
            "migration_branch": self.migration_branch,
            "committed": self.committed,
            "data": dict(self.data),
        }


@dataclass(frozen=True)
class StageCommitResult(ServiceResult):
    """Result returned by the shared stage commit boundary."""

    @property
    def commit_id(self) -> str | None:
        value = self.data.get("commit")
        return str(value) if value is not None else None


@dataclass(frozen=True)
class SetupResult(ServiceResult):
    context: StageContext | None = None


@dataclass(frozen=True)
class AnalysisResult(ServiceResult):
    fleet_interface: FleetInterface | None = None
    inventory: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class MigrationResult(ServiceResult):
    changes: tuple[MigrationChange, ...] = ()
    todos: tuple[TodoMarker, ...] = ()


@dataclass(frozen=True)
class BuildResult(ServiceResult):
    layout: WorkspaceLayout | None = None
    fix_attempts: int = 0

    def __post_init__(self) -> None:
        super().__post_init__()
        if not 0 <= self.fix_attempts <= 3:
            raise ValueError("fix_attempts must be between zero and three")


@dataclass(frozen=True)
class SetupState:
    """The branch facts persisted by setup in both local and committed forms."""

    schema_version: int
    source_branch: str
    migration_branch: str
    baseline_commit: str
    clean_working_tree: bool
    doctor_ros_created_branch: bool
    setup_outcome: Outcome = "success"
    fleet_prefix: str = ""
    subfolder_confirmed: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("schema_version must be 1")
        _non_empty(self.source_branch, "source_branch")
        _non_empty(self.migration_branch, "migration_branch")
        _non_empty(self.baseline_commit, "baseline_commit")
        if self.source_branch == self.migration_branch:
            raise ValueError("source_branch and migration_branch must differ")
        if self.setup_outcome not in ("success", "failure", "incomplete"):
            raise ValueError(f"unsupported setup outcome: {self.setup_outcome}")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "source_branch": self.source_branch,
            "migration_branch": self.migration_branch,
            "baseline_commit": self.baseline_commit,
            "clean_working_tree": self.clean_working_tree,
            "doctor_ros_created_branch": self.doctor_ros_created_branch,
            "setup_outcome": self.setup_outcome,
        }
        # Only subfolder fleets carry these keys, so top-level state stays byte-identical.
        if self.fleet_prefix:
            data["fleet_prefix"] = self.fleet_prefix
            data["subfolder_confirmed"] = self.subfolder_confirmed
        return data

    def to_yaml(self) -> str:
        """Render the deliberately flat state schema without a YAML dependency."""
        return "".join(
            f"{key}: {str(value).lower() if isinstance(value, bool) else value}\n"
            for key, value in self.to_dict().items()
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SetupState":
        def boolean(name: str) -> bool:
            value = data[name]
            if isinstance(value, bool):
                return value
            if str(value).lower() in ("true", "yes", "1"):
                return True
            if str(value).lower() in ("false", "no", "0"):
                return False
            raise ValueError(f"{name} must be boolean")

        return cls(
            schema_version=int(data["schema_version"]),
            source_branch=str(data["source_branch"]),
            migration_branch=str(data["migration_branch"]),
            baseline_commit=str(data["baseline_commit"]),
            clean_working_tree=boolean("clean_working_tree"),
            doctor_ros_created_branch=boolean("doctor_ros_created_branch"),
            setup_outcome=str(data.get("setup_outcome", "success")),
            fleet_prefix=str(data.get("fleet_prefix", "")),
            subfolder_confirmed=(
                str(data.get("subfolder_confirmed", "false")).lower() in ("true", "yes", "1")
                if not isinstance(data.get("subfolder_confirmed"), bool)
                else bool(data["subfolder_confirmed"])
            ),
        )

    @classmethod
    def from_yaml(cls, text: str) -> "SetupState":
        values: dict[str, Any] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition(":")
            if not separator:
                raise ValueError("invalid setup state YAML")
            values[key.strip()] = value.strip()
        return cls.from_dict(values)


# MigrationState is a useful descriptive alias for callers that persist setup facts.
MigrationState = SetupState
