"""The nav graph of each level, built from the fleet profile."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from doctor_ros.domain.fleet_profile import FleetProfile


@dataclass(frozen=True)
class NavGraph:
    level: str
    vertices: tuple[str, ...]                          # waypoint names, sorted
    positions: Mapping[str, tuple[float, float]]       # level map-frame metres
    lanes: tuple[Mapping[str, Any], ...]               # profile lanes on this level, sorted by (from, to)
    edges: tuple[tuple[str, str, bool], ...]           # directed (from, to, closed), in lane order

    def index(self, name: str) -> int:
        return self.vertices.index(name)


def build_graph(profile: Mapping[str, Any] | FleetProfile) -> dict[str, NavGraph]:
    view = profile if isinstance(profile, FleetProfile) else FleetProfile(profile)
    waypoints = {str(w["name"]): w for w in view.waypoints()}
    graphs: dict[str, NavGraph] = {}
    for level in sorted({str(item["name"]) for item in view.levels()}):
        names = tuple(sorted(name for name, w in waypoints.items() if w.get("level") == level))
        lanes = tuple(sorted(
            (lane for lane in view.lanes() if lane.get("from") in names and lane.get("to") in names),
            key=lambda lane: (str(lane["from"]), str(lane["to"])),
        ))
        edges: list[tuple[str, str, bool]] = []
        for lane in lanes:
            closed = lane.get("closed") is True
            edges.append((lane["from"], lane["to"], closed))
            if lane.get("bidirectional") is True:
                edges.append((lane["to"], lane["from"], closed))
        graphs[level] = NavGraph(
            level,
            names,
            {name: (float(waypoints[name]["x"]), float(waypoints[name]["y"])) for name in names},
            lanes,
            tuple(edges),
        )
    return graphs


__all__ = ["NavGraph", "build_graph"]
