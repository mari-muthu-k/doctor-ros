"""Ordered deterministic migration rule dispatch."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

from doctor_ros.domain.models import Diagnostic, MigrationChange, TodoMarker
from .python_rules import PythonAstMigration, PythonRuleResult
from .cpp_rules import CPP_RULES, CppMigrationResult, CppRuleEngine


@dataclass(frozen=True)
class RuleSpec:
    """Stable description of one rule family in the registry."""

    rule_id: str
    parser: str
    description: str
    automatic: bool = True
    matcher: Callable[[str], bool] | None = None
    transform: Callable[[str, str, str | None], object] | None = None


@dataclass(frozen=True)
class RuleResult:
    """Parser-neutral result returned by the existing Python/C++ rule engines."""

    source: str
    changed: bool
    changes: tuple = ()
    todos: tuple = ()
    applications: tuple = ()
    applied_rule_ids: tuple[str, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    # New workspace path of a converted file whose name changes (the source is removed).
    rename_to: str | None = None
    # Files generated next to the converted file, as (workspace-relative path, text).
    extra_files: tuple[tuple[str, str], ...] = ()

    @property
    def output(self) -> str:
        return self.source

    @property
    def content(self) -> str:
        return self.source

    @property
    def status(self) -> str:
        if any(getattr(item, "status", None) == "changed" for item in self.changes):
            return "changed"
        if self.todos:
            return "todo"
        return "unchanged"

    @property
    def source_path(self) -> str:
        items = self.changes or self.todos or self.applications
        return getattr(items[0], "source_path", "<memory>") if items else "<memory>"

    @property
    def output_path(self) -> str:
        items = self.changes or self.applications
        return getattr(items[0], "output_path", self.source_path) if items else self.source_path

    @property
    def rule_id(self) -> str | None:
        return self.applied_rule_ids[0] if self.applied_rule_ids else None

    @property
    def reason(self) -> str | None:
        items = self.todos
        return getattr(items[0], "reason", None) if items else None

    @property
    def robot_id(self) -> str | None:
        items = self.changes or self.todos or self.applications
        return getattr(items[0], "robot_id", None) if items else None

    @classmethod
    def from_python(cls, result: PythonRuleResult) -> "RuleResult":
        return cls(result.source, result.changed, result.changes, result.todos, result.applications, result.applied_rule_ids)

    @classmethod
    def from_cpp(cls, result: CppMigrationResult) -> "RuleResult":
        return cls(result.source, result.changed, result.changes, result.todos, (), result.applied_rule_ids, result.diagnostics)


@dataclass(frozen=True)
class StructuredRuleResult:
    """Result for metadata, interface, and launch rules.

    Unlike the parser-specific legacy result, this carries the proposed output
    path because interface definitions move into a ROS 2 interfaces package.
    """

    rule_id: str
    source_path: str
    output_path: str
    content: str
    status: str
    reason: str | None = None
    robot_id: str | None = None
    # Further changes of the same file, one per replacement (for example dependency renames).
    extra_changes: tuple[MigrationChange, ...] = ()
    # TODO markers of a converted file (dependency renames, gazebo_plugins).
    extra_todos: tuple[TodoMarker, ...] = ()
    # True when the converted content belongs at ``output_path`` and the source file is removed.
    rename: bool = False
    # Further files the rule generates, as (workspace-relative path, text).
    extra_files: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.status not in {"changed", "unchanged", "todo"}:
            raise ValueError(f"unsupported rule result status: {self.status}")
        if self.status == "changed" and self.reason is not None:
            raise ValueError("changed rule results cannot have a reason")
        if self.status != "changed" and not self.reason:
            raise ValueError("unchanged and todo rule results require a reason")

    @property
    def changed(self) -> bool:
        return self.status == "changed"

    @property
    def output(self) -> str:
        return self.content

    def migration_change(self) -> MigrationChange:
        return MigrationChange(self.rule_id, self.source_path, self.output_path, self.status, self.reason, self.robot_id)

    def todo_marker(self) -> TodoMarker | None:
        if self.status != "todo":
            return None
        return TodoMarker(self.rule_id, self.source_path, self.reason or "construct was preserved", self.robot_id)

    def to_rule_result(self) -> RuleResult:
        change = self.migration_change()
        todo = self.todo_marker()
        return RuleResult(
            self.content,
            self.status == "changed",
            changes=(change, *self.extra_changes),
            todos=((todo,) if todo is not None else ()) + self.extra_todos,
            applied_rule_ids=(self.rule_id, *dict.fromkeys(
                item.rule_id for item in (*self.extra_changes, *self.extra_todos) if item.rule_id != self.rule_id
            )),
            rename_to=self.output_path if self.rename and self.status == "changed" else None,
            extra_files=self.extra_files if self.status == "changed" else (),
        )


class MigrationRuleEngine:
    """Dispatch source files to the ordered, allow-listed rule registry."""

    PYTHON_SPECS = tuple(
        RuleSpec(rule_id, "ast", rule_id.replace("python.", "").replace(".", " "))
        for rule_id in PythonAstMigration.rule_ids
    )
    CPP_SPECS = tuple(
        RuleSpec(rule.rule_id, "tree-sitter-cpp", rule.rule_id.replace("cpp.", "").replace(".", " "))
        for rule in CPP_RULES
    )

    def __init__(self, python_rules: PythonAstMigration | None = None, cpp_rules: CppRuleEngine | None = None):
        from .launch_rules import LaunchXmlRule, _convert as _convert_launch
        from .gazebo_rules import GazeboHarmonicRule, convert_gazebo
        from .docker_rules import DockerJazzyRule, convert_docker
        from .metadata_rules import CMakeAmentRule, InterfaceRule, PackageFormatRule, PythonPackagingRule

        self.python_rules = python_rules or PythonAstMigration()
        self.cpp_rules = cpp_rules or CppRuleEngine()
        # Fleet knowledge for the launch converter (rosparam files, package roots); set by MigrationService.
        self.launch_context = None
        launch_spec = replace(
            LaunchXmlRule.spec,
            transform=lambda path, source, package_name=None: _convert_launch(path, source, package_name, self.launch_context),
        )
        gazebo_spec = replace(
            GazeboHarmonicRule.spec,
            transform=lambda path, source, package_name=None: convert_gazebo(path, source, package_name, self.launch_context),
        )
        docker_spec = replace(
            DockerJazzyRule.spec,
            transform=lambda path, source, package_name=None: convert_docker(path, source, package_name, self.launch_context),
        )
        self.structured_rules = (
            PackageFormatRule.spec,
            CMakeAmentRule.spec,
            PythonPackagingRule.spec,
            InterfaceRule.spec,
            launch_spec,
            gazebo_spec,
            docker_spec,
        )
        self.rules = self.PYTHON_SPECS + self.CPP_SPECS
        self.all_rules = self.rules + self.structured_rules

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return tuple(rule.rule_id for rule in self.all_rules)

    def migrate(self, source: str, *, source_path: str = "<memory>", robot_id: str | None = None, package_name: str | None = None) -> RuleResult:
        suffix = Path(source_path).suffix.lower()
        if suffix == ".py" and Path(source_path).name != "setup.py":
            self.python_rules.latched_topics = frozenset(getattr(self.launch_context, "latched_topics", frozenset()) or ())
            return RuleResult.from_python(self.python_rules.migrate(source, source_path=source_path, robot_id=robot_id))
        if suffix in {".cpp", ".cc", ".cxx", ".h", ".hh", ".hpp"}:
            return RuleResult.from_cpp(
                self.cpp_rules.migrate(source, source_path=source_path, robot_id=robot_id)
            )
        normalized = PurePosixPath(str(source_path).replace("\\", "/")).as_posix()
        for spec in self.structured_rules:
            if spec.matcher is not None and spec.matcher(normalized) and spec.transform is not None:
                result = spec.transform(normalized, source, package_name)
                if isinstance(result, StructuredRuleResult):
                    if result.robot_id != robot_id:
                        result = replace(
                            result,
                            robot_id=robot_id,
                            extra_changes=tuple(replace(c, robot_id=robot_id) for c in result.extra_changes),
                            extra_todos=tuple(replace(t, robot_id=robot_id) for t in result.extra_todos),
                        )
                    return result.to_rule_result()
                return result
        if source_path == "<memory>":
            return RuleResult.from_python(self.python_rules.migrate(source, source_path=source_path, robot_id=robot_id))
        reason = f"no deterministic parser is registered for {Path(source_path).suffix or 'this source type'}"
        return RuleResult(
            source,
            False,
            changes=(MigrationChange("migration.parser.unsupported", normalized, normalized, "todo", reason=reason, robot_id=robot_id),),
            todos=(TodoMarker("migration.parser.unsupported", normalized, reason, robot_id),),
            applied_rule_ids=("migration.parser.unsupported",),
        )

    def handles(self, source_path: str) -> bool:
        """Whether a registered rule converts this path (otherwise ``migrate`` reports it unsupported)."""
        path = Path(source_path)
        if path.suffix.lower() in {".py", ".cpp", ".cc", ".cxx", ".h", ".hh", ".hpp"}:
            return True
        normalized = PurePosixPath(str(source_path).replace("\\", "/")).as_posix()
        return any(spec.matcher is not None and spec.matcher(normalized) for spec in self.structured_rules)

    def apply_dependency_fix(self, source: str, *, source_path: str, dependency: str) -> RuleResult:
        """Apply the allow-listed, source-preserving build dependency patch."""
        from .metadata_rules import apply_dependency_fix

        return apply_dependency_fix(
            source,
            source_path=source_path,
            dependency=dependency,
        ).to_rule_result()

    def migrate_file(self, source: str, source_path: str, robot_id: str | None = None, package_name: str | None = None) -> RuleResult:
        return self.migrate(source, source_path=source_path, robot_id=robot_id, package_name=package_name)

    def apply_many(self, sources: Iterable[tuple[str, str]], *, package_name: str | None = None, robot_id: str | None = None) -> tuple[RuleResult, ...]:
        return tuple(self.migrate(content, source_path=path, package_name=package_name, robot_id=robot_id) for path, content in sorted(sources, key=lambda item: item[0].replace("\\", "/")))


__all__ = ["MigrationRuleEngine", "RuleResult", "RuleSpec", "StructuredRuleResult"]
