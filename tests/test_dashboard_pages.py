from __future__ import annotations

import html
import re
import time
from decimal import Decimal
from pathlib import Path

import pytest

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
    page = visible(text_of(response))
    for expected in ("ROS label: ROS 1", "ROS label: ROS 2", "Live status: running", "Live status: stopped",
                     "Live status: partly running", "Live status: unknown", "2 of 2 robots running",
                     "0 of 3 robots running", "1 of 4 robots running", "0 of 0 robots running"):
        assert expected in page
    for fleet in fleets:
        assert f'href="/fleet/{fleet.fleet_id}"' in text_of(response)
        assert str(fleet.path) in page


def test_empty_dashboard_names_the_start_folder(tmp_path):
    app = make_app(tmp_path, [])
    assert f"No fleets found in {tmp_path / 'start'}" in visible(text_of(get(app, "/")))


def test_unreadable_start_folder_is_reported_not_crashed(tmp_path):
    app = make_app(tmp_path, [])
    app.scanner.scan = lambda: (_ for _ in ()).throw(FleetScanError("start folder is not a readable folder: X"))
    response = get(app, "/")
    assert response.status == 200 and "not a readable folder" in text_of(response)


def test_label_notes_are_shown(tmp_path, labels):
    fleets = [fleet_of(tmp_path, "a"), fleet_of(tmp_path, "b")]
    labels["a"] = RosLabel("ROS 1", "state unreadable", None, True)
    labels["b"] = RosLabel("ROS 1", "history unreadable", "x", True)
    page = visible(text_of(get(make_app(tmp_path, fleets), "/")))
    assert "ROS 1 (state unreadable)" in page and "ROS 1 (history unreadable)" in page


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
    for expected in ("alpha", str(fleet.path), "ROS label: ROS 2", "Live status: partly running",
                     "1 of 2 robots running", "Report and patient chart", "Kiro credits", "Open-RMF view",
                     "Branch: doctor-ros/migration, commit abcdef1"):
        assert expected in page
    assert "abcdef12" not in page
    assert 'href="/"' in body
    assert f'<iframe sandbox="" src="/fleet/{fleet.fleet_id}/file/report"' in body
    assert f'<iframe sandbox="" src="/fleet/{fleet.fleet_id}/file/chart"' in body
    assert live.single_calls == [fleet.fleet_id]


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
    assert "file too large to show" in page and "not generated yet" in page
    assert "Kiro credits" in page
    git = FakeGit({
        "report.html": FileInfo("timed_out", None, None, "b", "git timed out"),
        "patient-chart.html": FileInfo("branch_unreadable", None, None, "b", "fatal: bad ref <x>"),
    })
    body = text_of(get(make_app(tmp_path, [fleet], git=git), f"/fleet/{fleet.fleet_id}"))
    assert "Git read timed out" in body and "Git error: fatal: bad ref &lt;x&gt;" in body
    assert "<iframe" not in body


def test_no_state_means_no_migration_recorded_and_no_git_read(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    git = FakeGit()
    page = visible(text_of(get(make_app(tmp_path, [fleet], git=git), f"/fleet/{fleet.fleet_id}")))
    assert page.count("no migration recorded") == 2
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
    assert "Total: 16.75 credits" in page and str(store.path) in page
    assert body.index("2024-03-01") < body.index("2024-02-01") < body.index("2024-01-01")
    assert "12.50 credits" in page and "&lt;b&gt;last&lt;/b&gt;" in body and "<b>last</b>" not in body


def test_missing_credits_file_is_created_by_viewing_the_fleet_page(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    store = credits_store(tmp_path, fleet)
    assert not store.path.exists()
    page = visible(text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")))
    assert store.path.is_file() and "Total: 0.00 credits" in page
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
    assert "invalid entry at position 2" in page and "Total: 2.50 credits" in page


def test_credits_parse_error_names_the_path(tmp_path):
    fleet = fleet_of(tmp_path, "alpha")
    store = credits_store(tmp_path, fleet)
    store.path.parent.mkdir(parents=True)
    store.path.write_text("entries: [\n", encoding="utf-8")
    page = visible(text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")))
    assert f"Cannot parse credits file {store.path}" in page and "Total: 0.00 credits" in page


def test_credits_write_error_names_the_path(tmp_path, monkeypatch):
    fleet = fleet_of(tmp_path, "alpha")
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a folder", encoding="utf-8")
    target = blocker / "credits.yaml"
    monkeypatch.setattr(pages_module, "credits_path_for", lambda path, fid: target)
    response = get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")
    page = visible(text_of(response))
    assert response.status == 200
    assert f"cannot write credits file {target}" in page and "Total: 0.00 credits" in page


@pytest.mark.parametrize("label, has_hint", [(RosLabel("ROS 1", None, None, False), True), (migrated(), False)])
def test_phase_one_open_rmf_texts(tmp_path, labels, label, has_hint):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = label
    page = visible(text_of(get(make_app(tmp_path, [fleet]), f"/fleet/{fleet.fleet_id}")))
    assert "Open-RMF view: coming in phase 2" in page
    assert ("Migrate this fleet to ROS 2 to use the Open-RMF view" in page) is has_hint


def test_dashboard_and_fleet_page_agree(tmp_path, labels):
    fleets = [fleet_of(tmp_path, "a"), fleet_of(tmp_path, "b")]
    labels["a"] = RosLabel("ROS 1", "state unreadable", None, True)
    labels["b"] = migrated()
    live = FakeLive({"a": LiveStatusResult("partly running", 1, 3), "b": LiveStatusResult("running", 2, 2)})
    app = make_app(tmp_path, fleets, live)
    dashboard = visible(text_of(get(app, "/")))
    for fleet in fleets:
        fleet_page = visible(text_of(get(app, f"/fleet/{fleet.fleet_id}")))
        row = dashboard[dashboard.index(f"{fleet.name} Folder"):]
        for field in ("Folder", "ROS label", "Live status", "Robots"):
            row_value = re.search(rf"{field}: (.*?)(?= (?:Folder|ROS label|Live status|Robots|[a-z]+ Folder):|$)", row)
            assert row_value and f"{field}: {row_value.group(1)}" in fleet_page


def test_live_status_failure_shows_unknown_and_the_rest_renders(tmp_path, labels):
    fleet = fleet_of(tmp_path, "alpha")
    labels["alpha"] = migrated()
    app = make_app(tmp_path, [fleet], FakeLive(fail=True))
    for path in ("/", f"/fleet/{fleet.fleet_id}"):
        response = get(app, path)
        page = visible(text_of(response))
        assert response.status == 200
        assert "Live status: unknown" in page and "0 of 0 robots running" in page and "ROS label: ROS 2" in page


def test_slow_live_status_keeps_the_dashboard_within_bounds(tmp_path):
    fleets = [fleet_of(tmp_path, f"f{index}") for index in range(3)]
    app = make_app(tmp_path, fleets, FakeLive(delay=3.0), deadline=0.3)
    start = time.monotonic()
    response = get(app, "/")
    assert time.monotonic() - start < 2.0
    page = visible(text_of(response))
    assert response.status == 200 and page.count("Live status: unknown") == 3
    single = fleet_of(tmp_path, "single")
    start = time.monotonic()
    page = visible(text_of(get(make_app(tmp_path, [single], FakeLive(delay=3.0), deadline=0.3), f"/fleet/{single.fleet_id}")))
    assert time.monotonic() - start < 2.0 and "Live status: unknown" in page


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


def test_stylesheet_uses_only_palette_colours():
    allowed = {value.upper() for value in PALETTE.values()} | {INK}
    used = {colour.upper() for colour in re.findall(r"#[0-9A-Fa-f]{6}\b", CSS.read_text(encoding="utf-8"))}
    assert used and used <= allowed
    text_colours = {value.upper() for name, value in PALETTE.items() if name in TEXT_COLOURS}
    for rule_colour in re.findall(r"(?<![-\w])color:(#[0-9A-Fa-f]{6})", CSS.read_text(encoding="utf-8")):
        assert rule_colour.upper() in text_colours


def test_assets_are_served_with_their_content_types(tmp_path):
    app = make_app(tmp_path, [])
    css = get(app, "/web/app.css")
    assert css.status == 200 and css.headers["Content-Type"] == "text/css; charset=utf-8"
    assert get(app, "/web/missing.css").status == 404
