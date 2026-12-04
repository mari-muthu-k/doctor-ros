"""Deterministic, repository-safe ROS 1 to ROS 2 migration orchestration."""

from __future__ import annotations

import ast
import json
import re
from importlib.resources import files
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
from doctor_ros.data.vendored_sources import VendoredPackage, overlay_copies, repos_file_text, vendored_in
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository
from doctor_ros.ports.state_store import state_store_for
from doctor_ros.rules.engine import MigrationRuleEngine, RuleResult
from doctor_ros.rules.gazebo_rules import bridge_plan, renamed_world, vendored_world_models
from doctor_ros.rules.launch_rules import LaunchContext
from doctor_ros.rules.python_rules import latched_publisher_topics
from .jazzy_dependencies import _dependency_names
from .outcome import outcome as stage_outcome, scan_todo_markers
from .repository import manifest_package_name
from .rmf_runners import gate_runner_nodes, runner_nodes
from .staging import StageCommitter, StageContextError, StageContextLoader


_MIGRATION_ARTIFACTS = ("migration/changes.md", "migration/changes.json")
_SOURCE_SUFFIXES = frozenset({".py", ".cpp", ".cc", ".cxx", ".h", ".hh", ".hpp"})
_INTERFACE_SUFFIXES = frozenset({".msg", ".srv", ".action"})
_LAUNCH_SUFFIXES = frozenset({".launch", ".launch.xml"})
# Gazebo, Docker and move_base configuration files. They are inputs of the Gazebo, Docker
# and launch converters. A file of these types is only handed to the rule engine when a
# registered rule converts it; the move_base .yaml files are read by the launch converter.
_CONVERTER_SUFFIXES = frozenset({".urdf", ".xacro", ".sdf", ".world", ".yaml", ".yml"})
_REWRITE_SKIP_PARTS = frozenset({".git", "migration", "__pycache__", "node_modules", ".hypothesis", ".venv"})
_REWRITE_BINARY_SUFFIXES = frozenset({
    ".pgm", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz", ".tar", ".so", ".pyc", ".dae", ".stl", ".ico",
})


def _is_converter_input(path: Path) -> bool:
    lower_name = path.name.lower()
    return (
        path.suffix.lower() in _CONVERTER_SUFFIXES
        or lower_name == "dockerfile"
        or lower_name.startswith("dockerfile.")
        or lower_name.endswith(".dockerfile")
        or (lower_name.startswith("docker-compose") and path.suffix.lower() in {".yaml", ".yml"})
    )


def _normal_path(path: Path | str) -> str:
    return str(path).replace("\\", "/")


_DEPENDENCY_RENAME_RULE_IDS = frozenset({
    "metadata.dependency_rename.package_xml",
    "metadata.dependency_rename.cmake_find_package",
})
# ROS 2 packages that converted launch and Python files use but ROS 1 manifests never listed.
# Every name is a rosdep key on Jazzy (see data/jazzy-snapshot.json).
_RUNTIME_PACKAGES = frozenset({
    "action_msgs", "ament_index_python", "geometry_msgs", "nav2_amcl", "nav2_bringup",
    "nav2_lifecycle_manager", "nav2_map_server", "nav2_msgs", "nav_msgs", "rcl_interfaces", "rclpy",
    "robot_state_publisher", "ros_gz_bridge", "ros_gz_sim", "sensor_msgs", "std_msgs",
    "std_srvs", "tf2_ros", "xacro",
})
_SIM_SUFFIXES = (".urdf", ".xacro", ".sdf", ".world")
_CPP_SUFFIXES = (".cpp", ".cc", ".cxx", ".h", ".hh", ".hpp")


def _ported_config_names(texts: dict[str, str]) -> set[str]:
    """ROS 1 Config_Rename names whose config a converter ported in this run.

    A name counts as ported when the ROS 2 replacement is present in the
    migrated files and no ROS 1 use of it is left. Python gazebo_msgs uses
    always get their own mapping or TODO, so only C++ uses keep that TODO.
    Gazebo names also need converted Gazebo output (ros_gz_sim launch or gz-sim plugins).
    """
    launch = "\n".join(text for path, text in texts.items() if path.endswith((".launch", ".launch.xml", ".launch.py")))
    yaml = "\n".join(text for path, text in texts.items() if path.endswith((".yaml", ".yml")))
    sim = "\n".join(text for path, text in texts.items() if path.endswith(_SIM_SUFFIXES))
    cpp = "\n".join(text for path, text in texts.items() if path.endswith(_CPP_SUFFIXES))
    old_move_base = re.search(r'pkg="move_base"', launch) is not None
    ported: set[str] = set()
    if 'pkg="nav2_amcl"' in launch and 'pkg="amcl"' not in launch:
        ported.add("amcl")
    if "nav2_bringup" in launch and not old_move_base:
        ported.add("move_base")
    if "dwb_core::DWBLocalPlanner" in yaml and not old_move_base:
        ported.update({"dwa_local_planner", "base_local_planner"})
    if "nav2_navfn_planner::NavfnPlanner" in yaml and not old_move_base:
        ported.update({"navfn", "global_planner"})
    if "ros_gz_sim" in launch and 'pkg="gazebo_ros"' not in launch:
        ported.add("gazebo_ros")
    # Gazebo names count as ported only when converted Gazebo output exists in this run;
    # a package that merely lists them keeps its TODO.
    gz_converted = "ros_gz_sim" in launch or "gz-sim" in sim or "gz::sim" in sim
    if gz_converted and "libgazebo_ros" not in sim and "libgazebo_ros" not in launch:
        ported.add("gazebo_plugins")
    if gz_converted and "gazebo_msgs" not in cpp:
        ported.add("gazebo_msgs")
    return ported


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
            or _is_converter_input(path)
        )

    def _input_paths(self) -> tuple[str, ...]:
        return tuple(sorted(
            _normal_path(path)
            for path in self.filesystem.walk(".")
            if self._is_input(path)
        ))

    def _add_runtime_dependencies(self, paths: Iterable[str]) -> list[str]:
        """Add ``exec_depend`` for ROS 2 packages the converted files reference at run time.

        Launch files name packages in ``pkg=`` and ``find-pkg-share``, Python files import
        them. Returns the package.xml paths that changed.
        """
        texts = self._final_texts(paths)
        manifests = {
            PurePosixPath(path).parent.as_posix(): path
            for path in texts
            if PurePosixPath(path).name.lower() == "package.xml" and "<build_type>ament_" in texts[path]
        }
        references: dict[str, set[str]] = {path: set() for path in manifests.values()}
        for path, text in texts.items():
            if not path.endswith((".launch.xml", ".launch.py", ".py", ".xacro", ".urdf")):
                continue
            owner = max(
                (root for root in manifests if root == "." or path.startswith(f"{root}/")),
                key=lambda root: len(PurePosixPath(root).parts) if root != "." else 0,
                default=None,
            )
            if owner is None:
                continue
            found = references[manifests[owner]]
            if path.endswith(".py") and not path.endswith(".launch.py"):
                found.update(re.findall(r"(?m)^\s*(?:from|import)\s+([A-Za-z_]\w*)", text))
            else:
                found.update(re.findall(r'\bpkg="([A-Za-z_]\w*)"', text))
                found.update(re.findall(r"\$\(find-pkg-(?:share|prefix)\s+([A-Za-z_]\w*)\)", text))
        changed: list[str] = []
        for manifest, used in references.items():
            text = texts[manifest]
            name = manifest_package_name(text, PurePosixPath(manifest).parent.name)
            declared = set(re.findall(r"<(?:build_depend|build_export_depend|exec_depend|depend|test_depend|buildtool_depend)>\s*([^<\s]+)\s*<", text))
            missing = sorted((used & _RUNTIME_PACKAGES) - declared - {name})
            if not missing or "</package>" not in text:
                continue
            lines = "".join(f"  <exec_depend>{item}</exec_depend>\n" for item in missing)
            anchor = text.find("<export>")
            anchor = text.rfind("\n", 0, anchor) + 1 if anchor >= 0 else text.rfind("</package>")
            self.filesystem.write_text_atomic(manifest, text[:anchor] + lines + text[anchor:])
            changed.append(manifest)
        return changed

    def _final_texts(self, paths: Iterable[str]) -> dict[str, str]:
        texts: dict[str, str] = {}
        for path in paths:
            try:
                if self.filesystem.exists(path):
                    texts[path] = self.filesystem.read_text(path)
            except Exception:
                continue
        return texts

    def _engine_handles(self, path: str) -> bool:
        handles = getattr(self.rule_engine, "handles", None)
        return bool(handles(path)) if callable(handles) else False

    def _launch_context(self, paths: Iterable[str]) -> LaunchContext:
        """Fleet knowledge for the launch converter: package roots, launch files, sim time."""
        paths = tuple(paths)
        package_of = self._package_names(paths)
        roots: dict[str, str] = {}
        launch_files: list[str] = []
        for path in paths:
            posix = PurePosixPath(path)
            if posix.name.lower() == "package.xml":
                root = posix.parent.as_posix()
                try:
                    name = manifest_package_name(self.filesystem.read_text(path), posix.parent.name)
                except Exception:
                    name = posix.parent.name
                roots[name] = "" if root == "." else root
            elif path.endswith((".launch", ".launch.xml")):
                launch_files.append(path)
        use_sim_time = False
        for path in launch_files:
            try:
                if re.search(r'name="/?use_sim_time"\s+value="true"', self.filesystem.read_text(path)):
                    use_sim_time = True
                    break
            except Exception:
                continue
        return LaunchContext(
            self.filesystem.read_text, roots, frozenset(launch_files), use_sim_time,
            model_paths=self._model_paths(paths),
            provided_models=self._provided_models(paths),
            bridge_files=self._bridge_files(paths, roots, package_of),
            vendored_packages=frozenset(item.name for item in self._vendored_dependencies(paths)),
            namespaced_nav2=self._namespaced_nav2(launch_files),
            latched_topics=self._latched_topics(paths),
        )

    def _latched_topics(self, paths: tuple[str, ...]) -> frozenset[str]:
        """Topic ends that a ROS 1 Python publisher of the Fleet latches (``latch=True``)."""
        found: set[str] = set()
        for path in paths:
            if not path.endswith(".py") or path.endswith(".launch.py"):
                continue
            try:
                found |= latched_publisher_topics(ast.parse(self.filesystem.read_text(path)))
            except Exception:
                continue  # unreadable or not Python 3: the Python converter reports it
        return frozenset(found)

    def _model_paths(self, paths: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
        """Package -> model folders its package.xml exports as ``gazebo_model_path``, plus the vendored ones."""
        found: dict[str, list[str]] = {}
        for path in paths:
            posix = PurePosixPath(path)
            if posix.name.lower() != "package.xml":
                continue
            try:
                text = self.filesystem.read_text(path)
                name = manifest_package_name(text, posix.parent.name)
            except Exception:
                continue
            for entries in re.findall(r"""<gazebo_ros\b[^>]*?\bgazebo_model_path\s*=\s*["']([^"']*)["']""", text):
                for entry in entries.split(":"):
                    entry = entry.strip()
                    if not entry.startswith("${prefix}"):
                        continue  # an absolute path of the build machine does not exist in the Jazzy image
                    folder = entry[len("${prefix}"):].strip("/") or "."
                    if folder not in found.setdefault(name, []):
                        found[name].append(folder)
        for package in self._vendored_dependencies(paths):
            for folder in package.model_dirs:
                if folder not in found.setdefault(package.name, []):
                    found[package.name].append(folder)
        return {name: tuple(folders) for name, folders in found.items()}

    def _namespaced_nav2(self, launch_files: Iterable[str]) -> bool:
        """Whether a ROS 1 launch file starts move_base under a ``ns`` (group or node)."""
        for path in launch_files:
            try:
                text = self.filesystem.read_text(path)
            except Exception:
                continue
            if re.search(r'type\s*=\s*"move_base"', text) and re.search(r'\bns\s*=\s*"[^"]+"', text):
                return True
        return False

    def _provided_models(self, paths: tuple[str, ...]) -> frozenset[str]:
        """Models that Fleet packages (``models/<name>/``) and Vendored_Packages provide."""
        names: set[str] = set()
        try:
            for item in self.filesystem.walk("."):
                parts = PurePosixPath(_normal_path(item)).parts
                if any(part in _REWRITE_SKIP_PARTS for part in parts):
                    continue
                for index, part in enumerate(parts[:-2]):
                    if part == "models":
                        names.add(parts[index + 1])
                        break
        except Exception:
            pass
        for package in self._vendored_dependencies(paths):
            names |= vendored_world_models(package.name)
        return frozenset(names)

    def _bridge_files(self, paths: tuple[str, ...], roots: dict[str, str], package_of: dict[str, str]) -> dict[str, str]:
        """Description file name -> path of the ros_gz_bridge YAML the Gazebo converter generates for it."""
        bridges: dict[str, str] = {}
        for path in paths:
            if not path.endswith((".urdf", ".xacro")):
                continue
            try:
                source = self.filesystem.read_text(path)
            except Exception:
                continue
            package = package_of.get(path)
            root = roots.get(package) if package else None
            plan = bridge_plan(path, source, None if root is None else (root or "."))
            if plan is not None:
                bridges[PurePosixPath(path).name] = plan.path
        return bridges

    def _rewrite_launch_references(self, renames: dict[str, str], skip: set[str]) -> list[str]:
        """Replace every old launch file name with its new name in all Fleet text files."""
        names = {PurePosixPath(old).name: PurePosixPath(new).name for old, new in renames.items()}
        pattern = re.compile(
            r"(?<![A-Za-z0-9_.\-])(" + "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True)) + r")"
            r"(?![A-Za-z0-9_\-])(?!\.(?:xml|py|yaml|yml)\b)"
        )
        rewritten: list[str] = []
        for item in self.filesystem.walk("."):
            path = _normal_path(item)
            parts = PurePosixPath(path).parts
            if (
                path in skip
                or any(part in _REWRITE_SKIP_PARTS for part in parts)
                or Path(path).suffix.lower() in _REWRITE_BINARY_SUFFIXES
            ):
                continue
            try:
                text = self.filesystem.read_text(path)
            except Exception:
                continue  # binary or unreadable
            if "\x00" in text:
                continue
            updated = pattern.sub(lambda match: names[match.group(1)], text)
            if updated != text:
                self.filesystem.write_text_atomic(path, updated)
                rewritten.append(path)
        return rewritten

    def _rewrite_world_references(self, new_name: str) -> list[str]:
        """Point ``/world/world/...`` topics and services and ``-world world`` spawn arguments at the renamed world."""
        pattern = re.compile(r"(?<![\w.\-])/world/world(?=/)|(?<![\w\-])(-world(?:\s+|=))world(?![\w\-])")

        def replace(match: re.Match[str]) -> str:
            return f"{match.group(1)}{new_name}" if match.group(1) else f"/world/{new_name}"

        rewritten: list[str] = []
        for item in self.filesystem.walk("."):
            path = _normal_path(item)
            parts = PurePosixPath(path).parts
            if (
                any(part in _REWRITE_SKIP_PARTS for part in parts)
                or Path(path).suffix.lower() in _REWRITE_BINARY_SUFFIXES
            ):
                continue
            try:
                text = self.filesystem.read_text(path)
            except Exception:
                continue  # binary or unreadable
            if "\x00" in text:
                continue
            updated = pattern.sub(replace, text)
            if updated != text:
                self.filesystem.write_text_atomic(path, updated)
                rewritten.append(path)
        return rewritten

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
        if hasattr(self.rule_engine, "launch_context"):
            self.rule_engine.launch_context = self._launch_context(paths)
        renames: dict[str, str] = {}
        world_renames: set[str] = set()
        unconverted_launch: set[str] = set()
        for relative in paths:
            if _is_converter_input(Path(relative)) and not self._engine_handles(relative):
                continue  # read by the launch converter or not covered by a rule yet; never reported as unsupported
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

            if relative.lower().endswith((".world", ".sdf")) and result.changed:
                new_world = renamed_world(relative, source)
                if new_world:
                    world_renames.add(new_world)
            target = getattr(result, "rename_to", None)
            if target and target != relative and self.filesystem.exists(target):
                reason = f"{target} already exists, so {relative} was left unchanged"
                marker = TodoMarker("launch.ros2_xml", relative, reason, effective_robot_id)
                todos.append(marker)
                changes.append(MigrationChange(marker.rule_id, relative, relative, "todo", reason, effective_robot_id))
                unconverted_launch.add(relative)
                outcome = "incomplete" if outcome == "success" else outcome
                continue
            changes.extend(result.changes)
            todos.extend(result.todos)
            applications.extend(self._application_records(result, relative, effective_robot_id))
            applied_ids.update(result.applied_rule_ids)
            diagnostics.extend(getattr(result, "diagnostics", ()))
            if relative.endswith((".launch", ".launch.xml")) and not result.changed and result.todos:
                unconverted_launch.add(relative)
            if result.changed and (result.source != source or target):
                try:
                    # Structured interface rules can report a destination
                    # package, but the source workspace path remains the
                    # authoritative in-place migration path. Only a rule that
                    # sets rename_to (the launch converter) moves a file.
                    self.filesystem.write_text_atomic(target or relative, result.source)
                    source_paths.add(target or relative)
                    if target and target != relative:
                        self.filesystem.remove(relative)
                        source_paths.add(relative)
                        renames[relative] = target
                    for extra_path, extra_text in getattr(result, "extra_files", ()):
                        self.filesystem.write_text_atomic(extra_path, extra_text)
                        source_paths.add(extra_path)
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

        if renames:
            rewritten = self._rewrite_launch_references(renames, unconverted_launch)
            for path in rewritten:
                source_paths.add(path)
                changes.append(MigrationChange(
                    "launch.reference_rewrite", path, path, "changed", None, effective_robot_id,
                ))

        if len(world_renames) == 1:
            # gz-sim 8 reserves the world name "world"; every /world/world/... reference follows the rename.
            for path in self._rewrite_world_references(next(iter(world_renames))):
                source_paths.add(path)
                changes.append(MigrationChange(
                    "gazebo.world_reference_rewrite", path, path, "changed", None, effective_robot_id,
                ))

        # In Open-RMF mode the fleet's own mission/task runners must stay idle; fleet_config's compose
        # override sets DOCTOR_ROS_RMF_MODE=1, and this condition is what makes the launch honor it.
        for path in sorted((set(paths) - set(renames)) | source_paths):
            if path in unconverted_launch or not self.filesystem.exists(path):
                continue
            if path.endswith(".launch.py"):
                try:
                    names = runner_nodes(path, self.filesystem.read_text(path))
                except Exception:
                    names = ()
                if names:
                    diagnostics.append(self._diagnostic(
                        "rmf_runner_not_gated",
                        "a runner node in a Python launch file still starts in Open-RMF mode; add "
                        "condition=UnlessCondition(EnvironmentVariable('DOCTOR_ROS_RMF_MODE', default_value='0')).",
                        path=path, configured_value=",".join(names)))
                continue
            if not path.endswith(".launch.xml"):
                continue
            try:
                text = self.filesystem.read_text(path)
                gated_text, gated, skipped = gate_runner_nodes(text)
                if gated:
                    self.filesystem.write_text_atomic(path, gated_text)
                    source_paths.add(path)
                    changes.append(MigrationChange(
                        "rmf.runner_condition", path, path, "changed", None, effective_robot_id,
                    ))
            except Exception as exc:
                diagnostics.append(self._diagnostic(
                    "rmf_runner_gate_failed", "runner nodes could not be switched off for Open-RMF mode.",
                    path=path, cause=str(exc)))
                continue
            if skipped:
                diagnostics.append(self._diagnostic(
                    "rmf_runner_not_gated",
                    "a runner node has its own if/unless, so it still starts in Open-RMF mode; "
                    "add DOCTOR_ROS_RMF_MODE to its condition by hand.",
                    path=path, configured_value=",".join(skipped)))

        vendored = self._vendored_dependencies(paths)
        if vendored:
            try:
                self.filesystem.write_text_atomic("fleet.repos", repos_file_text(vendored))
                source_paths.add("fleet.repos")
                changes.append(MigrationChange(
                    "vendored.repos", "fleet.repos", "fleet.repos", "changed", None, effective_robot_id,
                ))
                # The Dockerfile lays these over the vcs import checkout, as build does in its container.
                data = files("doctor_ros").joinpath("data")
                for package in vendored:
                    for relative, destination in overlay_copies(package):
                        text = data.joinpath(*relative.split("/")).read_text(encoding="utf-8")
                        self.filesystem.write_text_atomic(destination, text)
                        source_paths.add(destination)
                        changes.append(MigrationChange(
                            "vendored.overlay", relative, destination, "changed", None, effective_robot_id,
                        ))
            except Exception as exc:
                diagnostics.append(self._diagnostic(
                    "repos_file_write_failed", "fleet.repos could not be written.",
                    path="fleet.repos", cause=str(exc),
                ))
                outcome = "failure"

        final_paths = (set(paths) - set(renames)) | source_paths
        try:
            for manifest in self._add_runtime_dependencies(final_paths):
                source_paths.add(manifest)
                changes.append(MigrationChange(
                    "metadata.runtime_dependencies", manifest, manifest, "changed", None, effective_robot_id,
                ))
        except Exception as exc:
            diagnostics.append(self._diagnostic(
                "runtime_dependencies_failed", "runtime dependencies could not be added to package.xml.",
                cause=str(exc),
            ))

        # A generic "port its config manually" dependency TODO is dropped once a
        # dedicated converter in this run ported that config and no ROS 1 use is left.
        ported = _ported_config_names(self._final_texts(final_paths))
        dropped = [
            item for item in todos
            if item.rule_id in _DEPENDENCY_RENAME_RULE_IDS and item.ros1_name in ported
        ]
        if dropped:
            todos = [item for item in todos if item not in dropped]
            dropped_keys = {(item.rule_id, item.source_path, item.reason) for item in dropped}
            changes = [
                item for item in changes
                if not (item.status == "todo" and (item.rule_id, item.source_path, item.reason) in dropped_keys)
            ]
            applications = [
                item for item in applications
                if not (item.get("status") == "todo" and (item.get("rule_id"), item.get("source_path"), item.get("reason")) in dropped_keys)
            ]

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
        self._keep_earlier_renames(payload)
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

    def _keep_earlier_renames(self, payload: dict[str, Any]) -> None:
        """Carry rename entries of earlier runs whose output file still exists into this report."""
        try:
            if not self.filesystem.exists("migration/changes.json"):
                return
            earlier = json.loads(self.filesystem.read_text("migration/changes.json")).get("changes", [])
            current = payload["changes"]
            seen = {(item.get("source_path"), item.get("output_path")) for item in current}
            kept = []
            for item in earlier:
                source, output = item.get("source_path"), item.get("output_path")
                if (
                    isinstance(source, str) and isinstance(output, str) and source != output
                    and (source, output) not in seen and self.filesystem.exists(output)
                ):
                    kept.append(item)
                    seen.add((source, output))
            if kept:
                current.extend(kept)
                current.sort(key=lambda item: (
                    str(item.get("source_path", "")), str(item.get("rule_id", "")),
                    str(item.get("status", "")), str(item.get("reason") or ""),
                ))
        except Exception:
            return  # an unreadable earlier report only loses history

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
