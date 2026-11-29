"""HTTP server bound to 127.0.0.1 that hands every request to the router."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SERVER_NAME = "DoctorROS"


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, port: int, app: Any):
        self.app = app
        super().__init__(("127.0.0.1", port), _Handler)


class _Handler(BaseHTTPRequestHandler):
    def version_string(self) -> str:
        return SERVER_NAME

    def log_message(self, format: str, *args: Any) -> None:  # keep the terminal quiet
        return

    def _serve(self) -> None:
        try:
            response = self.server.app.handle(self.command, self.path, dict(self.headers))
            status, headers, body = response.status, dict(response.headers), response.body
        except Exception:
            status, headers, body = 500, {"Content-Type": "text/plain; charset=utf-8"}, b"Internal Server Error"
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _serve


def make_server(port: int, app: Any) -> DashboardServer:
    return DashboardServer(port, app)


__all__ = ["DashboardServer", "make_server"]
