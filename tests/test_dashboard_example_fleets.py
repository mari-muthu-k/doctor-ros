"""Dashboard integration tests against the real example fleets (no Docker, browser or internet)."""

from __future__ import annotations

import http.client
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from doctor_ros.dashboard import pages as pages_module
from doctor_ros.dashboard.cli_entry import run_dashboard
from doctor_ros.dashboard.git_read import CHART, REPORT, GitFileReader
from doctor_ros.dashboard.live_status import LiveStatusGateway
from doctor_ros.dashboard.ros_label import derive_ros_label
from doctor_ros.dashboard.scanner import FleetScanner
from doctor_ros.ports.process import ProcessResult

ENV_VAR = "DOCTOR_ROS_EXAMPLE_FLEETS"
REPO_ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def _location() -> Path:
    configured = os.environ.get(ENV_VAR)
    return Path(configured).expanduser() if configured else REPO_ROOT / "examples"


def _usable(location: Path) -> bool:
    try:
        return location.is_dir() and any(entry.name != ".git" for entry in location.iterdir())
    except OSError:
        return False


@pytest.fixture(scope="module")
def location() -> Path:
    path = _location()
    if not _usable(path):
        pytest.skip(f"example fleets location {path} does not exist or is empty (set {ENV_VAR} to change it)")
    return path.resolve()


@pytest.fixture(scope="module")
def fleets(location):
    found = FleetScanner(location).scan()
    return found


def _fake_compose_ps(compose_file, cwd, timeout):
    return ProcessResult("docker", exit_code=0, stdout="")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


@pytest.fixture(scope="module")
def server(location, tmp_path_factory):
    credits_dir = tmp_path_factory.mktemp("credits")
    patch = pytest.MonkeyPatch()
    patch.setattr(pages_module, "credits_path_for", lambda path, fleet_id: credits_dir / f"{fleet_id}.yaml")
    port = _free_port()
    holder: dict = {}

    def factory(port_number, app):
        from doctor_ros.dashboard.server import make_server

        holder["server"] = make_server(port_number, app)
        return holder["server"]

    arguments = SimpleNamespace(port=port, repository=str(location))
    thread = threading.Thread(
        target=run_dashboard,
        args=(arguments,),
        kwargs={
            "browser_opener": lambda url: True,
            "server_factory": factory,
            "live_status_gateway": LiveStatusGateway(_fake_compose_ps),
            "stdout": open(os.devnull, "w"),
            "stderr": open(os.devnull, "w"),
        },
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            socket.create_connection((HOST, port), timeout=1).close()
            break
        except OSError:
            time.sleep(0.05)
    else:
        patch.undo()
        pytest.fail("dashboard server did not start")
    yield SimpleNamespace(port=port, server=holder["server"])
    holder["server"].shutdown()
    thread.join(timeout=10)
    patch.undo()


def _get(port: int, path: str) -> tuple[int, str]:
    connection = http.client.HTTPConnection(HOST, port, timeout=30)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8", "replace")
    finally:
        connection.close()


def _expected(location: Path, fleets) -> set[str]:
    expected = {"my_hospital_fleet"}
    if (location / "hospital_fleets").is_dir():
        expected.add("hospital_fleets")
    return expected


def test_scanner_finds_expected_fleets_with_distinct_ids(location, fleets):
    names = [fleet.name for fleet in fleets]
    assert _expected(location, fleets) <= set(names)
    ids = [fleet.fleet_id for fleet in fleets]
    assert len(set(ids)) == len(ids)


def test_dashboard_lists_one_row_per_fleet(location, fleets, server):
    status, body = _get(server.port, "/")
    assert status == 200
    assert body.count('class="fleet-row"') == len(fleets)
    for fleet in fleets:
        assert f'href="/fleet/{fleet.fleet_id}"' in body
        assert fleet.name in body


def test_fleet_pages_are_200_and_unknown_id_is_404(fleets, server):
    for fleet in fleets:
        status, body = _get(server.port, f"/fleet/{fleet.fleet_id}")
        assert status == 200, fleet.name
        assert fleet.name in body
    assert _get(server.port, "/fleet/ffffffffffff")[0] == 404


def test_server_listens_on_loopback_only(server):
    assert server.server.socket.getsockname()[0] == HOST
    socket.create_connection((HOST, server.port), timeout=2).close()
    try:
        other = socket.gethostbyname(socket.gethostname())
    except OSError:
        return
    if other.startswith("127."):
        return
    with pytest.raises(OSError):
        socket.create_connection((other, server.port), timeout=2).close()


def _git(path: Path, *args: str) -> str:
    result = subprocess.run(("git", *args), cwd=path, capture_output=True, text=True, timeout=60)
    return result.stdout


def _snapshot(path: Path) -> tuple[str, str, str]:
    return (
        _git(path, "rev-parse", "--abbrev-ref", "HEAD"),
        _git(path, "status", "--porcelain"),
        _git(path, "ls-files", "-s"),
    )


def test_reading_report_and_chart_leaves_repository_untouched(fleets):
    with_state = []
    for fleet in fleets:
        label = derive_ros_label(fleet)
        if label.has_state and label.branch:
            with_state.append((fleet, label.branch))
    if not with_state:
        pytest.skip("no example fleet has a recorded migration branch")
    reader = GitFileReader()
    for fleet, branch in with_state:
        before = _snapshot(fleet.path)
        for name in (REPORT, CHART):
            reader.stat(fleet.path, branch, name)
            reader.read(fleet.path, branch, name)
        assert _snapshot(fleet.path) == before, fleet.name
