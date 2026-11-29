from __future__ import annotations

import html
import re
import time
from decimal import Decimal
from pathlib import Path

import pytest

from doctor_ros import __version__
from doctor_ros.chart.style import PALETTE, TEXT_COLOURS
from doctor_ros.dashboard import pages as pages_module
from doctor_ros.dashboard.credits import CreditEntry, CreditsStore
from doctor_ros.dashboard.git_read import FileContent, FileInfo
from doctor_ros.dashboard.live_status import LiveStatusResult
from doctor_ros.dashboard.pages import Pages
from doctor_ros.dashboard.ros_label import RosLabel
from doctor_ros.dashboard.router import DashboardApp
from doctor_ros.dashboard.scanner import DiscoveredFleet, FleetScanError

PORT = 8765
GOOD = {"Host": f"127.0.0.1:{PORT}"}
HOSTILE = "<script>alert(1)</script><p>hostile report</p>"
INK = "#0B0F0D"
# Colours the restyled dashboard adds to the shared chart palette: surfaces, secondary text, warning and error.
DASHBOARD_SURFACES = {"bg": INK, "panel": "#111814", "raised": "#16201B", "doom": "#123524"}
DASHBOARD_TEXT = {
    "text": "#EDF2EF", "text-2": "#A9BAB1", "text-3": "#7E9187",
    "mint": "#4CC38A", "amber": "#F2C46D", "red": "#F08A80",
}
CSS = Path(__file__).parents[1] / "src" / "doctor_ros" / "web" / "app.css"


class FakeScanner:
    def __init__(self, fleets):
        self.fleets = list(fleets)
        self.scans = 0

    def scan(self):
        self.scans += 1
        return tuple(self.fleets)


class FakeLive:
    def __init__(self, results=None, delay=0.0, fail=False):
        self.results = results or {}
        self.delay = delay
        self.fail = fail
        self.single_calls = []

    def query(self, fleet):
        self.single_calls.append(fleet.fleet_id)
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("compose exploded")
        return self.results.get(fleet.name, LiveStatusResult("unknown", 0, 0))

    def query_many(self, fleets):
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("compose exploded")
        return {fleet.fleet_id: self.results.get(fleet.name, LiveStatusResult("unknown", 0, 0)) for fleet in fleets}


class FakeGit:
    def __init__(self, infos=None, texts=None):
        self.infos = infos or {}
        self.texts = texts or {}
        self.calls = []

    def stat(self, path, branch, name):
        self.calls.append(("stat", name))
        return self.infos.get(name, FileInfo("ok", 10, "abc1234", branch))

    def read(self, path, branch, name):
        self.calls.append(("read", name))
        info = self.infos.get(name, FileInfo("ok", 10, "abc1234", branch))
        return FileContent(info, self.texts.get(name, "<p>content</p>") if info.status == "ok" else None)


def fleet_of(tmp_path, name, fleet_id=None):
    path = tmp_path / "start" / name
    path.mkdir(parents=True, exist_ok=True)
    return DiscoveredFleet(fleet_id or f"{abs(hash(name)) % 10**12:012d}", name, path)


@pytest.fixture
def labels():
    return {}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch, labels):
    monkeypatch.setattr(pages_module, "credits_path_for", lambda path, fid: tmp_path / "credits" / f"{fid}.yaml")
    monkeypatch.setattr(
        pages_module, "derive_ros_label",
        lambda fleet, runner=None: labels.get(fleet.name, RosLabel("ROS 1", None, None, False)),
    )


def make_app(tmp_path, fleets, live=None, git=None, **kwargs):
    pages = Pages(live_status=live or FakeLive(), git_reader=git or FakeGit(), **kwargs)
    return DashboardApp(tmp_path / "start", PORT, FakeScanner(fleets), pages)


def get(app, path):
    return app.handle("GET", path, GOOD)


def text_of(response):
    return response.body.decode("utf-8")


def visible(markup):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def migrated(branch="doctor-ros/migration"):
    return RosLabel("ROS 2", None, branch, True)


def row_html(body, fleet):
    match = re.search(rf'<a class="fleet-row" href="/fleet/{fleet.fleet_id}">(.*?)</a>', body, re.S)
    assert match, "no dashboard row for " + fleet.name
    return match.group(1)


STATUS = re.compile(r'<span class="status status-(\w+)"><span class="dot dot-\w+" aria-hidden="true"></span>([^<]*)</span>')
PILL = re.compile(r'<span class="pill(?: pill-2)?">([^<]*)</span>')


def shown_facts(markup, count_pattern):
    """The stack pill, the status word and the robot counts that a row or a fleet page shows."""
    return (
        PILL.search(markup).group(1),
        STATUS.search(markup).group(2),
        count_pattern.search(markup).groups(),
    )


def test_rows_are_sorted_by_lower_name_then_path(tmp_path):
    fleets = [fleet_of(tmp_path, "beta"), fleet_of(tmp_path, "Alpha"), fleet_of(tmp_path, "alpha")]
    body = text_of(get(make_app(tmp_path, fleets), "/"))
    order = [body.index(f'href="/fleet/{fleet.fleet_id}"') for fleet in (fleets[1], fleets[2], fleets[0])]
    assert order == sorted(order)
    same = [fleet_of(tmp_path / "x", "same", "000000000001"), fleet_of(tmp_path / "y", "same", "000000000002")]
    body = text_of(get(make_app(tmp_path, list(reversed(same))), "/"))
    assert body.index(str(same[0].path)) < body.index(str(same[1].path))


def test_rows_show_text_labels_counts_and_links(tmp_path, labels):
    fleets = [fleet_of(tmp_path, "a"), fleet_of(tmp_path, "b"), fleet_of(tmp_path, "c"), fleet_of(tmp_path, "d")]
    labels["b"] = migrated()
    live = FakeLive({
        "a": LiveStatusResult("running", 2, 2), "b": LiveStatusResult("stopped", 0, 3),
        "c": LiveStatusResult("partly running", 1, 4),
    })
    response = get(make_app(tmp_path, fleets, live), "/")
    assert response.status == 200
    body = text_of(response)
    expected = {
        "a": "ROS 1 Running 2/2 robots running",
        "b": "ROS 2 Stopped 0/3 robots running",
        "c": "ROS 1 Partly running 1/4 robots running",
        "d": "ROS 1 Unknown 0/0 robots running",
    }
    for fleet in fleets:
        assert visible(row_html(body, fleet)) == f"{fleet.name} {fleet.path} {expected[fleet.name]}"
        assert f'class="fleet-path mono" title="{html.escape(str(fleet.path))}"' in body
    assert "pill pill-2" in row_html(body, fleets[1]) and "pill pill-2" not in row_html(body, fleets[0])
    for fleet, kind in zip(fleets, ("running", "stopped", "partly", "unknown")):
        assert f'class="status status-{kind}"' in row_html(body, fleet)
    assert f"4 fleets in {tmp_path / 'start'}" in visible(body)
    assert body.count('class="fleet-row"') == 4


def test_robot_squares_are_filled_when_running_and_capped_at_twelve(tmp_path):
    fleets = [fleet_of(tmp_path, "small"), fleet_of(tmp_path, "big")]
    live = FakeLive({"small": LiveStatusResult("partly running", 1, 4), "big": LiveStatusResult("running", 15, 15)})
    body = text_of(get(make_app(tmp_path, fleets, live), "/"))
    small, big = row_html(body, fleets[0]), row_html(body, fleets[1])
    squares = re.compile(r'<span class="bot(?: bot-on)?"></span>')
    assert big.count('<span class="bot bot-on">') == 12 and len(squares.findall(big)) == 12
    assert '<span class="bot-more">+3</span>' in big and "15/15" in big
    assert small.count('<span class="bot bot-on">') == 1 and len(squares.findall(small)) == 4
    assert "bot-more" not in small


def test_empty_dashboard_names_the_start_folder(tmp_path):
    app = make_app(tmp_path, [])
    page = visible(text_of(get(app, "/")))
    assert f"No fleets found in {tmp_path / 'start'}" in page
    assert f"0 fleets in {tmp_path / 'start'}" in page and "ask Kiro to migrate a fleet" in page


def test_unreadable_start_folder_is_reported_not_crashed(tmp_path):
    app = make_app(tmp_path, [])
    app.scanner.scan = lambda: (_ for _ in ()).throw(FleetScanError("start folder is not a readable folder: X"))
    response = get(app, "/")
    assert response.status == 200 and "not a readable folder" in text_of(response)


def test_label_notes_are_shown(tmp_path, labels):
    fleets = [fleet_of(tmp_path, "a"), fleet_of(tmp_path, "b")]
    labels["a"] = RosLabel("ROS 1", "state unreadable", None, True)
    labels["b"] = RosLabel("ROS 1", "history unreadable", "x", True)
    body = text_of(get(make_app(tmp_path, fleets), "/"))
    assert visible(row_html(body, fleets[0])).endswith("ROS 1 State unreadable Unknown 0/0 robots running")
    assert visible(row_html(body, fleets[1])).endswith("ROS 1 History unreadable Unknown 0/0 robots running")


def test_dynamic_values_are_escaped(tmp_path):
    fleet = DiscoveredFleet("000000000009", "<b>x</b>&", tmp_path / "plain")
    app = make_app(tmp_path, [fleet])
    for path in ("/", f"/fleet/{fleet.fleet_id}"):
        body = text_of(get(app, path))
        assert "<b>x</b>" not in body and "&lt;b&gt;x&lt;/b&gt;&amp;" in body


def test_each_request_rescans(tmp_path):
    app = make_app(tmp_path, [fleet_of(tmp_path, "a")])
    get(app, "/")
    get(app, "/")
    assert app.scanner.scans == 2


def test_normal_pages_carry_security_headers(tmp_path):
    fleet = fleet_of(tmp_path, "a")
    app = make_app(tmp_path, [fleet])
    for path in ("/", f"/fleet/{fleet.fleet_id}", "/nowhere"):
        headers = get(app, path).headers
        assert headers["Content-Security-Policy"] == "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-src 'self'"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Content-Type"] == "text/html; charset=utf-8"


def test_fleet_page_fields_and_sections(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    live = FakeLive({"alpha": LiveStatusResult("partly running", 1, 2)})
    git = FakeGit({"report.html": FileInfo("ok", 10, "abcdef1234", "doctor-ros/migration")})
    body = text_of(get(make_app(tmp_path, [fleet], live, git), f"/fleet/{fleet.fleet_id}"))
    page = visible(body)
    for expected in ("Fleets / alpha", str(fleet.path), "Branch doctor-ros/migration", "Commit abcdef1",
                     "1 of 2 running", "Report", "Patient chart", "Kiro credits", "Open-RMF",
                     "report.html from doctor-ros/migration at abcdef1", "Open in new tab"):
        assert expected in page
    assert "abcdef12" not in page
    assert 'href="/"' in body
    assert f'<iframe sandbox="" src="/fleet/{fleet.fleet_id}/file/report"' in body
    assert f'<iframe sandbox="" src="/fleet/{fleet.fleet_id}/file/chart"' in body
    assert f'href="/fleet/{fleet.fleet_id}/file/report" target="_blank" rel="noopener">Open in new tab' in body
    assert live.single_calls == [fleet.fleet_id]
    header = body[body.index('<header class="page-head">'):body.index('<section class="panel facts"')]
    assert "ROS 2" in header and "Partly running" in header and "<h1>alpha</h1>" in header


def test_fleet_page_facts_and_tabs(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    live = FakeLive({"alpha": LiveStatusResult("running", 3, 3)})
    body = text_of(get(make_app(tmp_path, [fleet], live), f"/fleet/{fleet.fleet_id}"))
    facts = visible(body[body.index('<section class="panel facts"'):body.index('<div class="tabs">')])
    assert facts == "Robots 3 of 3 running Migration doctor-ros/migration abc1234 Kiro credits 0.00 credits"
    radios = re.findall(r'<input class="tab-radio" type="radio" name="tab" id="(tab-\w+)"( checked)?>', body)
    assert [name for name, _ in radios] == ["tab-report", "tab-chart", "tab-credits", "tab-rmf"]
    assert [bool(checked) for _, checked in radios] == [True, False, False, False]
    labels_found = re.findall(r'<label for="(tab-\w+)">([^<]*)</label>', body)
    assert labels_found == [("tab-report", "Report"), ("tab-chart", "Patient chart"),
                            ("tab-credits", "Kiro credits"), ("tab-rmf", "Open-RMF")]
    for name in ("report", "chart", "credits", "rmf"):
        assert f'id="panel-{name}"' in body


def test_fleet_without_migration_says_not_started(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    body = text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}"))
    assert "Migration Not started" in visible(body)


def test_sidebar_lists_fleet_names_and_marks_the_current_one(tmp_path):
    fleets = [fleet_of(tmp_path, "alpha"), fleet_of(tmp_path, "beta")]
    app = make_app(tmp_path, fleets)
    on_dashboard = text_of(get(app, "/"))
    assert '<a class="nav-item" href="/" aria-current="page">Fleets</a>' in on_dashboard
    assert on_dashboard.count('<a class="nav-fleet"') == 2
    assert "aria-current" not in on_dashboard[on_dashboard.index('<ul class="nav-fleets">'):on_dashboard.index("</aside>")]
    on_fleet = text_of(get(app, f"/fleet/{fleets[1].fleet_id}"))
    nav = on_fleet[on_fleet.index('<ul class="nav-fleets">'):on_fleet.index("</aside>")]
    assert re.findall(r'<a class="nav-fleet" href="/fleet/(\w+)"[^>]*?( aria-current="page")?>', nav) == [
        (fleets[0].fleet_id, ""), (fleets[1].fleet_id, ' aria-current="page"')]
    assert '<a class="nav-item" href="/">Fleets</a>' in on_fleet
    side = visible(on_fleet[on_fleet.index("<aside"):on_fleet.index("</aside>")])
    assert side.endswith(f"Doctor ROS {__version__} {tmp_path / 'start'}")


def test_sidebar_survives_a_failing_scan(tmp_path):
    app = make_app(tmp_path, [fleet_of(tmp_path, "alpha")])
    app.scanner.scan = lambda: (_ for _ in ()).throw(FleetScanError("gone"))
    response = app.pages.render_not_found(app)
    assert response.status == 404 and "<aside" in text_of(response)


def test_unknown_fleet_gives_404_page_with_logo_and_back_link(tmp_path):
    response = get(make_app(tmp_path, [fleet_of(tmp_path, "a")]), "/fleet/nope")
    body = text_of(response)
    assert response.status == 404
    assert "<svg" in body and 'href="/"' in body


@pytest.mark.parametrize("failure", ["missing", "garbage", "script"])
def test_logo_fallback_still_returns_200(tmp_path, monkeypatch, failure):
    def broken():
        if failure == "missing":
            raise FileNotFoundError("logo")
        return "not an svg" if failure == "garbage" else "<svg><script>x</script></svg>"

    monkeypatch.setattr(pages_module, "read_logo_svg", broken)
    fleet = fleet_of(tmp_path, "a")
    app = make_app(tmp_path, [fleet])
    for path in ("/", f"/fleet/{fleet.fleet_id}"):
        response = get(app, path)
        body = text_of(response)
        assert response.status == 200 and "Doctor ROS" in body and "<svg" not in body
    assert get(app, "/missing").status == 404


def test_hostile_report_is_only_reachable_through_the_sandboxed_file_route(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    git = FakeGit(texts={"report.html": HOSTILE})
    app = make_app(tmp_path, [fleet], git=git)
    for path in ("/", f"/fleet/{fleet.fleet_id}"):
        assert "<script" not in text_of(get(app, path)).lower()
    raw = get(app, f"/fleet/{fleet.fleet_id}/file/report")
    assert raw.status == 200
    assert raw.body.decode("utf-8") == HOSTILE
    assert raw.headers["Content-Type"] == "text/html; charset=utf-8"
    assert raw.headers["Content-Security-Policy"] == "sandbox"
    assert raw.headers["X-Content-Type-Options"] == "nosniff"


def test_file_route_serves_the_chart_and_rejects_other_names(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    git = FakeGit(texts={"patient-chart.html": "<p>chart</p>"})
    app = make_app(tmp_path, [fleet], git=git)
    assert get(app, f"/fleet/{fleet.fleet_id}/file/chart").body == b"<p>chart</p>"
    assert ("read", "patient-chart.html") in git.calls
    for which in ("other", "report.html", ".."):
        assert get(app, f"/fleet/{fleet.fleet_id}/file/{which}").status == 404
    assert get(app, "/fleet/nope/file/report").status == 404


@pytest.mark.parametrize("status", ["not_found", "too_large", "timed_out", "branch_unreadable"])
def test_file_route_is_404_when_the_file_is_not_ok(tmp_path, labels, status):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    git = FakeGit({"report.html": FileInfo(status, None, "abc1234", "b", "x")})
    response = get(make_app(tmp_path, [fleet], git=git), f"/fleet/{fleet.fleet_id}/file/report")
    assert response.status == 404 and response.headers["Content-Type"].startswith("text/plain")


def test_file_route_without_state_is_404_and_reads_nothing(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    git = FakeGit()
    assert get(make_app(tmp_path, [fleet], git=git), f"/fleet/{fleet.fleet_id}/file/report").status == 404
    assert git.calls == []


def test_file_state_texts(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    git = FakeGit({
        "report.html": FileInfo("too_large", 9_000_000, "abc1234", "b", "big"),
        "patient-chart.html": FileInfo("not_found", None, "abc1234", "b", "file not found on branch"),
    })
    page = visible(text_of(get(make_app(tmp_path, [fleet], git=git), f"/fleet/{fleet.fleet_id}")))
    assert "File too large to show" in page and "report.html is larger than 5 MiB" in page
    assert "Not generated yet" in page and "patient-chart.html is not committed on b" in page
    assert page.count("Open in new tab") == 0 and "Kiro credits" in page
    git = FakeGit({
        "report.html": FileInfo("timed_out", None, None, "b", "git timed out"),
        "patient-chart.html": FileInfo("branch_unreadable", None, None, "b", "fatal: bad ref <x>"),
    })
    body = text_of(get(make_app(tmp_path, [fleet], git=git), f"/fleet/{fleet.fleet_id}"))
    assert "Git read timed out" in body and "Git error: fatal: bad ref &lt;x&gt;" in body
    assert "<iframe" not in body and "bad ref <x>" not in body
    assert body.count('class="dot dot-warn"') == 1 and body.count('class="dot dot-error"') == 1


def test_git_error_without_a_branch_is_a_notice_in_both_viewers(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = RosLabel("ROS 1", "state unreadable", None, True)
    git = FakeGit()
    response = get(make_app(tmp_path, [fleet], git=git), f"/fleet/{fleet.fleet_id}")
    body = text_of(response)
    assert response.status == 200 and git.calls == []
    assert visible(body).count("Git error: state unreadable") == 2
    assert "<iframe" not in body and "Kiro credits" in visible(body)


def test_no_state_means_an_empty_state_and_no_git_read(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    git = FakeGit()
    page = visible(text_of(get(make_app(tmp_path, [fleet], git=git), f"/fleet/{fleet.fleet_id}")))
    assert page.count("No migration yet") == 2
    assert page.count(
        "Ask Kiro to migrate this fleet with the Doctor ROS power. "
        "The report and patient chart show up here after the first stage commit."
    ) == 2
    assert git.calls == [] and "Kiro credits" in page and "0.00 credits" in page


def credits_store(tmp_path, fleet):
    return CreditsStore(tmp_path / "credits" / f"{fleet.fleet_id}.yaml")


def test_credits_are_listed_newest_first_with_total_and_path(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    store = credits_store(tmp_path, fleet)
    store.write([
        CreditEntry("2024-01-01", "analyze", Decimal("12.50"), "first"),
        CreditEntry("2024-03-01", "verify", Decimal("1.25"), "<b>last</b>"),
        CreditEntry("2024-02-01", "build", Decimal("3.00")),
    ])
    body = text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}"))
    page = visible(body)
    assert '<span class="total-num">16.75</span><span class="total-unit">credits</span>' in body
    assert str(store.path) in page
    assert ("Credits come from credits.yaml. Add one entry per stage with date, stage, credits and note."
            in page)
    assert body.index("2024-03-01") < body.index("2024-02-01") < body.index("2024-01-01")
    assert '<td class="num">12.50</td>' in body and "Date Stage Credits Note" in page
    assert "&lt;b&gt;last&lt;/b&gt;" in body and "<b>last</b>" not in body


def test_missing_credits_file_is_created_by_viewing_the_fleet_page(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    store = credits_store(tmp_path, fleet)
    assert not store.path.exists()
    page = visible(text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")))
    assert store.path.is_file() and "0.00 credits" in page and "No entries yet." in page
    get(make_app(tmp_path, [fleet]), "/")
    assert credits_store(tmp_path, fleet_of(tmp_path, "other")).path.exists() is False


def test_invalid_entries_are_marked_with_their_position(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    store = credits_store(tmp_path, fleet)
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        'entries:\n  - {date: "2024-01-01", stage: a, credits: 2.5}\n  - {date: nope, stage: b, credits: 1}\n',
        encoding="utf-8",
    )
    page = visible(text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")))
    assert "Invalid entry at position 2" in page and "2.50 credits" in page


def test_credits_parse_error_names_the_path(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    store = credits_store(tmp_path, fleet)
    store.path.parent.mkdir(parents=True)
    store.path.write_text("entries: [\n", encoding="utf-8")
    page = visible(text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")))
    assert f"Cannot parse credits file {store.path}" in page and "0.00 credits" in page


def test_credits_write_error_names_the_path(tmp_path, monkeypatch):
    fleet = fleet_of(tmp_path, "alpha")
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a folder", encoding="utf-8")
    target = blocker / "credits.yaml"
    monkeypatch.setattr(pages_module, "credits_path_for", lambda path, fid: target)
    response = get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")
    page = visible(text_of(response))
    assert response.status == 200
    assert f"Cannot write credits file {target}" in page and "0.00 credits" in page


@pytest.mark.parametrize("label, has_hint", [(RosLabel("ROS 1", None, None, False), True), (migrated(), False)])
def test_phase_one_open_rmf_texts(tmp_path, labels, label, has_hint):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = label
    page = visible(text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")))
    assert "Live Open-RMF map, goals and robot edits are coming next." in page
    assert ("Migrate this fleet to ROS 2 Jazzy first." in page) is has_hint


def test_dashboard_and_fleet_page_agree(tmp_path, labels):
    fleets = [fleet_of(tmp_path, "a"), fleet_of(tmp_path, "b")]
    labels["a"] = RosLabel("ROS 1", "state unreadable", None, True)
    labels["b"] = migrated()
    live = FakeLive({"a": LiveStatusResult("partly running", 1, 3), "b": LiveStatusResult("running", 2, 2)})
    app = make_app(tmp_path, fleets, live)
    dashboard = text_of(get(app, "/"))
    row_count = re.compile(r'<span class="bot-count">(\d+)/(\d+)')
    page_count = re.compile(r"(\d+) of (\d+) running")
    for fleet in fleets:
        fleet_page = text_of(get(app, f"/fleet/{fleet.fleet_id}"))
        assert shown_facts(row_html(dashboard, fleet), row_count) == shown_facts(fleet_page, page_count)


def test_live_status_failure_shows_unknown_and_the_rest_renders(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    app = make_app(tmp_path, [fleet], FakeLive(fail=True))
    for path in ("/", f"/fleet/{fleet.fleet_id}"):
        response = get(app, path)
        body = text_of(response)
        assert response.status == 200
        assert 'class="status status-unknown"' in body and ("0/0" in body or "0 of 0 running" in body)
        assert '<span class="pill pill-2">ROS 2</span>' in body


def test_slow_live_status_keeps_the_dashboard_within_bounds(tmp_path):
    fleets = [fleet_of(tmp_path, f"f{index}") for index in range(3)]
    app = make_app(tmp_path, fleets, FakeLive(delay=3.0), deadline=0.3)
    start = time.monotonic()
    response = get(app, "/")
    assert time.monotonic() - start < 2.0
    assert response.status == 200 and text_of(response).count('class="status status-unknown"') == 3
    single = fleet_of(tmp_path, "single")
    start = time.monotonic()
    body = text_of(get(make_app(tmp_path, [single], FakeLive(delay=3.0), deadline=0.3), f"/fleet/{single.fleet_id}"))
    assert time.monotonic() - start < 2.0 and 'class="status status-unknown"' in body


def test_dashboard_queries_fleets_in_parallel(tmp_path):
    fleets = [fleet_of(tmp_path, f"f{index}") for index in range(4)]
    start = time.monotonic()
    assert get(make_app(tmp_path, fleets, FakeLive(delay=0.4)), "/").status == 200
    assert time.monotonic() - start < 1.5


def test_pages_use_only_credit_wording(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    app = make_app(tmp_path, [fleet])
    for path in ("/", f"/fleet/{fleet.fleet_id}", "/nowhere", "/web/app.css", "/web/base.html"):
        body = text_of(get(app, path)).lower()
        assert "token" not in body and "model" not in body
    for name in ("app.css", "base.html", "dashboard.html", "fleet.html"):
        text = (CSS.parent / name).read_text(encoding="utf-8").lower()
        assert "token" not in text and "model" not in text


def _luminance(colour):
    channels = []
    for index in (1, 3, 5):
        value = int(colour[index:index + 2], 16) / 255
        channels.append(value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(first, second):
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_palette_pairs_meet_wcag_aa():
    backgrounds = [INK, PALETTE["page"], PALETTE["panel"]]
    for background in backgrounds:
        for name in TEXT_COLOURS:
            assert _contrast(PALETTE[name], background) >= 4.5, (name, background)


def test_dashboard_palette_pairs_meet_wcag_aa():
    for background in DASHBOARD_SURFACES.values():
        for name, colour in DASHBOARD_TEXT.items():
            if background == DASHBOARD_SURFACES["doom"] and name not in ("text", "text-2", "mint"):
                continue
            assert _contrast(colour, background) >= 4.5, (name, background)
    assert _contrast(DASHBOARD_TEXT["mint"], DASHBOARD_SURFACES["doom"]) >= 4.5


def test_stylesheet_uses_only_palette_colours():
    css = CSS.read_text(encoding="utf-8")
    allowed = {value.upper() for value in PALETTE.values()} | {INK}
    allowed |= {value.upper() for value in (*DASHBOARD_SURFACES.values(), *DASHBOARD_TEXT.values())}
    used = {colour.upper() for colour in re.findall(r"#[0-9A-Fa-f]{6}\b", css)}
    assert used and used <= allowed
    text_colours = {value.upper() for name, value in PALETTE.items() if name in TEXT_COLOURS}
    text_colours |= {value.upper() for value in DASHBOARD_TEXT.values()}
    for rule_colour in re.findall(r"(?<![-\w])color:(#[0-9A-Fa-f]{6})", css):
        assert rule_colour.upper() in text_colours
    # every colour lives in :root as a variable, and the brand and surface values match the design
    root = re.search(r":root\{(.*?)\}", css, re.S).group(1)
    variables = dict(re.findall(r"--([\w-]+):(#[0-9A-Fa-f]{6})", root))
    expected = {"ink": "#0B0F0D", "doom": "#123524", "mint": "#4CC38A", "pale": "#EDF2EF", "bg": "#0B0F0D",
                "panel": "#111814", "raised": "#16201B", "text": "#EDF2EF", "text-2": "#A9BAB1",
                "text-3": "#7E9187", "amber": "#F2C46D", "red": "#F08A80"}
    assert {name: variables.get(name, "").upper() for name in expected} == {k: v.upper() for k, v in expected.items()}
    assert not re.search(r"#[0-9A-Fa-f]{6}\b", css.replace(root, ""))
    assert "rgba(237,242,239,.08)" in root and "rgba(237,242,239,.14)" in root


def test_column_template_is_defined_on_the_panel_that_holds_header_and_rows(tmp_path):
    css = CSS.read_text(encoding="utf-8")
    assert re.search(r"\.fleet-panel\{--cols:[^}]+\}", css) and ".fleet-list{--cols" not in css
    fleet = fleet_of(tmp_path, "alpha")
    body = text_of(get(make_app(tmp_path, [fleet]), "/"))
    panel = body[body.index('<section class="panel fleet-panel"'):]
    assert panel.index('class="list-head"') < panel.index('class="fleet-list"') < panel.index("</section>")


def test_wordmark_stays_on_one_line_and_credit_dates_are_not_monospace():
    css = CSS.read_text(encoding="utf-8")
    assert re.search(r"\.brand\{[^}]*white-space:nowrap", css)
    assert re.search(r"\.data \.date\{[^}]*font-family:var\(--sans\)", css)


def test_status_words_are_sentence_case_but_data_values_stay(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    live = FakeLive({"alpha": LiveStatusResult("partly running", 1, 2)})
    body = text_of(get(make_app(tmp_path, [fleet], live), "/"))
    assert "</span>Partly running</span>" in body and 'status-partly' in body and "partly running</span>" not in body


def test_stylesheet_has_focus_ring_system_fonts_and_reduced_motion():
    css = CSS.read_text(encoding="utf-8")
    assert "outline:2px solid var(--mint)" in css and "outline-offset:2px" in css
    assert "@media (prefers-reduced-motion:reduce)" in css and "animation:none" in css
    assert '"Segoe UI Variable Text","Segoe UI",-apple-system,system-ui,sans-serif' in css
    assert "text-transform" not in css and "gradient" not in css


def test_assets_are_served_with_their_content_types(tmp_path):
    app = make_app(tmp_path, [])
    css = get(app, "/web/app.css")
    assert css.status == 200 and css.headers["Content-Type"] == "text/css; charset=utf-8"
    assert get(app, "/web/missing.css").status == 404
