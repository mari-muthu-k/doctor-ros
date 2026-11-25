"""Real ROS adapters built on container sessions.

``NoeticBaselineRecorder`` records ROS 1 behavior in the Noetic image with
Gazebo Classic. ``JazzySimRunner`` builds and runs only the migrated
application in the jazzy-sim image with headless Gazebo Harmonic and Nav2.

Every value interpolated into an in-container command is shell-quoted, and
host paths are passed only as mounts: the workspace is visible read-only at
``/repo``, its build sources at the Spec 1 layout paths, and a per-run host
output directory at ``/out``.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from pathlib import Path, PurePosixPath
from typing import Any

from doctor_ros.domain.baseline import RosGraph, ScenarioSpec, goals_from_json
from doctor_ros.domain.models import WorkspaceLayout
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.containers import ContainerRuntime, ContainerStartError, Mount
from doctor_ros.ports.process import ProcessResult
from doctor_ros.resources import read_probe

from .ros import BaselineObservation, BaselinePlan, MigratedObservation, VerificationPlan

NOETIC_SETUP = "source /opt/ros/noetic/setup.bash"
JAZZY_SETUP = "source /opt/ros/jazzy/setup.bash"
q = shlex.quote


def _volume(layout: WorkspaceLayout, suffix: str) -> str:
    identity = str(Path(layout.source_root).resolve()).encode("utf-8", errors="replace")
    return f"doctor-ros-{hashlib.sha256(identity).hexdigest()[:16]}-{suffix}"


def _mounts(workspace: Path, layout: WorkspaceLayout, output_dir: Path, outputs: tuple[str, ...], prefix: str) -> list[Mount]:
    workspace = Path(workspace).resolve()
    if layout.kind == "catkin_workspace":
        source, target = workspace / "src", "/ws/src"
    else:
        source, target = workspace, layout.container_source_path
    mounts = [
        Mount(str(source), target, "bind", readonly=True),
        Mount(str(workspace), "/repo", "bind", readonly=True),
        Mount(str(Path(output_dir).resolve()), "/out", "bind"),
    ]
    mounts.extend(Mount(_volume(layout, f"{prefix}-{name}"), f"/ws/{name}", "volume") for name in outputs)
    return mounts


def _repo_path(relative: str) -> str:
    return str(PurePosixPath("/repo") / PurePosixPath(relative.replace("\\", "/")))


def _missing_assets(workspace: Path, assets: dict[str, str | None], required: tuple[str, ...]) -> list[str]:
    missing = []
    for name in required:
        value = assets.get(name)
        if not value:
            missing.append(f"{name}: not configured in inputs.yaml")
        elif not (Path(workspace) / value).is_file():
            missing.append(f"{name}: {value}")
    return missing


def _goals_json(scenario: ScenarioSpec) -> str:
    return json.dumps([goal.to_dict() for goal in scenario.goals], indent=2)


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def record(self, command: str, result: ProcessResult) -> ProcessResult:
        self.lines.append(f"$ {command}\nexit={result.exit_code}\n{result.stdout}{result.stderr}".rstrip() + "\n")
        return result

    def note(self, text: str) -> None:
        self.lines.append(text.rstrip() + "\n")

    def text(self, output_dir: Path) -> str:
        extra = []
        for name in ("launch.log", "gz.log", "gazebo.log", "nav2.log"):
            path = Path(output_dir) / name
            if path.is_file():
                extra.append(f"--- {name}\n{path.read_text(encoding='utf-8', errors='replace')}")
        return "".join(self.lines) + "".join(extra)


def _read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _start_failure(exc: Exception) -> Unavailable:
    if isinstance(exc, ContainerStartError) and exc.missing_executable:
        return Unavailable("runtime", f"container runtime executable is unavailable: {exc}")
    return Unavailable("container", str(exc))


class _SessionAdapter:
    def __init__(self, runtime: ContainerRuntime, *, step_timeout: float | None = 1800.0):
        self.runtime = runtime
        self.step_timeout = step_timeout

    def _exec(self, session, log: _Log, command: str, *, detach: bool = False) -> ProcessResult:
        return log.record(command, session.exec(command, detach=detach, timeout=self.step_timeout))


class NoeticBaselineRecorder(_SessionAdapter):
    """Record graph, bag and navigation outcomes from the original ROS 1 code."""

    def record(self, plan: BaselinePlan) -> BaselineObservation:
        log = _Log()
        output = Path(plan.output_dir)
        output.mkdir(parents=True, exist_ok=True)
        (output / "ros1_probe.py").write_text(read_probe("ros1_probe.py"), encoding="utf-8")
        if plan.layout is None:
            missing = Unavailable("baseline", "the baseline workspace layout could not be detected")
            return BaselineObservation(missing, None, missing, log_text="no workspace layout\n")
        if not plan.launch:
            missing = Unavailable("baseline", "no ROS 1 launch file is recorded in topics.yaml (launch.ros1)")
            return BaselineObservation(missing, None, missing, log_text="no launch file\n")
        if not (Path(plan.worktree) / plan.launch).is_file():
            missing = Unavailable("asset", f"ROS 1 launch file not found at the baseline commit: {plan.launch}")
            return BaselineObservation(missing, None, missing, log_text="launch file missing\n")
        scenario = plan.inputs.scenario if plan.inputs else None
        env = {"ROS_NAMESPACE": plan.namespace.strip("/")} if plan.namespace and plan.namespace.strip("/") else {}
        mounts = _mounts(plan.worktree, plan.layout, output, ("build", "devel"), "noetic")
        try:
            with self.runtime.start_session(plan.image, mounts, env) as session:
                return self._record(session, plan, scenario, log, output)
        except Exception as exc:
            failure = _start_failure(exc)
            log.note(f"session failed: {exc}")
            return BaselineObservation(failure, failure if plan.imported_bag is None else None, failure,
                                       log_text=log.text(output))

    def _record(self, session, plan: BaselinePlan, scenario: ScenarioSpec | None, log: _Log, output: Path) -> BaselineObservation:
        built = self._exec(session, log, f"{NOETIC_SETUP} && cd /ws && rosdep install --from-paths src --ignore-src -y && catkin_make")
        if not built.succeeded:
            failure = Unavailable("baseline", "the ROS 1 code at the baseline commit did not build (rosdep/catkin_make)")
            return BaselineObservation(failure, failure, failure, log_text=log.text(output))
        ws = f"{NOETIC_SETUP} && source /ws/devel/setup.bash"
        self._exec(session, log, f"{ws} && roscore > /out/roscore.log 2>&1", detach=True)
        self._exec(session, log, f"{ws} && for i in $(seq 60); do rosparam list >/dev/null 2>&1 && break; sleep 1; done")
        navigation: Any = Unavailable("baseline", "inputs.yaml has no scenario with navigation goals")
        gazebo_ready = False
        if scenario is not None and scenario.goals:
            missing = _missing_assets(Path(plan.worktree), scenario.assets("classic"), ("world", "robot_model"))
            if missing:
                navigation = Unavailable("asset", "missing scenario assets: " + "; ".join(missing))
            else:
                gazebo_ready = self._start_gazebo(session, plan, scenario, log, ws)
                if not gazebo_ready:
                    navigation = Unavailable("gazebo", "Gazebo Classic did not start headless in the Noetic container")
        self._exec(session, log, f"{ws} && roslaunch {q(_repo_path(plan.launch or ''))} > /out/launch.log 2>&1", detach=True)
        nodes = self._exec(session, log, f"{ws} && for i in $(seq 60); do rosnode list 2>/dev/null | grep -v '^/rosout$' | grep -q . && break; sleep 1; done; sleep 3; rosnode list")
        app_nodes = [line for line in nodes.stdout.splitlines() if line.strip() and line.strip() != "/rosout"]
        if not app_nodes:
            failure = Unavailable("baseline", "the ROS 1 launch file started no nodes")
            return BaselineObservation(failure, failure if plan.imported_bag is None else None, failure,
                                       log_text=log.text(output))
        graph: Any
        probed = self._exec(session, log, f"{ws} && python3 /out/ros1_probe.py graph --out /out/graph.json")
        data = _read_json(output / "graph.json") if probed.succeeded else None
        graph = RosGraph.from_dict(data) if isinstance(data, dict) else Unavailable(
            "baseline", "the ROS 1 graph probe did not produce graph.json")
        bag: Any = None
        if plan.imported_bag is None and plan.inputs is not None and plan.inputs.topics:
            (output / "inputs.json").write_text(json.dumps([t.to_dict() for t in plan.inputs.topics], indent=2), encoding="utf-8")
            topics = " ".join(q(topic) for topic in plan.record_topics) or "-a"
            self._exec(session, log, f"{ws} && rosbag record -O /out/baseline.bag {topics} > /out/record.log 2>&1", detach=True)
            self._exec(session, log, "sleep 2")
            played = self._exec(session, log, f"{ws} && python3 /out/ros1_probe.py play --inputs /out/inputs.json")
            self._exec(session, log, "pkill -INT -f 'rosbag record'; sleep 3")
            bag_path = output / "baseline.bag"
            bag = bag_path if played.succeeded and bag_path.is_file() else Unavailable(
                "bag", "scripted inputs were not recorded to baseline.bag")
        if gazebo_ready and scenario is not None:
            (output / "goals.json").write_text(_goals_json(scenario), encoding="utf-8")
            odom = q(plan.odometry_topic or "odom")
            driven = self._exec(session, log, f"{ws} && python3 /out/ros1_probe.py navigate --goals /out/goals.json --out /out/navigation.json --odom {odom}")
            data = _read_json(output / "navigation.json")
            if driven.exit_code == 3:
                navigation = Unavailable("baseline", "the move_base action server did not become available")
            elif driven.succeeded and data is not None:
                navigation = goals_from_json(json.dumps(data))
            else:
                navigation = Unavailable("baseline", "the ROS 1 navigation probe did not record outcomes")
        return BaselineObservation(graph, bag, navigation, log_text=log.text(output))

    def _start_gazebo(self, session, plan: BaselinePlan, scenario: ScenarioSpec, log: _Log, ws: str) -> bool:
        world = _repo_path(scenario.classic_world or "")
        self._exec(session, log, f"{ws} && rosparam set /use_sim_time true")
        self._exec(session, log, f"{ws} && roslaunch gazebo_ros empty_world.launch world_name:={q(world)} gui:=false headless:=true > /out/gazebo.log 2>&1", detach=True)
        ready = self._exec(session, log, f"{ws} && timeout 120 bash -c 'until rosservice list 2>/dev/null | grep -q /gazebo/spawn_urdf_model; do sleep 2; done'")
        if not ready.succeeded:
            return False
        model = _repo_path(scenario.robot_model or "")
        spawn = scenario.spawn
        position = " ".join(f"-{axis} {float(spawn.get(axis, 0.0))}" for axis in ("x", "y", "z"))
        spawned = self._exec(
            session, log,
            f"{ws} && rosrun xacro xacro {q(model)} > /out/robot.urdf && "
            f"rosparam set robot_description -t /out/robot.urdf && "
            f"rosrun gazebo_ros spawn_model -urdf -file /out/robot.urdf -model {q(plan.robot_id)} {position}",
        )
        return spawned.succeeded


class JazzySimRunner(_SessionAdapter):
    """Build and run only the migrated application, probe it, replay and drive it."""

    def run(self, plan: VerificationPlan) -> MigratedObservation:
        log = _Log()
        output = Path(plan.output_dir)
        output.mkdir(parents=True, exist_ok=True)
        (output / "ros2_probe.py").write_text(read_probe("ros2_probe.py"), encoding="utf-8")
        if plan.layout is None:
            missing = Unavailable("migrated_app", "the migrated workspace layout could not be detected")
            return MigratedObservation(missing, missing, missing, log_text="no workspace layout\n")
        if not plan.launch:
            missing = Unavailable("migrated_app", "no ROS 2 launch file is recorded in topics.yaml (launch.ros2)")
            return MigratedObservation(missing, missing, missing, log_text="no launch file\n")
        if not (Path(plan.workspace) / plan.launch).is_file():
            missing = Unavailable("asset", f"migrated launch file not found: {plan.launch}")
            return MigratedObservation(missing, missing, missing, log_text="launch file missing\n")
        mounts = _mounts(plan.workspace, plan.layout, output, ("build", "install", "log"), "verify")
        if plan.input_bag is not None:
            mounts.append(Mount(str(Path(plan.input_bag).resolve()), "/bags/input", "bind", readonly=True))
        env = {"ROS_NAMESPACE": plan.namespace.strip("/")} if plan.namespace and plan.namespace.strip("/") else {}
        try:
            with self.runtime.start_session(plan.image, mounts, env) as session:
                return self._run(session, plan, log, output)
        except Exception as exc:
            failure = _start_failure(exc)
            log.note(f"session failed: {exc}")
            return MigratedObservation(failure, failure, failure, log_text=log.text(output))

    def _run(self, session, plan: VerificationPlan, log: _Log, output: Path) -> MigratedObservation:
        built = self._exec(session, log, f"{JAZZY_SETUP} && cd /ws && rosdep install --from-paths src --ignore-src -y && colcon build")
        if not built.succeeded:
            failure = Unavailable("build", "the migrated workspace did not build in the jazzy-sim container")
            return MigratedObservation(failure, failure, failure, log_text=log.text(output))
        ws = f"{JAZZY_SETUP} && source /ws/install/setup.bash"
        navigation: Any = Unavailable("baseline", "the baseline has no scenario with navigation goals")
        assets: tuple[str, ...] = ()
        simulator_ready = False
        scenario = plan.scenario
        if scenario is not None and scenario.goals:
            required = scenario.assets("harmonic")
            required_names = ("world", "robot_model") + (("map",) if scenario.map else ())
            missing = _missing_assets(Path(plan.workspace), required, required_names)
            if missing:
                navigation = Unavailable("asset", "missing scenario assets: " + "; ".join(missing))
            else:
                assets = tuple(value for value in required.values() if value)
                navigation, simulator_ready = self._start_simulation(session, plan, scenario, log, ws)
        wrapper = (
            '<launch>\n  <set_parameter name="use_sim_time" value="true"/>\n'
            f'  <include file="{_repo_path(plan.launch or "")}"/>\n</launch>\n'
        )
        (output / "verify.launch.xml").write_text(wrapper, encoding="utf-8")
        self._exec(session, log, f"{ws} && ros2 launch /out/verify.launch.xml > /out/launch.log 2>&1", detach=True)
        nodes = self._exec(session, log, f"{ws} && for i in $(seq 30); do ros2 node list 2>/dev/null | grep -v doctor_ros_probe | grep -q . && break; sleep 1; done; sleep 3; ros2 node list")
        app_nodes = [line for line in nodes.stdout.splitlines() if line.strip() and "doctor_ros_probe" not in line]
        if not app_nodes:
            failure = Unavailable("migrated_app", "the migrated launch file started no ROS 2 nodes")
            return MigratedObservation(failure, failure, failure, assets, log.text(output))
        probed = self._exec(session, log, f"{ws} && python3 /out/ros2_probe.py graph --out /out/graph.json")
        data = _read_json(output / "graph.json") if probed.succeeded else None
        graph: Any = RosGraph.from_dict(data) if isinstance(data, dict) else Unavailable(
            "migrated_app", "the ROS 2 graph probe did not produce graph.json")
        output_bag: Any
        if plan.input_bag is None:
            output_bag = Unavailable("baseline", "no baseline bag to replay")
        else:
            topics = " ".join(q(topic) for topic in (*plan.input_topics, *plan.output_topics))
            inputs = " ".join(q(topic) for topic in plan.input_topics)
            self._exec(session, log, f"{ws} && ros2 bag record -s mcap --use-sim-time -o /out/output --topics {topics} > /out/record.log 2>&1", detach=True)
            self._exec(session, log, "sleep 2")
            played = self._exec(session, log, f"{ws} && ros2 bag play /bags/input --clock" + (f" --topics {inputs}" if inputs else ""))
            self._exec(session, log, "sleep 2; pkill -INT -f 'ros2 bag record'; sleep 3")
            bag_path = output / "output"
            output_bag = bag_path if played.succeeded and bag_path.is_dir() else Unavailable(
                "bag", "replayed outputs were not recorded")
        if simulator_ready and scenario is not None:
            (output / "goals.json").write_text(_goals_json(scenario), encoding="utf-8")
            odom = q(plan.odometry_topic or "odom")
            driven = self._exec(session, log, f"{ws} && python3 /out/ros2_probe.py navigate --goals /out/goals.json --out /out/navigation.json --odom {odom}")
            nav_data = _read_json(output / "navigation.json")
            if driven.exit_code == 3:
                navigation = Unavailable("nav2", "the NavigateToPose action server did not become available")
            elif driven.succeeded and nav_data is not None:
                navigation = goals_from_json(json.dumps(nav_data))
            else:
                navigation = Unavailable("nav2", "the ROS 2 navigation probe did not record outcomes")
        return MigratedObservation(graph, output_bag, navigation, assets, log.text(output))

    def _start_simulation(self, session, plan: VerificationPlan, scenario: ScenarioSpec, log: _Log, ws: str) -> tuple[Any, bool]:
        world = _repo_path(scenario.harmonic_world or "")
        self._exec(session, log, f"{ws} && gz sim -s -r {q(world)} > /out/gz.log 2>&1", detach=True)
        running = self._exec(session, log, "sleep 5; pgrep -f 'gz sim'")
        if not running.succeeded:
            return Unavailable("gazebo", "headless Gazebo Harmonic (gz sim -s) did not start"), False
        self._exec(session, log, f"{ws} && ros2 run ros_gz_bridge parameter_bridge /clock@rosgraph_msgs/msg/Clock[gz.msgs.Clock > /out/bridge.log 2>&1", detach=True)
        model = _repo_path(scenario.robot_model or "")
        spawn = scenario.spawn
        position = " ".join(f"-{axis} {float(spawn.get(axis, 0.0))}" for axis in ("x", "y", "z"))
        spawned = self._exec(
            session, log,
            f"{ws} && xacro {q(model)} > /out/robot.urdf && "
            f"ros2 run ros_gz_sim create -file /out/robot.urdf -name {q(plan.robot_id)} {position}",
        )
        if not spawned.succeeded:
            return Unavailable("gazebo", "the robot model could not be spawned in Gazebo Harmonic"), False
        if scenario.map:
            nav2 = f"ros2 launch nav2_bringup bringup_launch.py use_sim_time:=True map:={q(_repo_path(scenario.map))}"
        else:
            nav2 = "ros2 launch nav2_bringup navigation_launch.py use_sim_time:=True"
        self._exec(session, log, f"{ws} && {nav2} > /out/nav2.log 2>&1", detach=True)
        ready = self._exec(session, log, f"{ws} && timeout 180 bash -c 'until ros2 action list 2>/dev/null | grep -q navigate_to_pose; do sleep 2; done'")
        if not ready.succeeded:
            return Unavailable("nav2", "Nav2 did not provide navigate_to_pose within 180 s"), False
        return Unavailable("nav2", "navigation has not run yet"), True


__all__ = ["JazzySimRunner", "NoeticBaselineRecorder"]
