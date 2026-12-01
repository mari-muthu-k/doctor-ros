"""Packages without a Jazzy release that are built from pinned sources.

The table is data, not code: each entry is a frozen record checked when this
module is imported, so a bad commit or a missing overlay file fails early.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib.resources import files
from typing import Iterable, Mapping

_COMMIT = re.compile(r"[0-9a-f]{40}")
_OVERLAY_DIR = "overlays/aws_robomaker_hospital_world"


@dataclass(frozen=True)
class VendoredPackage:
    name: str
    git_url: str
    branch: str
    commit: str                       # 40 lowercase hex
    overlay_files: tuple[str, ...]    # package-data paths relative to doctor_ros/data

    def __post_init__(self) -> None:
        if not self.name or not self.git_url or not self.branch:
            raise ValueError(f"vendored package {self.name!r} needs a name, git URL and branch")
        if not _COMMIT.fullmatch(self.commit):
            raise ValueError(f"vendored package {self.name!r}: commit must be a 40-character lowercase hex SHA")
        data = files("doctor_ros").joinpath("data")
        for relative in self.overlay_files:
            if not data.joinpath(*relative.split("/")).is_file():
                raise ValueError(f"vendored package {self.name!r}: overlay file {relative!r} is not in package data")


def _validated(entries: Iterable[VendoredPackage]) -> Mapping[str, VendoredPackage]:
    table: dict[str, VendoredPackage] = {}
    for entry in entries:
        if entry.name in table:
            raise ValueError(f"duplicate vendored package {entry.name!r}")
        table[entry.name] = entry
    return table


SOURCE_TABLE: Mapping[str, VendoredPackage] = _validated((
    VendoredPackage(
        name="aws_robomaker_hospital_world",
        git_url="https://github.com/aws-robotics/aws-robomaker-hospital-world",
        branch="ros2",
        commit="7161eb8448f5cba6a469da7a79ae5d660b0b7f58",
        overlay_files=(
            f"{_OVERLAY_DIR}/CMakeLists.txt",
            f"{_OVERLAY_DIR}/package.xml",
            f"{_OVERLAY_DIR}/fetch_fuel_models.py",
            f"{_OVERLAY_DIR}/hooks/gz_resource_path.sh.in",
        ),
    ),
))


def overlay_destination(package: VendoredPackage, relative: str) -> str:
    """Path of an overlay file inside the cloned package, e.g. ``hooks/gz_resource_path.sh.in``."""
    prefix = f"overlays/{package.name}/"
    if not relative.startswith(prefix):
        raise ValueError(f"{relative!r} is not an overlay file of {package.name!r}")
    return relative[len(prefix):]


def vendored_in(names: Iterable[str]) -> tuple[VendoredPackage, ...]:
    """Table entries named in ``names``, sorted by package name."""
    wanted = set(names)
    return tuple(SOURCE_TABLE[name] for name in sorted(SOURCE_TABLE) if name in wanted)


def repos_file_text(packages: Iterable[VendoredPackage]) -> str:
    """The vcs-format Repos_File: ``repositories: {name: {type: git, url, version: <sha>}}``."""
    lines = ["repositories:"]
    for package in sorted(packages, key=lambda item: item.name):
        lines.extend([
            f"  {package.name}:",
            "    type: git",
            f"    url: {package.git_url}",
            f"    version: {package.commit}",
        ])
    return "\n".join(lines) + "\n"


__all__ = [
    "SOURCE_TABLE", "VendoredPackage", "overlay_destination", "repos_file_text", "vendored_in",
]
