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
    ros1_branch: str | None = None    # optional ROS 1 source (same repo) for the Noetic baseline build
    ros1_commit: str | None = None    # 40 lowercase hex, required with ros1_branch
    model_dirs: tuple[str, ...] = ()  # install-share folders with models, appended to GZ_SIM_RESOURCE_PATH

    def __post_init__(self) -> None:
        if not self.name or not self.git_url or not self.branch:
            raise ValueError(f"vendored package {self.name!r} needs a name, git URL and branch")
        if not _COMMIT.fullmatch(self.commit):
            raise ValueError(f"vendored package {self.name!r}: commit must be a 40-character lowercase hex SHA")
        if bool(self.ros1_branch) != bool(self.ros1_commit):
            raise ValueError(f"vendored package {self.name!r}: ros1_branch and ros1_commit go together")
        if self.ros1_commit and not _COMMIT.fullmatch(self.ros1_commit):
            raise ValueError(f"vendored package {self.name!r}: ros1_commit must be a 40-character lowercase hex SHA")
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
        ros1_branch="ros1",
        ros1_commit="39969a9d250135835cf13b480865647d1a87b6f4",
        model_dirs=("models", "fuel_models"),
    ),
))


def overlay_destination(package: VendoredPackage, relative: str) -> str:
    """Path of an overlay file inside the cloned package, e.g. ``hooks/gz_resource_path.sh.in``."""
    prefix = f"overlays/{package.name}/"
    if not relative.startswith(prefix):
        raise ValueError(f"{relative!r} is not an overlay file of {package.name!r}")
    return relative[len(prefix):]


# Fleet folder that migrate fills with the overlay files of the Vendored_Packages, so a Docker build
# (which only sees the fleet folder) can lay them over the ``vcs import`` checkout like build does.
# Each file gets OVERLAY_SUFFIX, so colcon, analyze and migrate never take the overlay's
# package.xml or scripts for a package or a source of the fleet.
OVERLAYS_DIR = "fleet_overlays"
OVERLAY_SUFFIX = ".overlay"


def overlay_copies(package: VendoredPackage) -> tuple[tuple[str, str], ...]:
    """(package-data path, fleet path) of each overlay file, e.g. ``fleet_overlays/<name>/CMakeLists.txt.overlay``."""
    return tuple(
        (relative, f"{OVERLAYS_DIR}/{package.name}/{overlay_destination(package, relative)}{OVERLAY_SUFFIX}")
        for relative in package.overlay_files
    )


def ros1_vendored(packages: Iterable[VendoredPackage]) -> tuple[VendoredPackage, ...]:
    """The entries that have a ROS 1 source, in the given order."""
    return tuple(item for item in packages if item.ros1_branch and item.ros1_commit)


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
    "OVERLAYS_DIR", "OVERLAY_SUFFIX", "SOURCE_TABLE", "VendoredPackage", "overlay_copies", "overlay_destination", "repos_file_text",
    "ros1_vendored", "vendored_in",
]
