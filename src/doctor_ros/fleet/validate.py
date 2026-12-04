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
# When a free corridor is this ratio narrower than the footprint, warn about planning risk.
NARROW_PASSAGE_RATIO = 1.5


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


def _narrow_passages(
    view: FleetProfile | Mapping[str, Any],
    graphs: Mapping[str, NavGraph],
    grids: Mapping[str, MapGrid],
) -> list[ValidationFailure]:
    """Warn when a lane's map corridor is narrow relative to the robot footprint.

    When the free corridor along a lane is less than ``NARROW_PASSAGE_RATIO`` times the
    footprint radius, the global planner has only a small band and may fail or produce
    poor paths.  Reported as ``narrow_passage`` (non-blocking: use it as a diagnostic
    warning, not a generation blocker).
    """
    if not isinstance(view, FleetProfile):
        view = FleetProfile(view)
    footprint = view.value("fleet.footprint")
    if not isinstance(footprint, (int, float)):
        return []
    radius = float(footprint)
    warnings: list[ValidationFailure] = []
    for level, graph in graphs.items():
        grid = grids.get(level)
        if grid is None:
            continue
        for lane in graph.lanes:
            cells = lane_cells(grid, graph, lane)
            if not cells:
                continue
            # Count free cells perpendicular to the lane; use a rough corridor width estimate.
            # The supercover gives all cells the lane crosses. We estimate the width at the
            # midpoint by looking at adjacent free cells in the perpendicular direction.
            if not cells:
                continue
            mid_cell = cells[len(cells) // 2]
            row, col = mid_cell
            # Estimate corridor width in metres by counting free cells in the 8-connected
            # neighbourhood perpendicular to the lane direction.
            lane_vec = (
                graph.positions[lane["to"]][0] - graph.positions[lane["from"]][0],
                graph.positions[lane["to"]][1] - graph.positions[lane["from"]][1],
            )
            length = math.hypot(*lane_vec) or 1.0
            # Perpendicular unit vector in image row/col space (approximate)
            perp_col = lane_vec[1] / length
            perp_row = -lane_vec[0] / length
            # Scan along perpendicular to find free cells
            free_half = 0
            for step in range(1, 20):
                r = int(round(row + step * perp_row))
                c = int(round(col + step * perp_col))
                if not grid.contains(r, c) or grid.is_occupied(r, c):
                    break
                free_half += 1
            # Both sides
            free_half_b = 0
            for step in range(1, 20):
                r = int(round(row - step * perp_row))
                c = int(round(col - step * perp_col))
                if not grid.contains(r, c) or grid.is_occupied(r, c):
                    break
                free_half_b += 1
            corridor_cells = 1 + free_half + free_half_b
            corridor_m = corridor_cells * grid.resolution
            if corridor_m < radius * NARROW_PASSAGE_RATIO:
                warnings.append(ValidationFailure(
                    "narrow_passage",
                    f"lane {lane['from']}->{lane['to']}",
                    f"map corridor {corridor_m:.2f} m at {mid_cell} is narrow relative to "
                    f"footprint radius {radius:.2f} m (level {level}); "
                    "consider a planner_only_robot_radius override in the fleet profile.",
                ))
    return warnings
    """Detect a single-line graph where two robots could face each other with no holding bay.

    A graph is 'linear' when every vertex has degree ≤ 2 and there are exactly two endpoints
    (degree-1 vertices).  Any robot whose home and charger both sit on the same side of the
    midpoint as another robot's home/charger from the opposite side can produce an RMF
    negotiation failure.  The check only fires when the fleet has two or more robots on that
    level, and there is at least one robot whose landmarks (start, charger) can only be reached
    from one end before passing through the other robot's landmarks.
    """
    failures: list[ValidationFailure] = []
    if not isinstance(view, FleetProfile):
        view = FleetProfile(view)
    robot_ids = view.robot_ids()
    if len(robot_ids) < 2:
        return failures

    for level, graph in graphs.items():
        if len(graph.vertices) < 2:
            continue
        # Build an undirected degree count (graph.edges has both directions for bidirectional lanes).
        degree: dict[str, int] = {v: 0 for v in graph.vertices}
        seen_undirected: set[frozenset[str]] = set()
        for a, b, _ in graph.edges:
            pair = frozenset((a, b))
            if pair not in seen_undirected:
                seen_undirected.add(pair)
                degree[a] += 1
                degree[b] += 1
        # A linear graph (simple path) has exactly two endpoints with degree 1.
        endpoints = [v for v, d in degree.items() if d <= 1]
        if len(endpoints) != 2:
            continue
        # Confirm it's a path: no vertex with degree > 2.
        if any(d > 2 for d in degree.values()):
            continue
        end_a, end_b = endpoints[0], endpoints[1]

        # Build the ordered path from end_a to end_b.
        adjacency: dict[str, list[str]] = {}
        for a, b, _ in graph.edges:
            if b not in adjacency.get(a, []):
                adjacency.setdefault(a, []).append(b)
            if a not in adjacency.get(b, []):
                adjacency.setdefault(b, []).append(a)
        path: list[str] = [end_a]
        while path[-1] != end_b:
            nexts = [v for v in adjacency.get(path[-1], []) if v not in path]
            if not nexts:
                break
            path.append(nexts[0])

        if len(path) < 2:
            continue

        # Assign each robot to the end it is closer to (by position in the path).
        half = len(path) // 2
        near_a: list[str] = []
        near_b: list[str] = []
        for robot_id in robot_ids:
            level_r = view.section_robot_value("maps", robot_id, "level")
            if level_r != level:
                continue
            start = view.robot_value(robot_id, "start")
            charger = view.section_robot_value("charging", robot_id, "charger")
            landmarks = {v for v in (start, charger) if v in graph.vertices}
            if not landmarks:
                continue
            # Use the minimum index of any landmark in the path as the robot's side.
            indices = [path.index(v) for v in landmarks if v in path]
            if not indices:
                continue
            min_idx = min(indices)
            if min_idx < half:
                near_a.append(robot_id)
            else:
                near_b.append(robot_id)

        if near_a and near_b:
            involved = sorted(set(near_a) | set(near_b))
            failures.append(ValidationFailure(
                "linear_deadlock",
                f"level {level}: {end_a} <-> {end_b}",
                "single-line graph with no holding bay; robots "
                + ", ".join(involved)
                + " can face each other and block. "
                "Declare a holding_bay waypoint in the fleet profile or add a branch.",
            ))
    return failures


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
    failures += _linear_deadlock(view, graphs)
    return tuple(sorted(failures, key=lambda failure: (failure.check, failure.element, failure.detail)))


def validate_warnings(
    profile: Mapping[str, Any] | FleetProfile,
    graphs: Mapping[str, NavGraph],
    grids: Mapping[str, MapGrid],
) -> tuple[ValidationFailure, ...]:
    """Non-blocking map geometry advisories (narrow passages). These do not block generation."""

    view = profile if isinstance(profile, FleetProfile) else FleetProfile(profile)
    warnings = _narrow_passages(view, graphs, grids)
    return tuple(sorted(warnings, key=lambda w: (w.check, w.element, w.detail)))


__all__ = ["SUPPORTED_TASK_TYPES", "lane_cells", "validate", "validate_warnings"]
