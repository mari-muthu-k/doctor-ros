"""Isolated ROS 2 Jazzy build orchestration."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from difflib import unified_diff
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, Mapping, Sequence

from importlib.resources import as_file

from doctor_ros.domain.models import (
    BuildConfiguration,
    BuildRequest,
    BuildResult,
    Diagnostic,
    StageContext,
    WorkspaceLayout,
)
from doctor_ros.ports.containers import (
    ContainerRuntime,
    DockerRuntime,
    PodmanRuntime,
)
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository, layout_of
from doctor_ros.ports.git_layout import RepositoryNotFound
from doctor_ros.ports.process import ProcessResult, ProcessRunner
from doctor_ros.data.vendored_sources import VendoredPackage, vendored_in
from doctor_ros.resources import bundled_resource, read_verify_fleet
from doctor_ros.domain.paths import normalize_repository_relative_path
from .images import ImagePreparer
from .missing_keys import (
    MissingRosdepKey,
    parse_missing_keys,
    read_runtime_only_keys,
    read_workspace_manifests,
)
from .jazzy_dependencies import _dependency_names
from .migration import MigrationService
from .staging import StageCommitter


BUILD_LOG = "migration/logs/build.json"
DEFAULT_JAZZY_IMAGE = "doctor-ros-jazzy:latest"
JAZZY_IMAGE_PREPARER = ImagePreparer(
    "jazzy.Dockerfile", {DEFAULT_JAZZY_IMAGE, "doctor-ros-jazzy"}, stage="build", label="Jazzy"
)


class WorkspaceLayoutError(ValueError):
    """Raised when a workspace cannot be mapped to a ROS build layout."""


class WorkspaceLayoutDetector:
    """Detect a catkin workspace or a single ROS package deterministically."""

    def __init__(self, repository_root: Path):
        self.repository_root = Path(repository_root).expanduser().resolve()

    @staticmethod
    def _package_name(manifest: Path) -> str:
        try:
            root = ET.fromstring(manifest.read_text(encoding="utf-8"))
            for child in root:
                if child.tag.rsplit("}", 1)[-1] == "name" and (child.text or "").strip():
                    return (child.text or "").strip()
        except (OSError, ET.ParseError) as exc:
            raise WorkspaceLayoutError(f"package.xml could not be read: {exc}") from exc
        raise WorkspaceLayoutError(f"package.xml has no package name: {manifest}")

    def detect(
        self,
        workspace_mount: Path,
        requested: str = "auto",
        package_name: str | None = None,
    ) -> WorkspaceLayout:
        mount = Path(workspace_mount).expanduser().resolve()
        if not mount.exists() or not mount.is_dir():
            raise WorkspaceLayoutError(f"workspace mount does not exist or is not a directory: {mount}")
        source_dir = mount / "src"
        root_manifest = mount / "package.xml"
        if source_dir.is_dir():
            if requested == "single_package":
                raise WorkspaceLayoutError("explicit single_package layout conflicts with workspace src/")
            if requested not in ("auto", "catkin_workspace"):
                raise WorkspaceLayoutError(f"unsupported workspace layout request: {requested}")
            return WorkspaceLayout(
                kind="catkin_workspace",
                package_name=None,
                source_root=mount,
                container_source_path="/ws/src",
            )
        if root_manifest.is_file():
            name = self._package_name(root_manifest)
            if package_name and package_name != name:
                raise WorkspaceLayoutError(
                    f"configured package name {package_name!r} does not match package.xml {name!r}"
                )
            if requested == "catkin_workspace":
                raise WorkspaceLayoutError("explicit catkin_workspace layout requires a src/ package tree")
            if requested not in ("auto", "single_package"):
                raise WorkspaceLayoutError(f"unsupported workspace layout request: {requested}")
            return WorkspaceLayout(
                kind="single_package",
                package_name=package_name or name,
                source_root=mount,
                container_source_path=f"/ws/src/{package_name or name}",
            )
        raise WorkspaceLayoutError(f"no ROS package.xml found under workspace mount: {mount}")


# Compatibility spelling for callers that use a shorter detector name.
WorkspaceDetector = WorkspaceLayoutDetector


def detect_workspace_layout(
    workspace_mount: Path,
    *,
    requested: str = "auto",
    package_name: str | None = None,
) -> WorkspaceLayout:
    return WorkspaceLayoutDetector(Path(workspace_mount)).detect(
        Path(workspace_mount), requested, package_name
    )


DEFAULT_BUILD_TIMEOUT = 1800.0
BUILD_TIMEOUT_ENV = "DOCTOR_ROS_BUILD_TIMEOUT"
_TIMEOUT_FROM_ENV: Any = object()


def _configured_timeout() -> float:
    """Seconds from DOCTOR_ROS_BUILD_TIMEOUT; the default when unset or not a positive number."""
    try:
        value = float(os.environ.get(BUILD_TIMEOUT_ENV, ""))
    except ValueError:
        return DEFAULT_BUILD_TIMEOUT
    return value if value > 0 and value != float("inf") else DEFAULT_BUILD_TIMEOUT


VERIFICATION_CHECKS = ("py_compile", "banned_references", "launch_parse", "crlf_scripts", "rosdep")


def parse_verify_report(stdout: str) -> dict[str, Any] | None:
    """The JSON report ``verify_fleet.py`` printed (its last JSON object line), or ``None``."""
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                report = json.loads(line)
            except ValueError:
                return None
            return report if isinstance(report, dict) else None
    return None


def verification_failures(
    report: Mapping[str, Any] | None,
    unresolved_keys: Sequence[Mapping[str, Any]] = (),
) -> dict[str, list[dict[str, Any]]]:
    """Failures per check: ``py_compile``, ``banned_references``, ``launch_parse``, ``crlf_scripts``, ``rosdep``."""
    report = report or {}
    result: dict[str, list[dict[str, Any]]] = {}
    for check in VERIFICATION_CHECKS[:-1]:
        section = report.get(check)
        items = section.get("failures", []) if isinstance(section, Mapping) else []
        result[check] = [dict(item) for item in items if isinstance(item, Mapping)]
    result["rosdep"] = [dict(item) for item in unresolved_keys]
    return result


def verification_passed(colcon_exit_code: int | None, failures: Mapping[str, Sequence[Any]]) -> bool:
    """Success only when colcon exits 0 and every check has zero failures."""
    return colcon_exit_code == 0 and all(not failures.get(check) for check in VERIFICATION_CHECKS)


def verification_diagnostics(failures: Mapping[str, Sequence[Mapping[str, Any]]]) -> list[Diagnostic]:
    """One diagnostic per failure, each naming the path (and line, error or key)."""
    result: list[Diagnostic] = []
    for item in failures.get("py_compile", ()):
        line = f":{item['line']}" if item.get("line") else ""
        result.append(BuildService._diagnostic(
            "fleet_py_compile_failed",
            f"py_compile failed for {item.get('path')}{line}.",
            path=str(item.get("path")),
            cause=str(item.get("error")),
        ))
    for item in failures.get("banned_references", ()):
        line = f":{item['line']}" if item.get("line") else ""
        result.append(BuildService._diagnostic(
            "fleet_banned_reference",
            f"leftover {item.get('reference')} reference at {item.get('path')}{line}.",
            path=str(item.get("path")),
            cause=str(item.get("text")),
        ))
    for item in failures.get("launch_parse", ()):
        result.append(BuildService._diagnostic(
            "fleet_launch_parse_failed",
            f"the ROS 2 launch parser failed to load {item.get('path')}.",
            path=str(item.get("path")),
            cause=str(item.get("error")),
        ))
    for item in failures.get("crlf_scripts", ()):
        result.append(BuildService._diagnostic(
            "fleet_crlf_shebang",
            f"{item.get('path')} is executable and its shebang line ends in CR, so it exits 127 in the Jazzy "
            "container. Fix: add a .gitattributes with '* text=auto eol=lf', then renormalize "
            "(git add --renormalize .) and check the files out again.",
            path=str(item.get("path")),
            cause=str(item.get("shebang") or item.get("error")),
        ))
    for item in failures.get("rosdep", ()):
        result.append(BuildService._diagnostic(
            "unresolved_rosdep_key",
            f"rosdep cannot resolve key {item.get('rosdep_key')} declared by package {item.get('package')}.",
            configured_value=str(item.get("rosdep_key")),
            cause=str(item.get("package")),
        ))
    return result


class BuildService:
    """Build migrated source without modifying source files for infrastructure errors."""

    def __init__(
        self,
        git: GitRepository,
        filesystem: FileSystem | None = None,
        process_runner: ProcessRunner | None = None,
        container_runtime: ContainerRuntime | None = None,
        stage_committer: StageCommitter | None = None,
        runtime_factory: Callable[[str, ProcessRunner], ContainerRuntime] | None = None,
        timeout: float | None = _TIMEOUT_FROM_ENV,
        runtime: ContainerRuntime | None = None,
        migration_service: MigrationService | None = None,
    ) -> None:
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)
        self.process_runner = process_runner or ProcessRunner()
        if container_runtime is not None and runtime is not None and container_runtime is not runtime:
            raise ValueError("provide only one injected container runtime")
        self.container_runtime = container_runtime or runtime
        self.stage_committer = stage_committer or StageCommitter(git)
        self.migration_service = migration_service or MigrationService(
            git,
            filesystem=self.filesystem,
            stage_committer=self.stage_committer,
        )
        self.runtime_factory = runtime_factory or self._default_runtime
        self.timeout = _configured_timeout() if timeout is _TIMEOUT_FROM_ENV else timeout

    @staticmethod
    def _default_runtime(name: str, runner: ProcessRunner) -> ContainerRuntime:
        if name == "docker":
            return DockerRuntime(runner)
        if name == "podman":
            return PodmanRuntime(runner)
        raise ValueError(f"unsupported container runtime: {name}")

    @staticmethod
    def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
        return Diagnostic(code=code, message=message, stage="build", **kwargs)

    @staticmethod
    def _process_data(result: ProcessResult) -> dict[str, Any]:
        return {
            "executable": result.executable,
            "argv": list(result.argv),
            "display_command": result.display_command,
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "duration_seconds": result.duration_seconds,
            "timed_out": result.timed_out,
            "canceled": result.canceled,
            "missing_executable": result.missing_executable,
            "succeeded": result.succeeded,
        }

    @staticmethod
    def _is_default_image(image: str) -> bool:
        return image in {DEFAULT_JAZZY_IMAGE, "doctor-ros-jazzy"}

    @staticmethod
    def _ignored(output: str, patterns: list[str]) -> bool:
        path = output.strip("/")
        for raw in patterns:
            pattern = raw.strip()
            if not pattern or pattern.startswith("#") or pattern.startswith("!"):
                continue
            directory = pattern.endswith("/")
            pattern = pattern.rstrip("/")
            if pattern.startswith("/"):
                pattern = pattern[1:]
            if directory and (path == pattern or path.startswith(pattern + "/")):
                return True
            if fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path, "*/" + pattern):
                return True
        return False

    def _verify_output_policy(self, configuration: BuildConfiguration, mount: Path) -> None:
        if configuration.output_mode == "external_volume":
            return
        # Ignore files in every directory from the mount up to the Git top level.
        try:
            top_level = layout_of(self.git).top_level.resolve()
        except RepositoryNotFound:
            top_level = self.git.root.resolve()
        directories = [mount]
        for parent in mount.parents:
            directories.append(parent)
            if parent == top_level:
                break
        else:
            directories = [mount]
        directories.append(self.git.root.resolve())
        ignore_files: list[Path] = []
        for directory in directories:
            candidate = directory / ".gitignore"
            if candidate not in ignore_files:
                ignore_files.append(candidate)
        patterns: list[str] = []
        for path in ignore_files:
            if path.is_file():
                patterns.extend(path.read_text(encoding="utf-8").splitlines())
        missing = [item for item in ("build", "install", "log") if not self._ignored(item, patterns)]
        if missing:
            raise WorkspaceLayoutError(
                "gitignored_paths requires build/, install/, and log/ to be ignored; "
                f"missing: {', '.join(missing)}"
            )

    @contextmanager
    def _dockerfile_path(self) -> Iterator[Path]:
        # as_file handles wheels, zip imports, and uvx's extracted resources.
        with as_file(bundled_resource("jazzy.Dockerfile")) as path:
            yield Path(path)

    def _runtime_for(self, name: str) -> ContainerRuntime:
        if self.container_runtime is not None:
            runtime_name = getattr(self.container_runtime, "name", name)
            if runtime_name != name:
                raise ValueError(
                    f"injected runtime is {runtime_name!r}, but configuration selects {name!r}"
                )
            return self.container_runtime
        return self.runtime_factory(name, self.process_runner)

    def _prepare_image(
        self,
        runtime: ContainerRuntime,
        configuration: BuildConfiguration,
        diagnostics: list[Diagnostic],
        operations: list[dict[str, Any]],
    ) -> bool:
        return JAZZY_IMAGE_PREPARER.prepare(
            runtime,
            configuration.image,
            configuration.runtime,
            diagnostics,
            operations,
            dockerfile_path=self._dockerfile_path,
        )

    @staticmethod
    def _runtime_result_diagnostics(
        result: ProcessResult,
        step: str,
        timeout: float | None = None,
    ) -> list[Diagnostic]:
        if result.timed_out:
            message = f"{step} timed out before completion."
            if timeout is not None:
                message = f"{step} timed out at the {timeout:g}s limit; set {BUILD_TIMEOUT_ENV} (seconds) to change it."
            return [BuildService._diagnostic("process_timeout", message, cause=result.stderr)]
        if result.canceled:
            return [BuildService._diagnostic(
                "process_canceled", f"{step} was canceled before completion.", cause=result.stderr
            )]
        if result.missing_executable:
            return [BuildService._diagnostic(
                "runtime_unavailable", f"container runtime is unavailable during {step}.", cause=result.stderr
            )]
        if not result.succeeded:
            return [BuildService._diagnostic(
                "build_process_failed", f"{step} exited unsuccessfully.", cause=result.stderr or result.stdout
            )]
        return []

    @staticmethod
    def _failure_identity(result: ProcessResult) -> str:
        text = f"{result.stdout}\n{result.stderr}"
        return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()

    @staticmethod
    def _classify_colcon_failure(result: ProcessResult) -> dict[str, Any]:
        """Classify only explicit missing-package diagnostics.

        Compiler errors, missing headers, arbitrary CMake failures, and output
        containing multiple possible packages are intentionally not fixable.
        """
        text = f"{result.stderr}\n{result.stdout}"
        patterns = (
            ("cmake_missing_package", re.compile(
                r"Could not find a package configuration file provided by\s+[\"']([^\"']+)[\"']",
                re.IGNORECASE,
            )),
            ("package_not_found", re.compile(
                r"(?:Package|No package)\s+[\"']?([A-Za-z][A-Za-z0-9_-]*)[\"']?\s+(?:was\s+)?not found",
                re.IGNORECASE,
            )),
        )
        matches: list[tuple[int, int, str, str]] = []
        for pattern_index, (kind, pattern) in enumerate(patterns):
            for match in pattern.finditer(text):
                matches.append((match.start(), pattern_index, kind, match.group(1)))
        matches.sort(key=lambda item: (item[0], item[1], item[3]))
        dependencies = sorted({match[3] for match in matches})
        base = {
            "failure_identity": BuildService._failure_identity(result),
            "message": text.strip(),
        }
        if not matches:
            return {"status": "unsupported", "code": "unsupported_build_failure", **base}
        if len(dependencies) != 1:
            return {
                "status": "ambiguous",
                "code": "ambiguous_build_failure",
                "dependencies": dependencies,
                **base,
            }
        match = matches[0]
        return {
            "status": "eligible",
            "kind": match[2],
            "dependency": match[3],
            **base,
        }

    @staticmethod
    def _source_location(source_path: str, before: str, after: str) -> dict[str, Any]:
        first_difference = next(
            (index for index, (left, right) in enumerate(zip(before, after)) if left != right),
            min(len(before), len(after)),
        )
        line_start = before.rfind("\n", 0, first_difference) + 1
        return {
            "path": source_path,
            "line": before.count("\n", 0, first_difference) + 1,
            "column": first_difference - line_start + 1,
        }

    def _dependency_source_path(
        self,
        layout: WorkspaceLayout,
        mount: Path,
    ) -> tuple[str | None, Diagnostic | None]:
        manifests = tuple(sorted(
            path for path in mount.rglob("package.xml")
            if path.is_file() and not any(part in {"build", "install", "log"} for part in path.parts)
        ))
        if layout.kind == "single_package":
            candidates = tuple(path for path in manifests if path == mount / "package.xml")
        elif layout.package_name:
            candidates = tuple(path for path in manifests if path.parent.name == layout.package_name)
        else:
            candidates = manifests
        if len(candidates) > 1:
            return None, self._diagnostic(
                "ambiguous_build_source",
                "multiple package manifests could receive the dependency fix; no source was guessed.",
                configured_value=", ".join(str(path) for path in candidates),
            )
        if candidates:
            return normalize_repository_relative_path(self.git.root, candidates[0]), None

        cmakes = tuple(sorted(
            path for path in mount.rglob("CMakeLists.txt")
            if path.is_file() and not any(part in {"build", "install", "log"} for part in path.parts)
        ))
        if len(cmakes) == 1:
            return normalize_repository_relative_path(self.git.root, cmakes[0]), None
        return None, self._diagnostic(
            "ambiguous_build_source" if len(cmakes) > 1 else "dependency_source_missing",
            "no single permitted package.xml or CMakeLists.txt was found for the dependency fix.",
            configured_value=", ".join(str(path) for path in cmakes),
        )

    def _apply_dependency_fix(
        self,
        layout: WorkspaceLayout,
        mount: Path,
        classification: Mapping[str, Any],
    ) -> tuple[dict[str, Any], str | None, Diagnostic | None]:
        source_path, source_error = self._dependency_source_path(layout, mount)
        if source_error is not None or source_path is None:
            return {
                "trigger": dict(classification),
                "rule_id": None,
                "source_path": None,
                "source_location": None,
                "before_sha256": None,
                "after_sha256": None,
                "diff_identity": None,
                "outcome": "rejected",
                "remaining_failure": dict(classification),
            }, None, source_error
        try:
            before = self.filesystem.read_text(source_path)
            result = self.migration_service.apply_dependency_fix(
                source_path,
                str(classification["dependency"]),
            )
            after = result.source
        except Exception as exc:
            diagnostic = self._diagnostic(
                "dependency_fix_failed",
                "the approved dependency rule could not apply a source-preserving patch.",
                path=source_path,
                cause=str(exc),
            )
            return {
                "trigger": dict(classification),
                "rule_id": None,
                "source_path": source_path,
                "source_location": {"path": source_path, "line": None, "column": None},
                "before_sha256": None,
                "after_sha256": None,
                "diff_identity": None,
                "outcome": "rejected",
                "remaining_failure": dict(classification),
            }, None, diagnostic

        rule_id = result.rule_id
        diff = "".join(unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=source_path,
            tofile=source_path,
        ))
        attempt = {
            "trigger": dict(classification),
            "rule_id": rule_id,
            "source_path": source_path,
            "source_location": self._source_location(source_path, before, after),
            "before_sha256": hashlib.sha256(before.encode("utf-8")).hexdigest(),
            "after_sha256": hashlib.sha256(after.encode("utf-8")).hexdigest(),
            "diff_identity": hashlib.sha256(diff.encode("utf-8")).hexdigest(),
            "outcome": "applied" if result.changed and before != after else "rejected",
            "remaining_failure": dict(classification),
        }
        if not result.changed or before == after:
            reason = result.reason or "the approved dependency rule made no source change"
            return attempt, None, self._diagnostic(
                "dependency_fix_rejected",
                reason,
                path=source_path,
                cause="the dependency is already declared or the structured rule could not prove a safe edit",
            )
        return attempt, source_path, None

    @staticmethod
    def _run_build(
        runtime: ContainerRuntime,
        image: str,
        layout: WorkspaceLayout,
        environment: Mapping[str, str],
        mount: Path,
        output_mode: str,
        timeout: float | None,
        resolve_gate: Callable[[ProcessResult], bool] | None = None,
        skip_keys: Callable[[ProcessResult], Sequence[str]] | None = None,
        vendored: Sequence[VendoredPackage] = (),
    ) -> tuple[ProcessResult, ProcessResult]:
        extra: dict[str, Any] = {"verify_script": read_verify_fleet()}
        if vendored:
            extra["vendored"] = tuple(vendored)
        try:
            return runtime.run_build(
                image,
                layout,
                environment,
                workspace_mount=mount,
                output_mode=output_mode,
                timeout=timeout,
                resolve_gate=resolve_gate,
                skip_keys=skip_keys,
                **extra,
            )
        except TypeError:
            return runtime.run_build(image, layout, environment)

    @staticmethod
    def _vendored_dependencies(mount: Path) -> tuple[VendoredPackage, ...]:
        """Source_Table packages that a Fleet package.xml depends on and the Fleet does not provide."""
        names: set[str] = set()
        provided: set[str] = set()
        for path in sorted(Path(mount).rglob("package.xml")):
            if not path.is_file() or any(part in {"build", "install", "log"} for part in path.parts):
                continue
            try:
                text = path.read_text(encoding="utf-8")
                names |= _dependency_names(text)
                provided.add(WorkspaceLayoutDetector._package_name(path))
            except (OSError, UnicodeDecodeError, WorkspaceLayoutError):
                continue
        return tuple(item for item in vendored_in(names) if item.name not in provided)

    @staticmethod
    def _missing_keys(
        resolve: ProcessResult | None,
        mount: Path,
        vendored: frozenset[str] = frozenset(),
    ) -> tuple[list[MissingRosdepKey] | None, str | None]:
        """Return ``(list, None)`` or ``(None, reason)`` when the list is unavailable.

        Vendored packages are workspace packages, so their keys are never missing.
        """
        if resolve is None:
            return None, "the container runtime did not run the rosdep resolve step"
        try:
            keys = parse_missing_keys(resolve, read_workspace_manifests(mount), read_runtime_only_keys(mount))
            if keys is not None and vendored:
                keys = [item for item in keys if item.rosdep_key not in vendored]
        except Exception as exc:  # unreadable workspace; fall back to the normal path
            return None, f"the rosdep resolve output could not be checked: {exc}"
        if keys is None:
            if resolve.timed_out or resolve.canceled or resolve.missing_executable:
                return None, "the rosdep resolve step did not complete"
            return None, "the rosdep resolve output could not be matched to the workspace packages"
        return keys, None

    @staticmethod
    def _blocking(keys: list[MissingRosdepKey] | None) -> list[MissingRosdepKey]:
        """Missing keys that colcon needs; runtime-only keys do not block the build."""
        return [item for item in keys or () if not item.runtime_only]

    @staticmethod
    def _runtime_gaps(keys: list[MissingRosdepKey] | None) -> list[str]:
        """Rosdep keys skipped by ``rosdep install`` because only runtime needs them.

        A key also used at build time by another package is not a runtime gap;
        it blocks the build instead.
        """
        blocking = {item.rosdep_key for item in BuildService._blocking(keys)}
        return sorted({item.rosdep_key for item in keys or () if item.runtime_only} - blocking)

    def _verify_fleet(
        self,
        verify: ProcessResult | None,
        missing: list[MissingRosdepKey] | None,
        payload: dict[str, Any],
    ) -> list[Diagnostic]:
        """Judge the post-colcon checks; the report is added to ``payload`` as ``verification``."""
        # Every unresolved build or exec key fails the build, runtime-only ones included.
        unresolved = [item.to_dict() for item in missing or ()]
        if verify is None:
            payload["verification"] = {"status": "not_run", "rosdep": {"failures": unresolved}}
            return verification_diagnostics({"rosdep": unresolved})
        report = parse_verify_report(verify.stdout)
        diagnostics: list[Diagnostic] = []
        if report is None:
            diagnostics.extend(self._runtime_result_diagnostics(verify, "fleet verification", self.timeout))
            diagnostics.append(self._diagnostic(
                "fleet_verification_unavailable",
                "fleet verification produced no JSON report, so the build cannot be reported as a success.",
                cause=verify.stderr or verify.stdout,
            ))
        failures = verification_failures(report, unresolved) if report is not None else {"rosdep": unresolved}
        diagnostics.extend(verification_diagnostics(failures))
        payload["verification"] = {
            "status": "unavailable" if report is None else (
                "passed" if verification_passed(0, failures) else "failed"
            ),
            "process": self._process_data(verify),
            "report": report,
            "failure_counts": {check: len(failures.get(check, ())) for check in VERIFICATION_CHECKS},
            "rosdep": {"failures": unresolved},
        }
        return diagnostics

    def _write_log(self, payload: Mapping[str, Any]) -> Diagnostic | None:
        try:
            self.filesystem.write_text_atomic(
                BUILD_LOG,
                json.dumps(dict(payload), indent=2, sort_keys=True) + "\n",
            )
        except Exception as exc:
            return self._diagnostic(
                "artifact_write_failed",
                "build outcome log could not be written; failure artifacts were not discarded.",
                path=BUILD_LOG,
                cause=str(exc),
            )
        return None

    def _result(
        self,
        outcome: str,
        diagnostics: list[Diagnostic],
        context: StageContext,
        layout: WorkspaceLayout | None,
        payload: dict[str, Any],
        *,
        source_paths: tuple[str, ...] = (),
        fix_attempts: int = 0,
        commit: bool = True,
    ) -> BuildResult:
        if commit:
            committed = self.stage_committer.commit_build(
                context,
                outcome,
                (BUILD_LOG,),
                source_paths=source_paths,
            )
            diagnostics.extend(committed.diagnostics)
            if not committed.committed:
                return BuildResult(
                    "failure", tuple(diagnostics), context.migration_branch, False,
                    data=payload, layout=layout, fix_attempts=fix_attempts,
                )
        return BuildResult(
            outcome,
            tuple(diagnostics),
            context.migration_branch,
            commit,
            data=payload,
            layout=layout,
            fix_attempts=fix_attempts,
        )

    def build(self, request: BuildRequest) -> BuildResult:
        context = request.context
        configuration = request.configuration
        diagnostics: list[Diagnostic] = []
        operations: list[dict[str, Any]] = []
        layout: WorkspaceLayout | None = None
        changed_sources: set[str] = set()
        fix_attempts = 0
        build_runs: list[dict[str, Any]] = []
        payload: dict[str, Any] = {
            "schema_version": 1,
            "outcome": "failure",
            "runtime": configuration.runtime,
            "image": configuration.image,
            "migration_branch": context.migration_branch,
            "workspace_mount": str(configuration.workspace_mount),
            "environment": dict(sorted(configuration.environment.items())),
            "output_mode": configuration.output_mode,
            "output_location": {
                "mode": configuration.output_mode,
                "build": "external container volume" if configuration.output_mode == "external_volume" else "verified gitignored path",
                "install": "external container volume" if configuration.output_mode == "external_volume" else "verified gitignored path",
                "log": "external container volume" if configuration.output_mode == "external_volume" else "verified gitignored path",
            },
            "automatic_fix_attempts": 0,
            "fix_attempts": [],
            "build_runs": build_runs,
            "image_operations": operations,
            "diagnostics": [],
        }

        branch_failure = self.stage_committer._ensure_migration_branch(context, "build")
        if branch_failure is not None:
            diagnostics.extend(branch_failure.diagnostics)
            payload["diagnostics"] = [item.to_dict() for item in diagnostics]
            payload["outcome"] = "failure"
            # A dirty source branch must not receive a migration artifact. The
            # committer is intentionally not called again because it cannot
            # safely switch branches in this state.
            return BuildResult(
                "failure", tuple(diagnostics), context.migration_branch, False,
                data=payload, layout=None, fix_attempts=0,
            )

        mount = Path(configuration.workspace_mount).expanduser()
        if not mount.is_absolute():
            mount = self.git.root / mount
        mount = mount.resolve()
        payload["workspace_mount"] = str(mount)
        try:
            mount.relative_to(self.git.root.resolve())
        except ValueError:
            diagnostics.append(self._diagnostic(
                "mount_outside_repository",
                "workspace mount must be inside the migration repository.",
                configured_value=str(mount),
            ))
        else:
            try:
                layout = WorkspaceLayoutDetector(self.git.root).detect(
                    mount, configuration.workspace_layout, configuration.package_name
                )
                self._verify_output_policy(configuration, mount)
                payload["layout"] = layout.to_dict()
                payload["container_source_path"] = layout.container_source_path
            except (WorkspaceLayoutError, OSError, ValueError) as exc:
                diagnostics.append(self._diagnostic(
                    "workspace_layout_invalid",
                    "workspace layout or output policy could not be established.",
                    configured_value=str(mount),
                    cause=str(exc),
                ))

        if layout is not None and not diagnostics:
            try:
                runtime = self._runtime_for(configuration.runtime)
            except Exception as exc:
                diagnostics.append(self._diagnostic(
                    "runtime_unavailable",
                    "the selected container runtime could not be configured.",
                    configured_value=configuration.runtime,
                    cause=str(exc),
                ))
            else:
                if self._prepare_image(runtime, configuration, diagnostics, operations):
                    vendored = self._vendored_dependencies(mount)
                    vendored_names = frozenset(item.name for item in vendored)
                    if vendored:
                        payload["vendored_packages"] = [
                            {"name": item.name, "git_url": item.git_url, "commit": item.commit}
                            for item in vendored
                        ]
                    while True:
                        try:
                            run = self._run_build(
                                runtime,
                                configuration.image,
                                layout,
                                configuration.environment,
                                mount,
                                configuration.output_mode,
                                self.timeout,
                                # False stops the runtime before rosdep install and colcon.
                                lambda resolved: not self._blocking(
                                    self._missing_keys(resolved, mount, vendored_names)[0]
                                ),
                                # Runtime-only missing keys are skipped by rosdep install.
                                lambda resolved: self._runtime_gaps(
                                    self._missing_keys(resolved, mount, vendored_names)[0]
                                ),
                                vendored,
                            )
                            rosdep, colcon = run[0], run[1]
                            resolve = getattr(run, "resolve", None)
                        except Exception as exc:
                            diagnostics.append(self._diagnostic(
                                "mount_setup_failed",
                                "the configured workspace mount could not be established for the runtime.",
                                configured_value=str(mount),
                                cause=str(exc),
                            ))
                            break

                        vendor_failure = getattr(run, "vendor_failure", None)
                        vendor_steps = list(getattr(run, "vendor_steps", ()) or ())
                        if vendor_steps:
                            payload["vendored_steps"] = [
                                {
                                    "package": step["package"],
                                    "step": step["step"],
                                    "process": self._process_data(step["process"]),
                                }
                                for step in vendor_steps
                            ]
                        if vendor_failure is not None:
                            failed = vendor_failure["process"]
                            build_runs.append({
                                "attempt": len(build_runs),
                                "vendor": f"{vendor_failure['package']}: {vendor_failure['step']} failed",
                                "rosdep_install": "not run",
                                "colcon": "not run",
                            })
                            diagnostics.append(self._diagnostic(
                                "vendored_package_failed",
                                f"vendored package {vendor_failure['package']} failed at step "
                                f"{vendor_failure['step']}; colcon was not run.",
                                configured_value=str(vendor_failure["package"]),
                                cause=failed.stderr or failed.stdout,
                            ))
                            break

                        missing, unavailable_reason = self._missing_keys(resolve, mount, vendored_names)
                        if self._blocking(missing):
                            listed = [item.to_dict() for item in missing]
                            build_runs.append({
                                "attempt": len(build_runs),
                                "resolve": self._process_data(resolve),
                                "rosdep_install": "not run",
                                "colcon": "not run",
                            })
                            payload["missing_keys"] = listed
                            payload.pop("missing_keys_unavailable", None)
                            payload.pop("reason", None)
                            diagnostics.append(self._diagnostic(
                                "missing_rosdep_keys",
                                f"{len(listed)} rosdep key(s) are missing; colcon was not run.",
                                cause=", ".join(f"{item['package']}: {item['rosdep_key']}" for item in listed),
                            ))
                            break
                        if missing is None:
                            payload["missing_keys_unavailable"] = True
                            payload["reason"] = unavailable_reason
                        else:
                            payload.pop("missing_keys_unavailable", None)
                            payload.pop("reason", None)
                        runtime_gaps = self._runtime_gaps(missing)
                        if runtime_gaps:
                            payload["missing_keys"] = [item.to_dict() for item in missing or ()]
                            payload["runtime_gaps"] = runtime_gaps
                            if not any(item.code == "runtime_rosdep_keys_skipped" for item in diagnostics):
                                diagnostics.append(self._diagnostic(
                                    "runtime_rosdep_keys_skipped",
                                    f"{len(runtime_gaps)} runtime-only rosdep key(s) are not available and were skipped; "
                                    "the packages build but these dependencies are missing at runtime.",
                                    cause=", ".join(runtime_gaps),
                                ))

                        run_number = len(build_runs)
                        build_runs.append({
                            "attempt": run_number,
                            "rosdep": self._process_data(rosdep),
                            "colcon": self._process_data(colcon),
                        })
                        payload["rosdep"] = self._process_data(rosdep)
                        payload["colcon"] = self._process_data(colcon)
                        payload["rosdep_command"] = rosdep.display_command
                        payload["colcon_command"] = colcon.display_command

                        if not rosdep.succeeded:
                            diagnostics.extend(self._runtime_result_diagnostics(rosdep, "rosdep install", self.timeout))
                            if not rosdep.timed_out:
                                diagnostics.append(self._diagnostic(
                                    "dependency_resolution_failed",
                                    "rosdep install failed; colcon was not run and no automatic fix was attempted.",
                                    cause=rosdep.stderr or rosdep.stdout,
                                ))
                            if payload["fix_attempts"]:
                                payload["fix_attempts"][-1]["remaining_failure"] = {
                                    "kind": "rosdep",
                                    "process": self._process_data(rosdep),
                                }
                            break

                        if colcon.succeeded:
                            if payload["fix_attempts"]:
                                payload["fix_attempts"][-1]["remaining_failure"] = None
                            diagnostics.extend(self._verify_fleet(
                                getattr(run, "verify", None), missing, payload
                            ))
                            break

                        runtime_diagnostics = self._runtime_result_diagnostics(colcon, "colcon build", self.timeout)
                        if colcon.timed_out or colcon.canceled or colcon.missing_executable:
                            diagnostics.extend(runtime_diagnostics)
                            break

                        classification = self._classify_colcon_failure(colcon)
                        if classification["status"] != "eligible":
                            diagnostics.extend(runtime_diagnostics)
                            diagnostics.append(self._diagnostic(
                                classification["code"],
                                "colcon failure is unsupported or ambiguous; no automatic source change was applied.",
                                cause=classification.get("message"),
                            ))
                            if payload["fix_attempts"]:
                                payload["fix_attempts"][-1]["remaining_failure"] = dict(classification)
                            break

                        if payload["fix_attempts"]:
                            payload["fix_attempts"][-1]["remaining_failure"] = dict(classification)
                        if fix_attempts >= 3:
                            diagnostics.extend(runtime_diagnostics)
                            diagnostics.append(self._diagnostic(
                                "automatic_fix_limit_reached",
                                "the maximum of three automatic dependency fixes was reached; remaining failure is for Kiro to fix.",
                                cause=classification.get("message"),
                            ))
                            if payload["fix_attempts"]:
                                payload["fix_attempts"][-1]["remaining_failure"] = dict(classification)
                            break

                        attempt, source_path, fix_diagnostic = self._apply_dependency_fix(
                            layout, mount, classification
                        )
                        attempt["attempt"] = fix_attempts + 1
                        payload["fix_attempts"].append(attempt)
                        if fix_diagnostic is not None or source_path is None:
                            diagnostics.extend(runtime_diagnostics)
                            if fix_diagnostic is not None:
                                diagnostics.append(fix_diagnostic)
                            break

                        fix_attempts += 1
                        changed_sources.add(source_path)
                        payload["automatic_fix_attempts"] = fix_attempts
                        # Persist the attempt before the next rosdep/colcon run.
                        payload["outcome"] = "failure"
                        payload["diagnostics"] = [item.to_dict() for item in diagnostics]
                        pre_retry_failure = self._write_log(payload)
                        if pre_retry_failure is not None:
                            diagnostics.append(pre_retry_failure)
                            break

        # Skipped runtime-only keys alone make the build incomplete, never a success.
        problems = [item for item in diagnostics if item.code != "runtime_rosdep_keys_skipped"]
        if any(item.code == "dependency_resolution_failed" for item in problems):
            outcome = "incomplete"
        elif problems:
            outcome = "failure"
        elif diagnostics:
            outcome = "incomplete"
        else:
            outcome = "success"
        payload["outcome"] = outcome
        payload["detected_layout"] = layout.to_dict() if layout else None
        payload["permitted_changed_source_paths"] = sorted(changed_sources)
        payload["automatic_fix_attempts"] = fix_attempts
        payload["diagnostics"] = [item.to_dict() for item in diagnostics]
        log_failure = self._write_log(payload)
        if log_failure is not None:
            diagnostics.append(log_failure)
            outcome = "failure"
            payload["outcome"] = outcome
            payload["diagnostics"] = [item.to_dict() for item in diagnostics]
        return self._result(
            outcome,
            diagnostics,
            context,
            layout,
            payload,
            source_paths=tuple(sorted(changed_sources)),
            fix_attempts=fix_attempts,
        )



__all__ = [
    "BUILD_LOG",
    "DEFAULT_JAZZY_IMAGE",
    "BuildService",
    "WorkspaceLayoutDetector",
    "WorkspaceLayoutError",
    "detect_workspace_layout",
]
