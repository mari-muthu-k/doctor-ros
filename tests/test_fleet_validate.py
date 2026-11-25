"""Task 6.1: nav graph building and fleet validation."""

from __future__ import annotations

from hypothesis import given as hgiven
from hypothesis import settings
from hypothesis import strategies as st

from doctor_ros.domain.fleet_profile import FleetProfile
from doctor_ros.fleet.defaults import apply_defaults
from doctor_ros.fleet.graph import build_graph
from doctor_ros.fleet.maps import MapGrid
from doctor_ros.fleet.validate import lane_cells, validate
from fakes.fleet import given, minimal_profile, waypoint


def free_grid(width=100, height=100, resolution=0.1, occupied=()):
    cells = bytearray(width * height)
    for row, col in occupied:
        cells[row * width + col] = 1
    return MapGrid(width, height, resolution, (0.0, 0.0, 0.0), bytes(cells), "maps/ward.yaml")


def build(points, lanes, robots=None, task_types=None):
    """points: name -> (x, y); lanes: (from, to, bidirectional[, closed]); robots: id -> (start, charger)."""
    robots = robots or {"r1": (next(iter(points)), next(iter(points)))}
    profile = minimal_profile(tuple(robots), waypoints=[waypoint(n, x, y) for n, (x, y) in points.items()])
    profile["traffic"]["lanes"] = [
        given({"from": a, "to": b, "bidirectional": bidi, **({"closed": True} if rest and rest[0] else {})})
        for a, b, bidi, *rest in lanes
    ]
    profile["charging"] = {"robots": {rid: {"charger": given(charger)} for rid, (_, charger) in robots.items()}}
    for entry in profile["robots"]:
        entry["start"] = given(robots[entry["id"]][0])
    if task_types is not None:
        profile["tasks"] = {"task_types": given(task_types)}
    filled, issues = apply_defaults(profile)
    assert issues == ()
    return filled


def run(profile, grid=None, map_errors=None):
    graphs = build_graph(profile)
    grids = {} if map_errors else {"L1": grid or free_grid()}
    return validate(profile, graphs, grids, map_errors)


POINTS = {"a": (1.0, 1.0), "b": (3.0, 1.0), "c": (3.0, 3.0), "d": (8.0, 8.0)}


def test_valid_fleet_has_no_failures():
    profile = build(POINTS, [("a", "b", True), ("b", "c", True), ("c", "d", True)], {"r1": ("a", "c")})
    assert run(profile) == ()
    graph = build_graph(profile)["L1"]
    assert graph.vertices == ("a", "b", "c", "d")
    assert len(graph.edges) == 6


def test_disconnected_graph_names_the_split_component():
    profile = build(POINTS, [("a", "b", True), ("b", "c", True)], {"r1": ("a", "c")})
    failures = [f for f in run(profile) if f.check == "disconnected"]
    assert [f.element for f in failures] == ["level L1: d"]


def test_one_way_lane_makes_the_start_unreachable_from_the_charger():
    profile = build(POINTS, [("a", "b", False), ("b", "c", True), ("c", "d", True)], {"r1": ("a", "c")})
    failures = run(profile)
    assert [(f.check, f.element) for f in failures] == [("unreachable", "robot r1: start a")]


def test_closed_lane_blocks_reachability_but_keeps_the_graph_connected():
    profile = build(POINTS, [("a", "b", True, True), ("b", "c", True), ("c", "d", True)], {"r1": ("a", "c")})
    checks = {(f.check, f.element) for f in run(profile)}
    assert checks == {("unreachable", "robot r1: charger c"), ("unreachable", "robot r1: start a")}


def test_start_or_charger_off_the_robot_level_is_reported():
    profile = build(POINTS, [("a", "b", True), ("b", "c", True), ("c", "d", True)], {"r1": ("a", "c")})
    profile["charging"]["robots"]["r1"]["charger"] = given("zz")
    assert ("unreachable", "robot r1: charger zz") in {(f.check, f.element) for f in run(profile)}


def test_unsupported_task_type_is_reported():
    profile = build(POINTS, [("a", "b", True), ("b", "c", True), ("c", "d", True)], {"r1": ("a", "c")},
                    task_types=["patrol", "disinfect"])
    assert [(f.check, f.element) for f in run(profile)] == [("unsupported_task_type", "disinfect")]


def test_lane_through_a_wall_reports_the_blocked_cells_and_map():
    profile = build({"a": (1.05, 5.05), "b": (8.05, 5.05)}, [("a", "b", True)], {"r1": ("a", "b")})
    wall = {(row, 50) for row in range(100)}
    failures = run(profile, free_grid(occupied=wall))
    assert len(failures) == 1
    failure = failures[0]
    assert failure.check == "lane_crosses_occupied" and failure.element == "lane a->b"
    assert failure.cells == ((49, 50),) and "maps/ward.yaml" in failure.detail


def test_map_errors_and_transform_conflicts_are_reported():
    profile = build(POINTS, [("a", "b", True), ("b", "c", True), ("c", "d", True)],
                    {"r1": ("a", "c"), "r2": ("b", "c")})
    profile["maps"]["robots"]["r2"]["transform"] = given({"tx": 1.0, "ty": 0.0, "yaw": 0.0, "scale": 1.0})
    failures = run(profile, map_errors={"L1": ("map_image_unsupported", "only PGM")})
    checks = [(f.check, f.element) for f in failures]
    assert checks == [("map_image_unsupported", "level L1"), ("transform_conflict", "level L1")]
    assert failures == tuple(sorted(failures, key=lambda f: (f.check, f.element, f.detail)))


def _weak_components(names, lanes):
    neighbours = {name: set() for name in names}
    for a, b, _ in lanes:
        neighbours[a].add(b)
        neighbours[b].add(a)
    seen, count = set(), 0
    for name in names:
        if name in seen:
            continue
        count += 1
        stack = [name]
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(neighbours[current] - seen)
    return count


_NAMES = ["a", "b", "c", "d", "e", "f"]


@st.composite
def _graphs(draw):
    names = draw(st.lists(st.sampled_from(_NAMES), unique=True, min_size=1, max_size=6))
    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1:]]
    chosen = draw(st.lists(st.sampled_from(pairs), unique=True, max_size=len(pairs))) if pairs else []
    return names, [(a, b, draw(st.booleans())) for a, b in chosen]


@settings(max_examples=150)
@hgiven(_graphs())
def test_disconnected_is_reported_exactly_for_more_than_one_weak_component(graph):
    """Feature: fleet-config, Property 7."""
    names, lanes = graph
    points = {name: (1.0 + i, 1.0 + i) for i, name in enumerate(names)}
    profile = build(points, lanes, {"r1": (names[0], names[0])})
    # An empty lane list is unset, so defaults may add two-way lanes; count the lanes in effect.
    effective = [(lane["from"], lane["to"], lane["bidirectional"]) for lane in FleetProfile(profile).lanes()]
    disconnected = [f for f in run(profile) if f.check == "disconnected"]
    assert len(disconnected) == _weak_components(names, effective) - 1


@settings(max_examples=100)
@hgiven(st.integers(1, 6))
def test_removing_the_only_path_reports_the_robot(length):
    """Feature: fleet-config, Property 7 (reachability)."""
    names = [f"w{i}" for i in range(length + 1)]
    points = {name: (1.0 + i, 1.0) for i, name in enumerate(names)}
    chain = [(a, b, True) for a, b in zip(names, names[1:])]
    assert run(build(points, chain, {"r1": (names[0], names[-1])})) == ()
    broken = chain[:-1] + [(names[-2], names[-1], True, True)]
    elements = {f.element for f in run(build(points, broken, {"r1": (names[0], names[-1])}))}
    assert elements == {f"robot r1: charger {names[-1]}", f"robot r1: start {names[0]}"}


_coordinate = st.floats(0.05, 9.95)


@settings(max_examples=150)
@hgiven(_coordinate, _coordinate, _coordinate, _coordinate, st.integers(0, 10_000))
def test_one_occupied_cell_on_the_lane_is_reported_exactly(x0, y0, x1, y1, pick):
    """Feature: fleet-config, Property 8."""
    if abs(x0 - x1) + abs(y0 - y1) < 0.01:
        return
    profile = build({"a": (x0, y0), "b": (x1, y1)}, [("a", "b", True)], {"r1": ("a", "b")})
    assert run(profile) == ()
    cells = lane_cells(free_grid(), build_graph(profile)["L1"], {"from": "a", "to": "b"})
    cell = cells[pick % len(cells)]
    failures = run(profile, free_grid(occupied={cell}))
    assert [(f.check, f.cells) for f in failures] == [("lane_crosses_occupied", (cell,))]


@settings(max_examples=100)
@hgiven(_coordinate, _coordinate, st.floats(10.5, 30.0))
def test_a_lane_end_outside_the_image_is_reported(x0, y0, outside):
    """Feature: fleet-config, Property 8 (bounds)."""
    profile = build({"a": (x0, y0), "b": (outside, y0)}, [("a", "b", True)], {"r1": ("a", "b")})
    failures = run(profile)
    assert [f.check for f in failures] == ["lane_outside_map"]
    assert all(col >= 100 for _, col in failures[0].cells)
