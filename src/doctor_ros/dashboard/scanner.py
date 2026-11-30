"""Find fleet folders under the dashboard's start folder."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from doctor_ros.ports.git_layout import RepositoryNotFound, resolve_git_layout

COMPOSE_NAMES = ("docker-compose.yaml", "docker-compose.yml", "compose.yaml", "compose.yml")
SKIPPED = frozenset({"node_modules", "build", "install", "log"})
MAX_DEPTH = 2


class FleetScanError(Exception):
    """The start folder cannot be read."""


@dataclass(frozen=True)
class DiscoveredFleet:
    fleet_id: str
    name: str
    path: Path


def fleet_id_of(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:12]


def compose_file_of(path: Path) -> Path | None:
    for name in COMPOSE_NAMES:
        candidate = Path(path) / name
        if candidate.is_file():
            return candidate
    return None


def state_path_of(path: Path) -> Path | None:
    """The Doctor ROS migration state file of a fleet folder, if one exists."""
    try:
        state = resolve_git_layout(path).state_path
    except (RepositoryNotFound, OSError):
        return None
    return state if state.is_file() else None


def _skipped(name: str) -> bool:
    return name.startswith(".") or name in SKIPPED


def _has_ros_package(path: Path) -> bool:
    for _, folders, files in os.walk(path):
        if "package.xml" in files:
            return True
        folders[:] = [name for name in folders if not _skipped(name)]
    return False


class FleetScanner:
    def __init__(self, start_folder: Path):
        self.start_folder = Path(start_folder)

    def scan(self) -> tuple[DiscoveredFleet, ...]:
        if not os.access(self.start_folder, os.R_OK | os.X_OK) or not self.start_folder.is_dir():
            raise FleetScanError(f"start folder is not a readable folder: {self.start_folder}")
        found: list[DiscoveredFleet] = []
        self._examine(self.start_folder, 0, found)
        return tuple(sorted(found, key=lambda fleet: (fleet.name.lower(), str(fleet.path))))

    def _examine(self, folder: Path, depth: int, found: list[DiscoveredFleet]) -> None:
        if self._qualifies(folder):
            path = folder.resolve()
            found.append(DiscoveredFleet(fleet_id_of(path), path.name, path))
            return
        if depth >= MAX_DEPTH:
            return
        try:
            with os.scandir(folder) as entries:
                children = [Path(entry.path) for entry in entries if entry.is_dir() and not _skipped(entry.name)]
        except OSError:
            return
        for child in children:
            self._examine(child, depth + 1, found)
    @staticmethod
    def _qualifies(folder: Path) -> bool:
        try:
            if compose_file_of(folder) is not None and _has_ros_package(folder):
                return True
            return state_path_of(folder) is not None
        except OSError:
            return False


__all__ = ["DiscoveredFleet", "FleetScanError", "FleetScanner", "compose_file_of", "state_path_of"]
