"""Parse the upfront ``rosdep resolve`` step into a Missing_Keys_List."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from doctor_ros.rules.jazzy_rename import RENAME_TABLE

DEPENDENCY_TAGS = frozenset({
    "depend",
    "build_depend",
    "build_export_depend",
    "buildtool_depend",
    "buildtool_export_depend",
    "exec_depend",
    "test_depend",
    "doc_depend",
    "run_depend",
})

_EXIT_MARKER = re.compile(r"^rosdep_resolve_exit=(\d+)\s*$")
_NO_RULE = re.compile(r"^ERROR:\s*no rosdep rule for\s+(?P<key>.+?)\s*$")
_EXCLUDED_DIRS = frozenset({"build", "install", "log"})


@dataclass(frozen=True)
class MissingRosdepKey:
    """One rosdep key that no rosdep source resolves, with its declaring package."""

    package: str
    rosdep_key: str
    ros2_target: str | None = None
    documentation_url: str | None = None
    # True when the package declares the key only in <exec_depend>: colcon does
    # not need it, so the build skips it and reports a runtime gap.
    runtime_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"package": self.package, "rosdep_key": self.rosdep_key}
        if self.ros2_target is not None:
            data["ros2_target"] = self.ros2_target
        if self.documentation_url is not None:
            data["documentation_url"] = self.documentation_url
        if self.runtime_only:
            data["runtime_only"] = True
        return data


def _unquote(key: str) -> str:
    if len(key) >= 2 and key[0] == key[-1] and key[0] in "'\"":
        return key[1:-1]
    return key


def parse_missing_keys(
    resolve_output: Any,
    manifests: Mapping[str, frozenset[str]],
    runtime_only: Mapping[str, frozenset[str]] | None = None,
) -> list[MissingRosdepKey] | None:
    """Return the sorted, deduplicated missing keys, or ``None`` if unparsable.

    ``resolve_output`` is the ProcessResult-like ``resolve`` of a build run (any
    object with ``stdout`` and ``stderr`` text) or a plain string with the
    combined output. ``manifests`` maps package name to its declared keys and
    ``runtime_only`` maps package name to the keys it declares only in
    ``<exec_depend>``.
    """
    runtime_only = runtime_only or {}
    if isinstance(resolve_output, str):
        stdout, stderr = resolve_output, ""
    else:
        stdout = getattr(resolve_output, "stdout", "") or ""
        stderr = getattr(resolve_output, "stderr", "") or ""

    exit_code: int | None = None
    unknown: set[str] = set()
    for line in (stdout + "\n" + stderr).splitlines():
        line = line.strip()
        marker = _EXIT_MARKER.match(line)
        if marker:
            exit_code = int(marker.group(1))
            continue
        if not line.startswith("ERROR:"):
            continue
        rule = _NO_RULE.match(line)
        if rule is None:
            return None
        key = _unquote(rule.group("key"))
        if not key:
            return None
        unknown.add(key)

    if not unknown:
        return [] if exit_code == 0 else None

    found: set[tuple[str, str]] = set()
    for key in unknown:
        declaring = [package for package, keys in manifests.items() if key in keys]
        if not declaring:
            return None
        found.update((package, key) for package in declaring)

    result: list[MissingRosdepKey] = []
    for package, key in sorted(found):
        entry = RENAME_TABLE.get(key)
        result.append(MissingRosdepKey(
            package,
            key,
            entry.ros2_target if entry is not None else None,
            entry.doc_url if entry is not None else None,
            runtime_only=key in runtime_only.get(package, frozenset()),
        ))
    return result


def _read_tagged_manifests(root: Path) -> dict[str, dict[str, set[str]]]:
    """Map package name to {dependency name: tags declaring it}."""
    manifests: dict[str, dict[str, set[str]]] = {}
    paths = sorted(
        path for path in Path(root).rglob("package.xml")
        if path.is_file() and not any(part in _EXCLUDED_DIRS for part in path.parts)
    )
    for path in paths:
        try:
            tree = ET.parse(path)
        except (ET.ParseError, OSError):
            continue
        name_node = tree.getroot().find("name")
        name = (name_node.text or "").strip() if name_node is not None else ""
        name = name or path.parent.name
        keys = manifests.setdefault(name, {})
        for node in tree.getroot():
            if node.tag in DEPENDENCY_TAGS and node.text and node.text.strip():
                keys.setdefault(node.text.strip(), set()).add(node.tag)
    return manifests


def read_workspace_manifests(root: Path) -> dict[str, frozenset[str]]:
    """Map package name to declared dependency names from ``package.xml`` files."""
    return {name: frozenset(keys) for name, keys in _read_tagged_manifests(root).items()}


def read_runtime_only_keys(root: Path) -> dict[str, frozenset[str]]:
    """Map package name to the dependency names it declares only in ``<exec_depend>``."""
    return {
        name: frozenset(key for key, tags in keys.items() if tags == {"exec_depend"})
        for name, keys in _read_tagged_manifests(root).items()
    }
