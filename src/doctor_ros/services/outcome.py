"""Stage outcome mapping and TODO marker rescanning shared by analyze and migrate."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from doctor_ros.domain.models import TodoMarker
from doctor_ros.ports.filesystem import FileSystem

# Text written by the migration rules above a construct that needs manual work.
TODO_MARKER = "TODO(doctor-ros)"
TODO_RULE_ID = "migration.todo.marker"

_MARKER_LINE = re.compile(re.escape(TODO_MARKER) + r"[:\s]*(?P<text>.*)")
_SKIP_PARTS = frozenset({".git", "migration", "__pycache__", "node_modules"})
_TEXT_SUFFIXES = frozenset({
    ".py", ".cpp", ".cc", ".cxx", ".h", ".hh", ".hpp", ".xml", ".launch", ".yaml", ".yml",
    ".urdf", ".xacro", ".sdf", ".world", ".txt", ".cmake", ".msg", ".srv", ".action", ".md",
})
_TEXT_NAMES = frozenset({"dockerfile"})


def outcome(open_count: int) -> str:
    """Return ``success`` when nothing is open, otherwise ``incomplete``."""
    return "success" if open_count == 0 else "incomplete"


def _is_text_candidate(path: Path) -> bool:
    if any(part in _SKIP_PARTS for part in path.parts):
        return False
    return path.suffix.lower() in _TEXT_SUFFIXES or path.name.lower() in _TEXT_NAMES


def scan_todo_markers(filesystem: FileSystem, paths: Iterable[Path | str] | None = None) -> list[TodoMarker]:
    """Return one marker per TODO comment currently present in the Fleet.

    The scan reads the files as they are now, so a TODO whose comment was
    removed or fixed is not reported. Unreadable files are skipped.
    """
    candidates = paths if paths is not None else filesystem.walk(".")
    markers: list[TodoMarker] = []
    for item in candidates:
        path = Path(item)
        if not _is_text_candidate(path):
            continue
        relative = path.as_posix()
        try:
            text = filesystem.read_text(relative)
        except Exception:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            match = _MARKER_LINE.search(line)
            if match:
                detail = match.group("text").strip().removesuffix("-->").strip() or "manual action required"
                markers.append(TodoMarker(TODO_RULE_ID, relative, f"line {number}: {detail}"))
    return sorted(markers, key=lambda m: m.source_path)


__all__ = ["TODO_MARKER", "TODO_RULE_ID", "outcome", "scan_todo_markers"]
