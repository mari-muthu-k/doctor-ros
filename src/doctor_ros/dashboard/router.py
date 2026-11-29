"""Request gating and routing for the local dashboard (no sockets here)."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

from doctor_ros.dashboard.scanner import FleetScanError
from doctor_ros.dashboard.web_assets import content_type_of, read_web_asset

STATE_CHANGING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


def text_response(status: int, text: str, content_type: str = "text/html; charset=utf-8") -> Response:
    return Response(status, {"Content-Type": content_type}, text.encode("utf-8"))


class DashboardApp:
    """Maps (method, target, headers) to a Response. ``pages`` renders the HTML."""

    def __init__(self, start_folder: Path, port: int, scanner: Any, pages: Any):
        self.start_folder = start_folder
        self.port = port
        self.scanner = scanner
        self.pages = pages

    def handle(self, method: str, target: str, headers: Mapping[str, str]) -> Response:
        method = method.upper()
        lowered = {str(key).lower(): value for key, value in headers.items()}
        if not self._host_allowed(lowered.get("host")):
            return self._plain(403, "Forbidden")
        if method in STATE_CHANGING and not self._origin_allowed(lowered.get("origin")):
            return self._plain(403, "Forbidden")

        path = unquote(urlsplit(target).path)
        route = self._match(path)
        if method in STATE_CHANGING or (route is not None and method not in ("GET", "HEAD")):
            return Response(405, {"Content-Type": "text/plain; charset=utf-8", "Allow": "GET"}, b"Method Not Allowed")
        if route is None:
            return self._not_found()
        kind, argument = route
        if kind == "dashboard":
            return self.pages.render_dashboard(self)
        if kind == "asset":
            body = read_web_asset(argument)
            if body is None:
                return self._not_found()
            headers = {"Content-Type": content_type_of(argument), "X-Content-Type-Options": "nosniff"}
            return Response(200, headers, body)
        fleet_id, _, which = argument.partition("/")
        try:
            fleet = next((item for item in self.scanner.scan() if item.fleet_id == fleet_id), None)
        except FleetScanError:
            fleet = None
        if fleet is None:
            return self._not_found()
        if kind == "file":
            return self.pages.render_file(self, fleet, which)
        return self.pages.render_fleet(self, fleet)

    @staticmethod
    def _match(path: str) -> tuple[str, str] | None:
        if path == "/":
            return "dashboard", ""
        parts = path.split("/")
        if len(parts) == 5 and parts[:2] == ["", "fleet"] and parts[3] == "file" and parts[2] and parts[4]:
            return "file", f"{parts[2]}/{parts[4]}"
        for prefix, kind in (("/fleet/", "fleet"), ("/web/", "asset")):
            name = path[len(prefix):]
            if path.startswith(prefix) and name and "/" not in name:
                return kind, name
        return None

    @staticmethod
    def _host_allowed(host: str | None) -> bool:
        if not host:
            return False
        name = host.rsplit(":", 1)[0] if ":" in host else host
        return name.lower() in LOCAL_HOSTS

    def _origin_allowed(self, origin: str | None) -> bool:
        return origin is None or origin in {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}

    def _not_found(self) -> Response:
        return dataclasses.replace(self.pages.render_not_found(self), status=404)

    @staticmethod
    def _plain(status: int, text: str) -> Response:
        return text_response(status, text, "text/plain; charset=utf-8")


__all__ = ["DashboardApp", "Response", "text_response"]
