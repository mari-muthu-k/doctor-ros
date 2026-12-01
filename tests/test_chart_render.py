"""Tests for the patient chart style and renderer (spec 10, task 3.1)."""

from __future__ import annotations

import re

from hypothesis import given, settings, strategies as st

from doctor_ros.chart import render_chart
from doctor_ros.chart.model import (
    BuildSection,
    ChartInputs,
    ConditionRow,
    Header,
    HeaderField,
    OverallCondition,
    PackageBuild,
    PackageChart,
    RobotRow,
    StageRow,
)
from doctor_ros.chart.packages import LAUNCH_LABEL
from doctor_ros.chart.style import BACKGROUNDS, PALETTE, STATE_LABELS, STYLE, TEXT_COLOURS
from doctor_ros.resources import read_logo_svg


def _channel(value: int) -> float:
    c = value / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _luminance(hex_colour: str) -> float:
    r, g, b = (int(hex_colour[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def _ratio(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _field(value: str = "x") -> HeaderField:
    return HeaderField("ok", value)


def _inputs(*, robots: int = 1, label: str = "in_progress", build_state: str = "not_run",
            condition: str = "not_found", verdict: str = "PASS", mode: str = "none") -> ChartInputs:
    header = Header(_field("fleet"), _field("migration/x"), _field("main"), _field("a" * 40),
                    OverallCondition(label, (StageRow("analyze", "ok", "success"),)),  # type: ignore[arg-type]
                    "analyze", "success")
    package = PackageChart(
        "pkg_a", PackageBuild(build_state), "pkg_a/package.xml",  # type: ignore[arg-type]
        tuple(f"r{i}" for i in range(robots)),
        (ConditionRow("launch", LAUNCH_LABEL, condition),))  # type: ignore[arg-type]
    rows = tuple(RobotRow(f"r{i}", verdict, ("pkg_a",)) for i in range(robots))  # type: ignore[arg-type]
    return ChartInputs(header, (package,), BuildSection("ok", mode, "passed"),  # type: ignore[arg-type]
                       rows, "ok", "ok", "ok")


def test_every_palette_pair_meets_wcag_aa() -> None:
    for text in TEXT_COLOURS:
        for background in BACKGROUNDS:
            assert _ratio(PALETTE[text], PALETTE[background]) >= 4.5, (text, background)


def test_palette_colours_are_in_style_and_match_the_mark() -> None:
    for colour in PALETTE.values():
        assert colour in STYLE
    assert PALETTE["page"] == "#123524" and PALETTE["accent"] == "#4CC38A"
    assert PALETTE["text"] == "#EDF2EF" and PALETTE["panel"] == "#1B4A33"


def test_logo_inline_and_fallback() -> None:
    logo = read_logo_svg()
    assert logo.strip() in render_chart(_inputs(), logo)
    for bad in (None, "", "<p>x</p>", '<svg><script>alert(1)</script></svg>'):
        html = render_chart(_inputs(), bad)
        assert "Doctor ROS</span>" in html and "<script" not in html


def test_document_is_self_contained_and_normalised() -> None:
    html = render_chart(_inputs(), read_logo_svg())
    assert html.endswith("\n") and not html.endswith("\n\n") and "\r" not in html
    for banned in ("<script", "<link", "@import", "url("):
        assert banned not in html
    assert set(re.findall(r'href="([^"]*)"', html)) <= {"#pkg-1"}
    assert "pkg-1" in html


def test_launch_label_literal_and_sections() -> None:
    html = render_chart(_inputs(), None)
    assert "XML launch (ROS 1) -&gt; ROS 2 launch (XML)" in html
    for marker in ('id="header"', 'id="overall"', 'id="diagnoses"', 'id="build"', 'id="tests"'):
        assert marker in html
    assert html.index('id="header"') < html.index('id="overall"') < html.index('id="diagnoses"') \
        < html.index('id="build"') < html.index('id="tests"')
    assert "not run" in html


def test_build_mode_sentences() -> None:
    assert "Results are per package" in render_chart(_inputs(mode="per_package"), None)
    assert "The result is overall and not per package" in render_chart(_inputs(mode="overall"), None)


def test_fleet_of_one_and_three_use_the_same_path() -> None:
    one = render_chart(_inputs(robots=1), None)
    three = render_chart(_inputs(robots=3), None)
    assert one.splitlines()[:8] == three.splitlines()[:8]
    for robot in ("r0", "r1", "r2"):
        assert f"<td>{robot}</td>" in three
    assert "<td>r1</td>" not in one


def test_unknown_robot_packages_and_hostile_text() -> None:
    inputs = _inputs()
    robots = (RobotRow("<b>r</b>", "UNRESOLVED", None),)
    html = render_chart(ChartInputs(inputs.header, inputs.packages, inputs.build, robots, "ok", "ok", "ok"), None)
    assert "not known" in html and "&lt;b&gt;r&lt;/b&gt;" in html and "<b>r</b>" not in html


def test_row_cap() -> None:
    inputs = _inputs()
    robots = tuple(RobotRow(f"r{i:04d}", "PASS", None) for i in range(250))
    html = render_chart(ChartInputs(inputs.header, inputs.packages, inputs.build, robots, "ok", "ok", "ok"), None)
    assert "50 more rows are not shown." in html and "r0249" not in html


_CHECKS = {
    "label": ["healthy", "critical", "in_progress"],
    "build_state": ["passed", "failed", "not_run", "unreadable"],
    "condition": ["found", "not_found", "not_diagnosed", "unreadable"],
    "verdict": ["PASS", "PARTIAL", "FAIL", "UNRESOLVED", "not_run", "unreadable"],
}


@settings(max_examples=100, deadline=None)
@given(label=st.sampled_from(_CHECKS["label"]), build_state=st.sampled_from(_CHECKS["build_state"]),
       condition=st.sampled_from(_CHECKS["condition"]), verdict=st.sampled_from(_CHECKS["verdict"]))
def test_property_5_every_state_has_a_text_label(label: str, build_state: str, condition: str,
                                                 verdict: str) -> None:
    """Feature: 10-patient-chart, Property 5

    **Validates: Requirements 2.4**
    """
    html = render_chart(_inputs(label=label, build_state=build_state, condition=condition,
                                verdict=verdict), None)
    for key in (label, build_state, condition, verdict):
        text, css = STATE_LABELS[key]
        assert f'<span class="state {css}">{text}</span>' in html


# --- Task 5.1: determinism, escaping and host independence (Properties 3, 4, 6) ----------------

import ast  # noqa: E402
import json  # noqa: E402
from html import escape as _html_escape  # noqa: E402
from html.parser import HTMLParser  # noqa: E402
from pathlib import Path  # noqa: E402

import yaml  # noqa: E402

from doctor_ros.chart.collect import STAGE_PATHS, collect_chart  # noqa: E402
from doctor_ros.report.collect import BUILD_PATH, STATE_PATH, VERIFICATION_PATH  # noqa: E402

_FRAGMENTS = (
    "<script>alert(1)</script>", '"', "'", "&", "&amp;", "javascript:alert(1)", "\n", "\r\n", "\r", "\x00",
    "\x1b[31m", "\x7f", "\x85", "</pre>", "<img src=x onerror=alert(1)>", "<style>", "http://evil.example/x",
    "\u2028", "`", "{{x}}", "-->", "<a href='javascript:x'>", "' onmouseover='x",
)
_SAFE = "abcxyz019_- "
_KNOWN_RULES = ("python.rospy.node", "cpp.include.roscpp", "metadata.ament_cmake", "launch.ros2_xml",
                "interfaces.rosidl", "build.dependency.cmake")
_VERDICTS = ("PASS", "PARTIAL", "FAIL", "UNRESOLVED")


def _hostile(extra=()):
    fragment = st.sampled_from(_FRAGMENTS + tuple(extra))
    return st.lists(st.one_of(fragment, st.text(alphabet=_SAFE, max_size=6)), min_size=1, max_size=4).map("".join)


@st.composite
def _artifact_case(draw, extra=()):
    """Hostile values in package names, robot ids, branches, rule IDs, paths, TODO and build text."""

    h = _hostile(extra)
    suffixes = draw(st.lists(h, min_size=1, max_size=3, unique=True))
    dirs = [f"src/d{s}" for s in suffixes]
    names = [draw(h) for _ in dirs]
    files = st.tuples(st.sampled_from(range(len(dirs))), h).map(lambda t: f"{dirs[t[0]]}/{t[1]}")
    rule = st.one_of(st.sampled_from(_KNOWN_RULES), h.map(lambda s: "x." + s), h.map(lambda s: "python." + s))
    rows = draw(st.lists(st.tuples(files, rule, st.sampled_from(("changed", "todo", "unchanged"))), max_size=6))
    todos = draw(st.lists(st.tuples(files, rule, h), max_size=5))
    robot_ids = draw(st.lists(h, min_size=0, max_size=3, unique=True))
    robots = {rid: draw(st.lists(files, max_size=3)) for rid in robot_ids}
    verdicts = {rid: draw(st.sampled_from(_VERDICTS)) for rid in draw(st.lists(st.one_of(
        st.sampled_from(robot_ids) if robot_ids else h, h), max_size=3, unique=True))}
    statuses = draw(st.lists(st.tuples(st.sampled_from(("Finished", "Failed", "Aborted")),
                                       st.sampled_from(range(len(dirs)))), max_size=4))
    return {
        "source_branch": draw(h), "migration_branch": draw(h), "prefix": draw(st.one_of(st.just(""), h)),
        "baseline": draw(st.text(alphabet="0123456789abcdef", min_size=40, max_size=40)),
        "dirs": dirs, "names": names, "rows": rows, "todos": todos, "robots": robots, "verdicts": verdicts,
        "statuses": statuses, "stderr": draw(h), "mount": draw(st.one_of(st.just(""), h)),
        "outcome": draw(st.sampled_from(("success", "failure", "incomplete"))),
        "overall": draw(st.sampled_from(_VERDICTS)), "verdict_list": draw(st.booleans()),
    }


def _artifacts(case):
    """Artifact texts as python objects (JSON) or strings, keyed by artifact path."""

    manifests = {}
    for directory, name in zip(case["dirs"], case["names"]):
        manifests[f"{directory}/package.xml"] = f"<package><name>{_html_escape(name, quote=False)}</name></package>"
    paths = set(manifests)
    for item in (*case["rows"], *case["todos"]):
        paths.add(item[0])
    for locations in case["robots"].values():
        paths.update(locations)
    line = lambda text: len(text) % 50 + 1  # noqa: E731
    changes = {
        "outcome": "success",
        "changes": [{"rule_id": r, "source_path": p, "output_path": p, "status": s, "reason": "why"}
                    for p, r, s in case["rows"]],
        "todos": [{"rule_id": r, "source_path": p, "reason": t, "robot_id": None} for p, r, t in case["todos"]],
        "applications": [{"rule_id": r, "source_path": p, "status": "todo", "reason": t,
                          "source_location": {"path": p, "line": line(t), "column": None}}
                         for p, r, t in case["todos"]],
    }
    stdout = "".join(f"{status} <<< {''.join(case['names'][i].split()) or 'x'} [1s]\n"
                     for status, i in case["statuses"])
    verification_robots = [{"robot_id": rid, "overall": v} for rid, v in case["verdicts"].items()]
    arts = {
        STATE_PATH: {"source_branch": case["source_branch"], "migration_branch": case["migration_branch"],
                     "baseline_commit": case["baseline"], "fleet_prefix": case["prefix"]},
        STAGE_PATHS["analyze"]: {
            "outcome": "success", "inventory": [{"path": p, "category": "source"} for p in sorted(paths)],
            "fleet_interface": {"robots": [{"robot_id": rid, "source_locations": [{"path": p} for p in locs]}
                                           for rid, locs in case["robots"].items()]}},
        STAGE_PATHS["migrate"]: changes,
        BUILD_PATH: {"outcome": case["outcome"], "workspace_mount": case["mount"],
                     "colcon": {"stdout": stdout, "stderr": case["stderr"]}},
        VERIFICATION_PATH: {"overall": case["overall"],
                            "robots": verification_robots if case["verdict_list"]
                            else {r["robot_id"]: r for r in verification_robots}},
        STAGE_PATHS["fleet_config"]: {"outcome": "success"},
        STAGE_PATHS["deploy"]: {"outcome": "incomplete"},
    }
    return arts, manifests


def _mix(value, rnd):
    if isinstance(value, dict):
        items = [(k, _mix(v, rnd)) for k, v in value.items()]
        rnd.shuffle(items)
        return dict(items)
    if isinstance(value, list):
        items = [_mix(v, rnd) for v in value]
        rnd.shuffle(items)
        return items
    return value


def _texts_of(case, rnd=None):
    arts, manifests = _artifacts(case)
    texts = dict(manifests)
    for path, obj in arts.items():
        obj = _mix(obj, rnd) if rnd is not None else obj
        texts[path] = yaml.safe_dump(obj, sort_keys=False) if path == STATE_PATH else json.dumps(obj)
    if rnd is not None:
        items = list(texts.items())
        rnd.shuffle(items)
        texts = dict(items)
    return texts


def _render(texts, redactions=(), logo=None):
    return render_chart(collect_chart(texts, stage="build", outcome="success", redactions=redactions), logo)


@settings(max_examples=100, deadline=None)
@given(case=_artifact_case(), rnd=st.randoms(use_true_random=False))
def test_property_3_deterministic_and_independent_of_input_order(case, rnd) -> None:
    """Feature: 10-patient-chart, Property 3: output is deterministic and independent of input order.

    **Validates: Requirements 1.6, 4.1, 6.1, 7.4, 7.6**
    """
    logo = read_logo_svg()
    plain = _render(_texts_of(case), logo=logo)
    assert plain == _render(_texts_of(case), logo=logo)
    assert plain == _render(_texts_of(case, rnd), logo=logo)
    assert "\r" not in plain and plain.endswith("\n")


_TAGS = {"html", "head", "meta", "title", "style", "body", "h1", "h2", "h3", "span", "nav", "a", "p",
         "table", "tr", "th", "td", "pre"}
_CLASSES = {css for _, css in STATE_LABELS.values()} | {"state", "logo", "logo-text"}
_ID = re.compile(r"^(header|overall|diagnoses|build|tests|pkg-\d+)$")


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str, str | None]] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, key, value) for key, value in attrs]


@settings(max_examples=100, deadline=None)
@given(case=_artifact_case())
def test_property_4_hostile_values_are_escaped_and_document_is_self_contained(case) -> None:
    """Feature: 10-patient-chart, Property 4: the document is self-contained and escapes hostile values.

    **Validates: Requirements 2.3, 7.3**
    """
    html = _render(_texts_of(case))
    parser = _Tags()
    parser.feed(html)
    parser.close()
    assert "script" not in parser.tags
    assert set(parser.tags) <= _TAGS
    for tag, key, value in parser.attrs:
        assert key in {"lang", "charset", "class", "id", "href"}, (tag, key, value)
        if key == "href":
            assert tag == "a" and re.fullmatch(r"#pkg-\d+", value or ""), value
        elif key == "class":
            assert set((value or "").split()) <= _CLASSES, value
        elif key == "id":
            assert _ID.match(value or ""), value
        else:
            assert value in {"en", "utf-8"}, value
    assert "url(" not in html and "@import" not in html
    assert not [c for c in html if ord(c) < 32 and c not in "\n\t"]


_ROOT_NAME = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=5, max_size=10)


@settings(max_examples=100, deadline=None)
@given(data=st.data())
def test_property_6_no_timestamp_and_no_host_path(data) -> None:
    """Feature: 10-patient-chart, Property 6: no timestamp and no host path in the output.

    **Validates: Requirements 7.5**
    """
    name = data.draw(_ROOT_NAME)
    roots = (f"/srv/{name}", f"C:\\Users\\{name}\\repo", f"/mnt/ws-{name}", f"/home/{name}x")
    case = data.draw(_artifact_case(extra=roots))
    case["mount"] = roots[2] + data.draw(st.sampled_from(("", "/sub")))
    html = _render(_texts_of(case), redactions=roots)
    for root in roots:
        assert root not in html, root
    assert not re.search(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", html)


def test_property_6_chart_modules_read_no_clock() -> None:
    """Feature: 10-patient-chart, Property 6: the chart modules import no clock.

    **Validates: Requirements 7.5**
    """
    root = Path(__file__).resolve().parents[1] / "src" / "doctor_ros"
    files = [*sorted((root / "chart").glob("*.py")), root / "services" / "chart.py"]
    assert len(files) >= 8
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & {"datetime", "time"}, path
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in {"datetime", "time"}, path
            elif isinstance(node, ast.Attribute):
                assert not (isinstance(node.value, ast.Name) and node.value.id in {"time", "datetime"}), path
                assert node.attr not in {"strftime", "utcnow", "now", "today"}, path


def test_duplicate_robot_names_give_the_same_verdict_in_either_order() -> None:
    from doctor_ros.chart.collect import build_robots

    def rows(order):
        items = [{"robot_id": "r", "overall": v} for v in order]
        text = json.dumps({"overall": "PARTIAL", "robots": items})
        return build_robots({VERIFICATION_PATH: text}, {"r": ("p",)}, ())[0]

    assert rows(("PASS", "PARTIAL")) == rows(("PARTIAL", "PASS"))
    assert rows(("PASS", "PARTIAL"))[0].verdict == "PARTIAL"
