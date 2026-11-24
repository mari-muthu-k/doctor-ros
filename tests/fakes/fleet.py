"""Fleet profile builders shared by the fleet-config tests."""

from __future__ import annotations

import copy
from typing import Any

from doctor_ros.domain.fleet_profile import inferred, provided
from doctor_ros.fleet.defaults import apply_defaults

FI = "migration/fleet/fleet-interface.yaml"
MISSION = "config/missions/round.yaml"
MAP = "maps/ward.yaml"
CONFIG = "docs/fleet.xlsx"


def waypoint(name: str, x: float, y: float, *, level: str = "L1", source: str = MISSION, **extra: Any) -> dict:
    return inferred({"name": name, "level": level, "x": float(x), "y": float(y), **extra}, source)


def minimal_profile(robot_ids=("r1",), waypoints=None) -> dict[str, Any]:
    """Only inferred values, as a fresh skeleton would hold; valid after defaults."""

    if waypoints is None:
        waypoints = [waypoint(f"{robot_id}_charger", 1.0 + 2 * index, 1.0) for index, robot_id in enumerate(robot_ids)]
        waypoints.append(waypoint("ward", 1.0, 3.0))
    return {
        "schema": "doctor-ros/fleet-profile",
        "version": 1,
        "robots": [{"id": robot_id, "navigation_stack": inferred("ros1_move_base", f"{FI}#robots/{robot_id}")}
                   for robot_id in robot_ids],
        "state_tracking": {"robots": {robot_id: {"odometry_topic": inferred("odom", "src/base.py:3")}
                                      for robot_id in robot_ids}},
        "maps": {"levels": [inferred({"name": "L1", "map_file": MAP, "elevation": 0.0}, MAP)]},
        "traffic": {"waypoints": waypoints},
    }


def complete_profile(robot_ids=("r1",), **kwargs) -> dict[str, Any]:
    profile, issues = apply_defaults(minimal_profile(robot_ids, **kwargs))
    assert issues == (), issues
    return profile


def with_value(profile: dict[str, Any], dotted: str, node: Any) -> dict[str, Any]:
    result = copy.deepcopy(profile)
    target = result
    parts = dotted.split(".")
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = node
    return result


def given(value: Any) -> dict[str, Any]:
    return provided(value, CONFIG)


def pgm(width: int, height: int, occupied=(), *, ascii: bool = False, maxval: int = 255) -> bytes:
    """A PGM image: free cells are near white, ``occupied`` ``(row, col)`` cells are black."""

    free = round(254 * maxval / 255)
    cells = set(occupied)
    values = [0 if (row, col) in cells else free for row in range(height) for col in range(width)]
    if ascii:
        body = "\n".join(" ".join(str(v) for v in values[r * width:(r + 1) * width]) for r in range(height))
        return f"P2\n# test map\n{width} {height}\n{maxval}\n{body}\n".encode("ascii")
    header = f"P5\n# test map\n{width} {height}\n{maxval}\n".encode("ascii")
    if maxval < 256:
        return header + bytes(values)
    return header + b"".join(value.to_bytes(2, "big") for value in values)


def map_yaml(image: str = "ward.pgm", resolution: float = 0.1, origin=(0.0, 0.0, 0.0), negate: int = 0) -> str:
    return (f"image: {image}\nresolution: {resolution}\norigin: [{origin[0]}, {origin[1]}, {origin[2]}]\n"
            f"negate: {negate}\noccupied_thresh: 0.65\nfree_thresh: 0.196\n")


# -- the fleet fixture in tests/fixtures/fleet ---------------------------------

import shutil  # noqa: E402
from pathlib import Path  # noqa: E402

import yaml  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "fleet"


def fixture_profile(name: str = "complete") -> dict[str, Any]:
    return yaml.safe_load((FIXTURE / "profiles" / f"{name}.yaml").read_text(encoding="utf-8"))


def fixture_map() -> tuple[str, bytes]:
    return ((FIXTURE / "repo/maps/ward.yaml").read_text(encoding="utf-8"),
            (FIXTURE / "repo/maps/ward.pgm").read_bytes())


def write_fleet_repo(root: Path, profile: str | None = "complete", *, analysis: bool = True,
                     spreadsheet: bool = True) -> Path:
    """Copy the fixture workspace with its recorded analysis; optionally place a profile."""

    shutil.copytree(FIXTURE / "repo", root, dirs_exist_ok=True)
    if spreadsheet:
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs/fleet.xlsx").write_bytes(b"not read by doctor ros")
    if analysis:
        (root / "migration/fleet").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE / "fleet-interface.yaml", root / "migration/fleet/fleet-interface.yaml")
        shutil.copyfile(FIXTURE / "analysis.json", root / "migration/analysis.json")
    if profile is not None:
        (root / "migration/fleet").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE / "profiles" / f"{profile}.yaml", root / "migration/fleet/fleet-profile.yaml")
    return root
