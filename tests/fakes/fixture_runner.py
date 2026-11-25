"""A fixture-aware fake MigratedRunner for the verify fault-injection tests.

It derives every observation from the migrated fixture package on disk, so
editing a copy of that package (wrong waypoint, inverted threshold, wrong
QoS) changes what verification observes:

* graph and QoS come from ``create_publisher``/``create_subscription`` calls (``ast``);
* replay outputs apply the monitor's comparison and threshold to the input bag;
* goal outcomes drive the named waypoints in ``config/waypoints.yaml``.
"""

from __future__ import annotations

import ast
import math
import operator
import shutil
from pathlib import Path
from typing import Any

import yaml

from doctor_ros.domain.baseline import EndpointInfo, GoalOutcome, RosGraph
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.bags import RosbagsReader
from doctor_ros.ports.ros import MigratedObservation, VerificationPlan
from fakes.bags import write_ros2_bag

FIXTURE_ROOT = Path(__file__).parents[1] / "fixtures" / "verify"
LEVELS = (0.9, 0.5, 0.15, 0.1)
MAP_BOUNDS = (0.0, 10.0)
SPEED_M_PER_S = 0.5
_OPERATORS = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


def build_fixture_repo(root: Path) -> Path:
    """Copy the migrated package and its migration/ artifacts into ``root`` and write the baseline bag."""

    from fakes.bags import write_ros1_bag

    shutil.copytree(FIXTURE_ROOT / "battery_monitor", root)
    shutil.copytree(FIXTURE_ROOT / "migration", root / "migration")
    write_ros1_bag(root / "migration/baseline/robot_1/baseline.bag", {
        "/battery": ("std_msgs/msg/Float32", [(1_000_000_000 + i * 100_000_000, {"data": v}) for i, v in enumerate(LEVELS)]),
        "/low_battery": ("std_msgs/msg/Bool", [(1_010_000_000 + i * 100_000_000, {"data": v < 0.2}) for i, v in enumerate(LEVELS)]),
    })
    return root


def _policy(node: ast.AST) -> str | None:
    return node.attr if isinstance(node, ast.Attribute) else None


def _qos(node: ast.AST, assignments: dict[str, ast.AST]) -> dict[str, str] | None:
    if isinstance(node, ast.Name):
        node = assignments.get(node.id, node)
    if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "QoSProfile"):
        return None
    values = {"history": "KEEP_LAST", "depth": "10", "reliability": "RELIABLE", "durability": "VOLATILE"}
    for keyword in node.keywords:
        if keyword.arg == "depth" and isinstance(keyword.value, ast.Constant):
            values["depth"] = str(keyword.value.value)
        elif keyword.arg in ("reliability", "durability", "history") and _policy(keyword.value):
            values[keyword.arg] = str(_policy(keyword.value))
    return values


def _endpoints(source: str, node_name: str) -> tuple[list[tuple[str, dict]], list[tuple[str, dict]]]:
    tree = ast.parse(source)
    assignments = {
        target.id: item.value
        for item in ast.walk(tree) if isinstance(item, ast.Assign)
        for target in item.targets if isinstance(target, ast.Name)
    }
    publishers, subscribers = [], []
    for item in ast.walk(tree):
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute):
            if item.func.attr == "create_publisher" and len(item.args) >= 3:
                publishers.append(("/" + item.args[1].value, _qos(item.args[2], assignments)))
            elif item.func.attr == "create_subscription" and len(item.args) >= 4:
                subscribers.append(("/" + item.args[1].value, _qos(item.args[3], assignments)))
    return publishers, subscribers


def _threshold_rule(source: str):
    tree = ast.parse(source)
    threshold = next(
        item.value.value for item in ast.walk(tree)
        if isinstance(item, ast.Assign) and any(getattr(t, "id", None) == "LOW_BATTERY_THRESHOLD" for t in item.targets)
    )
    compare = next(
        item for item in ast.walk(tree)
        if isinstance(item, ast.Compare)
        and any(getattr(side, "id", None) == "LOW_BATTERY_THRESHOLD" for side in item.comparators)
    )
    return _OPERATORS[type(compare.ops[0])], float(threshold)


class FixtureRunner:
    def __init__(self, package_root: Path):
        self.package_root = Path(package_root)
        self.plans: list[VerificationPlan] = []

    def run(self, plan: VerificationPlan) -> MigratedObservation:
        self.plans.append(plan)
        output = Path(plan.output_dir)
        output.mkdir(parents=True, exist_ok=True)
        package = self.package_root / "battery_monitor"
        nodes = {
            "/battery_monitor": (package / "monitor.py").read_text(encoding="utf-8"),
            "/fleet_reporter": (package / "reporter.py").read_text(encoding="utf-8"),
        }
        publishers: dict[str, list[EndpointInfo]] = {}
        subscribers: dict[str, list[EndpointInfo]] = {}
        for node, source in nodes.items():
            pubs, subs = _endpoints(source, node)
            for topic, qos in pubs:
                publishers.setdefault(topic, []).append(EndpointInfo(node, qos))
            for topic, qos in subs:
                subscribers.setdefault(topic, []).append(EndpointInfo(node, qos))
        # The bag player publishes the replayed inputs with the recorded (reliable) profile.
        publishers.setdefault("/battery", []).append(EndpointInfo("/player", {
            "history": "KEEP_LAST", "depth": "1", "reliability": "RELIABLE", "durability": "VOLATILE"}))
        topics = {"/battery": "std_msgs/msg/Float32", "/low_battery": "std_msgs/msg/Bool"}
        graph = RosGraph(frozenset(nodes), topics, {k: tuple(v) for k, v in publishers.items()},
                         {k: tuple(v) for k, v in subscribers.items()})
        return MigratedObservation(
            graph=graph,
            output_bag=self._replay(plan, nodes["/battery_monitor"], output),
            navigation=self._navigate(plan),
            loaded_assets=tuple(v for v in (plan.scenario.assets("harmonic").values() if plan.scenario else ()) if v),
            log_text="fixture runner\n",
        )

    def _replay(self, plan: VerificationPlan, monitor: str, output: Path) -> Any:
        if plan.input_bag is None:
            return Unavailable("baseline", "no baseline bag")
        inputs = RosbagsReader().read(plan.input_bag, ["/battery"])
        if isinstance(inputs, Unavailable):
            return inputs
        compare, threshold = _threshold_rule(monitor)
        battery = inputs.get("/battery", ())
        return write_ros2_bag(output / "output", {
            "/battery": ("std_msgs/msg/Float32", [(s.time_ns, {"data": s.fields["data"]}) for s in battery]),
            "/low_battery": ("std_msgs/msg/Bool", [
                (s.time_ns + 10_000_000, {"data": bool(compare(s.fields["data"], threshold))}) for s in battery
            ]),
        })

    def _navigate(self, plan: VerificationPlan) -> Any:
        if plan.scenario is None:
            return Unavailable("baseline", "no scenario")
        waypoints = yaml.safe_load((self.package_root / "config/waypoints.yaml").read_text(encoding="utf-8"))["waypoints"]
        position = (float(plan.scenario.spawn.get("x", 0.0)), float(plan.scenario.spawn.get("y", 0.0)))
        outcomes = []
        for order, goal in enumerate(plan.scenario.goals, start=1):
            point = waypoints.get(goal.goal_id)
            target = (float(point["x"]), float(point["y"])) if point else None
            reachable = target is not None and all(MAP_BOUNDS[0] <= value <= MAP_BOUNDS[1] for value in target)
            if not reachable:
                outcomes.append(GoalOutcome(goal.goal_id, order, False))
                continue
            length = math.dist(position, target)
            outcomes.append(GoalOutcome(goal.goal_id, order, True, length / SPEED_M_PER_S, length))
            position = target
        return tuple(outcomes)
