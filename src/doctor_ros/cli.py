"""The six-command Doctor ROS command-line adapter.

This module is deliberately a thin adapter.  It parses argv, creates one fresh
service bundle for an invocation, dispatches directly to a shared service, and
formats the structured result.  It never imports or starts the MCP adapter.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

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
from doctor_ros.ports.state_store import LEGACY_STATE_PATH, state_store_for
from doctor_ros.services.repository import missing_repository_diagnostic, resolve_repository
from doctor_ros.serialization import deploy_summary, fleet_config_summary, to_json, verification_summary
from doctor_ros.services.build import DEFAULT_JAZZY_IMAGE
from doctor_ros.services.staging import StageContextError, StageContextLoader
from doctor_ros.services.wiring import create_service_bundle

COMMANDS = ("analyze", "migrate", "build", "verify", "fleet-config", "deploy")
DASHBOARD_COMMAND = "start"


class CliError(ValueError):
    """A user-facing validation or dispatch error without a traceback."""

    def __init__(self, message: str, *, code: str = "invalid_arguments", path: str | None = None):
        super().__init__(message)
        self.code = code
        self.path = path


@dataclass
class ServiceContainer:
    """Fresh shared services for exactly one CLI invocation."""

    analysis: Any
    migration: Any
    build: Any
    # No command returns a scope status any more; the slot keeps the
    # positional container layout of earlier callers.
    scope: Any = None
    verify: Any = None
    fleet_config: Any = None
    deploy: Any = None


@dataclass(frozen=True)
class CLIResult:
    """The adapter result before it is written to stdout and stderr."""

    command: str
    exit_code: int
    payload: Mapping[str, Any]
    errors: tuple[str, ...] = ()


def _add_common_options(parser: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    default = argparse.SUPPRESS if suppress_defaults else "."
    parser.add_argument(
        "-r", "--repository", "--repo", dest="repository", default=default,
        help="migration repository root (default: current directory)",
    )
    parser.add_argument(
        "--branch", default=argparse.SUPPRESS if suppress_defaults else None,
        help="alternative or recorded migration branch name",
    )
    parser.add_argument(
        "--state", default=argparse.SUPPRESS if suppress_defaults else None,
        help="path to an authoritative migration state file",
    )
    parser.add_argument(
        "--output", choices=("text", "json"), default=argparse.SUPPRESS if suppress_defaults else "text",
        help="result format (default: text)",
    )
    parser.add_argument(
        "--json", "--machine-readable", dest="json_output", action="store_true",
        default=argparse.SUPPRESS if suppress_defaults else False,
        help="write the result as JSON",
    )
    parser.add_argument(
        "-y", "--yes", dest="yes", action="store_true",
        default=argparse.SUPPRESS if suppress_defaults else False,
        help="confirm that a fleet folder inside a larger Git repository is the fleet root",
    )


def _add_command_parser(subparsers: Any, name: str) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(name, help=f"{name} migration operation")
    _add_common_options(parser, suppress_defaults=True)
    parser.add_argument("--robot-id", default=None, help="source robot identifier")
    return parser


def build_parser() -> argparse.ArgumentParser:
    """Build the explicit six-command parser without importing MCP code."""

    parser = argparse.ArgumentParser(prog="doctor-ros", description="ROS 1 to ROS 2 migration services")
    _add_common_options(parser, suppress_defaults=False)
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    _add_command_parser(subparsers, "analyze")
    _add_command_parser(subparsers, "migrate")

    build = _add_command_parser(subparsers, "build")
    build.add_argument("--runtime", choices=("docker", "podman"), default="docker")
    build.add_argument("--image", default=DEFAULT_JAZZY_IMAGE)
    build.add_argument("--workspace-mount", "--mount", dest="workspace_mount", default=None)
    build.add_argument("--output-mode", choices=("external_volume", "gitignored_paths"), default="external_volume")
    build.add_argument("--workspace-layout", choices=("auto", "catkin_workspace", "single_package"), default="auto")
    build.add_argument("--package-name", default=None)
    build.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="container environment value")

    verify = _add_command_parser(subparsers, "verify")
    verify.add_argument("--robot", dest="robots", action="append", default=[], metavar="ROBOT_ID",
                        help="robot to verify (repeatable; default: every robot in the Fleet Interface)")
    verify.add_argument("--record-baseline", action="store_true",
                        help="record the ROS 1 baseline from the baseline commit before verifying")
    verify.add_argument("--import-bag", default=None, metavar="PATH",
                        help="use an existing ROS 1 bag as the baseline (one robot)")
    verify.add_argument("--repair-cycle", action="store_true",
                        help="count this run as a self-repair attempt (at most three per robot)")
    verify.add_argument("--runtime", choices=("docker", "podman"), default="docker")

    fleet_config = _add_command_parser(subparsers, "fleet-config")
    fleet_config.add_argument(
        "--config", dest="config_paths", action="append", default=[], metavar="PATH",
        help="user fleet configuration file whose values were written into fleet-profile.yaml "
             "(repeatable; repository-relative; never parsed by Doctor ROS)",
    )

    deploy = _add_command_parser(subparsers, "deploy")
    deploy.add_argument(
        "--target", choices=DEPLOY_TARGETS, default="site",
        help="deployment target (default: site; aws is not supported yet and is rejected)",
    )

    start = subparsers.add_parser(DASHBOARD_COMMAND, help="serve the local dashboard")
    start.add_argument("-r", "--repository", "--repo", dest="repository", default=argparse.SUPPRESS,
                       help="folder to scan for fleets (default: current directory)")
    start.add_argument("--port", default="8765", help="port on 127.0.0.1 (default: 8765)")
    return parser


def _diagnostic(code: str, message: str, *, command: str, path: str | None = None, cause: str | None = None) -> Diagnostic:
    return Diagnostic(code=code, message=message, path=path, cause=cause, stage=command)


def _error_result(command: str, diagnostic: Diagnostic) -> CLIResult:
    payload = {
        "command": command,
        "outcome": "failure",
        "completed": False,
        "diagnostics": [diagnostic.to_dict()],
        "migration_branch": None,
        "committed": False,
        "data": {},
    }
    return CLIResult(command, 1, payload, (diagnostic.message,))


def _repository_root(value: str) -> Path:
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise CliError(
            f"repository root does not exist or is not a directory: {root}",
            code="missing_repository",
            path=str(root),
        )
    try:
        resolve_repository(root)
    except RepositoryNotFound:
        diagnostic = missing_repository_diagnostic(root)
        raise CliError(diagnostic.message, code=diagnostic.code, path=str(root)) from None
    return root


def _validate_branch(value: str | None) -> None:
    if value is None:
        return
    try:
        validate_branch_name(value)
    except InvalidBranchName as exc:
        raise CliError(str(exc), code="invalid_branch") from exc


def _state_path(root: Path, value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if not path.is_file():
        raise CliError(f"migration state file does not exist: {path}", code="missing_state", path=str(path))
    return path


def _parse_environment(values: Sequence[str]) -> dict[str, str]:
    environment: dict[str, str] = {}
    for item in values:
        key, separator, value = item.partition("=")
        if not separator or not key or "\x00" in key or "\x00" in value:
            raise CliError(f"invalid environment assignment: {item!r}; expected KEY=VALUE")
        environment[key] = value
    return environment


def create_services(repository_root: Path) -> ServiceContainer:
    """Construct an isolated service graph for one command invocation."""

    # Each call creates every service anew and shares no mutable adapter state
    # across CLI invocations, which keeps in-process invocations repeatable.
    return ServiceContainer(**create_service_bundle(GitRepositoryAdapter(repository_root)))


def _service(container: Any, name: str) -> Any:
    if isinstance(container, Mapping):
        aliases = {"analysis": ("analysis", "analysis_service"), "migration": ("migration", "migration_service"), "build": ("build", "build_service"), "verify": ("verify", "verify_service"), "fleet_config": ("fleet_config", "fleet_config_service"), "deploy": ("deploy", "deploy_service")}
        for key in aliases[name]:
            if key in container:
                return container[key]
        raise CliError(f"service container is missing {name}")
    for key in (name, f"{name}_service"):
        if hasattr(container, key):
            return getattr(container, key)
    raise CliError(f"service container is missing {name}")


def _load_context(root: Path, state: Path | None) -> StageContext:
    filesystem = FileSystemAdapter(root)
    loader = StageContextLoader(filesystem, state_store_for(GitRepositoryAdapter(root), filesystem))
    if state is None:
        return loader.load(root)
    try:
        text = state.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(
            f"migration state file is invalid: {state}: {exc}",
            code="invalid_state",
            path=str(state),
        ) from exc
    # A supplied state file may only restate the authoritative record.
    return loader.load_with_override(root, text)


def _result_data(result: Any) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if isinstance(result, ServiceResult):
        data.update(result.to_dict())
    else:
        data.update({
            "outcome": getattr(result, "outcome", "failure"),
            "diagnostics": [_to_jsonable(item) for item in getattr(result, "diagnostics", ())],
            "migration_branch": getattr(result, "migration_branch", None),
            "committed": bool(getattr(result, "committed", False)),
            "data": _to_jsonable(getattr(result, "data", {})),
        })
    for name in ("context", "fleet_interface", "inventory", "changes", "todos", "layout", "fix_attempts"):
        value = getattr(result, name, None)
        if value is not None:
            data[name] = _to_jsonable(value)
    return data


def _to_jsonable(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return _to_jsonable(value.to_dict())
    if isinstance(value, Mapping):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _service_payload(command: str, result: Any) -> tuple[dict[str, Any], int, tuple[str, ...]]:
    result_data = _result_data(result)
    outcome = result_data.get("outcome", "failure")
    if outcome not in ("success", "failure", "incomplete", "subfolder_confirmation_required"):
        outcome = "failure"
    diagnostics = _to_jsonable(result_data.get("diagnostics", []))
    payload = {"command": command, **result_data, "outcome": outcome, "completed": outcome == "success"}
    summary = verification_summary(result)
    if summary is not None:
        payload["verification"] = summary
    fleet_summary = fleet_config_summary(result)
    if fleet_summary is not None:
        payload["fleet_config"] = fleet_summary
    deploy = deploy_summary(result)
    if deploy is not None:
        payload["deploy"] = deploy
    errors = tuple(
        str(item.get("message", item)) if isinstance(item, Mapping) else str(item)
        for item in diagnostics
    )
    return payload, 0 if outcome == "success" else 1, errors


def dispatch(
    arguments: argparse.Namespace,
    services: Any | None = None,
    *,
    service_factory: Callable[[Path], Any] | None = None,
    confirm_prompt: Callable[[Mapping[str, Any]], bool] | None = None,
) -> CLIResult:
    """Dispatch one parsed command directly to one shared service.

    ``confirm_prompt`` is only supplied for an interactive terminal; it receives the
    confirmation payload and returns whether the user accepted the subfolder.
    """

    command = getattr(arguments, "command", None)
    if command not in COMMANDS:
        diagnostic = _diagnostic("unknown_command", "unknown top-level command.", command=str(command))
        return _error_result(str(command or ""), diagnostic)

    try:
        _validate_branch(getattr(arguments, "branch", None))
        repository_value = getattr(arguments, "repository", ".")
        target = getattr(arguments, "target", "site") if command == "deploy" else None
        # Injected service graphs bring their own Git port, and the aws target is
        # rejected before any Git access, so neither needs a resolvable repository.
        if services is None and service_factory is None and target != "aws":
            root = _repository_root(repository_value)
        else:
            root = Path(repository_value).expanduser().resolve()
        state = None if target == "aws" else _state_path(root, getattr(arguments, "state", None))
        if services is None:
            services = (service_factory or create_services)(root)

        if command == "analyze":
            analysis = _service(services, "analysis")
            confirmed = bool(getattr(arguments, "yes", False))
            branch = getattr(arguments, "branch", None)
            robot_id = getattr(arguments, "robot_id", None)
            result = analysis.analyze(AnalysisRequest(root, branch, robot_id, confirm_subfolder=confirmed))
            if (
                getattr(result, "outcome", None) == "subfolder_confirmation_required"
                and confirm_prompt is not None
                and confirm_prompt(getattr(result, "data", {}))
            ):
                result = analysis.analyze(AnalysisRequest(root, branch, robot_id, confirm_subfolder=True))
        elif command == "migrate":
            context = _load_context(root, state)
            branch = getattr(arguments, "branch", None)
            if branch is not None and branch != context.migration_branch:
                raise CliError(
                    "--branch for migrate must match the recorded migration branch",
                    code="invalid_branch",
                )
            result = _service(services, "migration").migrate(
                MigrationRequest(context, robot_id=getattr(arguments, "robot_id", None))
            )
        elif command == "build":
            context = _load_context(root, state)
            branch = getattr(arguments, "branch", None)
            if branch is not None and branch != context.migration_branch:
                raise CliError(
                    "--branch for build must match the recorded migration branch",
                    code="invalid_branch",
                )
            runtime = getattr(arguments, "runtime", "docker")
            image = str(getattr(arguments, "image", DEFAULT_JAZZY_IMAGE)).strip()
            if not image:
                raise CliError("--image must not be empty")
            mount_value = getattr(arguments, "workspace_mount", None)
            mount = Path(mount_value).expanduser().resolve() if mount_value else root
            configuration = BuildConfiguration(
                runtime=runtime,
                image=image,
                workspace_mount=mount,
                environment=_parse_environment(getattr(arguments, "env", ())),
                output_mode=getattr(arguments, "output_mode", "external_volume"),
                workspace_layout=getattr(arguments, "workspace_layout", "auto"),
                package_name=getattr(arguments, "package_name", None),
            )
            result = _service(services, "build").build(BuildRequest(context, configuration))
        elif command == "verify":
            context = _load_context(root, state)
            branch = getattr(arguments, "branch", None)
            if branch is not None and branch != context.migration_branch:
                raise CliError(
                    "--branch for verify must match the recorded migration branch",
                    code="invalid_branch",
                )
            robots = list(getattr(arguments, "robots", None) or [])
            if getattr(arguments, "robot_id", None):
                robots.append(arguments.robot_id)
            import_bag = getattr(arguments, "import_bag", None)
            request = VerifyRequest(
                context,
                robot_ids=tuple(robots),
                record_baseline=bool(getattr(arguments, "record_baseline", False)),
                import_bag=Path(import_bag).expanduser().resolve() if import_bag else None,
                repair_cycle=bool(getattr(arguments, "repair_cycle", False)),
                runtime=getattr(arguments, "runtime", "docker"),
            )
            result = _service(services, "verify").verify(request)
        elif command == "fleet-config":
            context = _load_context(root, state)
            branch = getattr(arguments, "branch", None)
            if branch is not None and branch != context.migration_branch:
                raise CliError(
                    "--branch for fleet-config must match the recorded migration branch",
                    code="invalid_branch",
                )
            request = FleetConfigRequest(context, tuple(getattr(arguments, "config_paths", None) or ()))
            result = _service(services, "fleet_config").fleet_config(request)
        else:
            target = getattr(arguments, "target", "site")
            if target == "aws":
                # Rejected before any state, Git or file access: aws is F9 (Spec 5).
                result = _service(services, "deploy").deploy(DeployRequest(None, "aws"))
            else:
                context = _load_context(root, state)
                branch = getattr(arguments, "branch", None)
                if branch is not None and branch != context.migration_branch:
                    raise CliError(
                        "--branch for deploy must match the recorded migration branch",
                        code="invalid_branch",
                    )
                result = _service(services, "deploy").deploy(DeployRequest(context, target))

        payload, exit_code, errors = _service_payload(command, result)
        return CLIResult(command, exit_code, payload, errors)
    except CliError as exc:
        diagnostic = _diagnostic(exc.code, str(exc), command=command, path=exc.path)
        return _error_result(command, diagnostic)
    except StageContextError as exc:
        message = str(exc)
        code = "missing_state" if "missing" in message.lower() else "invalid_stage_context"
        diagnostic = _diagnostic(code, message, command=command, path=_state_display_path(arguments))
        return _error_result(command, diagnostic)
    except FileNotFoundError as exc:
        diagnostic = _diagnostic("missing_repository", str(exc), command=command)
        return _error_result(command, diagnostic)
    except ValueError as exc:
        diagnostic = _diagnostic("invalid_arguments", str(exc), command=command)
        return _error_result(command, diagnostic)
    except Exception as exc:
        diagnostic = _diagnostic("unexpected_error", f"{command} operation failed.", command=command, cause=str(exc))
        return _error_result(command, diagnostic)


def _state_display_path(arguments: argparse.Namespace) -> str:
    try:
        root = Path(getattr(arguments, "repository", ".")).expanduser().resolve()
        filesystem = FileSystemAdapter(root)
        return state_store_for(GitRepositoryAdapter(root), filesystem).display_path
    except Exception:
        return LEGACY_STATE_PATH


def _stdin_is_tty() -> bool:
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError):
        return False


def _prompt_for_subfolder(data: Mapping[str, Any]) -> bool:
    """Ask the user to confirm a fleet folder inside a larger Git repository."""
    lines = [
        "The fleet folder is a subfolder of a Git repository.",
        f"  Git top level: {data.get('git_top_level')}",
        f"  Fleet prefix: {data.get('fleet_prefix')}",
        f"  Proposed migration branch: {data.get('proposed_migration_branch')}",
    ]
    if data.get("leftover_git_dir"):
        lines.append(
            f"  Leftover folder: {data['leftover_git_dir']} (you can delete it, Doctor ROS will not)"
        )
    sys.stderr.write("\n".join(lines) + "\n")
    sys.stderr.write("Use this folder as the fleet root? [y/N] ")
    sys.stderr.flush()
    try:
        answer = input()
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _write_result(result: CLIResult, *, output: str, json_output: bool) -> None:
    machine = json_output or output == "json"
    if machine:
        sys.stdout.write(json.dumps(_to_jsonable(result.payload), sort_keys=True) + "\n")
    else:
        sys.stdout.write(f"{result.command}: {result.payload.get('outcome', 'failure')}\n")
        if result.payload.get("completed"):
            sys.stdout.write("completed: true\n")
        else:
            sys.stdout.write("completed: false\n")
        if "deploy" in result.payload:
            summary = result.payload["deploy"]
            sys.stdout.write(f"target: {summary['target']}\n")
            for gate in summary["gates"]:
                eligible = "eligible" if gate["eligible"] else f"blocked ({gate['reason']})"
                sys.stdout.write(f"{gate['robot_id']}: {gate['verdict']} {gate['stack']} {eligible}\n")
            for step in summary["rollout"]:
                sys.stdout.write(f"step {step['index']}: switch {step['robot_id']}\n")
            for item in summary["unsupported"]:
                sys.stdout.write(f"unsupported: {item['robot_id']}: {item['name']}: {item['reason']}\n")
            for path in [*summary["generated"], *summary["artifact_paths"]]:
                sys.stdout.write(f"artifact: {path}\n")
        elif "verification" in result.payload:
            summary = result.payload["verification"]
            sys.stdout.write(f"overall: {summary['overall']}\n")
            for robot_id, robot in summary["robots"].items():
                checks = ", ".join(f"{name}={verdict}" for name, verdict in robot["checks"].items())
                sys.stdout.write(f"{robot_id}: {robot['overall']} ({checks}) attempt={robot['attempt']}\n")
            for path in summary["artifact_paths"]:
                sys.stdout.write(f"artifact: {path}\n")
        elif "fleet_config" in result.payload:
            summary = result.payload["fleet_config"]
            counts = ", ".join(f"{name}={value}" for name, value in summary["counts"].items())
            sys.stdout.write(f"profile: {summary['profile_path']} ({counts})\n")
            for failure in summary["validation"]:
                sys.stdout.write(f"validation: {failure['check']} {failure['element']}: {failure['detail']}\n")
            for rule in summary["unsupported"]:
                sys.stdout.write(f"unsupported: {rule['area']}: {rule['description']}\n")
            for path in [*summary["generated"], *summary["artifact_paths"]]:
                sys.stdout.write(f"artifact: {path}\n")
        else:
            sys.stdout.write(to_json(result.payload.get("data", {}), indent=2) + "\n")
    for error in result.errors:
        sys.stderr.write(f"doctor-ros: {error}\n")


def main(
    argv: Sequence[str] | None = None,
    services: Any | None = None,
    *,
    service_factory: Callable[[Path], Any] | None = None,
) -> int:
    """Run the CLI and return a process-compatible exit code."""

    parser = build_parser()
    try:
        arguments = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse has already emitted the parse diagnostic (or help text).
        return int(exc.code) if isinstance(exc.code, int) else 2

    if arguments.command == DASHBOARD_COMMAND:
        from doctor_ros.dashboard.cli_entry import run_dashboard

        return run_dashboard(arguments)

    machine = bool(getattr(arguments, "json_output", False)) or getattr(arguments, "output", "text") == "json"
    interactive = not machine and _stdin_is_tty()
    result = dispatch(
        arguments,
        services=services,
        service_factory=service_factory,
        confirm_prompt=_prompt_for_subfolder if interactive else None,
    )
    _write_result(
        result,
        output=getattr(arguments, "output", "text"),
        json_output=bool(getattr(arguments, "json_output", False)),
    )
    return result.exit_code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "COMMANDS",
    "CLIResult",
    "ServiceContainer",
    "build_parser",
    "create_services",
    "dispatch",
    "main",
]
