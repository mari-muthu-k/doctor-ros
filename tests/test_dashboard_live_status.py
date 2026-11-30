from __future__ import annotations

import json
import threading
import time

import pytest

from doctor_ros.dashboard.live_status import LiveStatusGateway, LiveStatusResult, classify
from doctor_ros.dashboard.scanner import DiscoveredFleet
from doctor_ros.ports.process import ProcessResult

COMPOSE = """
services:
  alpha:
    command: roslaunch robot bringup.launch
  beta:
    command: roslaunch robot bringup.launch
  roscore:
    command: roscore
"""


def make_fleet(tmp_path, name="fleet", compose=COMPOSE):
    folder = tmp_path / name
    folder.mkdir()
    if compose is not None:
        (folder / "docker-compose.yaml").write_text(compose, encoding="utf-8")
    return DiscoveredFleet(f"id-{name}", name, folder)


def ok(stdout: str) -> ProcessResult:
    return ProcessResult("docker", (), exit_code=0, stdout=stdout)


class Recorder:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def __call__(self, compose_file, cwd, timeout):
        self.calls.append((compose_file, cwd, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def entries(*pairs):
    return [{"Service": service, "State": state} for service, state in pairs]


@pytest.mark.parametrize("total,running,status", [
    (0, 0, "unknown"), (3, 3, "running"), (3, 0, "stopped"), (3, 1, "partly running"), (1, 1, "running"),
])
def test_classify(total, running, status):
    result = classify(total, running)
    assert (result.status, result.running_count, result.robot_count) == (status, running if status != "unknown" else 0, total)


def test_ndjson_output_is_counted(tmp_path):
    lines = "\n".join(json.dumps(e) for e in entries(("alpha", "running"), ("beta", "exited"), ("roscore", "running")))
    runner = Recorder(ok(lines + "\n"))
    result = LiveStatusGateway(runner).query(make_fleet(tmp_path))
    assert result == LiveStatusResult("partly running", 1, 2)
    compose_file, cwd, timeout = runner.calls[0]
    assert compose_file.name == "docker-compose.yaml" and cwd.name == "fleet" and timeout == 10


def test_json_array_output_is_counted(tmp_path):
    text = json.dumps(entries(("alpha", "running"), ("beta", "running")))
    assert LiveStatusGateway(Recorder(ok(text))).query(make_fleet(tmp_path)) == LiveStatusResult("running", 2, 2)


def test_empty_output_means_stopped(tmp_path):
    assert LiveStatusGateway(Recorder(ok(""))).query(make_fleet(tmp_path)) == LiveStatusResult("stopped", 0, 2)


@pytest.mark.parametrize("result", [
    ProcessResult("docker", (), stderr="missing", missing_executable=True),
    ProcessResult("docker", (), timed_out=True),
    ProcessResult("docker", (), exit_code=1, stderr="daemon down"),
    ok("not json"),
    ok('{"Service": "alpha"'),
    ok('"a string"'),
])
def test_failures_give_unknown_with_zero_running(tmp_path, result):
    assert LiveStatusGateway(Recorder(result)).query(make_fleet(tmp_path)).status == "unknown"
    assert LiveStatusGateway(Recorder(result)).query(make_fleet(tmp_path, "again")).running_count == 0


@pytest.mark.parametrize("error", [FileNotFoundError("docker"), RuntimeError("boom"), TimeoutError()])
def test_raising_runner_gives_unknown(tmp_path, error):
    result = LiveStatusGateway(Recorder(error)).query(make_fleet(tmp_path))
    assert (result.status, result.running_count) == ("unknown", 0)


def test_no_robot_services_is_unknown_and_runner_not_called(tmp_path):
    runner = Recorder(ok("[]"))
    fleet = make_fleet(tmp_path, compose="services:\n  roscore:\n    command: roscore\n")
    assert LiveStatusGateway(runner).query(fleet).status == "unknown"
    assert runner.calls == []


def test_no_compose_file_is_unknown_and_runner_not_called(tmp_path):
    runner = Recorder(ok("[]"))
    assert LiveStatusGateway(runner).query(make_fleet(tmp_path, compose=None)) == LiveStatusResult("unknown", 0, 0)
    assert runner.calls == []


def test_unreadable_compose_yaml_is_unknown(tmp_path):
    runner = Recorder(ok("[]"))
    assert LiveStatusGateway(runner).query(make_fleet(tmp_path, compose="a: [unclosed")).status == "unknown"
    assert runner.calls == []


def test_query_many_gives_every_fleet_a_result_even_when_one_runner_call_raises(tmp_path):
    fleets = [make_fleet(tmp_path, f"f{n}") for n in range(4)]

    def runner(compose_file, cwd, timeout):
        if cwd.name == "f1":
            raise RuntimeError("boom")
        return ok(json.dumps(entries(("alpha", "running"), ("beta", "running"))))

    results = LiveStatusGateway(runner).query_many(fleets)
    assert set(results) == {fleet.fleet_id for fleet in fleets}
    assert results["id-f1"].status == "unknown"
    assert results["id-f0"].status == "running"


def test_query_many_runs_in_parallel(tmp_path):
    fleets = [make_fleet(tmp_path, f"f{n}") for n in range(4)]
    barrier = threading.Barrier(4, timeout=5)

    def runner(compose_file, cwd, timeout):
        barrier.wait()  # only passes if all four calls are in flight together
        time.sleep(0.2)
        return ok("[]")

    started = time.monotonic()
    results = LiveStatusGateway(runner).query_many(fleets)
    assert time.monotonic() - started < 2
    assert all(result.status == "stopped" for result in results.values())


def test_query_many_empty():
    assert LiveStatusGateway().query_many([]) == {}
