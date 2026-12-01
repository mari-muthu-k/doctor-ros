"""Deterministic, repository-safe ROS 1 to ROS 2 migration orchestration."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from doctor_ros.domain.models import (
    Diagnostic,
    MigrationChange,
    MigrationRequest,
    MigrationResult,
    StageContext,
    TodoMarker,
)
from doctor_ros.data.vendored_sources import VendoredPackage, repos_file_text, vendored_in
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository
from doctor_ros.ports.state_store import state_store_for
from doctor_ros.rules.engine import MigrationRuleEngine, RuleResult
from .jazzy_dependencies import _dependency_names
from .outcome import outcome as stage_outcome, scan_todo_markers
from .repository import manifest_package_name
from .staging import StageCommitter, StageContextError, StageContextLoader


_MIGRATION_ARTIFACTS = ("migration/changes.md", "migration/changes.json")
_SOURCE_SUFFIXES = frozenset({".py", ".cpp", ".cc", ".cxx", ".h", ".hh", ".hpp"})
_INTERFACE_SUFFIXES = frozenset({".msg", ".srv", ".action"})
_LAUNCH_SUFFIXES = frozenset({".launch", ".launch.xml"})


def _normal_path(path: Path | str) -> str:
    return str(path).replace("\\", "/")


class MigrationService:
    """Apply the allow-listed rules and commit one deterministic stage result.

    The service deliberately owns orchestration only. Parsers and rule families
    propose content and report entries; this class decides which workspace
    paths are inputs, which outputs may be written, and which paths are passed
    to :class:`StageCommitter`.
    """

    def __init__(
        self,
        git: GitRepository,
        filesystem: FileSystem | None = None,
        stage_committer: StageCommitter | None = None,
        rule_engine: MigrationRuleEngine | None = None,
    ) -> None:
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)
        self.stage_committer = stage_committer or StageCommitter(git)
        self.rule_engine = rule_engine or MigrationRuleEngine()

    @staticmethod
    def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
        return Diagnostic(code=code, message=message, stage="migrate", **kwargs)

    def _context(self, request: MigrationRequest) -> tuple[StageContext | None, tuple[Diagnostic, ...]]:
        """Prefer the authoritative local state, with a compatibility fallback.

        Older callers and small unit fakes pass a context directly without a
        state file. Real later-stage runs have the setup state, which must win
        over any stale or hand-written request context.
        """
        root = Path(request.context.repository_root).expanduser().resolve()
        if root != self.git.root.resolve():
            return None, (self._diagnostic(
                "repository_mismatch",
                "migration request does not identify the injected repository root.",
                configured_value=str(request.context.repository_root),
            ),)
        state_store = state_store_for(self.git, self.filesystem)
        if not state_store.exists():
            return request.context, ()
        try:
            return StageContextLoader(self.filesystem, state_store).load(root), ()
        except StageContextError as exc:
            return None, (self._diagnostic(
                "invalid_stage_context",
                str(exc),
                path=state_store.display_path,
                cause=str(exc),
            ),)

    @staticmethod
    def _is_input(path: Path) -> bool:
        """Return whether a path is one of the supported migration inputs."""
        normalized = _normal_path(path)
        if ".git/" in f"{normalized}/" or normalized == ".git":
            return False
        if normalized == "migration" or normalized.startswith("migration/"):
            return False
        name = path.name
        lower_name = name.lower()
        suffix = path.suffix.lower()
        return (
            suffix in _SOURCE_SUFFIXES
            or suffix in _INTERFACE_SUFFIXES
            or suffix in _LAUNCH_SUFFIXES
            or lower_name.endswith(".launch.xml")
            or lower_name in {"package.xml", "cmakelists.txt", "setup.py"}
        )

    def _input_paths(self) -> tuple[str, ...]:
        return tuple(sorted(
            _normal_path(path)
            for path in self.filesystem.walk(".")
            if self._is_input(path)
        ))

    def _vendored_dependencies(self, paths: Iterable[str]) -> tuple[VendoredPackage, ...]:
        """Source_Table packages that any Fleet package.xml depends on."""
        names: set[str] = set()
        for path in paths:
            if PurePosixPath(path).name.lower() != "package.xml":
                continue
            try:
                names |= _dependency_names(self.filesystem.read_text(path))
            except Exception:
                continue  # an unparsable manifest is reported by the rules, not here
        return vendored_in(names)

    def _package_names(self, paths: Iterable[str]) -> dict[str, str]:
        """Map each supported input to its nearest package manifest name."""
        manifests = [path for path in paths if PurePosixPath(path).name.lower() == "package.xml"]
        package_roots: dict[str, str] = {}
        for manifest in manifests:
            try:
                root = PurePosixPath(manifest).parent.as_posix()
                source = self.filesystem.read_text(manifest)
                package_roots[root] = manifest_package_name(source, PurePosixPath(root).name)
            except Exception:
                package_roots[PurePosixPath(manifest).parent.as_posix()] = PurePosixPath(manifest).parent.name

        result: dict[str, str] = {}
        for path in paths:
            parent = PurePosixPath(path).parent
            candidates: list[tuple[int, str]] = []
            for root, package in package_roots.items():
                root_path = PurePosixPath(root)
                try:
                    parent.relative_to(root_path)
                except ValueError:
                    continue
                candidates.append((len(root_path.parts), package))
            if candidates:
                # Interface definitions stay in their own package and are
                # generated there by rosidl_generate_interfaces.
                result[path] = max(candidates, key=lambda item: item[0])[1]
        return result

    @staticmethod
    def _application_records(result: RuleResult, source_path: str, robot_id: str | None) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for application in getattr(result, "applications", ()):
            record = application.to_dict() if hasattr(application, "to_dict") else dict(application)
            record.setdefault("source_location", {"path": source_path, "line": None, "column": None})
            record.setdefault("robot_id", robot_id)
            records.append(record)
        if records:
            return records
        # C++ and structured rules expose MigrationChange entries rather than
        # Python's richer RuleApplication objects. Keep the report schema
        # uniform by supplying a path-only source location.
        for change in result.changes:
            records.append({
                "rule_id": change.rule_id,
                "source_path": change.source_path,
                "output_path": change.output_path,
                "status": change.status,
                "source_location": {"path": change.source_path, "line": None, "column": None},
                "reason": change.reason,
                "robot_id": change.robot_id if change.robot_id is not None else robot_id,
            })
        return records

    def apply_dependency_fix(self, source_path: str, dependency: str) -> RuleResult:
        """Apply one narrow dependency patch through the migration rule boundary.

        The rule engine returns the proposed source and this service is the only
        layer that persists it. That keeps the patch source-preserving and lets
        BuildService use the same filesystem and repository boundary as normal
        migration.
        """
        normalized = _normal_path(source_path)
        source = self.filesystem.read_text(normalized)
        result = self.rule_engine.apply_dependency_fix(
            source,
            source_path=normalized,
            dependency=dependency,
        )
        if result.changed and result.source != source:
            self.filesystem.write_text_atomic(normalized, result.source)
        return result

    def migrate(self, request: MigrationRequest) -> MigrationResult:
        context, context_diagnostics = self._context(request)
        if context is None:
            return MigrationResult("failure", context_diagnostics, committed=False)

        branch_failure = self.stage_committer._ensure_migration_branch(context, "migrate")
        if branch_failure is not None:
            return MigrationResult(
                "failure",
                context_diagnostics + branch_failure.diagnostics,
                migration_branch=context.migration_branch,
                committed=False,
                data=branch_failure.data,
            )

        effective_robot_id = request.robot_id
        if effective_robot_id is None and request.fleet_interface is not None and request.fleet_interface.is_single_robot:
            effective_robot_id = request.fleet_interface.robots[0].robot_id
        if effective_robot_id is not None and request.fleet_interface is not None:
            known_robot_ids = {robot.robot_id for robot in request.fleet_interface.robots}
            if known_robot_ids and effective_robot_id not in known_robot_ids:
                diagnostic = self._diagnostic(
                    "unknown_robot",
                    "the requested robot is not present in the recorded Fleet Interface.",
                    configured_value=effective_robot_id,
                )
                # The request is still committed as a failure when the branch
                # is usable, preserving any pending migration-branch work.
                payload = {
                    "schema_version": 1,
                    "outcome": "failure",
                    "migration_branch": context.migration_branch,
                    "changes": [],
                    "todos": [],
                    "applications": [],
                    "applied_rule_ids": [],
                    "diagnostics": [diagnostic.to_dict()],
                }
                report_failure = self._write_reports(payload, diagnostic, context)
                commit = self.stage_committer.commit_migration(context, "failure", _MIGRATION_ARTIFACTS)
                report_diagnostics = (report_failure,) if report_failure is not None else ()
                return MigrationResult(
                    "failure",
                    (diagnostic, *report_diagnostics, *commit.diagnostics),
                    context.migration_branch,
                    commit.committed,
                    payload,
                )

        # Rescan first, so a TODO the user already resolved is not reported open.
        try:
            marker_todos = scan_todo_markers(self.filesystem)
        except Exception:
            marker_todos = []
        changes: list[MigrationChange] = []
        todos: list[TodoMarker] = []
        applications: list[dict[str, Any]] = []
        applied_ids: set[str] = set()
        source_paths: set[str] = set()
        diagnostics: list[Diagnostic] = list(context_diagnostics)
        outcome = "success"
        try:
            paths = self._input_paths()
        except Exception as exc:
            paths = ()
            outcome = "failure"
            diagnostics.append(self._diagnostic(
                "workspace_walk_failed",
                "migration inputs could not be enumerated.",
                cause=str(exc),
            ))

        package_names = self._package_names(paths)
        for relative in paths:
            try:
                source = self.filesystem.read_text(relative)
            except Exception as exc:
                reason = f"source could not be read: {exc}"
                marker = TodoMarker("migration.source.read", relative, reason, effective_robot_id)
                todos.append(marker)
                changes.append(MigrationChange(marker.rule_id, relative, relative, "todo", reason, effective_robot_id))
                applications.append({
                    "rule_id": marker.rule_id,
                    "source_path": relative,
                    "output_path": relative,
                    "status": "todo",
                    "source_location": {"path": relative, "line": None, "column": None},
                    "reason": reason,
                    "robot_id": effective_robot_id,
                })
                diagnostics.append(self._diagnostic("source_read_failed", reason, path=relative, cause=str(exc)))
                outcome = "incomplete" if outcome == "success" else outcome
                continue

            try:
                result = self.rule_engine.migrate(
                    source,
                    source_path=relative,
                    robot_id=effective_robot_id,
                    package_name=package_names.get(relative),
                )
            except Exception as exc:
                reason = f"deterministic rule processing failed: {exc}"
                marker = TodoMarker("migration.rule.failure", relative, reason, effective_robot_id)
                changes.append(MigrationChange(marker.rule_id, relative, relative, "todo", reason, effective_robot_id))
                todos.append(marker)
                applications.append({
                    "rule_id": marker.rule_id,
                    "source_path": relative,
                    "output_path": relative,
                    "status": "todo",
                    "source_location": {"path": relative, "line": None, "column": None},
                    "reason": reason,
                    "robot_id": effective_robot_id,
                })
                diagnostics.append(self._diagnostic("rule_processing_failed", reason, path=relative, cause=str(exc)))
                outcome = "incomplete" if outcome == "success" else outcome
                continue

            changes.extend(result.changes)
            todos.extend(result.todos)
            applications.extend(self._application_records(result, relative, effective_robot_id))
            applied_ids.update(result.applied_rule_ids)
            diagnostics.extend(getattr(result, "diagnostics", ()))
            if result.changed and result.source != source:
                try:
                    # Structured interface rules can report a destination
                    # package, but the source workspace path remains the
                    # authoritative in-place migration path. They never cause
                    # an extra generated file to be written here.
                    self.filesystem.write_text_atomic(relative, result.source)
                    source_paths.add(relative)
                except Exception as exc:
                    diagnostics.append(self._diagnostic(
                        "source_write_failed",
                        "migrated source could not be written in place.",
                        path=relative,
                        cause=str(exc),
                    ))
                    outcome = "failure"
            if result.todos and outcome == "success":
                outcome = "incomplete"

        vendored = self._vendored_dependencies(paths)
        if vendored:
            try:
                self.filesystem.write_text_atomic("fleet.repos", repos_file_text(vendored))
                source_paths.add("fleet.repos")
                changes.append(MigrationChange(
                    "vendored.repos", "fleet.repos", "fleet.repos", "changed", None, effective_robot_id,
                ))
            except Exception as exc:
                diagnostics.append(self._diagnostic(
                    "repos_file_write_failed", "fleet.repos could not be written.",
                    path="fleet.repos", cause=str(exc),
                ))
                outcome = "failure"

        # A file whose rules report TODOs again already counts them; other open markers are added.
        reported_paths = {item.source_path for item in todos}
        for marker in marker_todos:
            if marker.source_path not in reported_paths:
                todos.append(marker)
                changes.append(MigrationChange(marker.rule_id, marker.source_path, marker.source_path, "todo", marker.reason, effective_robot_id))
        if outcome != "failure":
            outcome = stage_outcome(len(todos))

        changes.sort(key=lambda item: (item.source_path, item.rule_id, item.status, item.reason or ""))
        todos.sort(key=lambda item: (item.source_path, item.rule_id, item.reason))
        applications.sort(key=lambda item: (
            str(item.get("source_location", {}).get("path", "")),
            int(item.get("source_location", {}).get("line") or 0),
            int(item.get("source_location", {}).get("column") or 0),
            str(item.get("rule_id", "")),
            str(item.get("status", "")),
            str(item.get("reason", "")),
        ))
        payload: dict[str, Any] = {
            "schema_version": 1,
            "outcome": outcome,
            "migration_branch": context.migration_branch,
            "changes": [item.to_dict() for item in changes],
            "todos": [item.to_dict() for item in todos],
            "todo_count": len(todos),
            "applications": applications,
            "applied_rule_ids": sorted(applied_ids),
            "vendored": [
                {"name": item.name, "class": "vendored", "git_url": item.git_url, "branch": item.branch, "commit": item.commit}
                for item in vendored
            ],
            "diagnostics": [item.to_dict() for item in diagnostics],
        }
        report_failure = self._write_reports(payload, None, context)
        if report_failure is not None:
            diagnostics.append(report_failure)
        if payload.get("outcome") == "failure":
            outcome = "failure"
        else:
            outcome = str(payload["outcome"])

        commit = self.stage_committer.commit_migration(
            context,
            outcome,
            _MIGRATION_ARTIFACTS,
            source_paths=tuple(sorted(source_paths)),
        )
        diagnostics.extend(commit.diagnostics)
        if not commit.committed:
            return MigrationResult(
                "failure",
                tuple(diagnostics),
                migration_branch=context.migration_branch,
                committed=False,
                data=payload,
                changes=tuple(changes),
                todos=tuple(todos),
            )
        return MigrationResult(
            outcome,
            tuple(diagnostics),
            migration_branch=context.migration_branch,
            committed=True,
            data=payload,
            changes=tuple(changes),
            todos=tuple(todos),
        )

    def _write_reports(
        self,
        payload: dict[str, Any],
        diagnostic: Diagnostic | None,
        context: StageContext,
    ) -> Diagnostic | None:
        """Write both reports where possible, retaining failure diagnostics."""
        if diagnostic is not None:
            payload.setdefault("diagnostics", []).append(diagnostic.to_dict())
        try:
            self.filesystem.write_text_atomic(
                "migration/changes.json",
                json.dumps(payload, indent=2, sort_keys=True) + "\n",
            )
            self.filesystem.write_text_atomic("migration/changes.md", self._markdown(payload))
        except Exception as exc:
            failure = self._diagnostic(
                "artifact_write_failed",
                "migration reports could not be written.",
                cause=str(exc),
            )
            payload["outcome"] = "failure"
            payload.setdefault("diagnostics", []).append(failure.to_dict())
            # A failing filesystem fake may reject every write. Each retry is
            # isolated so one report can still preserve useful failure data.
            for path, content in (
                ("migration/changes.json", json.dumps(payload, indent=2, sort_keys=True) + "\n"),
                ("migration/changes.md", self._markdown(payload)),
            ):
                try:
                    self.filesystem.write_text_atomic(path, content)
                except Exception:
                    pass
            return failure
        return None

    @staticmethod
    def _markdown(payload: dict[str, Any]) -> str:
        lines = [
            "# Migration Changes",
            "",
            f"- Outcome: `{payload['outcome']}`",
            f"- Migration branch: `{payload['migration_branch']}`",
            "",
            "## Applied Rule IDs",
            "",
        ]
        lines.extend(f"- `{rule_id}`" for rule_id in payload.get("applied_rule_ids", []))
        lines.extend(["", "## Changes", ""])
        for change in payload.get("changes", []):
            status = change.get("status", "")
            reason = f": {change['reason']}" if change.get("reason") else ""
            lines.append(
                f"- `{change['source_path']}` -> `{change['output_path']}` "
                f"(`{change['rule_id']}`, `{status}`){reason}"
            )
        if payload.get("vendored"):
            lines.extend(["", "## Vendored packages", ""])
            for item in payload["vendored"]:
                lines.append(f"- `{item['name']}` (vendored): {item['git_url']} at `{item['commit']}`, listed in `fleet.repos`")
        lines.extend(["", "## TODO Markers", ""])
        if payload.get("todos"):
            lines.extend([f"Open TODOs: {len(payload['todos'])}", ""])
        for todo in payload.get("todos", []):
            robot = f" [{todo['robot_id']}]" if todo.get("robot_id") else ""
            lines.append(f"- `{todo['source_path']}` (`{todo['rule_id']}`){robot}: {todo['reason']}")
        return "\n".join(lines) + "\n"


__all__ = ["MigrationService"]
