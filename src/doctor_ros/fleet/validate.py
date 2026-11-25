"""Fleet validation before any Open-RMF file is written.

Every check runs and every failure is returned, sorted by check and element:
map availability, connected nav graph per level, robot start and charger
reachability, lanes inside the map and off occupied cells, supported task
types and one robot transform per level.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Mapping

from doctor_ros.domain.fleet_profile import FleetProfile, ValidationFailure

from .graph import NavGraph
from .maps import MapGrid, supercover

# The task types the generator maps to Open-RMF task capabilities.
SUPPORTED_TASK_TYPES = ("delivery", "go-to-place", "patrol")


def _components(graph: NavGraph) -> list[tuple[str, ...]]:
    parent = {name: name for name in graph.vertices}

    def find(name: str) -> str:
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    for start, end, _ in graph.edges:
        a, b = find(start), find(end)
        if a != b:
            parent[max(a, b)] = min(a, b)
    groups: dict[str, list[str]] = {}
    for name in graph.vertices:
        groups.setdefault(find(name), []).append(name)
    return sorted((tuple(sorted(group)) for group in groups.values()), key=lambda group: (-len(group), group))


def _reachable(graph: NavGraph, start: str) -> set[str]:
    adjacency: dict[str, list[str]] = {}
    for a, b, closed in graph.edges:
        if not closed:
            adjacency.setdefault(a, []).append(b)
    seen = {start}
    queue = deque([start])
    while queue:
        for nxt in adjacency.get(queue.popleft(), ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def _connectivity(graphs: Mapping[str, NavGraph]) -> list[ValidationFailure]:
    failures = []
    for level, graph in graphs.items():
        for component in _components(graph)[1:]:
            failures.append(ValidationFailure(
                "disconnected", f"level {level}: {', '.join(component)}",
                "these waypoints are not connected to the rest of the level's nav graph",
            ))
    return failures


def _reachability(view: FleetProfile, graphs: Mapping[str, NavGraph]) -> list[ValidationFailure]:
    failures = []
    for robot_id in view.robot_ids():
        level = view.section_robot_value("maps", robot_id, "level")
        start = view.robot_value(robot_id, "start")
        charger = view.section_robot_value("charging", robot_id, "charger")
        graph = graphs.get(level)
        missing = False
        for role, name in (("start", start), ("charger", charger)):
            if graph is None or name not in graph.vertices:
                failures.append(ValidationFailure(
                    "unreachable", f"robot {robot_id}: {role} {name}",
                    f"is not a waypoint of the robot's level {level}",
                ))
                missing = True
        if missing:
            continue
        if charger not in _reachable(graph, start):
            failures.append(ValidationFailure(
                "unreachable", f"robot {robot_id}: charger {charger}",
                f"cannot be reached from start {start} along open lanes",
            ))
        if start not in _reachable(graph, charger):
            failures.append(ValidationFailure(
                "unreachable", f"robot {robot_id}: start {start}",
                f"cannot be reached from charger {charger} along open lanes",
            ))
    return failures


def lane_cells(grid: MapGrid, graph: NavGraph, lane: Mapping[str, Any]) -> tuple[tuple[int, int], ...]:
    return supercover(grid, graph.positions[lane["from"]], graph.positions[lane["to"]])


def _lanes_in_map(graphs: Mapping[str, NavGraph], grids: Mapping[str, MapGrid]) -> list[ValidationFailure]:
    failures = []
    for level, graph in graphs.items():
        grid = grids.get(level)
        if grid is None:
            continue
        for lane in graph.lanes:
            cells = lane_cells(grid, graph, lane)
            element = f"lane {lane['from']}->{lane['to']}"
            outside = tuple(sorted(cell for cell in cells if not grid.contains(*cell)))
            blocked = tuple(sorted(cell for cell in cells if grid.is_occupied(*cell)))
            if outside:
                failures.append(ValidationFailure(
                    "lane_outside_map", element, f"leaves the map {grid.map_file} of level {level}", outside))
            if blocked:
                failures.append(ValidationFailure(
                    "lane_crosses_occupied", element,
                    f"crosses occupied cells of the map {grid.map_file} of level {level}", blocked))
    return failures


def _task_types(view: FleetProfile) -> list[ValidationFailure]:
    types = view.value("tasks.task_types") or []
    return [
        ValidationFailure("unsupported_task_type", str(name),
                          f"Open-RMF task types generated by Doctor ROS are {', '.join(SUPPORTED_TASK_TYPES)}")
        for name in types if name not in SUPPORTED_TASK_TYPES
    ]


def _transforms(view: FleetProfile) -> list[ValidationFailure]:
    by_level: dict[str, dict[str, list[str]]] = {}
    for robot_id in view.robot_ids():
        level = view.section_robot_value("maps", robot_id, "level")
        transform = view.section_robot_value("maps", robot_id, "transform")
        key = repr(sorted((transform or {}).items()))
        by_level.setdefault(str(level), {}).setdefault(key, []).append(robot_id)
    return [
        ValidationFailure(
            "transform_conflict", f"level {level}",
            "robots " + "; ".join(", ".join(ids) for ids in groups.values())
            + " use different transforms; the fleet adapter uses one transform per level",
        )
        for level, groups in sorted(by_level.items()) if len(groups) > 1
    ]


def validate(
    profile: Mapping[str, Any] | FleetProfile,
    graphs: Mapping[str, NavGraph],
    grids: Mapping[str, MapGrid],
    map_errors: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[ValidationFailure, ...]:
    """Run every check; ``map_errors`` maps a level to ``(code, detail)`` when its map could not load."""

    view = profile if isinstance(profile, FleetProfile) else FleetProfile(profile)
    failures: list[ValidationFailure] = [
        ValidationFailure(code, f"level {level}", detail) for level, (code, detail) in (map_errors or {}).items()
    ]
    for level in graphs:
        if level not in grids and level not in (map_errors or {}):
            failures.append(ValidationFailure("map_unavailable", f"level {level}", "no map was loaded for this level"))
    failures += _connectivity(graphs)
    failures += _reachability(view, graphs)
    failures += _lanes_in_map(graphs, grids)
    failures += _task_types(view)
    failures += _transforms(view)
    return tuple(sorted(failures, key=lambda failure: (failure.check, failure.element, failure.detail)))


__all__ = ["SUPPORTED_TASK_TYPES", "lane_cells", "validate"]
