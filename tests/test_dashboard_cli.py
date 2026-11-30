from __future__ import annotations

import io
import socket
import threading
import time

import pytest

import doctor_ros
from doctor_ros import cli
from doctor_ros.cli import COMMANDS, DASHBOARD_COMMAND, build_parser, main
from doctor_ros.dashboard.cli_entry import run_dashboard
from doctor_ros.dashboard.router import Response
from doctor_ros.dashboard.server import DashboardServer, make_server
from doctor_ros.mcp_server import TOOL_NAMES


class FakePages:
    def render_dashboard(self, app):
        return Response(200, {}, b"dashboard")

    def render_fleet(self, app, fleet):
        return Response(200, {}, b"fleet")

    def render_not_found(self, app=None):
        return Response(404, {}, b"missing")


class FakeServer:
    def __init__(self, interrupt=True):
        self.interrupt = interrupt
        self.served = False
        self.closed = False

    def serve_forever(self):
        self.served = True
        if self.interrupt:
            raise KeyboardInterrupt

    def shutdown(self):
        pass

    def server_close(self):
        self.closed = True


def run(tmp_path, *argv, **overrides):
    arguments = build_parser().parse_args(["start", "-r", str(tmp_path), *argv])
    out, err = io.StringIO(), io.StringIO()
    overrides.setdefault("browser_opener", lambda url: True)
    code = run_dashboard(arguments, stdout=out, stderr=err, pages_factory=FakePages, **overrides)
    return code, out.getvalue(), err.getvalue()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_start_is_listed_and_existing_surface_is_unchanged():
    assert "start" in build_parser().format_help()
    assert DASHBOARD_COMMAND == "start"
    assert COMMANDS == ("analyze", "migrate", "build", "verify", "fleet-config", "deploy")
    assert TOOL_NAMES == ("analyze", "migrate", "build", "verify", "fleet_config", "deploy")
    assert doctor_ros.__version__ == "1.0.0"


def test_main_runs_start_before_dispatch(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr("doctor_ros.dashboard.cli_entry.run_dashboard", lambda arguments: seen.append(arguments) or 0)
    monkeypatch.setattr(cli, "dispatch", lambda *a, **k: pytest.fail("dispatch must not run"))
    assert main(["start", "--port", "9000", "-r", str(tmp_path)]) == 0
    assert (seen[0].port, seen[0].repository) == ("9000", str(tmp_path))


def test_default_and_custom_port_and_default_repository():
    defaults = build_parser().parse_args(["start"])
    assert (defaults.port, defaults.repository) == ("8765", ".")


def test_default_port_is_used_and_address_is_printed(tmp_path):
    ports = []

    def factory(port, app):
        ports.append(port)
        return FakeServer()

    code, out, _ = run(tmp_path, server_factory=factory)
    assert code == 0 and ports == [8765]
    assert "Doctor ROS dashboard: http://127.0.0.1:8765/" in out
    assert "Press Ctrl+C to stop." in out


def test_custom_port_and_browser_opened_with_address(tmp_path):
    ports, opened = [], []
    code, out, _ = run(
        tmp_path, "--port", "9123",
        server_factory=lambda port, app: ports.append(port) or FakeServer(),
        browser_opener=opened.append,
    )
    assert code == 0 and ports == [9123] and opened == ["http://127.0.0.1:9123/"]


@pytest.mark.parametrize("value", ["0", "65536", "-1", "abc", "", "80.5", "99999999999"])
def test_invalid_port_is_rejected_before_any_socket(tmp_path, value):
    calls = []
    code, _, err = run(tmp_path, "--port", value, server_factory=lambda *a: calls.append(a))
    assert code != 0 and calls == []
    assert repr(value) in err and "1 to 65535" in err


@pytest.mark.parametrize("value", ["1", "65535"])
def test_port_boundaries_are_accepted(tmp_path, value):
    code, _, _ = run(tmp_path, "--port", value, server_factory=lambda port, app: FakeServer())
    assert code == 0


def test_missing_start_folder_names_the_folder(tmp_path):
    missing = tmp_path / "nope"
    arguments = build_parser().parse_args(["start", "-r", str(missing)])
    err, calls = io.StringIO(), []
    code = run_dashboard(arguments, stdout=io.StringIO(), stderr=err, server_factory=lambda *a: calls.append(a),
                         pages_factory=FakePages)
    assert code != 0 and calls == [] and str(missing.resolve()) in err.getvalue()


def test_port_in_use_reports_and_fails(tmp_path):
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        code, out, err = run(tmp_path, "--port", str(port), server_factory=make_server)
    assert code != 0 and f"port {port} is already in use" in err
    assert "Doctor ROS dashboard" not in out


@pytest.mark.parametrize("failure", ["raises", "false"])
def test_browser_failure_still_serves_and_prints_address(tmp_path, failure):
    server = FakeServer()

    def opener(url):
        if failure == "raises":
            raise RuntimeError("no browser")
        return False

    code, out, _ = run(tmp_path, server_factory=lambda port, app: server, browser_opener=opener)
    assert code == 0 and server.served
    assert "http://127.0.0.1:8765/" in out
    assert "could not open the browser; open the address above" in out


def test_keyboard_interrupt_releases_the_port_and_returns_zero(tmp_path):
    port = free_port()
    created = []

    class Interrupting(DashboardServer):
        def serve_forever(self, *args):
            worker = threading.Thread(target=super().serve_forever, daemon=True)
            worker.start()
            time.sleep(0.2)
            raise KeyboardInterrupt

    def factory(number, app):
        created.append(Interrupting(number, app))
        return created[0]

    code, out, _ = run(tmp_path, "--port", str(port), server_factory=factory)
    assert code == 0 and "Doctor ROS dashboard" in out
    with socket.socket() as again:
        again.bind(("127.0.0.1", port))
    assert created[0].socket.fileno() == -1
