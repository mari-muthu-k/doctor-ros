"""Dashboard, fleet and 404 pages (string builders over static templates).

Every dynamic value goes through ``_e`` (``html.escape``). Templates live in
``doctor_ros/web`` and use ``{{slot}}`` markers that are replaced in a single
pass, so a value that itself contains ``{{x}}`` is never expanded again. Pages
carry no script, no web font and no absolute URL; the only logo markup that is
not escaped is the packaged SVG, which is validated first.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Mapping

from doctor_ros.dashboard.credits import (
    CreditsReadResult,
    CreditsStore,
    CreditsWriteError,
    credits_path_for,
    total_text,
)
from doctor_ros.dashboard.git_read import CHART, REPORT, FileInfo, GitFileReader
from doctor_ros.dashboard.live_status import UNKNOWN, LiveStatusGateway, LiveStatusResult
from doctor_ros.dashboard.ros_label import HISTORY_UNREADABLE, RosLabel, derive_ros_label
from doctor_ros.dashboard.router import Response
from doctor_ros.dashboard.scanner import DiscoveredFleet, FleetScanError
from doctor_ros.dashboard.web_assets import read_web_asset
from doctor_ros.report.render import _e
from doctor_ros.resources import read_logo_svg

DEADLINE_SECONDS = 15.0
MAX_WORKERS = 8
FALLBACK_LOGO = '<span class="logo-text">Doctor ROS</span>'
NORMAL_CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-src 'self'"
FILES = {"report": ("Report", REPORT), "chart": ("Patient chart", CHART)}
LIVE_CLASSES = {"running": "s-ok", "stopped": "s-idle", "partly running": "s-warn", "unknown": "s-idle"}
FALLBACK_LABEL = RosLabel("ROS 1", HISTORY_UNREADABLE, None, False)
_SLOT = re.compile(r"\{\{(\w+)\}\}")


@dataclass(frozen=True)
class FleetView:
    """Everything one dashboard row and the fleet page show; built once, rendered twice."""

    fleet: DiscoveredFleet
    ros_label: str
    ros_note: str | None
    has_state: bool
    branch: str | None
    live_status: str
    running_count: int
    robot_count: int


def build_fleet_view(fleet: DiscoveredFleet, ros_label: RosLabel, live_status: LiveStatusResult) -> FleetView:
    return FleetView(
        fleet, ros_label.label, ros_label.note, ros_label.has_state, ros_label.branch,
        live_status.status, live_status.running_count, live_status.robot_count,
    )


def _fill(template: str, slots: Mapping[str, str]) -> str:
    return _SLOT.sub(lambda match: slots.get(match.group(1), ""), template)


def _template(name: str) -> str:
    data = read_web_asset(name)
    if data is None:
        raise RuntimeError(f"missing packaged web asset: {name}")
    return data.decode("utf-8")


def _logo_markup() -> str:
    try:
        text = read_logo_svg()
    except Exception:
        return FALLBACK_LOGO
    if isinstance(text, str):
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if text.startswith("<svg") and "<script" not in text.lower():
            return f'<span class="logo-mark">{text}</span>'
    return FALLBACK_LOGO


def _field(label: str, value_html: str) -> str:
    return f'<p class="field"><span class="muted">{_e(label)}:</span> {value_html}</p>'


def _summary(view: FleetView) -> str:
    """The fields shared by a dashboard row and the fleet page."""
    ros = f'<span class="state">{_e(view.ros_label)}</span>'
    if view.ros_note:
        ros += f' <span class="note">({_e(view.ros_note)})</span>'
    live = f'<span class="state {LIVE_CLASSES.get(view.live_status, "s-idle")}">{_e(view.live_status)}</span>'
    count = f"{view.running_count} of {view.robot_count} robots running"
    return "\n".join((
        _field("Folder", f'<span class="path">{_e(view.fleet.path)}</span>'),
        _field("ROS label", ros),
        _field("Live status", live),
        _field("Robots", _e(count)),
    ))


def _row(view: FleetView) -> str:
    href = f"/fleet/{_e(view.fleet.fleet_id)}"
    return (
        f'<li class="fleet-row">\n<h2><a href="{href}">{_e(view.fleet.name)}</a></h2>\n'
        f"{_summary(view)}\n</li>"
    )


class Pages:
    def __init__(
        self,
        live_status: Any = None,
        runner: Any = None,
        git_reader: Any = None,
        deadline: float = DEADLINE_SECONDS,
    ):
        self.live_status = live_status if live_status is not None else LiveStatusGateway()
        self.runner = runner
        self.git_reader = git_reader if git_reader is not None else GitFileReader(runner)
        self.deadline = deadline

    # ---- routes -------------------------------------------------------------

    def render_dashboard(self, app: Any) -> Response:
        start = _e(app.start_folder)
        try:
            fleets = tuple(sorted(app.scanner.scan(), key=lambda f: (f.name.lower(), str(f.path))))
        except FleetScanError as exc:
            return self._page("Doctor ROS", self._dashboard(start, f'<p class="empty">{_e(exc)}</p>'))
        if not fleets:
            return self._page("Doctor ROS", self._dashboard(start, f'<p class="empty">No fleets found in {start}</p>'))
        labels, live = self._collect(fleets, many=True)
        views = [build_fleet_view(f, labels[f.fleet_id], live.get(f.fleet_id, UNKNOWN)) for f in fleets]
        rows = '<ul class="fleet-list">\n' + "\n".join(_row(view) for view in views) + "\n</ul>"
        return self._page("Doctor ROS", self._dashboard(start, rows))

    def render_fleet(self, app: Any, fleet: DiscoveredFleet) -> Response:
        labels, live = self._collect((fleet,), many=False)
        view = build_fleet_view(fleet, labels[fleet.fleet_id], live.get(fleet.fleet_id, UNKNOWN))
        content = _fill(_template("fleet.html"), {
            "name": _e(fleet.name),
            "summary": _summary(view),
            "files": self._files(view),
            "credits": self._credits(fleet),
            "rmf": self._rmf(view),
        })
        return self._page(fleet.name, content)

    def render_file(self, app: Any, fleet: DiscoveredFleet, which: str) -> Response:
        """The raw report or chart text, served only to the sandboxed iframe."""
        if which not in FILES:
            return self._file_not_found()
        label = self._ros_label(fleet)
        if not label.has_state or label.branch is None:
            return self._file_not_found()
        content = self.git_reader.read(fleet.path, label.branch, FILES[which][1])
        if content.info.status != "ok" or content.text is None:
            return self._file_not_found()
        return Response(200, {
            "Content-Type": "text/html; charset=utf-8",
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
        }, content.text.encode("utf-8"))

    def render_not_found(self) -> Response:
        content = '<h1>Page not found</h1>\n<p><a href="/">Back to all fleets</a></p>'
        return self._page("Not found", content, status=404)

    # ---- helpers ------------------------------------------------------------

    @staticmethod
    def _file_not_found() -> Response:
        return Response(404, {
            "Content-Type": "text/plain; charset=utf-8",
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
        }, b"Not found")

    @staticmethod
    def _dashboard(start: str, rows: str) -> str:
        return _fill(_template("dashboard.html"), {"start_folder": start, "rows": rows})

    @staticmethod
    def _page(title: str, content: str, status: int = 200) -> Response:
        html = _fill(_template("base.html"), {"title": _e(title), "logo": _logo_markup(), "content": content})
        return Response(status, {
            "Content-Type": "text/html; charset=utf-8",
            "Content-Security-Policy": NORMAL_CSP,
            "X-Content-Type-Options": "nosniff",
        }, html.encode("utf-8"))

    def _ros_label(self, fleet: DiscoveredFleet) -> RosLabel:
        try:
            return derive_ros_label(fleet, self.runner)
        except Exception:
            return FALLBACK_LABEL

    def _collect(self, fleets: tuple[DiscoveredFleet, ...], many: bool) -> tuple[dict, dict]:
        """ROS labels and live status for ``fleets``, in parallel, within the deadline."""
        pool = ThreadPoolExecutor(max_workers=1 + min(MAX_WORKERS, len(fleets)))
        try:
            if many:
                live_future = pool.submit(self.live_status.query_many, fleets)
            else:
                live_future = pool.submit(self.live_status.query, fleets[0])
            label_futures = {f.fleet_id: pool.submit(derive_ros_label, f, self.runner) for f in fleets}
            end = time.monotonic() + self.deadline
            live = self._result(live_future, end, None)
            if live is None:
                live = {}
            elif not many:
                live = {fleets[0].fleet_id: live}
            labels = {fid: self._result(fut, end, FALLBACK_LABEL) for fid, fut in label_futures.items()}
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return labels, live

    @staticmethod
    def _result(future: Any, end: float, default: Any) -> Any:
        try:
            return future.result(timeout=max(0.0, end - time.monotonic()))
        except Exception:
            return default

    # ---- fleet page sections -------------------------------------------------

    def _files(self, view: FleetView) -> str:
        parts = []
        for which, (title, name) in FILES.items():
            parts.append(f"<h3>{_e(title)}</h3>")
            if not view.has_state:
                parts.append('<p class="muted">no migration recorded</p>')
                continue
            if view.branch is None:
                parts.append(f'<p class="note">Git error: {_e(view.ros_note or "state unreadable")}</p>')
                continue
            info = self._stat(view, name)
            parts.append(self._file_block(view.fleet.fleet_id, which, title, info))
        return "\n".join(parts)

    def _stat(self, view: FleetView, name: str) -> FileInfo:
        try:
            return self.git_reader.stat(view.fleet.path, view.branch, name)
        except Exception as exc:
            return FileInfo("branch_unreadable", branch=view.branch, error=str(exc) or "git failed")

    @staticmethod
    def _file_block(fleet_id: str, which: str, title: str, info: FileInfo) -> str:
        lines = []
        if info.branch:
            commit = f", commit {_e((info.short_commit or '')[:7])}" if info.short_commit else ""
            lines.append(f'<p class="frame-note">Branch: {_e(info.branch)}{commit}</p>')
        if info.status == "ok":
            src = f"/fleet/{_e(fleet_id)}/file/{which}"
            lines.append(f'<iframe sandbox="" src="{src}" title="{_e(title)}"></iframe>')
        elif info.status == "not_found":
            lines.append('<p class="muted">not generated yet</p>')
        elif info.status == "too_large":
            lines.append('<p class="note">file too large to show</p>')
        elif info.status == "timed_out":
            lines.append('<p class="note">Git read timed out</p>')
        else:
            lines.append(f'<p class="note">Git error: {_e(info.error or "branch unreadable")}</p>')
        return "\n".join(lines)

    def _credits(self, fleet: DiscoveredFleet) -> str:
        store = CreditsStore(credits_path_for(fleet.path, fleet.fleet_id))
        parts = []
        try:
            store.ensure_exists()
        except CreditsWriteError as exc:
            parts.append(f'<p class="note">{_e(exc)}</p>')
        result = store.read()
        parts.append(f'<p class="field"><span class="muted">Credits file:</span> <span class="path">{_e(store.path)}</span></p>')
        if result.parse_error:
            verb = "read" if result.parse_error.startswith("cannot read") else "parse"
            parts.append(f'<p class="note">Cannot {verb} credits file {_e(store.path)}</p>')
        parts.append(f'<p class="field"><span class="muted">Total:</span> <span class="state">{_e(total_text(result.total))}</span></p>')
        parts.append(self._entries(result))
        return "\n".join(parts)

    @staticmethod
    def _entries(result: CreditsReadResult) -> str:
        if not result.entries and not result.invalid_positions:
            return '<p class="muted">No entries yet.</p>'
        lines = []
        if result.entries:
            lines.append("<table>\n<tr><th>Date</th><th>Stage</th><th>Credits</th><th>Note</th></tr>")
            for entry in CreditsStore.sorted_for_display(result.entries):
                lines.append(
                    f"<tr><td>{_e(entry.date)}</td><td>{_e(entry.stage)}</td>"
                    f"<td>{_e(total_text(entry.credits))}</td><td>{_e(entry.note)}</td></tr>"
                )
            lines.append("</table>")
        for position in result.invalid_positions:
            lines.append(f'<p class="note">invalid entry at position {position}</p>')
        return "\n".join(lines)

    @staticmethod
    def _rmf(view: FleetView) -> str:
        lines = ["<p>Open-RMF view: coming in phase 2</p>"]
        if view.ros_label == "ROS 1":
            lines.append("<p>Migrate this fleet to ROS 2 to use the Open-RMF view</p>")
        return "\n".join(lines)


__all__ = ["FleetView", "Pages", "build_fleet_view"]
