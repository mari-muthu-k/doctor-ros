"""Access bundled runtime resources from an installed distribution."""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib.resources import files
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # importlib.resources.abc only exists on Python 3.11+; the package supports
    # 3.10, so the type is needed for annotations only.
    from importlib.resources.abc import Traversable


_PACKAGE = "doctor_ros"


def bundled_resource(name: str) -> Traversable:
    """Return a package resource without relying on a checkout or ``__file__``."""
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ValueError("resource name must be a direct bundled filename")
    resource = files(_PACKAGE).joinpath("data", name)
    if not resource.is_file():
        raise FileNotFoundError(f"bundled resource not found: {name}")
    return resource


def read_bundled_resource(name: str, encoding: str = "utf-8") -> str:
    return bundled_resource(name).read_text(encoding=encoding)


def read_jazzy_dockerfile() -> str:
    return read_bundled_resource("jazzy.Dockerfile")


def read_noetic_dockerfile() -> str:
    return read_bundled_resource("noetic.Dockerfile")


def read_jazzy_sim_dockerfile() -> str:
    return read_bundled_resource("jazzy-sim.Dockerfile")


def read_rmf_demo_dockerfile() -> str:
    return read_bundled_resource("rmf-demo.Dockerfile")


def read_ros1_bridge_dockerfile() -> str:
    return read_bundled_resource("ros1-bridge.Dockerfile")


def read_logo_svg() -> str:
    return read_bundled_resource("doctor-ros-mark.svg")


JAZZY_SNAPSHOT_NAME = "jazzy-snapshot.json"


class JazzySnapshotError(RuntimeError):
    """The packaged Jazzy snapshot is missing, unreadable or malformed."""


@dataclass(frozen=True)
class SnapshotSource:
    url: str
    commit: str


@dataclass(frozen=True)
class JazzySnapshot:
    snapshot_date: str
    packages: frozenset[str]
    system_keys: frozenset[str]
    sources: tuple[SnapshotSource, ...]


def read_jazzy_snapshot() -> dict:
    """Return the parsed packaged Jazzy snapshot (raw dict)."""
    try:
        return json.loads(read_bundled_resource(JAZZY_SNAPSHOT_NAME))
    except (OSError, ValueError) as exc:
        raise JazzySnapshotError(
            f"jazzy snapshot {JAZZY_SNAPSHOT_NAME} is missing or unreadable: {exc}"
        ) from exc


def load_jazzy_snapshot() -> JazzySnapshot:
    """Load the packaged snapshot with frozenset package and system-key collections."""
    data = read_jazzy_snapshot()
    try:
        return JazzySnapshot(
            snapshot_date=str(data["snapshot_date"]),
            packages=frozenset(data["packages"]),
            system_keys=frozenset(data["system_keys"]),
            sources=tuple(SnapshotSource(url=s["url"], commit=s["commit"]) for s in data["sources"]),
        )
    except (KeyError, TypeError) as exc:
        raise JazzySnapshotError(
            f"jazzy snapshot {JAZZY_SNAPSHOT_NAME} is malformed: {exc!r}"
        ) from exc


def read_demo_script(name: str) -> str:
    """Return a bundled fleet demo script (``demo_robot.py`` or ``demo_fleet_adapter.py``)."""
    if name not in ("demo_robot.py", "demo_fleet_adapter.py"):
        raise ValueError(f"unknown demo script: {name}")
    return read_bundled_resource(name)


def read_verify_fleet() -> str:
    """Return the in-container Fleet verification script ``verify_fleet.py``."""
    return read_bundled_resource("verify_fleet.py")


def read_probe(name: str) -> str:
    """Return a bundled in-container probe script (``ros1_probe.py`` or ``ros2_probe.py``)."""
    if name not in ("ros1_probe.py", "ros2_probe.py"):
        raise ValueError(f"unknown probe script: {name}")
    return read_bundled_resource(name)
