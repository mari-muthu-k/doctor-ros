"""The ``doctor-ros start`` command: validate, bind, announce, serve."""

from __future__ import annotations

import os
import sys
import webbrowser
from pathlib import Path
from typing import Any, Callable

DEFAULT_PORT = 8765
HOST = "127.0.0.1"


def _default_pages(live_status_gateway: Any = None, runner: Any = None) -> Any:
    from doctor_ros.dashboard.pages import Pages

    return Pages(live_status=live_status_gateway, runner=runner)


def _default_server_factory(port: int, app: Any) -> Any:
    from doctor_ros.dashboard.server import make_server

    return make_server(port, app)


def _parse_port(value: object) -> int | None:
    text = str(value).strip()
    if not text.isascii() or not text.isdigit():
        return None
    port = int(text)
    return port if 1 <= port <= 65535 else None


def run_dashboard(
    arguments: Any,
    *,
    browser_opener: Callable[[str], Any] = webbrowser.open,
    server_factory: Callable[[int, Any], Any] | None = None,
    runner: Any = None,
    stdout: Any = None,
    stderr: Any = None,
    pages_factory: Callable[[], Any] | None = None,
    live_status_gateway: Any = None,
) -> int:
    """Serve the dashboard until Ctrl+C; return a process exit code.

    ``runner`` is the process runner for read-only git calls; ``live_status_gateway``
    and ``browser_opener`` let tests replace Docker and the browser.
    """

    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    raw_port = getattr(arguments, "port", DEFAULT_PORT)
    port = _parse_port(raw_port)
    if port is None:
        stderr.write(f"doctor-ros: invalid port {raw_port!r}; use an integer from 1 to 65535\n")
        return 2

    start_folder = Path(getattr(arguments, "repository", ".")).expanduser().resolve()
    if not start_folder.is_dir() or not os.access(start_folder, os.R_OK | os.X_OK):
        stderr.write(f"doctor-ros: start folder does not exist or is not a readable folder: {start_folder}\n")
        return 1

    from doctor_ros.dashboard.router import DashboardApp
    from doctor_ros.dashboard.scanner import FleetScanner

    pages = pages_factory() if pages_factory else _default_pages(live_status_gateway, runner)
    app = DashboardApp(start_folder, port, FleetScanner(start_folder), pages)
    try:
        server = (server_factory or _default_server_factory)(port, app)
    except OSError:
        stderr.write(f"doctor-ros: port {port} is already in use\n")
        return 1

    url = f"http://{HOST}:{port}/"
    stdout.write(f"Doctor ROS dashboard: {url}\n")
    stdout.write("Press Ctrl+C to stop.\n")
    stdout.flush()
    try:
        opened = browser_opener(url)
    except Exception:
        opened = False
    if opened is False:
        stdout.write("could not open the browser; open the address above\n")
        stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        server.server_close()
    return 0


__all__ = ["DEFAULT_PORT", "run_dashboard"]
