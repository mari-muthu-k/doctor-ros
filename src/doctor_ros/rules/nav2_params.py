"""Build a Nav2 parameter file from ROS 1 move_base configuration.

The input is a flat list of ``(key path, value, source file)`` entries in load
order (later entries win), collected from the ``rosparam`` and ``param``
elements of a ``move_base`` node. Every key that has a Nav2 equivalent is
carried over with its original value. Every other key is returned in
``Nav2Params.unmapped`` so the caller can report it; nothing is dropped
silently.

Parameter names follow the Nav2 Jazzy ``nav2_params.yaml``: parameters live
under ``<node>: ros__parameters:``, DWB is the ``FollowPath`` controller plugin
of ``controller_server``, costmap nodes are ``<name>: <name>: ros__parameters``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable

import yaml

ParamEntry = tuple[tuple[str, ...], Any, str]


@dataclass
class Nav2Params:
    text: str
    # (move_base key path such as "DWAPlannerROS/holonomic_robot", source file)
    unmapped: list[tuple[str, str]] = field(default_factory=list)
    tree: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


_COSTMAP_IDENTITY = frozenset({
    "global_frame", "robot_base_frame", "update_frequency", "publish_frequency", "rolling_window",
    "width", "height", "resolution", "origin_x", "origin_y", "transform_tolerance",
    "footprint_padding", "robot_radius", "track_unknown_space", "always_send_full_costmap",
})
# Nav2 declares these costmap parameters as integers; ROS 1 files write them as 4.0.
_COSTMAP_INTEGERS = frozenset({"width", "height"})
_PLUGIN_TYPES = {
    "costmap_2d::StaticLayer": "nav2_costmap_2d::StaticLayer",
    "costmap_2d::ObstacleLayer": "nav2_costmap_2d::ObstacleLayer",
    "costmap_2d::VoxelLayer": "nav2_costmap_2d::VoxelLayer",
    "costmap_2d::InflationLayer": "nav2_costmap_2d::InflationLayer",
}
_OBSTACLE_LAYER_IDENTITY = frozenset({
    "enabled", "footprint_clearing_enabled", "max_obstacle_height", "combination_method",
})
_SOURCE_IDENTITY = frozenset({
    "topic", "data_type", "marking", "clearing", "inf_is_valid", "sensor_frame",
    "observation_persistence", "expected_update_rate", "min_obstacle_height", "max_obstacle_height",
    "obstacle_min_range", "obstacle_max_range", "raytrace_min_range", "raytrace_max_range",
})
_SOURCE_RENAMES = {"obstacle_range": "obstacle_max_range", "raytrace_range": "raytrace_max_range"}
_INFLATION_IDENTITY = frozenset({
    "enabled", "inflation_radius", "cost_scaling_factor", "inflate_unknown", "inflate_around_unknown",
})
_STATIC_IDENTITY = frozenset({
    "enabled", "map_topic", "subscribe_to_updates", "first_map_only", "lethal_cost_threshold",
    "unknown_cost_value", "trinary_costmap", "use_maximum", "map_subscribe_transient_local",
})
_DWB_IDENTITY = frozenset({
    "max_vel_x", "min_vel_x", "max_vel_y", "min_vel_y", "max_vel_theta", "acc_lim_x", "acc_lim_y",
    "acc_lim_theta", "decel_lim_x", "decel_lim_y", "decel_lim_theta", "sim_time", "vx_samples",
    "vy_samples", "transform_tolerance",
})
_DWB_RENAMES = {
    "max_vel_trans": "max_speed_xy",
    "min_vel_trans": "min_speed_xy",
    "min_vel_theta": "min_speed_theta",
    "vth_samples": "vtheta_samples",
    "sim_granularity": "linear_granularity",
    "angular_sim_granularity": "angular_granularity",
    "trans_stopped_vel": "trans_stopped_velocity",
    "theta_stopped_vel": "theta_stopped_velocity",
}
_DWB_CRITIC_SCALES = {
    "path_distance_bias": "PathDist",
    "goal_distance_bias": "GoalDist",
    "occdist_scale": "BaseObstacle",
}
_DWB_CRITICS = ["RotateToGoal", "Oscillation", "BaseObstacle", "GoalAlign", "PathAlign", "PathDist", "GoalDist"]
_NAVFN_RENAMES = {"allow_unknown": "allow_unknown", "default_tolerance": "tolerance", "use_astar": "use_astar"}
_TOP_LEVEL_DICTS = frozenset({"local_costmap", "global_costmap", "DWAPlannerROS", "NavfnROS"})


def _flow(value: Any) -> str:
    return yaml.safe_dump(value, default_flow_style=True, width=10**6).strip()


def flatten_yaml(data: Any, prefix: Iterable[str], source: str) -> list[ParamEntry]:
    """Flatten a parsed YAML mapping into leaf entries below ``prefix``."""
    base = tuple(part for part in prefix if part)
    if not isinstance(data, dict):
        return [(base, data, source)] if base else []
    entries: list[ParamEntry] = []
    for key, value in data.items():
        path = (*base, str(key))
        if isinstance(value, dict):
            entries.extend(flatten_yaml(value, path, source))
        else:
            entries.append((path, value, source))
    return entries


def _leaves(value: Any, path: tuple[str, ...]) -> list[tuple[str, ...]]:
    if isinstance(value, dict):
        found: list[tuple[str, ...]] = []
        for key, item in value.items():
            found.extend(_leaves(item, (*path, str(key))))
        return found
    return [path]


class _Builder:
    def __init__(self, entries: Iterable[ParamEntry]):
        self.config: dict[str, Any] = {}
        self.sources: dict[tuple[str, ...], str] = {}
        self.unmapped: list[tuple[str, str]] = []
        self.notes: list[str] = []
        for path, value, source in entries:
            if not path:
                continue
            node = self.config
            for part in path[:-1]:
                child = node.get(part)
                if not isinstance(child, dict):
                    child = {}
                    node[part] = child
                node = child
            node[path[-1]] = value
            self.sources[path] = source

    def source_of(self, path: tuple[str, ...]) -> str:
        # An exact leaf wins, otherwise the closest recorded descendant or ancestor.
        if path in self.sources:
            return self.sources[path]
        for known, source in self.sources.items():
            if known[: len(path)] == path or path[: len(known)] == known:
                return source
        return "<unknown>"

    def report(self, path: tuple[str, ...]) -> None:
        item = ("/".join(path), self.source_of(path))
        if item not in self.unmapped:
            self.unmapped.append(item)

    def report_all(self, value: Any, path: tuple[str, ...]) -> None:
        for leaf in _leaves(value, path):
            self.report(leaf)

    # --- costmaps -------------------------------------------------------
    def _integer(self, costmap: str, key: str, value: float) -> int:
        """Nav2 declares costmap ``width`` and ``height`` as integers; a double fails at start-up."""
        if isinstance(value, int) or float(value).is_integer():
            return int(value)
        rounded = math.ceil(value)
        note = f"{costmap} {key} {value} was rounded up to {rounded}: Nav2 declares costmap {key} as an integer"
        if note not in self.notes:
            self.notes.append(note)
        return rounded

    def _footprint(self, value: Any) -> Any:
        if isinstance(value, (list, tuple)):
            return _flow(value)
        if isinstance(value, str) and "$(" in value and not value.endswith(" "):
            # navigation_launch.py loads the file through RewrittenYaml (which re-dumps the YAML and
            # drops quotes) and then ParameterFile(allow_substs=True) (which substitutes the raw text).
            # A bare footprint list would then parse as a nested YAML array, which ROS 2 cannot hold.
            # The trailing space makes YAML keep the value quoted; the Nav2 footprint parser ignores it.
            return value + " "
        return value

    def _layer(self, cm: str, name: str, layer_type: str, config: dict[str, Any], params: dict[str, Any]) -> None:
        out: dict[str, Any] = {"plugin": layer_type}
        path = (cm, name)
        kind = layer_type.rsplit("::", 1)[-1]
        sources: list[str] = []
        if kind in {"ObstacleLayer", "VoxelLayer"} and isinstance(config.get("observation_sources"), str):
            sources = config["observation_sources"].split()
        for key, value in config.items():
            sub = (*path, key)
            if kind in {"ObstacleLayer", "VoxelLayer"}:
                if key in _OBSTACLE_LAYER_IDENTITY:
                    out[key] = value
                elif key == "observation_sources":
                    out[key] = value
                elif key in sources and isinstance(value, dict):
                    mapped: dict[str, Any] = {}
                    for skey, svalue in value.items():
                        if skey in _SOURCE_IDENTITY:
                            mapped[skey] = svalue
                        elif skey in _SOURCE_RENAMES:
                            mapped[_SOURCE_RENAMES[skey]] = svalue
                        else:
                            self.report_all(svalue, (*sub, str(skey)))
                    out[key] = mapped
                else:
                    self.report_all(value, sub)
            elif kind == "InflationLayer":
                if key in _INFLATION_IDENTITY:
                    out[key] = value
                else:
                    self.report_all(value, sub)
            elif kind == "StaticLayer":
                if key in _STATIC_IDENTITY:
                    out[key] = value
                elif key == "track_unknown_space":
                    params["track_unknown_space"] = value
                else:
                    self.report_all(value, sub)
            else:
                self.report_all(value, sub)
        params[name] = out

    def costmap(self, cm: str, config: dict[str, Any], known_layers: set[str]) -> dict[str, Any]:
        params: dict[str, Any] = {}
        layers: dict[str, str] = {}
        plugins = config.get("plugins")
        if isinstance(plugins, list):
            names: list[str] = []
            for item in plugins:
                if not isinstance(item, dict) or "name" not in item or "type" not in item:
                    self.report((cm, "plugins"))
                    continue
                mapped_type = _PLUGIN_TYPES.get(str(item["type"]))
                if mapped_type is None:
                    self.report((cm, "plugins", str(item["name"])))
                    continue
                names.append(str(item["name"]))
                layers[str(item["name"])] = mapped_type
            params["plugins"] = names
        elif plugins is not None:
            self.report((cm, "plugins"))
        for key, value in config.items():
            if key == "plugins":
                continue
            if key == "footprint":
                params["footprint"] = self._footprint(value)
            elif key in _COSTMAP_INTEGERS and isinstance(value, (int, float)) and not isinstance(value, bool):
                params[key] = self._integer(cm, key, value)
            elif key in _COSTMAP_IDENTITY and not isinstance(value, dict):
                params[key] = value
            elif isinstance(value, dict) and key in layers:
                continue  # handled below, after the layer list order is fixed
            elif isinstance(value, dict) and key in known_layers:
                continue  # configured for the other costmap only; inert here
            else:
                self.report_all(value, (cm, key))
        for name, layer_type in layers.items():
            layer_config = config.get(name)
            self._layer(cm, name, layer_type, layer_config if isinstance(layer_config, dict) else {}, params)
        return {cm: {cm: {"ros__parameters": params}}}

    # --- planners -------------------------------------------------------
    def controller(self, out: dict[str, Any]) -> None:
        dwa = self.config.get("DWAPlannerROS")
        cfg = self.config
        local: dict[str, Any] = {}
        follow: dict[str, Any] = {}
        goal: dict[str, Any] = {}
        progress: dict[str, Any] = {}
        critics: dict[str, Any] = {}
        planner = cfg.get("base_local_planner")
        use_dwb = isinstance(dwa, dict) and (planner is None or str(planner).endswith("DWAPlannerROS"))
        if planner is not None and not str(planner).endswith("DWAPlannerROS"):
            self.report(("base_local_planner",))
        if isinstance(dwa, dict) and not use_dwb:
            self.report_all(dwa, ("DWAPlannerROS",))
        if use_dwb:
            follow["plugin"] = "dwb_core::DWBLocalPlanner"
            for key, value in dwa.items():
                path = ("DWAPlannerROS", key)
                if key in _DWB_IDENTITY:
                    follow[key] = value
                elif key in _DWB_RENAMES:
                    follow[_DWB_RENAMES[key]] = value
                elif key in {"xy_goal_tolerance", "yaw_goal_tolerance"}:
                    goal[key] = value
                elif key == "latch_xy_goal_tolerance":
                    goal["stateful"] = value
                elif key in _DWB_CRITIC_SCALES:
                    critics[_DWB_CRITIC_SCALES[key]] = {"scale": value}
                else:
                    self.report_all(value, (*path,))
            if critics:
                follow["critics"] = list(_DWB_CRITICS)
                follow.update(critics)
        for key, value in cfg.items():
            if key == "controller_frequency":
                local["controller_frequency"] = value
            elif key == "oscillation_timeout":
                progress["movement_time_allowance"] = value
            elif key == "oscillation_distance":
                progress["required_movement_radius"] = value
        if goal:
            local["goal_checker_plugins"] = ["general_goal_checker"]
            local["general_goal_checker"] = {"plugin": "nav2_controller::SimpleGoalChecker", **goal}
        if progress:
            local["progress_checker_plugins"] = ["progress_checker"]
            local["progress_checker"] = {"plugin": "nav2_controller::SimpleProgressChecker", **progress}
        if follow:
            local["controller_plugins"] = ["FollowPath"]
            local["FollowPath"] = follow
        if local:
            out["controller_server"] = {"ros__parameters": local}

    def planner(self, out: dict[str, Any]) -> None:
        params: dict[str, Any] = {}
        navfn = self.config.get("NavfnROS")
        if isinstance(navfn, dict):
            grid: dict[str, Any] = {"plugin": "nav2_navfn_planner::NavfnPlanner"}
            for key, value in navfn.items():
                if key in _NAVFN_RENAMES:
                    grid[_NAVFN_RENAMES[key]] = value
                else:
                    self.report_all(value, ("NavfnROS", key))
            params["planner_plugins"] = ["GridBased"]
            params["GridBased"] = grid
        if "planner_frequency" in self.config:
            params["expected_planner_frequency"] = self.config["planner_frequency"]
        if params:
            out["planner_server"] = {"ros__parameters": params}

    def frames(self, out: dict[str, Any], costmaps: dict[str, dict[str, Any]]) -> None:
        def value(cm: str, key: str) -> Any:
            return costmaps.get(cm, {}).get(key)

        base = value("local_costmap", "robot_base_frame") or value("global_costmap", "robot_base_frame")
        global_frame = value("global_costmap", "global_frame")
        local_frame = value("local_costmap", "global_frame")
        bt: dict[str, Any] = {}
        behavior: dict[str, Any] = {}
        if global_frame:
            bt["global_frame"] = global_frame
            behavior["global_frame"] = global_frame
        if base:
            bt["robot_base_frame"] = base
            behavior["robot_base_frame"] = base
        if local_frame:
            behavior["local_frame"] = local_frame
        if bt:
            out["bt_navigator"] = {"ros__parameters": bt}
        if behavior:
            out["behavior_server"] = {"ros__parameters": behavior}

    def smoother_and_friends(self, out: dict[str, Any], costmaps: dict[str, dict[str, Any]]) -> None:
        """Parameters of the nodes Jazzy ``navigation_launch.py`` starts besides the move_base ones.

        collision_monitor and docking_server fail to configure without them, which aborts
        the navigation lifecycle manager.
        """
        local = costmaps.get("local_costmap", {})
        glob = costmaps.get("global_costmap", {})
        base = local.get("robot_base_frame") or glob.get("robot_base_frame")
        odom = local.get("global_frame") or glob.get("global_frame")

        dwa = self.config.get("DWAPlannerROS")
        dwa = dwa if isinstance(dwa, dict) else {}

        def number(key: str, default: float = 0.0) -> float:
            value = dwa.get(key)
            return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default

        if any(key in dwa for key in ("max_vel_x", "max_vel_theta", "acc_lim_x", "acc_lim_theta")):
            vx, vy, vth = number("max_vel_x"), number("max_vel_y"), number("max_vel_theta")
            ax, ay, ath = number("acc_lim_x"), number("acc_lim_y"), number("acc_lim_theta")
            smoother: dict[str, Any] = {
                "smoothing_frequency": 20.0,
                "scale_velocities": False,
                "feedback": "OPEN_LOOP",
                "max_velocity": [vx, vy, vth],
                # Negative x and theta minimums keep the backup recovery working.
                "min_velocity": [-vx if vx else 0.0, number("min_vel_y", -vy if vy else 0.0), -vth if vth else 0.0],
                "max_accel": [ax, ay, ath],
                "max_decel": [-ax if ax else 0.0, -ay if ay else 0.0, -ath if ath else 0.0],
                "odom_topic": "odom",
            }
            out["velocity_smoother"] = {"ros__parameters": smoother}

        monitor: dict[str, Any] = {}
        if base:
            monitor["base_frame_id"] = base
        if odom:
            monitor["odom_frame_id"] = odom
        monitor.update({
            "cmd_vel_in_topic": "cmd_vel_smoothed",
            "cmd_vel_out_topic": "cmd_vel",
            "transform_tolerance": 0.5,
            "source_timeout": 5.0,
            "base_shift_correction": True,
            "stop_pub_timeout": 2.0,
            "polygons": ["FootprintApproach"],
            # Disabled: commands pass through unchanged, like move_base.
            "FootprintApproach": {
                "type": "polygon",
                "action_type": "approach",
                "footprint_topic": "local_costmap/published_footprint",
                "time_before_collision": 1.2,
                "simulation_time_step": 0.1,
                "min_points": 6,
                "visualize": False,
                "enabled": False,
            },
        })
        topic = self._observation_topic(local) or self._observation_topic(glob)
        # Without an obstacle layer topic, fall back to scan: collision_monitor does not configure
        # without observation_sources.
        monitor["observation_sources"] = ["scan"]
        monitor["scan"] = {"type": "scan", "topic": topic or "scan"}
        out["collision_monitor"] = {"ros__parameters": monitor}

        docking: dict[str, Any] = {}
        if base:
            docking["base_frame"] = base
        if odom:
            docking["fixed_frame"] = odom
        docking["dock_plugins"] = ["simple_charging_dock"]
        docking["simple_charging_dock"] = {"plugin": "opennav_docking::SimpleChargingDock"}
        out["docking_server"] = {"ros__parameters": docking}

    @staticmethod
    def _observation_topic(costmap: dict[str, Any]) -> str | None:
        for layer in costmap.values():
            if not isinstance(layer, dict) or "ObstacleLayer" not in str(layer.get("plugin", "")) and "VoxelLayer" not in str(layer.get("plugin", "")):
                continue
            sources = layer.get("observation_sources")
            for name in sources.split() if isinstance(sources, str) else ():
                source = layer.get(name)
                if isinstance(source, dict) and isinstance(source.get("topic"), str):
                    return source["topic"]
        return None

    def build(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        known_layers: set[str] = set()
        for cm in ("local_costmap", "global_costmap"):
            plugins = self.config.get(cm, {}).get("plugins") if isinstance(self.config.get(cm), dict) else None
            if isinstance(plugins, list):
                known_layers.update(str(p.get("name")) for p in plugins if isinstance(p, dict))
        costmaps: dict[str, dict[str, Any]] = {}
        costmap_nodes: dict[str, Any] = {}
        for cm in ("local_costmap", "global_costmap"):
            config = self.config.get(cm)
            if isinstance(config, dict):
                node = self.costmap(cm, config, known_layers)
                costmap_nodes.update(node)
                costmaps[cm] = node[cm][cm]["ros__parameters"]
            elif config is not None:
                self.report((cm,))
        self.controller(out)
        self.planner(out)
        self.frames(out, costmaps)
        if costmaps:
            self.smoother_and_friends(out, costmaps)
        out.update(costmap_nodes)
        handled = {
            "controller_frequency", "oscillation_timeout", "oscillation_distance", "planner_frequency",
            "base_local_planner",
        }
        for key, value in self.config.items():
            if key in _TOP_LEVEL_DICTS or key in handled:
                continue
            self.report_all(value, (key,))
        return out


def build_nav2_params(entries: Iterable[ParamEntry], *, header: str = "") -> Nav2Params:
    builder = _Builder(entries)
    tree = builder.build()
    header_lines = header.splitlines() + [f"Note: {note}" for note in builder.notes]
    lines = [f"# {line}" if line else "#" for line in header_lines]
    body = yaml.safe_dump(tree, sort_keys=False, default_flow_style=False, width=10**6) if tree else "{}\n"
    text = ("\n".join(lines) + "\n" if lines else "") + body
    return Nav2Params(text, builder.unmapped, tree, builder.notes)


__all__ = ["Nav2Params", "ParamEntry", "build_nav2_params", "flatten_yaml"]
