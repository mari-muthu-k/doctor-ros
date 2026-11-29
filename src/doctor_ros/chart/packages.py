"""Packages, conditions, changes and TODO rows of the patient chart.

Packages come from ``package.xml`` locations. A condition is ``found`` only when
``changes.json`` has an ``applications`` or ``todos`` record from its rule family in
the package (``catkin -> ament`` is also ``found`` through ``package.xml`` or
``CMakeLists.txt``). Conditions are never inferred from file kinds.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Iterable, Mapping, Sequence

from doctor_ros.chart.model import (
    ConditionRow,
    PackageBuild,
    PackageChart,
    SectionState,
    TodoRow,
)
from doctor_ros.report.collect import ANALYSIS_PATH, CHANGES_PATH, _json

LAUNCH_LABEL = "XML launch (ROS 1) -> ROS 2 launch (XML)"
ROOT_PACKAGE_NAME = "(repository root)"

# (key, label), in the fixed display order. ``interfaces`` is shown only when found.
CONDITIONS = (
    ("rospy", "rospy -> rclpy"),
    ("roscpp", "roscpp -> rclcpp"),
    ("catkin", "catkin -> ament"),
    ("launch", LAUNCH_LABEL),
)
INTERFACES_CONDITION = ("interfaces", "msg/srv")

_LINE_PREFIX = re.compile(r"^line (\d+):")


def family_of(rule_id: str) -> str | None:
    """Condition key of a Rule ID, or ``None`` when it belongs to no condition."""

    if rule_id.startswith("python."):
        return "rospy"
    if rule_id.startswith("cpp."):
        return "roscpp"
    if rule_id.startswith("metadata."):
        return "catkin"
    if rule_id == "launch.ros2_xml":
        return "launch"
    if rule_id == "interfaces.rosidl":
        return "interfaces"
    return None


def _norm(path: str) -> str:
    value = path.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def _is_manifest(path: str) -> bool:
    return PurePosixPath(path).name.lower() == "package.xml"


def _loads(text: str | None) -> Mapping[str, Any] | None:
    if text is None:
        return None
    try:
        return _json(text)
    except Exception:
        return None


def _strings(items: Any, *keys: str) -> Iterable[str]:
    if not isinstance(items, (list, tuple)):
        return
    for item in items:
        if not isinstance(item, Mapping):
            continue
        for key in keys:
            value = item.get(key)
            if isinstance(value, str) and value:
                yield _norm(value)


def _all_paths(analysis: Mapping[str, Any] | None, changes: Mapping[str, Any] | None) -> set[str]:
    paths: set[str] = set()
    if analysis is not None:
        paths.update(_strings(analysis.get("inventory"), "path"))
    if changes is not None:
        for key in ("changes", "todos", "applications"):
            paths.update(_strings(changes.get(key), "source_path"))
    return paths


def manifest_paths_from_texts(texts: Mapping[str, str | None]) -> tuple[str, ...]:
    """Sorted, unique ``package.xml`` paths in the analysis inventory and the change rows. Never raises."""

    try:
        paths = _all_paths(_loads(texts.get(ANALYSIS_PATH)), _loads(texts.get(CHANGES_PATH)))
    except Exception:
        return ()
    return tuple(sorted(path for path in paths if _is_manifest(path)))


def _manifest_name(root: str, text: str | None) -> str:
    fallback = PurePosixPath(root).name
    try:
        if text is None:
            raise ValueError("manifest is not readable")
        xml_root = ET.fromstring(text)
        return next((
            (child.text or "").strip()
            for child in xml_root
            if child.tag.rsplit("}", 1)[-1] == "name" and (child.text or "").strip()
        ), fallback)
    except Exception:
        return fallback


class PackageIndex:
    """Assign repository paths to the package with the deepest ``package.xml`` root."""

    def __init__(self, manifests: Iterable[str], texts: Mapping[str, str | None], redactions: Sequence[str] = ()) -> None:
        from doctor_ros.chart.collect import clean

        self.roots: dict[str, str] = {}
        self.manifest_of: dict[str, str] = {}
        for manifest in sorted({_norm(item) for item in manifests}):
            root = PurePosixPath(manifest).parent.as_posix()
            name = _manifest_name(root, texts.get(manifest))
            self.roots[root] = clean(name, redactions) or ROOT_PACKAGE_NAME
            self.manifest_of[root] = manifest

    def package_of(self, path: str) -> str | None:
        parent = PurePosixPath(_norm(path)).parent
        best: tuple[int, str] | None = None
        for root, name in self.roots.items():
            root_path = PurePosixPath(root)
            try:
                parent.relative_to(root_path)
            except ValueError:
                continue
            depth = len(root_path.parts)
            if best is None or depth > best[0]:
                best = (depth, name)
        return None if best is None else best[1]

    def assign(self, paths: Iterable[str]) -> dict[str, str]:
        result: dict[str, str] = {}
        for path in paths:
            name = self.package_of(path)
            if name is not None:
                result[path] = name
        return result


@dataclass(frozen=True)
class PackageCollection:
    packages: tuple[PackageChart, ...] = ()
    packages_state: SectionState = "not_run"
    changes_state: SectionState = "not_run"
    # robot id -> package names, ``None`` when no source location maps to a package
    robot_packages: Mapping[str, tuple[str, ...] | None] = field(default_factory=dict)


def _valid_changes(data: Mapping[str, Any] | None) -> bool:
    return (
        data is not None
        and isinstance(data.get("outcome"), str)
        and all(isinstance(data.get(key), list) for key in ("changes", "todos", "applications"))
    )


def robot_packages(analysis: Mapping[str, Any] | None, index: PackageIndex) -> dict[str, tuple[str, ...] | None]:
    """Packages of each robot from ``fleet_interface.robots[].source_locations``."""

    result: dict[str, tuple[str, ...] | None] = {}
    interface = analysis.get("fleet_interface") if analysis is not None else None
    robots = interface.get("robots") if isinstance(interface, Mapping) else None
    if not isinstance(robots, list):
        return result
    for robot in robots:
        if not isinstance(robot, Mapping) or not isinstance(robot.get("robot_id"), str) or not robot["robot_id"]:
            continue
        names = {
            name
            for path in _strings(robot.get("source_locations"), "path")
            if (name := index.package_of(path)) is not None
        }
        result[robot["robot_id"]] = tuple(sorted(names)) if names else None
    return result


def _todo_line(todo: Mapping[str, Any], applications: Mapping[tuple[str, str, str], list[int]]) -> int | None:
    key = (_norm(todo["source_path"]), todo["rule_id"], todo["reason"])
    pending = applications.get(key)
    if pending:
        # Records with the same path, rule and text are interchangeable; each takes the next line.
        return pending.pop(0)
    match = _LINE_PREFIX.match(todo["reason"])
    return int(match.group(1)) if match else None


def _application_lines(applications: list[Any]) -> dict[tuple[str, str, str], list[int]]:
    lines: dict[tuple[str, str, str], list[int]] = {}
    for item in applications:
        if not isinstance(item, Mapping) or item.get("status") != "todo":
            continue
        location = item.get("source_location")
        path = item.get("source_path") or (location.get("path") if isinstance(location, Mapping) else None)
        line = location.get("line") if isinstance(location, Mapping) else None
        if isinstance(path, str) and isinstance(item.get("rule_id"), str) and isinstance(item.get("reason"), str):
            if isinstance(line, int) and not isinstance(line, bool) and line > 0:
                lines.setdefault((_norm(path), item["rule_id"], item["reason"]), []).append(line)
    for pending in lines.values():
        pending.sort()
    return lines


def collect_packages(
    texts: Mapping[str, str | None],
    *,
    redactions: Sequence[str] = (),
) -> PackageCollection:
    """Build one diagnosis per package from the analysis, the change records and the manifests.

    ``texts`` maps artifact paths and ``package.xml`` paths to their text (``None`` when missing).
    ``PackageChart.build`` is a ``not run`` placeholder; the build log parser fills it later.
    """

    from doctor_ros.chart.collect import clean

    analysis_text, changes_text = texts.get(ANALYSIS_PATH), texts.get(CHANGES_PATH)
    analysis, changes = _loads(analysis_text), _loads(changes_text)

    if changes_text is None:
        changes_state: SectionState = "not_run"
    elif _valid_changes(changes):
        changes_state = "ok"
    else:
        changes_state = "unreadable"
    changes_ok = changes_state == "ok"

    manifests = manifest_paths_from_texts(texts)
    index = PackageIndex(manifests, texts, redactions)
    by_name: dict[str, list[str]] = {}
    for root, name in sorted(index.roots.items()):
        by_name.setdefault(name, []).append(root)

    robot_map = robot_packages(analysis, index)
    robots_of: dict[str, set[str]] = {name: set() for name in by_name}
    for robot_id, names in robot_map.items():
        for name in names or ():
            robots_of.setdefault(name, set()).add(clean(robot_id, redactions))

    paths = _all_paths(analysis, changes)
    cmake_of: dict[str, bool] = {}
    for path, name in index.assign(paths).items():
        if PurePosixPath(path).name.lower() == "cmakelists.txt":
            cmake_of[name] = True

    # Per package: records by family, changed rows, todos.
    records: dict[str, set[str]] = {}
    changed: dict[str, dict[str, dict[str, set[str]]]] = {}  # name -> family|other -> rule -> files
    counts: dict[str, dict[str, dict[str, int]]] = {}
    todos: dict[str, list[TodoRow]] = {}
    if changes_ok:
        assert changes is not None
        for item in changes["applications"]:
            if isinstance(item, Mapping) and isinstance(item.get("rule_id"), str):
                location = item.get("source_location")
                path = item.get("source_path") or (location.get("path") if isinstance(location, Mapping) else None)
                name = index.package_of(path) if isinstance(path, str) and path else None
                fam = family_of(item["rule_id"])
                if name is not None and fam is not None:
                    records.setdefault(name, set()).add(fam)
        lines = _application_lines(changes["applications"])
        for item in changes["todos"]:
            if not (
                isinstance(item, Mapping)
                and all(isinstance(item.get(key), str) and item.get(key) for key in ("rule_id", "source_path", "reason"))
            ):
                continue
            name = index.package_of(item["source_path"])
            if name is None:
                continue
            fam = family_of(item["rule_id"])
            if fam is not None:
                records.setdefault(name, set()).add(fam)
            todos.setdefault(name, []).append(TodoRow(
                clean(_norm(item["source_path"]), redactions),
                clean(item["rule_id"], redactions),
                clean(item["reason"], redactions),
                _todo_line(item, lines),
            ))
        for item in changes["changes"]:
            if not (
                isinstance(item, Mapping)
                and item.get("status") == "changed"
                and isinstance(item.get("rule_id"), str)
                and isinstance(item.get("source_path"), str)
                and item["rule_id"]
                and item["source_path"]
            ):
                continue
            name = index.package_of(item["source_path"])
            if name is None:
                continue
            fam = family_of(item["rule_id"]) or "other"
            rule = clean(item["rule_id"], redactions)
            changed.setdefault(name, {}).setdefault(fam, {}).setdefault(rule, set()).add(
                clean(_norm(item["source_path"]), redactions)
            )
            bucket = counts.setdefault(name, {}).setdefault(fam, {})
            bucket[rule] = bucket.get(rule, 0) + 1

    packages = []
    for name in sorted(by_name):
        has_manifest = True  # a package exists only because a package.xml is known
        rows = []
        for key, label in (*CONDITIONS, INTERFACES_CONDITION):
            if not changes_ok:
                if key == "interfaces":
                    continue
                rows.append(ConditionRow(key, label, "not_diagnosed" if changes_state == "not_run" else "unreadable"))
                continue
            from_records = key in records.get(name, set())
            from_manifest = key == "catkin" and (has_manifest or cmake_of.get(name, False))
            found = from_records or from_manifest
            # Counts are kept even for a condition without records so totals reconcile with changes.json.
            rule_counts = tuple(sorted(counts.get(name, {}).get(key, {}).items()))
            files = sorted({f for hit in changed.get(name, {}).get(key, {}).values() for f in hit})
            if key == "interfaces" and not (found or rule_counts):
                continue
            evidence = (
                "both" if from_records and from_manifest
                else "records" if from_records
                else "manifest" if from_manifest
                else "none"
            )
            rows.append(ConditionRow(
                key, label, "found" if found else "not_found", evidence,
                tuple(files), rule_counts, sum(n for _, n in rule_counts),
            ))
        other = tuple(sorted(counts.get(name, {}).get("other", {}).items()))
        todo_rows = tuple(sorted(
            todos.get(name, []), key=lambda row: (row.path, row.line or 0, row.rule_id, row.text)
        ))
        packages.append(PackageChart(
            name=name,
            build=PackageBuild("not_run"),
            manifest_path=clean(min(index.manifest_of[root] for root in by_name[name]), redactions),
            robots=tuple(sorted(robots_of.get(name, ()))),
            conditions=tuple(rows),
            other_rules=other,
            todos=todo_rows,
        ))

    if packages:
        packages_state: SectionState = "ok"
    elif analysis_text is None and changes_text is None:
        packages_state = "not_run"
    elif (analysis_text is not None and analysis is None) or (changes_text is not None and changes is None):
        packages_state = "unreadable"
    else:
        packages_state = "ok"
    return PackageCollection(tuple(packages), packages_state, changes_state, robot_map)


__all__ = [
    "CONDITIONS",
    "INTERFACES_CONDITION",
    "LAUNCH_LABEL",
    "PackageCollection",
    "PackageIndex",
    "ROOT_PACKAGE_NAME",
    "collect_packages",
    "family_of",
    "manifest_paths_from_texts",
    "robot_packages",
]
