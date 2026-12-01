"""Local, dependency-free MCP server for Doctor ROS.

The server implements the MCP JSON-RPC stdio transport directly so the
published package has no network, credential, or language-model dependency.
Each request creates a fresh service graph by default.  Service methods return
structured domain results; this adapter owns only protocol translation.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, IO, Mapping, Sequence

from doctor_ros import __version__
from doctor_ros.domain.branches import InvalidBranchName, validate_branch_name
from doctor_ros.domain.models import (
    AnalysisRequest,
    BuildConfiguration,
    BuildRequest,
    Diagnostic,
    MigrationRequest,
    ServiceResult,
    StageContext,
)
from doctor_ros.domain.deploy import DEPLOY_TARGETS, DeployRequest
from doctor_ros.domain.fleet_profile import FleetConfigRequest
from doctor_ros.domain.verification import VerifyRequest
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.ports.git_layout import RepositoryNotFound
from doctor_ros.ports.state_store import state_store_for
from doctor_ros.services.repository import missing_repository_diagnostic, resolve_repository
from doctor_ros.serialization import deploy_summary, fleet_config_summary, verification_summary
from doctor_ros.services.build import DEFAULT_JAZZY_IMAGE
from doctor_ros.services.staging import StageContextError, StageContextLoader
from doctor_ros.services.wiring import create_service_bundle


TOOL_NAMES = ("analyze", "migrate", "build", "verify", "fleet_config", "deploy")

INSTRUCTIONS = (
    "Keep every message to the user short and precise. "
    "Report results as one line (stage, result, key numbers) plus at most 5 short bullets "
    "(failures with file and line, decisions needed, paths to open, next step), "
    "explain in 1 to 3 plain sentences, and report errors as what failed, where and what to do next. "
    "Ask only when blocked, one question at a time with the recommended option first, "
    "and never restate the request, recap steps, add a closing summary or paste raw tool JSON "
    "(point to the file under migration/ instead)."
)


@dataclass
class ServiceContainer:
    """The shared services used by one MCP request."""

    analysis: Any
    migration: Any
    build: Any
    # No tool returns a scope status any more; the slot keeps the positional
    # container layout of earlier callers.
    scope: Any = None
    verify: Any = None
    fleet_config: Any = None
    deploy: Any = None


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_schema: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": _jsonable(self.input_schema),
        }


class MCPError(ValueError):
    """An error that maps to a JSON-RPC error response."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


_COMMON_PROPERTIES: dict[str, Any] = {
    "repository": {"type": "string", "description": "Migration repository root."},
    "branch": {"type": "string", "description": "Alternative branch for analyze or recorded branch for later stages."},
    "state": {"type": "string", "description": "Optional path to the authoritative migration state file."},
    "robot_id": {"type": "string", "description": "Optional source robot identifier."},
}


def _schema(*, build: bool = False, verify: bool = False, fleet_config: bool = False,
            deploy: bool = False, analyze: bool = False) -> dict[str, Any]:
    properties: dict[str, Any] = dict(_COMMON_PROPERTIES)
    if deploy:
        properties["target"] = {
            "type": "string", "enum": list(DEPLOY_TARGETS), "default": "site",
            "description": "Deployment target. 'site' writes on-site rollout files; 'aws' is not supported yet "
                           "and is rejected without writing anything.",
        }
    if fleet_config:
        properties["config_paths"] = {
            "type": "array", "items": {"type": "string"},
            "description": "Repository-relative user fleet configuration files whose values were written into "
                           "migration/fleet/fleet-profile.yaml. They are never parsed.",
        }
    if verify:
        properties.update({
            "robots": {"type": "array", "items": {"type": "string"},
                       "description": "Robots to verify; default is every robot in the Fleet Interface."},
            "record_baseline": {"type": "boolean",
                                "description": "Record the ROS 1 baseline from the baseline commit first."},
            "import_bag": {"type": "string", "description": "Existing ROS 1 bag to use as the baseline (one robot)."},
            "repair_cycle": {"type": "boolean",
                             "description": "Count this run as a self-repair attempt (at most three per robot)."},
            "runtime": {"type": "string", "enum": ["docker", "podman"]},
        })
    if build:
        properties.update({
            "runtime": {"type": "string", "enum": ["docker", "podman"]},
            "image": {"type": "string"},
            "workspace_mount": {"type": "string"},
            "output_mode": {"type": "string", "enum": ["external_volume", "gitignored_paths"]},
            "workspace_layout": {"type": "string", "enum": ["auto", "catkin_workspace", "single_package"]},
            "package_name": {"type": "string"},
            "env": {"type": "object", "additionalProperties": {"type": "string"}},
        })
    if analyze:
        properties["confirm_subfolder"] = {
            "type": "boolean", "default": False,
            "description": "Set to true after the user confirms that the repository folder, a subfolder of a "
                           "larger Git repository, is the fleet root. Used after subfolder_confirmation_required.",
        }
    return {"type": "object", "properties": properties, "additionalProperties": False}


_TOOL_DEFINITIONS = (
    ToolDefinition("analyze", "Inventory a ROS 1 migration workspace.", _schema(analyze=True)),
    ToolDefinition("migrate", "Apply deterministic ROS 1 to ROS 2 migration rules.", _schema()),
    ToolDefinition("build", "Build migrated ROS 2 source in a configured Jazzy container.", _schema(build=True)),
    ToolDefinition(
        "verify",
        "Verify migrated robots against their recorded ROS 1 baseline: replay, graph, QoS and a "
        "headless Gazebo Harmonic navigation scenario. Use record_baseline to record the baseline first.",
        _schema(verify=True),
    ),
    ToolDefinition(
        "fleet_config",
        "Generate Open-RMF fleet configuration from migration/fleet/fleet-profile.yaml. Without a profile it "
        "writes a skeleton from the Fleet Interface; otherwise it checks provenance, applies documented "
        "defaults, validates the nav graph, robots, chargers, lanes and task types, and lists unsupported "
        "rules in migration/fleet/assumptions.md.",
        _schema(fleet_config=True),
    ),
    ToolDefinition(
        "deploy",
        "Write on-site rollout files under migration/deploy/ for robots with a PASS or PARTIAL verify verdict "
        "and a fresh successful fleet_config: a ros1_bridge mapping for robots still on ROS 1, DDS discovery and "
        "domain settings, QoS profiles, a one-robot-at-a-time rollout plan with rollback and the simulated fleet "
        "demo. It only writes files. Target aws is not supported yet.",
        _schema(deploy=True),
    ),
)
_TOOL_BY_NAME = {tool.name: tool for tool in _TOOL_DEFINITIONS}


def create_services(repository_root: Path) -> ServiceContainer:
    """Create an isolated service graph for a single request."""

    return ServiceContainer(**create_service_bundle(GitRepositoryAdapter(repository_root)))


def _jsonable(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return _jsonable(value.to_dict())
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _service(container: Any, name: str) -> Any:
    aliases = {
        "analysis": ("analysis", "analysis_service"),
        "migration": ("migration", "migration_service"),
        "build": ("build", "build_service"),
        "verify": ("verify", "verify_service"),
        "fleet_config": ("fleet_config", "fleet_config_service"),
        "deploy": ("deploy", "deploy_service"),
    }
    if isinstance(container, Mapping):
        for alias in aliases[name]:
            if alias in container:
                return container[alias]
    else:
        for alias in aliases[name]:
            if hasattr(container, alias):
                return getattr(container, alias)
    raise MCPError(-32603, f"service container is missing {name}")


def _repository_root(arguments: Mapping[str, Any]) -> Path:
    value = arguments.get("repository", arguments.get("repository_root", arguments.get("repo", ".")))
    if not isinstance(value, str) or not value.strip():
        raise MCPError(-32602, "repository must be a non-empty string")
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise MCPError(-32602, f"repository root does not exist or is not a directory: {root}")
    return root


def _optional_string(arguments: Mapping[str, Any], name: str) -> str | None:
    value = arguments.get(name)
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise MCPError(-32602, f"{name} must be a non-empty string when provided")
    return value


def _optional_branch(arguments: Mapping[str, Any]) -> str | None:
    value = _optional_string(arguments, "branch")
    if value is not None:
        try:
            validate_branch_name(value)
        except InvalidBranchName as exc:
            raise MCPError(-32602, str(exc), {"code": "invalid_branch"}) from exc
    return value


def _state_path(root: Path, value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if not path.is_file():
        raise MCPError(-32602, f"migration state file does not exist: {path}")
    return path


def _load_context(root: Path, state_value: str | None) -> StageContext:
    try:
        state = _state_path(root, state_value)
        filesystem = FileSystemAdapter(root)
        loader = StageContextLoader(filesystem, state_store_for(GitRepositoryAdapter(root), filesystem))
        if state is not None:
            # A supplied state file may only restate the authoritative record.
            return loader.load_with_override(root, state.read_text(encoding="utf-8"))
        return loader.load(root)
    except MCPError:
        raise
    except StageContextError as exc:
        raise MCPError(-32602, str(exc), {"code": "invalid_stage_context"}) from exc
    except Exception as exc:
        raise MCPError(-32602, f"migration state is invalid: {exc}") from exc


def _validate_arguments(name: str, arguments: Any) -> dict[str, Any]:
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise MCPError(-32602, "tool arguments must be an object")
    allowed = set(_TOOL_BY_NAME[name].input_schema.get("properties", {}))
    # ``repository_root`` and ``repo`` are harmless aliases for clients that
    # use the domain request field rather than the CLI spelling.
    allowed.update({"repository_root", "repo"})
    unknown = sorted(set(arguments) - allowed)
    if unknown:
        raise MCPError(-32602, f"unknown tool argument: {unknown[0]}")
    return dict(arguments)


def _service_payload(tool_name: str, result: Any) -> dict[str, Any]:
    if isinstance(result, ServiceResult):
        payload = result.to_dict()
    else:
        payload = {
            "outcome": getattr(result, "outcome", "failure"),
            "diagnostics": _jsonable(getattr(result, "diagnostics", ())),
            "migration_branch": getattr(result, "migration_branch", None),
            "committed": bool(getattr(result, "committed", False)),
            "data": _jsonable(getattr(result, "data", {})),
        }
    payload = _jsonable(payload)
    outcome = payload.get("outcome", "failure")
    if outcome not in ("success", "failure", "incomplete", "subfolder_confirmation_required"):
        outcome = "failure"
    payload["outcome"] = outcome
    payload["completed"] = outcome == "success"
    payload["tool"] = tool_name
    for field in ("context", "fleet_interface", "inventory", "changes", "todos", "layout", "fix_attempts"):
        value = getattr(result, field, None)
        if value is not None:
            payload[field] = _jsonable(value)
    summary = verification_summary(result)
    if summary is not None:
        payload["verification"] = summary
    fleet_summary = fleet_config_summary(result)
    if fleet_summary is not None:
        payload["fleet_config"] = fleet_summary
    deploy = deploy_summary(result)
    if deploy is not None:
        payload["deploy"] = deploy
    return payload


def _missing_repository_payload(tool_name: str, root: Path) -> dict[str, Any]:
    diagnostic = missing_repository_diagnostic(root, stage=tool_name)
    return {
        "tool": tool_name,
        "outcome": "failure",
        "completed": False,
        "diagnostics": [diagnostic.to_dict()],
        "migration_branch": None,
        "committed": False,
        "data": {},
    }


def _fleet_config_request(context: StageContext, args: Mapping[str, Any]) -> FleetConfigRequest:
    paths = args.get("config_paths", [])
    if not isinstance(paths, list) or any(not isinstance(item, str) or not item.strip() for item in paths):
        raise MCPError(-32602, "config_paths must be a list of non-empty strings")
    return FleetConfigRequest(context, tuple(paths))


def _optional_bool(arguments: Mapping[str, Any], name: str) -> bool:
    value = arguments.get(name, False)
    if not isinstance(value, bool):
        raise MCPError(-32602, f"{name} must be a boolean")
    return value


def _verify_request(root: Path, context: StageContext, args: Mapping[str, Any]) -> VerifyRequest:
    robots = args.get("robots", [])
    if not isinstance(robots, list) or any(not isinstance(item, str) or not item.strip() for item in robots):
        raise MCPError(-32602, "robots must be a list of non-empty strings")
    robots = list(robots)
    robot_id = _optional_string(args, "robot_id")
    if robot_id:
        robots.append(robot_id)
    runtime = args.get("runtime", "docker")
    if runtime not in ("docker", "podman"):
        raise MCPError(-32602, "runtime must be docker or podman")
    import_bag = _optional_string(args, "import_bag")
    bag_path = None
    if import_bag is not None:
        bag_path = Path(import_bag).expanduser()
        bag_path = (bag_path if bag_path.is_absolute() else root / bag_path).resolve()
    return VerifyRequest(
        context,
        robot_ids=tuple(robots),
        record_baseline=_optional_bool(args, "record_baseline"),
        import_bag=bag_path,
        repair_cycle=_optional_bool(args, "repair_cycle"),
        runtime=runtime,
    )


def _deploy_target(args: Mapping[str, Any]) -> str:
    target = args.get("target", "site")
    if target not in DEPLOY_TARGETS:
        raise MCPError(-32602, "target must be site or aws")
    return target


def dispatch_tool(
    name: str,
    arguments: Mapping[str, Any] | None = None,
    services: Any | None = None,
    *,
    service_factory: Callable[[Path], Any] | None = None,
) -> dict[str, Any]:
    """Dispatch one tool directly to a shared service."""

    if name not in _TOOL_BY_NAME:
        raise MCPError(-32602, f"unknown tool: {name}")
    args = _validate_arguments(name, arguments)
    root = _repository_root(args)
    is_aws = name == "deploy" and _deploy_target(args) == "aws"
    if services is None and service_factory is None and not is_aws:
        try:
            resolve_repository(root)
        except RepositoryNotFound:
            return _missing_repository_payload(name, root)
    container = services if services is not None else (service_factory or create_services)(root)
    if is_aws:
        # Rejected before any state, Git or file access: aws is F9 (Spec 5).
        result = _service(container, "deploy").deploy(DeployRequest(None, "aws"))
    elif name == "analyze":
        result = _service(container, "analysis").analyze(
            AnalysisRequest(
                root,
                _optional_branch(args),
                _optional_string(args, "robot_id"),
                confirm_subfolder=_optional_bool(args, "confirm_subfolder"),
            )
        )
    else:
        branch = _optional_branch(args)
        context = _load_context(root, _optional_string(args, "state"))
        if branch is not None and branch != context.migration_branch:
            raise MCPError(-32602, "branch must match the recorded migration branch for this tool")
        if name == "migrate":
            result = _service(container, "migration").migrate(
                MigrationRequest(context, robot_id=_optional_string(args, "robot_id"))
            )
        elif name == "verify":
            result = _service(container, "verify").verify(_verify_request(root, context, args))
        elif name == "fleet_config":
            result = _service(container, "fleet_config").fleet_config(_fleet_config_request(context, args))
        elif name == "deploy":
            result = _service(container, "deploy").deploy(DeployRequest(context, _deploy_target(args)))
        else:
            runtime = args.get("runtime", "docker")
            image = args.get("image", DEFAULT_JAZZY_IMAGE)
            workspace_mount = args.get("workspace_mount", args.get("mount", str(root)))
            if not isinstance(runtime, str) or runtime not in ("docker", "podman"):
                raise MCPError(-32602, "runtime must be docker or podman")
            if not isinstance(image, str) or not image.strip():
                raise MCPError(-32602, "image must be a non-empty string")
            if not isinstance(workspace_mount, str) or not workspace_mount.strip():
                raise MCPError(-32602, "workspace_mount must be a non-empty string")
            output_mode = args.get("output_mode", "external_volume")
            workspace_layout = args.get("workspace_layout", "auto")
            if output_mode not in ("external_volume", "gitignored_paths"):
                raise MCPError(-32602, "output_mode must be external_volume or gitignored_paths")
            if workspace_layout not in ("auto", "catkin_workspace", "single_package"):
                raise MCPError(-32602, "workspace_layout is invalid")
            package_name = args.get("package_name")
            if package_name is not None and (not isinstance(package_name, str) or not package_name.strip()):
                raise MCPError(-32602, "package_name must be a non-empty string when provided")
            environment = args.get("env", {})
            if not isinstance(environment, Mapping) or any(
                not isinstance(key, str) or not isinstance(value, str) for key, value in environment.items()
            ):
                raise MCPError(-32602, "env must be an object containing string values")
            configuration = BuildConfiguration(
                runtime=runtime,
                image=image,
                workspace_mount=Path(workspace_mount).expanduser().resolve(),
                environment=dict(environment),
                output_mode=output_mode,
                workspace_layout=workspace_layout,
                package_name=package_name,
            )
            result = _service(container, "build").build(BuildRequest(context, configuration))
    return _service_payload(name, result)


def _text_result(payload: Mapping[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    text = json.dumps(_jsonable(payload), sort_keys=True, separators=(",", ":"))
    return {"content": [{"type": "text", "text": text}], "structuredContent": _jsonable(payload), "isError": is_error}


class MCPServer:
    """JSON-RPC MCP server with deterministic registration and stdio I/O."""

    def __init__(
        self,
        services: Any | None = None,
        *,
        service_factory: Callable[[Path], Any] | None = None,
    ):
        self._services = services
        self._service_factory = service_factory

    @property
    def tool_names(self) -> tuple[str, ...]:
        return TOOL_NAMES

    def list_tools(self) -> list[dict[str, Any]]:
        return [tool.to_dict() for tool in _TOOL_DEFINITIONS]

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        try:
            payload = dispatch_tool(
                name,
                arguments,
                self._services,
                service_factory=self._service_factory,
            )
            return _text_result(payload, is_error=payload.get("outcome") == "failure")
        except MCPError:
            raise
        except Exception as exc:
            payload = {
                "tool": name,
                "outcome": "failure",
                "completed": False,
                "diagnostics": [{"code": "service_exception", "message": f"{name} operation failed.", "cause": str(exc)}],
                "migration_branch": None,
                "committed": False,
                "data": {},
            }
            return _text_result(payload, is_error=True)

    def handle_request(self, request: Any) -> dict[str, Any] | None:
        if not isinstance(request, Mapping):
            return _rpc_error(None, -32600, "invalid request")
        request_id = request.get("id")
        if request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return _rpc_error(request_id, -32600, "invalid request") if "id" in request else None
        method = request["method"]
        params = request.get("params", {})
        if method == "notifications/initialized" or method == "notifications/cancelled":
            return None
        try:
            if method == "initialize":
                if params is not None and not isinstance(params, Mapping):
                    raise MCPError(-32602, "initialize params must be an object")
                result = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "doctor-ros-mcp", "version": __version__},
                    "instructions": INSTRUCTIONS,
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.list_tools()}
            elif method == "tools/call":
                if not isinstance(params, Mapping):
                    raise MCPError(-32602, "tools/call params must be an object")
                name = params.get("name")
                if not isinstance(name, str):
                    raise MCPError(-32602, "tools/call requires a tool name")
                result = self.call_tool(name, params.get("arguments", {}))
            else:
                return _rpc_error(request_id, -32601, f"method not found: {method}") if "id" in request else None
        except MCPError as exc:
            return _rpc_error(request_id, exc.code, str(exc), exc.data) if "id" in request else None
        except Exception as exc:  # protocol boundary must never emit a traceback
            return _rpc_error(request_id, -32603, "internal server error", str(exc)) if "id" in request else None
        return {"jsonrpc": "2.0", "id": request_id, "result": result} if "id" in request else None

    def run(self, input_stream: IO[Any] | None = None, output_stream: IO[Any] | None = None) -> int:
        input_stream = _binary_input(input_stream or sys.stdin)
        output_stream = output_stream or sys.stdout
        for message, framed in _read_messages(input_stream):
            try:
                # JSON-RPC bodies are UTF-8 bytes; never decode with the locale.
                request = json.loads(message.decode("utf-8"))
            except (TypeError, ValueError) as exc:
                response = _rpc_error(None, -32700, "parse error", str(exc))
            else:
                response = self.handle_request(request)
            if response is not None:
                _write_message(output_stream, response, framed=framed)
        return 0


def _rpc_error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = _jsonable(data)
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _binary_input(stream: IO[Any]) -> IO[bytes]:
    """Return a byte stream for *stream* so framing is independent of locale."""

    if isinstance(stream, io.TextIOBase):
        buffer = getattr(stream, "buffer", None)
        if buffer is not None:
            return buffer
        # In-memory text streams have no byte buffer; their text is UTF-8 encoded.
        return io.BytesIO(stream.read().encode("utf-8"))
    return stream


def _read_messages(stream: IO[bytes]):
    """Read newline-delimited MCP messages and byte-accurate Content-Length frames."""

    while True:
        first = stream.readline()
        if not first:
            return
        if first.lower().startswith(b"content-length:"):
            try:
                length = int(first.split(b":", 1)[1].strip())
            except ValueError:
                yield first, True
                continue
            while True:
                header = stream.readline()
                if not header or header in (b"\n", b"\r\n"):
                    break
            yield stream.read(length), True
        else:
            yield first.strip(), False


def _write_message(stream: IO[Any], response: Mapping[str, Any], *, framed: bool) -> None:
    payload = json.dumps(response, sort_keys=True, separators=(",", ":")).encode("utf-8")
    data = (b"Content-Length: %d\r\n\r\n" % len(payload) + payload) if framed else payload + b"\n"
    if isinstance(stream, io.TextIOBase):
        buffer = getattr(stream, "buffer", None)
        if buffer is None:
            stream.write(data.decode("utf-8"))
            stream.flush()
            return
        stream.flush()
        buffer.write(data)
        buffer.flush()
        return
    stream.write(data)
    stream.flush()


def main(argv: Sequence[str] | None = None) -> int:
    """Start the local MCP server; command-line arguments are intentionally unused."""

    parser = argparse.ArgumentParser(prog="doctor-ros-mcp", description="Local Doctor ROS MCP stdio server")
    parser.parse_args(argv)
    return MCPServer().run()


__all__ = [
    "MCPError",
    "MCPServer",
    "ServiceContainer",
    "TOOL_NAMES",
    "ToolDefinition",
    "create_services",
    "dispatch_tool",
    "main",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
