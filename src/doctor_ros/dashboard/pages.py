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
from typing import Any, Iterable, Mapping

from doctor_ros import __version__
from doctor_ros.dashboard.credits import (
    CreditsReadResult,
    CreditsStore,
    CreditsWriteError,
    credits_path_for,
    total_text,
)
from doctor_ros.dashboard.git_read import CHART, REPORT, FileInfo, GitFileReader, MAX_BYTES
from doctor_ros.dashboard.live_status import UNKNOWN, LiveStatusGateway, LiveStatusResult
from doctor_ros.dashboard.ros_label import HISTORY_UNREADABLE, RosLabel, derive_ros_label
from doctor_ros.dashboard.router import Response
from doctor_ros.dashboard.scanner import DiscoveredFleet, FleetScanError
from doctor_ros.dashboard.web_assets import read_web_asset
from doctor_ros.report.render import _e
from doctor_ros.resources import read_logo_svg

DEADLINE_SECONDS = 15.0
MAX_WORKERS = 8
MAX_SQUARES = 12
FALLBACK_LOGO = '<span class="logo-mark logo-fallback" aria-hidden="true">D</span>'
NORMAL_CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-src 'self'"
FILES = {"report": ("Report", REPORT), "chart": ("Patient chart", CHART)}
LIVE_CLASSES = {"running": "running", "stopped": "stopped", "partly running": "partly", "unknown": "unknown"}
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


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _mono(text: Any) -> str:
    return f'<span class="mono">{_e(text)}</span>'


def _sort_key(fleet: DiscoveredFleet) -> tuple[str, str]:
    return (fleet.name.lower(), str(fleet.path))


# ---- small building blocks shared by the pages -------------------------------


def _pill(label: str) -> str:
    extra = " pill-2" if label == "ROS 2" else ""
    return f'<span class="pill{extra}">{_e(label)}</span>'


def _status(live_status: str) -> str:
    kind = LIVE_CLASSES.get(live_status, "unknown")
    return f'<span class="status status-{kind}"><span class="dot dot-{kind}" aria-hidden="true"></span>{_e(_sentence(live_status))}</span>'


def _bots(running: int, total: int, count_text: str, hidden_suffix: str = "") -> str:
    """Robot squares (filled when running, at most 12) followed by a count."""
    shown = min(total, MAX_SQUARES)
    filled = max(0, min(running, shown))
    squares = '<span class="bot bot-on"></span>' * filled + '<span class="bot"></span>' * (shown - filled)
    more = f'<span class="bot-more">+{total - shown}</span>' if total > shown else ""
    suffix = f'<span class="sr-only">{_e(hidden_suffix)}</span>' if hidden_suffix else ""
    return (
        f'<span class="bots"><span class="bot-squares" aria-hidden="true">{squares}</span>{more}'
        f'<span class="bot-count">{_e(count_text)}{suffix}</span></span>'
    )


def _notice(kind: str, title: str, body_html: str = "") -> str:
    """A small notice row; ``kind`` is ``warn`` (amber) or ``error`` (red). ``title`` is escaped here."""
    body = f'\n<p class="notice-body">{body_html}</p>' if body_html else ""
    return (
        f'<div class="notice"><span class="dot dot-{kind}" aria-hidden="true"></span>'
        f'<div><p class="notice-title">{_e(title)}</p>{body}</div></div>'
    )


def _empty_state(title: str, *paragraphs: str) -> str:
    body = "\n".join(f"<p>{_e(text)}</p>" for text in paragraphs)
    return f'<div class="panel empty-state">\n<h2>{_e(title)}</h2>\n{body}\n</div>'


def _row(view: FleetView) -> str:
    fleet = view.fleet
    path = _e(fleet.path)
    stack = _pill(view.ros_label)
    if view.ros_note:
        stack += f'\n<span class="hint">{_e(_sentence(view.ros_note))}</span>'
    count = f"{view.running_count}/{view.robot_count}"
    return (
        f'<li><a class="fleet-row" href="/fleet/{_e(fleet.fleet_id)}">\n'
        f'<span class="cell-fleet"><span class="fleet-name">{_e(fleet.name)}</span>'
        f'<span class="fleet-path mono" title="{path}">{path}</span></span>\n'
        f'<span class="cell-stack">{stack}</span>\n'
        f'<span class="cell-status">{_status(view.live_status)}</span>\n'
        f'<span class="cell-robots">{_bots(view.running_count, view.robot_count, count, " robots running")}</span>\n'
        "</a></li>"
    )


def _nav_fleets(fleets: Iterable[DiscoveredFleet], current_id: str | None) -> str:
    items = []
    for fleet in fleets:
        current = ' aria-current="page"' if fleet.fleet_id == current_id else ""
        items.append(
            f'<li><a class="nav-fleet" href="/fleet/{_e(fleet.fleet_id)}" title="{_e(fleet.name)}"{current}>{_e(fleet.name)}</a></li>'
        )
    return "\n".join(items)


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
            fleets = tuple(sorted(app.scanner.scan(), key=_sort_key))
        except FleetScanError as exc:
            lede = f'Start folder {_mono(app.start_folder)}'
            body = f'<div class="panel">{_notice("error", str(exc))}</div>'
            return self._page("Doctor ROS", self._dashboard(lede, body), app, (), "dashboard")
        count = len(fleets)
        lede = f'{count} fleet{"" if count == 1 else "s"} in {_mono(app.start_folder)}'
        if not fleets:
            body = _empty_state(
                f"No fleets found in {app.start_folder}",
                "A fleet folder has a Compose file and a ROS package, or a recorded Doctor ROS migration. "
                "Pick another start folder, or ask Kiro to migrate a fleet with the Doctor ROS power.",
            )
            return self._page("Doctor ROS", self._dashboard(lede, body), app, fleets, "dashboard")
        labels, live = self._collect(fleets, many=True)
        views = [build_fleet_view(f, labels[f.fleet_id], live.get(f.fleet_id, UNKNOWN)) for f in fleets]
        body = (
            '<section class="panel fleet-panel" aria-label="Fleets">\n'
            '<div class="list-head" aria-hidden="true"><span>Fleet</span><span>Stack</span><span>Status</span><span>Robots</span></div>\n'
            '<ul class="fleet-list">\n' + "\n".join(_row(view) for view in views) + "\n</ul>\n</section>"
        )
        return self._page("Doctor ROS", self._dashboard(lede, body), app, fleets, "dashboard")

    def render_fleet(self, app: Any, fleet: DiscoveredFleet) -> Response:
        labels, live = self._collect((fleet,), many=False)
        view = build_fleet_view(fleet, labels[fleet.fleet_id], live.get(fleet.fleet_id, UNKNOWN))
        kind, infos = self._file_infos(view)
        commit = next((info.short_commit[:7] for info in infos.values() if info.short_commit), None)
        credits_html, credits_total = self._credits(fleet)
        content = _fill(_template("fleet.html"), {
            "name": _e(fleet.name),
            "pill": _pill(view.ros_label),
            "status": _status(view.live_status),
            "meta": self._meta(view, commit),
            "facts": self._facts(view, commit, credits_total),
            "report": self._viewer(view, "report", kind, infos.get("report")),
            "chart": self._viewer(view, "chart", kind, infos.get("chart")),
            "credits": credits_html,
            "rmf": self._rmf(view),
        })
        return self._page(fleet.name, content, app, self._scan_quietly(app), fleet.fleet_id)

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

    def render_not_found(self, app: Any = None) -> Response:
        content = (
            '<header class="page-head">\n<h1>Page not found</h1>\n'
            '<p class="lede">That page does not exist, or the fleet is no longer in the start folder.</p>\n</header>\n'
            '<p><a class="btn" href="/">Back to fleets</a></p>'
        )
        return self._page("Not found", content, app, self._scan_quietly(app), None, status=404)

    # ---- helpers ------------------------------------------------------------

    @staticmethod
    def _file_not_found() -> Response:
        return Response(404, {
            "Content-Type": "text/plain; charset=utf-8",
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
        }, b"Not found")

    @staticmethod
    def _dashboard(lede: str, rows: str) -> str:
        return _fill(_template("dashboard.html"), {"lede": lede, "rows": rows})

    @staticmethod
    def _scan_quietly(app: Any) -> tuple[DiscoveredFleet, ...]:
        """Fleet names for the sidebar; a failing scan just leaves the list empty."""
        try:
            return tuple(sorted(app.scanner.scan(), key=_sort_key))
        except Exception:
            return ()

    @staticmethod
    def _page(
        title: str,
        content: str,
        app: Any,
        fleets: Iterable[DiscoveredFleet],
        current: str | None,
        status: int = 200,
    ) -> Response:
        start = _e(getattr(app, "start_folder", "") or "")
        html = _fill(_template("base.html"), {
            "title": _e(title),
            "logo": _logo_markup(),
            "fleets_current": ' aria-current="page"' if current == "dashboard" else "",
            "nav_fleets": _nav_fleets(fleets, None if current == "dashboard" else current),
            "version": _e(__version__),
            "start_folder": start,
            "content": content,
        })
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

    def _file_infos(self, view: FleetView) -> tuple[str, dict[str, FileInfo]]:
        """``none`` without a migration, ``error`` when the branch is unknown, else ``git`` plus one FileInfo per file."""
        if not view.has_state:
            return "none", {}
        if view.branch is None:
            return "error", {}
        return "git", {which: self._stat(view, name) for which, (_, name) in FILES.items()}

    def _stat(self, view: FleetView, name: str) -> FileInfo:
        try:
            return self.git_reader.stat(view.fleet.path, view.branch, name)
        except Exception as exc:
            return FileInfo("branch_unreadable", branch=view.branch, error=str(exc) or "git failed")

    @staticmethod
    def _meta(view: FleetView, commit: str | None) -> str:
        path = _e(view.fleet.path)
        parts = [f'<span class="mono" title="{path}">{path}</span>']
        if view.branch:
            parts.append(f"<span>Branch {_mono(view.branch)}</span>")
            if commit:
                parts.append(f"<span>Commit {_mono(commit)}</span>")
        return "\n".join(parts)

    @staticmethod
    def _facts(view: FleetView, commit: str | None, credits_total: str) -> str:
        robots = _bots(view.running_count, view.robot_count, f"{view.running_count} of {view.robot_count} running")
        if view.branch:
            migration = _mono(view.branch) + (_mono(commit) if commit else "")
            if view.ros_note:
                migration += f'<span class="hint">{_e(_sentence(view.ros_note))}</span>'
        elif view.has_state:
            migration = f'<span class="hint">{_e(_sentence(view.ros_note or "state unreadable"))}</span>'
        else:
            migration = '<span class="muted">Not started</span>'
        facts = (("Robots", robots), ("Migration", migration), ("Kiro credits", f'<span class="fact-num">{_e(credits_total)}</span>'))
        return "\n".join(
            f'<div class="fact"><p class="fact-label">{label}</p><div class="fact-value">{value}</div></div>'
            for label, value in facts
        )

    @staticmethod
    def _viewer(view: FleetView, which: str, kind: str, info: FileInfo | None) -> str:
        title, name = FILES[which]
        if kind == "none":
            return _empty_state(
                "No migration yet",
                "Ask Kiro to migrate this fleet with the Doctor ROS power. "
                "The report and patient chart show up here after the first stage commit.",
            )
        if kind == "error" or info is None:
            error = _notice("error", f"Git error: {view.ros_note or 'state unreadable'}")
            return f'<div class="panel">{error}</div>'
        source = ""
        if info.branch:
            source = f"from {_mono(info.branch)}"
            if info.short_commit:
                source += f" at {_mono(info.short_commit[:7])}"
        fleet_id = _e(view.fleet.fleet_id)
        link = ""
        if info.status == "ok":
            link = f'<a class="btn" href="/fleet/{fleet_id}/file/{which}" target="_blank" rel="noopener">Open in new tab</a>'
        bar = (
            f'<div class="viewer-bar"><h2 class="sr-only">{_e(title)}</h2>'
            f'<span class="viewer-file mono">{_e(name)}</span>'
            f'<span class="viewer-src">{source}</span>{link}</div>'
        )
        if info.status == "ok":
            src = f"/fleet/{fleet_id}/file/{which}"
            body = f'<iframe sandbox="" src="{src}" title="{_e(title)}" loading="lazy"></iframe>'
        elif info.status == "not_found":
            where = f" on {_mono(info.branch)}" if info.branch else ""
            body = _notice("warn", "Not generated yet", f"{_e(name)} is not committed{where}.")
        elif info.status == "too_large":
            limit = MAX_BYTES // (1024 * 1024)
            body = _notice("warn", "File too large to show", f"{_e(name)} is larger than {limit} MiB, so it is not loaded here.")
        elif info.status == "timed_out":
            body = _notice("warn", "Git read timed out", "Git did not answer in time. Reload the page to try again.")
        else:
            body = _notice("error", f"Git error: {info.error or 'branch unreadable'}")
        return f'<div class="panel">\n{bar}\n{body}\n</div>'

    def _credits(self, fleet: DiscoveredFleet) -> tuple[str, str]:
        """The credits panel and the total text for the facts row."""
        store = CreditsStore(credits_path_for(fleet.path, fleet.fleet_id))
        notices = []
        try:
            store.ensure_exists()
        except CreditsWriteError as exc:
            notices.append(_notice("error", _sentence(str(exc))))
        result = store.read()
        if result.parse_error:
            verb = "read" if result.parse_error.startswith("cannot read") else "parse"
            notices.append(_notice("error", f"Cannot {verb} credits file {store.path}"))
        for position in result.invalid_positions:
            notices.append(_notice("warn", f"Invalid entry at position {position}", "It is left out of the total."))
        parts = ['<div class="panel">']
        parts.extend(notices)
        parts.append(
            f'<div class="credits-total"><span class="total-num">{_e(f"{result.total:.2f}")}</span>'
            '<span class="total-unit">credits</span></div>'
        )
        parts.append(self._entries(result))
        parts.append(
            '<div class="helper"><p>Credits come from credits.yaml. Add one entry per stage with date, stage, credits and note.</p>'
            f'{_mono(store.path)}</div>'
        )
        parts.append("</div>")
        return "\n".join(parts), total_text(result.total)

    @staticmethod
    def _entries(result: CreditsReadResult) -> str:
        if not result.entries:
            return '<p class="no-entries">No entries yet.</p>'
        rows = [
            f'<tr><td class="date">{_e(entry.date)}</td><td>{_e(entry.stage)}</td>'
            f'<td class="num">{_e(f"{entry.credits:.2f}")}</td><td>{_e(entry.note)}</td></tr>'
            for entry in CreditsStore.sorted_for_display(result.entries)
        ]
        return (
            '<div class="table-wrap"><table class="data">\n'
            '<thead><tr><th>Date</th><th>Stage</th><th class="num">Credits</th><th>Note</th></tr></thead>\n'
            "<tbody>\n" + "\n".join(rows) + "\n</tbody>\n</table></div>"
        )

    @staticmethod
    def _rmf(view: FleetView) -> str:
        lines = ["Live Open-RMF map, goals and robot edits are coming next."]
        if view.ros_label == "ROS 1":
            lines.append("Migrate this fleet to ROS 2 Jazzy first.")
        return _empty_state("Open-RMF", *lines)


__all__ = ["FleetView", "Pages", "build_fleet_view"]
