"""Baseline, topic-mapping, graph and navigation models used by verify."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from typing import Any, Literal, Mapping

import yaml

Direction = Literal["input", "output"]
MappingKind = Literal["topic", "action"]
BaselineSource = Literal["scripted", "imported", "none"]

TOPICS_SCHEMA_VERSION = 1


def _absolute(name: str) -> str:
    name = str(name).strip()
    return name if name.startswith("/") else "/" + name


def _str_map(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    return {str(key): str(item) for key, item in value.items()}


@dataclass(frozen=True)
class TopicMapping:
    ros1_name: str
    ros2_name: str
    ros1_type: str = ""
    ros2_type: str = ""
    direction: Direction = "output"
    kind: MappingKind = "topic"
    semantic: str | None = None
    field_map: Mapping[str, str] = field(default_factory=dict)
    rule_id: str | None = None
    expected_qos: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.ros1_name or not self.ros2_name:
            raise ValueError("topic mapping needs ROS 1 and ROS 2 names")
        if self.direction not in ("input", "output"):
            raise ValueError(f"unsupported direction: {self.direction}")
        if self.kind not in ("topic", "action"):
            raise ValueError(f"unsupported mapping kind: {self.kind}")
        object.__setattr__(self, "ros1_name", _absolute(self.ros1_name))
        object.__setattr__(self, "ros2_name", _absolute(self.ros2_name))
        object.__setattr__(self, "field_map", _str_map(self.field_map))
        object.__setattr__(self, "expected_qos", _str_map(self.expected_qos))

    def to_dict(self) -> dict[str, Any]:
        return {
            "ros1_name": self.ros1_name,
            "ros2_name": self.ros2_name,
            "ros1_type": self.ros1_type,
            "ros2_type": self.ros2_type,
            "direction": self.direction,
            "kind": self.kind,
            "semantic": self.semantic,
            "field_map": dict(self.field_map),
            "rule_id": self.rule_id,
            "expected_qos": dict(self.expected_qos),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TopicMapping":
        return cls(
            ros1_name=str(data["ros1_name"]),
            ros2_name=str(data.get("ros2_name") or data["ros1_name"]),
            ros1_type=str(data.get("ros1_type") or ""),
            ros2_type=str(data.get("ros2_type") or ""),
            direction=data.get("direction", "output"),
            kind=data.get("kind", "topic"),
            semantic=data.get("semantic"),
            field_map=data.get("field_map") or {},
            rule_id=data.get("rule_id"),
            expected_qos=data.get("expected_qos") or {},
        )


@dataclass(frozen=True)
class Tolerances:
    """Documented default tolerances; every value can be edited in topics.yaml."""

    numeric_abs: float = 1e-6
    numeric_rel: float = 1e-3
    count_abs: int = 0
    path_length_rel: float = 0.25
    time_to_goal_rel: float = 0.5
    latency_ms: float = 200.0
    ignore_fields: tuple[str, ...] = ("header.stamp", "header.seq")

    def __post_init__(self) -> None:
        object.__setattr__(self, "ignore_fields", tuple(str(item) for item in self.ignore_fields))
        for name in ("numeric_abs", "numeric_rel", "path_length_rel", "time_to_goal_rel", "latency_ms"):
            if float(getattr(self, name)) < 0:
                raise ValueError(f"tolerance {name} must not be negative")
        if int(self.count_abs) < 0:
            raise ValueError("tolerance count_abs must not be negative")

    def to_dict(self) -> dict[str, Any]:
        data = {item.name: getattr(self, item.name) for item in fields(self)}
        data["ignore_fields"] = list(self.ignore_fields)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "Tolerances":
        data = dict(data or {})
        defaults = cls()
        return cls(
            numeric_abs=float(data.get("numeric_abs", defaults.numeric_abs)),
            numeric_rel=float(data.get("numeric_rel", defaults.numeric_rel)),
            count_abs=int(data.get("count_abs", defaults.count_abs)),
            path_length_rel=float(data.get("path_length_rel", defaults.path_length_rel)),
            time_to_goal_rel=float(data.get("time_to_goal_rel", defaults.time_to_goal_rel)),
            latency_ms=float(data.get("latency_ms", defaults.latency_ms)),
            ignore_fields=tuple(data.get("ignore_fields", defaults.ignore_fields)),
        )


@dataclass(frozen=True)
class TopicsSpec:
    """The editable per-robot mapping file ``migration/baseline/<robot_id>/topics.yaml``."""

    robot_id: str
    launch_ros1: str | None = None
    launch_ros2: str | None = None
    odometry_topic: str | None = None
    node_map: Mapping[str, str] = field(default_factory=dict)
    topics: tuple[TopicMapping, ...] = ()
    tolerances: Tolerances = field(default_factory=Tolerances)
    # ``key:=value`` launch arguments, e.g. the robot name and spawn pose of a compose service.
    launch_args_ros1: Mapping[str, str] = field(default_factory=dict)
    launch_args_ros2: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.robot_id:
            raise ValueError("topics spec needs a robot_id")
        object.__setattr__(self, "launch_args_ros1", _str_map(self.launch_args_ros1))
        object.__setattr__(self, "launch_args_ros2", _str_map(self.launch_args_ros2))
        object.__setattr__(self, "node_map", {_absolute(k): _absolute(v) for k, v in _str_map(self.node_map).items()})
        object.__setattr__(self, "topics", tuple(sorted(self.topics, key=lambda item: item.ros1_name)))
        names = [item.ros1_name for item in self.topics]
        if len(names) != len(set(names)):
            raise ValueError("topics.yaml lists a ROS 1 name twice")

    def topic_mappings(self, direction: str | None = None) -> tuple[TopicMapping, ...]:
        return tuple(
            item for item in self.topics
            if item.kind == "topic" and (direction is None or item.direction == direction)
        )

    def to_dict(self) -> dict[str, Any]:
        launch: dict[str, Any] = {"ros1": self.launch_ros1, "ros2": self.launch_ros2}
        if self.launch_args_ros1:
            launch["ros1_args"] = dict(self.launch_args_ros1)
        if self.launch_args_ros2:
            launch["ros2_args"] = dict(self.launch_args_ros2)
        return {
            "schema_version": TOPICS_SCHEMA_VERSION,
            "robot_id": self.robot_id,
            "launch": launch,
            "odometry_topic": self.odometry_topic,
            "node_map": dict(sorted(self.node_map.items())),
            "topics": [item.to_dict() for item in self.topics],
            "tolerances": self.tolerances.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TopicsSpec":
        if not isinstance(data, Mapping):
            raise ValueError("topics.yaml must contain a mapping")
        launch = data.get("launch") or {}
        if not isinstance(launch, Mapping):
            raise ValueError("topics.yaml launch must be a mapping")
        topics = data.get("topics") or []
        if not isinstance(topics, list):
            raise ValueError("topics.yaml topics must be a list")
        return cls(
            robot_id=str(data["robot_id"]),
            launch_ros1=launch.get("ros1"),
            launch_ros2=launch.get("ros2"),
            odometry_topic=data.get("odometry_topic"),
            node_map=data.get("node_map") or {},
            topics=tuple(TopicMapping.from_dict(item) for item in topics),
            tolerances=Tolerances.from_dict(data.get("tolerances")),
            launch_args_ros1=launch.get("ros1_args") or {},
            launch_args_ros2=launch.get("ros2_args") or {},
        )

    def to_yaml(self) -> str:
        return dump_yaml(self.to_dict())

    @classmethod
    def from_yaml(cls, text: str) -> "TopicsSpec":
        return cls.from_dict(load_yaml(text))


@dataclass(frozen=True)
class EndpointInfo:
    node: str
    qos: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "node", _absolute(self.node))
        if self.qos is not None:
            object.__setattr__(self, "qos", _str_map(self.qos))

    def to_dict(self) -> dict[str, Any]:
        return {"node": self.node, "qos": dict(self.qos) if self.qos is not None else None}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | str) -> "EndpointInfo":
        if isinstance(data, str):
            return cls(data)
        return cls(str(data["node"]), data.get("qos"))


def _endpoints(value: Any) -> dict[str, tuple[EndpointInfo, ...]]:
    if not isinstance(value, Mapping):
        return {}
    return {
        _absolute(topic): tuple(sorted((EndpointInfo.from_dict(item) for item in items), key=lambda e: e.node))
        for topic, items in value.items()
    }


@dataclass(frozen=True)
class RosGraph:
    nodes: frozenset[str] = frozenset()
    topics: Mapping[str, str] = field(default_factory=dict)
    publishers: Mapping[str, tuple[EndpointInfo, ...]] = field(default_factory=dict)
    subscribers: Mapping[str, tuple[EndpointInfo, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "nodes", frozenset(_absolute(item) for item in self.nodes))
        object.__setattr__(self, "topics", {_absolute(k): str(v) for k, v in dict(self.topics).items()})
        object.__setattr__(self, "publishers", {_absolute(k): tuple(v) for k, v in dict(self.publishers).items()})
        object.__setattr__(self, "subscribers", {_absolute(k): tuple(v) for k, v in dict(self.subscribers).items()})

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes": sorted(self.nodes),
            "topics": dict(sorted(self.topics.items())),
            "publishers": {k: [e.to_dict() for e in v] for k, v in sorted(self.publishers.items())},
            "subscribers": {k: [e.to_dict() for e in v] for k, v in sorted(self.subscribers.items())},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RosGraph":
        return cls(
            frozenset(str(item) for item in data.get("nodes", ())),
            {str(k): str(v) for k, v in dict(data.get("topics") or {}).items()},
            _endpoints(data.get("publishers")),
            _endpoints(data.get("subscribers")),
        )


@dataclass(frozen=True)
class GoalOutcome:
    goal_id: str
    order: int
    reached: bool
    time_to_goal_s: float | None = None
    path_length_m: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "order": self.order,
            "reached": self.reached,
            "time_to_goal_s": self.time_to_goal_s,
            "path_length_m": self.path_length_m,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "GoalOutcome":
        def number(name: str) -> float | None:
            value = data.get(name)
            return None if value is None else float(value)

        return cls(str(data["goal_id"]), int(data["order"]), bool(data["reached"]),
                   number("time_to_goal_s"), number("path_length_m"))


def goals_from_json(text: str) -> tuple[GoalOutcome, ...]:
    data = json.loads(text)
    items = data.get("goals", ()) if isinstance(data, Mapping) else data
    return tuple(sorted((GoalOutcome.from_dict(item) for item in items), key=lambda g: g.order))


def goals_to_json(goals: tuple[GoalOutcome, ...]) -> str:
    return json.dumps({"goals": [goal.to_dict() for goal in sorted(goals, key=lambda g: g.order)]},
                      indent=2, sort_keys=True) + "\n"


@dataclass(frozen=True)
class MessageSample:
    index: int
    time_ns: int
    fields: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", dict(self.fields))

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "time_ns": self.time_ns, "fields": dict(self.fields)}


@dataclass(frozen=True)
class ScenarioGoal:
    goal_id: str
    x: float
    y: float
    yaw: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.goal_id, "x": self.x, "y": self.y, "yaw": self.yaw}


@dataclass(frozen=True)
class ScenarioSpec:
    classic_world: str | None = None
    harmonic_world: str | None = None
    map: str | None = None
    robot_model: str | None = None
    spawn: Mapping[str, float] = field(default_factory=dict)
    goals: tuple[ScenarioGoal, ...] = ()
    # Optional: a launch file (keys ``ros1`` and ``ros2``) that brings up the world and the map, and
    # a robot launch that spawns the robot and starts its own localization and navigation.
    world_launch: Mapping[str, str] = field(default_factory=dict)
    robot_spawns_itself: bool = False

    def world_launch_path(self, simulator: Literal["classic", "harmonic"]) -> str | None:
        return self.world_launch.get("ros1" if simulator == "classic" else "ros2") or None

    def assets(self, simulator: Literal["classic", "harmonic"]) -> dict[str, str | None]:
        world = self.classic_world if simulator == "classic" else self.harmonic_world
        return {"world": world, "map": self.map, "robot_model": self.robot_model}

    def required_assets(self, simulator: Literal["classic", "harmonic"]) -> dict[str, str | None]:
        """The files that must exist: a world launch replaces world and map, a self-spawning robot the model."""
        assets = self.assets(simulator)
        if self.world_launch_path(simulator):
            required: dict[str, str | None] = {"world_launch": self.world_launch_path(simulator)}
        else:
            required = {"world": assets["world"]}
            if simulator == "harmonic" and self.map:
                required["map"] = self.map
        if not self.robot_spawns_itself:
            required["robot_model"] = assets["robot_model"]
        return required

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "classic_world": self.classic_world,
            "harmonic_world": self.harmonic_world,
            "map": self.map,
            "robot_model": self.robot_model,
            "spawn": dict(self.spawn),
            "goals": [goal.to_dict() for goal in self.goals],
        }
        if self.world_launch:
            data["world_launch"] = dict(self.world_launch)
        if self.robot_spawns_itself:
            data["robot_spawns_itself"] = True
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ScenarioSpec":
        goals = tuple(
            ScenarioGoal(str(item.get("id", f"goal_{index}")), float(item["x"]), float(item["y"]),
                         float(item.get("yaw", 0.0)))
            for index, item in enumerate(data.get("goals") or (), start=1)
        )
        return cls(
            data.get("classic_world"), data.get("harmonic_world"), data.get("map"),
            data.get("robot_model"), {str(k): float(v) for k, v in dict(data.get("spawn") or {}).items()}, goals,
            _str_map(data.get("world_launch")), data.get("robot_spawns_itself") is True,
        )


@dataclass(frozen=True)
class ScriptedTopic:
    name: str
    message_type: str
    rate_hz: float = 1.0
    messages: tuple[Mapping[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.message_type, "rate_hz": self.rate_hz,
                "messages": [dict(item) for item in self.messages]}


@dataclass(frozen=True)
class InputsSpec:
    """User-provided ``migration/baseline/<robot_id>/inputs.yaml``."""

    topics: tuple[ScriptedTopic, ...] = ()
    scenario: ScenarioSpec | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"topics": [item.to_dict() for item in self.topics],
                "scenario": self.scenario.to_dict() if self.scenario else None}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "InputsSpec":
        if not isinstance(data, Mapping):
            raise ValueError("inputs.yaml must contain a mapping")
        topics = tuple(
            ScriptedTopic(_absolute(item["name"]), str(item["type"]), float(item.get("rate_hz", 1.0)),
                          tuple(dict(message) for message in item.get("messages") or ()))
            for item in data.get("topics") or ()
        )
        scenario = data.get("scenario")
        return cls(topics, ScenarioSpec.from_dict(scenario) if isinstance(scenario, Mapping) else None)

    @classmethod
    def from_yaml(cls, text: str) -> "InputsSpec":
        return cls.from_dict(load_yaml(text) or {})


@dataclass(frozen=True)
class BaselineManifest:
    """``migration/baseline/<robot_id>/baseline.yaml``."""

    robot_id: str
    baseline_commit: str
    source: BaselineSource
    bag: str | None = None
    bag_sha256: str | None = None
    graph: str | None = None
    navigation: str | None = None
    log_path: str | None = None

    def __post_init__(self) -> None:
        if self.source not in ("scripted", "imported", "none"):
            raise ValueError(f"unsupported baseline source: {self.source}")

    def to_dict(self) -> dict[str, Any]:
        return {item.name: getattr(self, item.name) for item in fields(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BaselineManifest":
        return cls(**{item.name: data.get(item.name) for item in fields(cls)})

    def to_yaml(self) -> str:
        return dump_yaml(self.to_dict())

    @classmethod
    def from_yaml(cls, text: str) -> "BaselineManifest":
        return cls.from_dict(load_yaml(text) or {})


def load_yaml(text: str) -> Any:
    return yaml.safe_load(text)


def dump_yaml(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)


__all__ = [
    "BaselineManifest",
    "EndpointInfo",
    "GoalOutcome",
    "InputsSpec",
    "MessageSample",
    "RosGraph",
    "ScenarioGoal",
    "ScenarioSpec",
    "ScriptedTopic",
    "TopicMapping",
    "TopicsSpec",
    "Tolerances",
    "dump_yaml",
    "goals_from_json",
    "goals_to_json",
    "load_yaml",
]
