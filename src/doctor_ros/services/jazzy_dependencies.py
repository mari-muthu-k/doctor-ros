"""Classify the dependencies of every ``package.xml`` against the Jazzy snapshot."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Collection, Literal, Mapping

from doctor_ros.resources import JazzySnapshot
from doctor_ros.rules.jazzy_rename import RENAME_TABLE
from .repository import manifest_package_name

DependencyClass = Literal["workspace", "renamed", "on jazzy", "system key", "not on jazzy"]

DEPENDENCY_CLASSES: tuple[DependencyClass, ...] = ("on jazzy", "renamed", "workspace", "system key", "not on jazzy")

# Small literal on purpose: analyze must not import a rules module for the tag set.
_DEPENDENCY_TAGS = frozenset({
    "depend", "build_depend", "build_export_depend", "exec_depend",
    "buildtool_depend", "test_depend", "doc_depend", "run_depend",
})


class DependencyManifestError(ValueError):
    """A ``package.xml`` of the fleet could not be parsed."""

    def __init__(self, path: str, cause: str) -> None:
        super().__init__(f"{path}: {cause}")
        self.path = path
        self.cause = cause


@dataclass(frozen=True)
class DependencyRow:
    package: str
    dependency: str
    dependency_class: DependencyClass
    ros2_target: str | None
    robots: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "dependency": self.dependency,
            "class": self.dependency_class,
            "ros2_target": self.ros2_target,
            "robots": list(self.robots),
        }


@dataclass(frozen=True)
class DependencyTable:
    snapshot_date: str
    counts: Mapping[str, int]
    rows: tuple[DependencyRow, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_date": self.snapshot_date,
            "counts": dict(self.counts),
            "rows": [row.to_dict() for row in self.rows],
        }


def classify(
    dependency: str,
    package: str,
    snapshot: JazzySnapshot,
    workspace: Collection[str] = (),
) -> DependencyClass:
    """First match wins: workspace, renamed, on jazzy, system key, not on jazzy.

    ``workspace`` holds the names of the packages found in the analyzed repository.
    A package never counts as a workspace dependency of itself.
    """
    if dependency != package and dependency in workspace:
        return "workspace"
    if dependency in RENAME_TABLE:
        return "renamed"
    if dependency in snapshot.packages:
        return "on jazzy"
    if dependency in snapshot.system_keys:
        return "system key"
    return "not on jazzy"


def _dependency_names(source: str) -> set[str]:
    root = ET.fromstring(source)
    return {
        (child.text or "").strip()
        for child in root
        if child.tag.rsplit("}", 1)[-1] in _DEPENDENCY_TAGS and (child.text or "").strip()
    }


def build_dependency_table(
    package_xmls: Mapping[str, str],
    snapshot: JazzySnapshot,
    robot_packages: Mapping[str, tuple[str, ...] | None] | None = None,
) -> DependencyTable:
    """One row per distinct (package, dependency) pair across every ``package.xml``.

    ``package_xmls`` maps a manifest path to its text. ``robot_packages`` maps a robot id to
    the packages it uses. Raises ``DependencyManifestError`` for a manifest that cannot be parsed.
    """
    parsed: list[tuple[str, set[str]]] = []
    for path in sorted(package_xmls):
        fallback = PurePosixPath(path).parent.name
        try:
            name = manifest_package_name(package_xmls[path], fallback)
            names = _dependency_names(package_xmls[path])
        except ET.ParseError as exc:
            raise DependencyManifestError(path, str(exc)) from exc
        parsed.append((name, names))

    workspace = frozenset(name for name, _ in parsed)
    pairs: set[tuple[str, str]] = {(name, dep) for name, deps in parsed for dep in deps}
    robots_of: dict[str, list[str]] = {}
    for robot, packages in (robot_packages or {}).items():
        for package in packages or ():
            robots_of.setdefault(package, []).append(robot)

    rows = []
    for package, dependency in sorted(pairs):
        kind = classify(dependency, package, snapshot, workspace)
        target = RENAME_TABLE[dependency].ros2_target if kind == "renamed" else None
        rows.append(DependencyRow(package, dependency, kind, target, tuple(sorted(set(robots_of.get(package, ()))))))
    counts = {kind: sum(1 for row in rows if row.dependency_class == kind) for kind in DEPENDENCY_CLASSES}
    return DependencyTable(snapshot.snapshot_date, counts, tuple(rows))
