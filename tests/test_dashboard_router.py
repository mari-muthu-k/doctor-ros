from __future__ import annotations

import http.client
import threading

import pytest

from doctor_ros.dashboard.router import DashboardApp, Response
from doctor_ros.dashboard.scanner import DiscoveredFleet
from doctor_ros.dashboard.server import make_server
from doctor_ros.ports.process import ProcessRunner

PORT = 8765
GOOD = {"Host": f"127.0.0.1:{PORT}"}


class FakeScanner:
    def __init__(self, fleets=()):
        self.fleets = tuple(fleets)
        self.scans = 0

    def scan(self):
        self.scans += 1
        return self.fleets


class FakePages:
    def __init__(self):
        self.calls = []

    def render_dashboard(self, app):
        self.calls.append("dashboard")
        return Response(200, {"Content-Type": "text/html"}, b"dashboard")

    def render_fleet(self, app, fleet):
        self.calls.append(("fleet", fleet.fleet_id))
        return Response(200, {"Content-Type": "text/html"}, b"fleet " + fleet.name.encode())

    def render_not_found(self, app=None):
        self.calls.append("not_found")
        return Response(200, {"Content-Type": "text/html"}, b"not found")


class SpyRunner(ProcessRunner):
    def __init__(self):
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append(argv)
        raise AssertionError("no external command may run")


@pytest.fixture
def app(tmp_path):
    fleet = DiscoveredFleet("abc123abc123", "alpha", tmp_path / "alpha")
    return DashboardApp(tmp_path, PORT, FakeScanner([fleet]), FakePages())


@pytest.mark.parametrize("host", [None, "", "evil.example", "evil.example:8765", "127.0.0.2:8765", "localhost.evil.com"])
def test_bad_or_missing_host_is_403(app, host):
    headers = {} if host is None else {"Host": host}
    assert app.handle("GET", "/", headers).status == 403
    assert app.pages.calls == [] and app.scanner.scans == 0


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8765", "localhost", "LOCALHOST:8765", "localhost:1"])
def test_local_hosts_are_accepted(app, host):
    assert app.handle("GET", "/", {"host": host}).status == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("origin", ["http://evil.example", "http://127.0.0.1:9", "https://127.0.0.1:8765", "null"])
def test_foreign_origin_on_state_changing_method_is_403(app, method, origin):
    assert app.handle(method, "/", {**GOOD, "Origin": origin}).status == 403


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("origin", [None, "http://127.0.0.1:8765", "http://localhost:8765"])
@pytest.mark.parametrize("path", ["/", "/fleet/abc123abc123", "/nowhere"])
def test_state_changing_methods_are_405_in_phase_one(app, method, origin, path):
    headers = dict(GOOD) if origin is None else {**GOOD, "Origin": origin}
    response = app.handle(method, path, headers)
    assert response.status == 405 and response.headers["Allow"] == "GET"
    assert app.pages.calls == [] and app.scanner.scans == 0


def test_get_with_foreign_origin_is_not_origin_checked(app):
    assert app.handle("GET", "/", {**GOOD, "Origin": "http://evil.example"}).status == 200


@pytest.mark.parametrize("path", ["/", "/fleet/abc123abc123", "/web/app.css"])
def test_known_path_with_wrong_method_is_405(app, path):
    for method in ("OPTIONS", "TRACE"):
        response = app.handle(method, path, GOOD)
        assert response.status == 405 and response.headers["Allow"] == "GET"
    assert app.pages.calls == []


@pytest.mark.parametrize("path", ["/nowhere", "/fleet", "/fleet/", "/fleet/a/b", "/web/", "/web/../x", "/web/a/b"])
def test_unknown_paths_are_404_pages(app, path):
    response = app.handle("GET", path, GOOD)
    assert response.status == 404 and response.body == b"not found"


def test_unknown_fleet_is_404_and_known_fleet_renders(app):
    assert app.handle("GET", "/fleet/ffffffffffff", GOOD).status == 404
    ok = app.handle("GET", "/fleet/abc123abc123", GOOD)
    assert ok.status == 200 and ok.body == b"fleet alpha"
    assert app.handle("HEAD", "/", GOOD).status == 200


def test_missing_web_asset_is_404_and_bad_name_is_404(app):
    assert app.handle("GET", "/web/does-not-exist.css", GOOD).status == 404
    assert app.handle("GET", "/web/%2e%2e", GOOD).status == 404


def test_requests_run_no_external_command(app, monkeypatch):
    spy = SpyRunner()
    monkeypatch.setattr(ProcessRunner, "run", spy.run)
    for method, path in [("GET", "/"), ("GET", "/nowhere"), ("POST", "/"), ("DELETE", "/fleet/abc123abc123"),
                         ("GET", "/fleet/zzzzzzzzzzzz")]:
        app.handle(method, path, {**GOOD, "Origin": "http://evil.example"})
    assert spy.calls == []


def test_real_server_round_trip_with_fixed_server_header_and_generic_500(tmp_path):
    class Exploding(FakePages):
        def render_dashboard(self, app):
            raise RuntimeError("secret detail")

    server = make_server(0, DashboardApp(tmp_path, 0, FakeScanner(), Exploding()))
    port = server.server_address[1]
    server.app.port = port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/")
        response = connection.getresponse()
        assert response.status == 500 and response.getheader("Server") == "DoctorROS"
        assert b"secret" not in response.read()
        connection.request("POST", "/", headers={"Origin": f"http://127.0.0.1:{port}"})
        assert connection.getresponse().status == 405
        connection.request("HEAD", "/nowhere")
        head = connection.getresponse()
        assert head.status == 500 or head.status == 404
        assert head.read() == b""
    finally:
        server.shutdown()
        server.server_close()
