"""The one deterministic generator from the fleet profile to Open-RMF files.

Key names follow the Open-RMF references checked when this module was
written:

* fleet adapter: ``rmf_demos`` branch ``jazzy``,
  ``rmf_demos/config/office/tinyRobot_config.yaml`` (``rmf_fleet`` with
  ``limits``, ``profile``, ``battery_system``, ``mechanical_system``,
  ``ambient_system``, ``tool_system``, ``task_capabilities``,
  ``finishing_request`` and ``robots.<name>.charger``; plus
  ``reference_coordinates.<level>.rmf|robot`` point lists);
* building map and nav graph: ``rmf_traffic_editor`` branch ``main``,
  ``rmf_building_map_tools/building_map/{building,level,vertex}.py``
  (``coordinate_system: cartesian_meters``, vertices ``[x, y, z, name,
  params]``, edges ``[start, end, params]``, params ``[type, value]`` with
  1 string, 2 int, 3 double, 4 bool; nav graphs with ``building_name``,
  ``levels.<level>.vertices [x, y, params]`` and ``lanes [i, j, params]``,
  ``doors``, ``lifts`` and ``zones``).

Output paths are relative to ``migration/fleet/rmf/``. The output depends
only on the profile and the map bytes; everything is sorted.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from doctor_ros.domain.fleet_profile import FleetProfile

from .emit import dump_yaml
from .graph import NavGraph, build_graph
from .maps import MapGrid, apply_transform
from .runtime import fleet_manager_section, runtime_files

_STRING, _INT, _DOUBLE, _BOOL = 1, 2, 3, 4
_REFERENCE_POINTS = ((0.0, 0.0), (10.0, 0.0), (0.0, 10.0), (10.0, 10.0))


def _doors(view: FleetProfile, graphs: Mapping[str, NavGraph]) -> dict[str, list[dict[str, Any]]]:
    """Doors per level with endpoints across the middle of their lane."""

    by_level: dict[str, list[dict[str, Any]]] = {}
    for door in sorted(view.value("access.doors") or [], key=lambda item: str(item["name"])):
        a, b = door["lane"]
        for level, graph in graphs.items():
            if a in graph.positions and b in graph.positions:
                (ax, ay), (bx, by) = graph.positions[a], graph.positions[b]
                length = math.hypot(bx - ax, by - ay) or 1.0
                nx, ny = -(by - ay) / length, (bx - ax) / length
                mx, my = (ax + bx) / 2, (ay + by) / 2
                half = float(door["width"]) / 2
                by_level.setdefault(level, []).append({
                    "name": door["name"],
                    "type": door["type"],
                    "lane": {a, b},
                    "endpoints": ((mx + nx * half, my + ny * half), (mx - nx * half, my - ny * half)),
                })
                break
    return by_level


def _door_on(doors: list[dict[str, Any]], a: str, b: str) -> str | None:
    for door in doors:
        if door["lane"] == {a, b}:
            return str(door["name"])
    return None


def _chargers(view: FleetProfile) -> set[str]:
    return {str(view.section_robot_value("charging", robot_id, "charger")) for robot_id in view.robot_ids()}


def fleet_adapter(view: FleetProfile) -> dict[str, Any]:
    types = set(view.value("tasks.task_types") or ())
    robots = {}
    for robot_id in view.robot_ids():
        state = lambda name: view.section_robot_value("state_tracking", robot_id, name)  # noqa: E731
        robots[robot_id] = {
            "charger": view.section_robot_value("charging", robot_id, "charger"),
            # Values the Doctor ROS fleet adapter reads; Open-RMF ignores this block.
            "doctor_ros": {
                "navigation_stack": view.robot_value(robot_id, "navigation_stack"),
                "namespace": view.robot_value(robot_id, "namespace"),
                "start": view.robot_value(robot_id, "start"),
                "level": view.section_robot_value("maps", robot_id, "level"),
                "odometry_topic": state("odometry_topic"),
                "battery_topic": state("battery_topic"),
                "mode_topic": state("mode_topic"),
                "emergency_stop": view.value("access.emergency_stop"),
                "manual_mode_topic": view.value("access.manual_mode_topic"),
            },
        }
    reference: dict[str, Any] = {}
    for level in sorted(str(item["name"]) for item in view.levels()):
        transform = next(
            (view.section_robot_value("maps", robot_id, "transform") for robot_id in view.robot_ids()
             if view.section_robot_value("maps", robot_id, "level") == level),
            {"tx": 0.0, "ty": 0.0, "yaw": 0.0, "scale": 1.0},
        )
        reference[level] = {
            "rmf": [list(apply_transform(transform, x, y)) for x, y in _REFERENCE_POINTS],
            "robot": [[x, y] for x, y in _REFERENCE_POINTS],
        }
    fleet = lambda name: view.value(f"fleet.{name}")  # noqa: E731
    return {
        "rmf_fleet": {
            "name": fleet("name"),
            "limits": {"linear": fleet("limits.linear"), "angular": fleet("limits.angular")},
            "profile": {"footprint": fleet("footprint"), "vicinity": fleet("vicinity")},
            "reversible": fleet("reversible"),
            "battery_system": {
                "voltage": fleet("battery_system.voltage"),
                "capacity": fleet("battery_system.capacity"),
                "charging_current": fleet("battery_system.charging_current"),
            },
            "mechanical_system": {
                "mass": fleet("mechanical_system.mass"),
                "moment_of_inertia": fleet("mechanical_system.moment_of_inertia"),
                "friction_coefficient": fleet("mechanical_system.friction_coefficient"),
            },
            "ambient_system": {"power": fleet("ambient_system.power")},
            "tool_system": {"power": fleet("tool_system.power")},
            "recharge_threshold": view.value("charging.recharge_threshold"),
            "recharge_soc": view.value("charging.recharge_soc"),
            "publish_fleet_state": fleet("publish_fleet_state"),
            "account_for_battery_drain": fleet("account_for_battery_drain"),
            # go-to-place needs no capability flag; every fleet accepts it.
            "task_capabilities": {"loop": "patrol" in types, "delivery": "delivery" in types},
            "finishing_request": fleet("finishing_request"),
            "robots": robots,
        },
        "reference_coordinates": reference,
        "fleet_manager": fleet_manager_section(view),
    }


def building_map(view: FleetProfile, graphs: Mapping[str, NavGraph], doors: Mapping[str, list]) -> dict[str, Any]:
    chargers = _chargers(view)
    elevations = {str(item["name"]): float(item["elevation"]) for item in view.levels()}
    levels = {}
    for level, graph in sorted(graphs.items()):
        vertices = [[x, y, 0.0, name, {"is_charger": [_BOOL, name in chargers]}]
                    for name in graph.vertices for x, y in (graph.positions[name],)]
        lanes = [[graph.index(lane["from"]), graph.index(lane["to"]), {
            "bidirectional": [_BOOL, lane.get("bidirectional") is True],
            "graph_idx": [_INT, 0],
            "orientation": [_STRING, ""],
            "speed_limit": [_DOUBLE, float(lane.get("speed_limit") or 0.0)],
        }] for lane in graph.lanes]
        door_edges = []
        for door in doors.get(level, ()):
            start = len(vertices)
            for x, y in door["endpoints"]:
                vertices.append([x, y, 0.0, "", {}])
            door_edges.append([start, start + 1, {
                "name": [_STRING, door["name"]],
                "type": [_STRING, door["type"]],
                "motion_axis": [_STRING, "start"],
                "motion_degrees": [_DOUBLE, 90.0],
                "motion_direction": [_INT, 1],
            }])
        levels[level] = {
            "elevation": elevations.get(level, 0.0),
            "drawing": {"filename": f"maps/{level}.pgm"},
            "vertices": vertices,
            "lanes": lanes,
            "doors": door_edges,
        }
    return {"name": view.value("fleet.name"), "coordinate_system": "cartesian_meters", "levels": levels, "lifts": {}}


def nav_graph(view: FleetProfile, graphs: Mapping[str, NavGraph], doors: Mapping[str, list]) -> dict[str, Any]:
    chargers = _chargers(view)
    speeds = {(lane["from"], lane["to"]): lane.get("speed_limit") for graph in graphs.values() for lane in graph.lanes}
    # Capacity-1 lanes map to Open-RMF mutex groups: only one robot may traverse the lane at a time.
    capacity_1_lanes: set[frozenset[str]] = set()
    for graph in graphs.values():
        for lane in graph.lanes:
            if lane.get("capacity") == 1:
                capacity_1_lanes.add(frozenset((lane["from"], lane["to"])))
    levels = {}
    door_map = {}
    mutex_names: dict[frozenset[str], str] = {}
    for level, graph in sorted(graphs.items()):
        lanes = []
        for a, b, _ in graph.edges:
            params: dict[str, Any] = {"speed_limit": float(speeds.get((a, b), speeds.get((b, a))) or 0.0)}
            door = _door_on(doors.get(level, []), a, b)
            if door is not None:
                params["door_name"] = door
            pair = frozenset((a, b))
            if pair in capacity_1_lanes:
                if pair not in mutex_names:
                    mutex_names[pair] = "mutex_" + "_".join(sorted(pair))
                params["mutex"] = mutex_names[pair]
            lanes.append([graph.index(a), graph.index(b), params])
        levels[level] = {
            "vertices": [[*graph.positions[name], {"name": name, "is_charger": name in chargers}]
                         for name in graph.vertices],
            "lanes": lanes,
        }
        for door in doors.get(level, ()):
            door_map[door["name"]] = {"endpoints": [list(point) for point in door["endpoints"]], "map": level}
    return {"building_name": view.value("fleet.name"), "levels": levels, "doors": door_map, "lifts": {}, "zones": {}}


def lane_closures(view: FleetProfile, graphs: Mapping[str, NavGraph]) -> dict[str, Any]:
    closed = []
    for level, graph in sorted(graphs.items()):
        for index, (a, b, is_closed) in enumerate(graph.edges):
            if is_closed:
                closed.append({"level": level, "from": a, "to": b, "lane_index": index})
    return {"fleet_name": view.value("fleet.name"), "closed_lanes": closed}


def generate(
    profile: Mapping[str, Any] | FleetProfile,
    grids: Mapping[str, MapGrid],
    map_bytes: Mapping[str, bytes],
    runners: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, bytes]:
    """Return every generated file, keyed by its path below ``migration/fleet/rmf/``.

    ``runners`` maps base-compose services to the mission or task runner nodes that RMF mode
    switches off (see :func:`doctor_ros.fleet.runtime.compose_override`).
    """

    del grids  # geometry is validated before generation; coordinates are map-frame metres
    view = profile if isinstance(profile, FleetProfile) else FleetProfile(profile)
    graphs = build_graph(view)
    doors = _doors(view, graphs)
    name = view.value("fleet.name")
    files = {
        "fleet_adapter.yaml": dump_yaml(fleet_adapter(view)).encode("utf-8"),
        f"{name}.building.yaml": dump_yaml(building_map(view, graphs, doors)).encode("utf-8"),
        f"nav_graphs/{name}.yaml": dump_yaml(nav_graph(view, graphs, doors)).encode("utf-8"),
        "lane_closures.yaml": dump_yaml(lane_closures(view, graphs)).encode("utf-8"),
    }
    files.update(runtime_files(view, runners))
    for level in sorted(graphs):
        files[f"maps/{level}.pgm"] = bytes(map_bytes[level])
    return dict(sorted(files.items()))


__all__ = ["building_map", "fleet_adapter", "generate", "lane_closures", "nav_graph"]
