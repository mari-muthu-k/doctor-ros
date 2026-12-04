"""Find the fleet's own mission and task runner nodes for Open-RMF mode.

In Open-RMF mode the traffic schedule and the task dispatcher decide where every robot goes,
so the fleet's own runners must not send goals as well. The analysis inventory lists the
compose files and launch files of the repository. A compose service that starts a launch file
with a runner node is reported with the node's name; the compose override then switches the
node off through ``DOCTOR_ROS_RMF_DISABLE_NODES`` without editing the base project.

A node is a runner when its name, ``type`` or ``executable`` is a mission, task, trip, job,
patrol or route word followed by a runner, executor, manager, scheduler or sequencer word
(``mission_runner``, ``task-executor.py``). Only the launch file a service starts is read,
not the files it includes.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath
from typing import Any, Mapping, Sequence

from doctor_ros.ports.filesystem import FileSystem

from .compose_robots import ComposeRobotReader

RUNNER = re.compile(r"(mission|task|trip|job|patrol|route)\w*?[_-]?(runner|executor|manager|scheduler|sequencer)", re.I)
_PY_ATTRIBUTE = re.compile(r"""\b(?:executable|name)\s*=\s*['"]([^'"]+)['"]""")


def _stem(value: str) -> str:
    return PurePosixPath(value).stem or value


def runner_nodes(path: str, text: str) -> tuple[str, ...]:
    """Names of the runner nodes a launch file starts."""

    names: set[str] = set()
    if path.lower().endswith(".py"):
        for match in _PY_ATTRIBUTE.finditer(text):
            if RUNNER.search(match.group(1)):
                names.add(_stem(match.group(1)))
        return tuple(sorted(names))
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return ()
    for element in root.iter("node"):
        attributes = [element.attrib.get(key) for key in ("name", "type", "exec")]
        if any(value and RUNNER.search(value) for value in attributes):
            names.add(_stem(element.attrib.get("name") or element.attrib.get("type") or element.attrib.get("exec") or ""))
    return tuple(sorted(name for name in names if name))


def find_runners(
    filesystem: FileSystem, inventory: Sequence[Mapping[str, Any]], yaml_parser: Any
) -> dict[str, tuple[str, ...]]:
    """Map each compose service that starts a launch file with runner nodes to those nodes."""

    launch_files: dict[str, str] = {}
    for item in inventory:
        if item.get("category") == "launch" and item.get("path"):
            launch_files.setdefault(PurePosixPath(str(item["path"])).name, str(item["path"]))
    nodes_by_file: dict[str, tuple[str, ...]] = {}
    result: dict[str, tuple[str, ...]] = {}
    for item in inventory:
        if item.get("category") != "compose" or not item.get("path"):
            continue
        try:
            data = yaml_parser.parse(filesystem.read_text(str(item["path"])), path=str(item["path"]))
        except Exception:
            continue  # an unreadable compose file simply names no services
        for launch in ComposeRobotReader(accept_ros2=True).read(data, str(item["path"])):
            name = PurePosixPath(launch.launch_file).name
            path = launch_files.get(name)
            if path is None:
                continue
            if path not in nodes_by_file:
                try:
                    nodes_by_file[path] = runner_nodes(path, filesystem.read_text(path))
                except (OSError, UnicodeDecodeError, ValueError):
                    nodes_by_file[path] = ()
            if nodes_by_file[path]:
                result[launch.service] = nodes_by_file[path]
    return dict(sorted(result.items()))


__all__ = ["find_runners", "runner_nodes"]
