"""Verify timing: one /clock publisher, goals after the robot pose, graph after every mapped node."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from doctor_ros.ports.ros_containers import JazzySimRunner, NoeticBaselineRecorder
from doctor_ros.ports.process import ProcessResult
from fakes.verify import RecordingRuntime
from test_verify_fleet_launch_fixes import WORLD_LAUNCH, _jazzy_hook, _jazzy_plan, _noetic_hook, _noetic_plan

NODES = ("/linen_bot/mission_runner", "/linen_bot/amcl")
DATA = Path(__file__).parents[1] / "src" / "doctor_ros" / "data"


def _run_jazzy(tmp_path, *, clock_published: bool, **overrides):
    plan = _jazzy_plan(tmp_path, WORLD_LAUNCH, **overrides)
    runtime = RecordingRuntime()
    _jazzy_hook(runtime, plan.output_dir)
    inner = runtime.on_exec

    def hook(command: str):
        if "topic info /clock" in command and not clock_published:
            return ProcessResult("docker", ("exec",), 1)
        return inner(command)

    runtime.on_exec = hook
    JazzySimRunner(runtime).run(plan)
    return runtime


def test_harness_clock_bridge_is_skipped_when_the_world_launch_publishes_clock(tmp_path):
    runtime = _run_jazzy(tmp_path, clock_published=True)
    assert any("topic info /clock" in c for c in runtime.commands)
    assert not any("parameter_bridge" in c for c in runtime.commands)


def test_harness_clock_bridge_starts_when_nothing_publishes_clock(tmp_path):
    runtime = _run_jazzy(tmp_path, clock_published=False)
    probe = next(i for i, c in enumerate(runtime.commands) if "topic info /clock" in c)
    bridge = next(i for i, c in enumerate(runtime.commands) if "parameter_bridge /clock@" in c)
    assert probe < bridge and runtime.commands[bridge] in runtime.detached
    world = next(i for i, c in enumerate(runtime.commands) if "ros2 launch /repo/launch/hospital_sim.launch.xml" in c)
    assert world < probe


def test_jazzy_graph_waits_for_every_mapped_node(tmp_path):
    runtime = _run_jazzy(tmp_path, clock_published=True, expected_nodes=NODES)
    wait = next(c for c in runtime.commands if "grep -qxF" in c)
    assert all(node in wait for node in NODES) and "seq 90" in wait
    listing = next(i for i, c in enumerate(runtime.commands) if "grep -qxF" in c)
    graph = next(i for i, c in enumerate(runtime.commands) if "ros2_probe.py graph" in c)
    assert listing < graph


def test_no_node_wait_without_mapped_nodes(tmp_path):
    runtime = _run_jazzy(tmp_path, clock_published=True)
    assert not any("grep -qxF" in c for c in runtime.commands)


def test_noetic_graph_waits_for_every_mapped_node(tmp_path):
    plan = _noetic_plan(tmp_path, expected_nodes=("/linen_bot/move_base", "/linen_bot/mission_runner"))
    runtime = RecordingRuntime()
    _noetic_hook(runtime, plan.output_dir)
    NoeticBaselineRecorder(runtime).record(plan)
    wait = next(i for i, c in enumerate(runtime.commands) if "grep -qxF" in c)
    graph = next(i for i, c in enumerate(runtime.commands) if "ros1_probe.py graph" in c)
    assert wait < graph and "rosnode list" in runtime.commands[wait]


def test_navigation_probe_receives_the_robot_base_frame_and_pose_topic(tmp_path):
    plan = _jazzy_plan(tmp_path, WORLD_LAUNCH, namespace="/linen_bot")
    runtime = RecordingRuntime()
    _jazzy_hook(runtime, plan.output_dir)
    JazzySimRunner(runtime).run(plan)
    probe = next(c for c in runtime.commands if "ros2_probe.py navigate" in c)
    assert "--base-frame linen_bot/base_footprint" in probe
    assert "--pose-topic /linen_bot/amcl_pose" in probe and "--pose-timeout 90" in probe

    bare = _noetic_plan(tmp_path / "n")
    runtime = RecordingRuntime()
    _noetic_hook(runtime, bare.output_dir)
    NoeticBaselineRecorder(runtime).record(bare)
    probe = next(c for c in runtime.commands if "ros1_probe.py navigate" in c)
    assert "--base-frame base_footprint" in probe and "--pose-topic /amcl_pose" in probe


def test_probes_wait_for_the_pose_before_the_first_goal():
    for name, send in (("ros2_probe.py", "send_goal_async"), ("ros1_probe.py", "client.send_goal(")):
        source = (DATA / name).read_text(encoding="utf-8")
        body = source[source.index("def _navigate"):]
        assert body.index("_wait_for_pose(") < body.index(send), name
        assert "--pose-timeout" in source and "default=90.0" in source
        spec = importlib.util.spec_from_file_location(name[:-3], DATA / name)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert callable(module._wait_for_pose)
