"""collect_chart: robot verdicts and section isolation (Feature 10-patient-chart; Requirements 6.1-6.6, 7.2)."""

from __future__ import annotations

import json
from pathlib import Path

from hypothesis import given, settings, strategies as st

from doctor_ros.chart.collect import collect_chart
from doctor_ros.chart.model import ChartInputs
from doctor_ros.report.collect import BUILD_PATH, VERIFICATION_PATH
from fakes.chart import artifact_texts as _texts, changes_payload as _changes

_VERDICTS = ("PASS", "PARTIAL", "FAIL", "UNRESOLVED")


def _verification(rows, overall="PASS", as_list=False):
    robots = list(rows.values()) if as_list else rows
    return json.dumps({"overall": overall, "robots": robots})


def _row(robot_id, overall="PASS"):
    return {"robot_id": robot_id, "overall": overall}


def _fleet(**extra):
    texts = _texts({"a": "alpha", "b": "beta"}, changes=_changes(), robots={"r2": ["b/x.py"], "r1": ["a/x.py"], "r3": ["zzz/x.py"]})
    texts.update(extra)
    return texts


def test_robots_sorted_union_with_not_run_and_not_known():
    texts = _fleet(**{VERIFICATION_PATH: _verification({"r1": _row("r1", "FAIL"), "r9": _row("r9")})})
    result = collect_chart(texts)
    assert [(r.robot_id, r.verdict, r.packages) for r in result.robots] == [
        ("r1", "FAIL", ("alpha",)),
        ("r2", "not_run", ("beta",)),
        ("r3", "not_run", None),
        ("r9", "PASS", None),
    ]
    assert result.verification_state == "ok"
    assert all(p.unit_tests == "not_run" for p in result.packages)


def test_verification_as_list_is_accepted():
    texts = _fleet(**{VERIFICATION_PATH: _verification({"r1": _row("r1", "PARTIAL")}, as_list=True)})
    assert {r.robot_id: r.verdict for r in collect_chart(texts).robots}["r1"] == "PARTIAL"


def test_malformed_single_robot_row_is_isolated():
    rows = {"r1": _row("r1", "PASS"), "r2": {"robot_id": "r2", "overall": "BOGUS"}, "r3": "junk"}
    result = collect_chart(_fleet(**{VERIFICATION_PATH: _verification(rows)}))
    assert {r.robot_id: r.verdict for r in result.robots} == {"r1": "PASS", "r2": "unreadable", "r3": "unreadable"}
    assert result.verification_state == "ok"


def test_verification_missing_every_robot_not_run():
    result = collect_chart(_fleet())
    assert result.verification_state == "not_run"
    assert {r.verdict for r in result.robots} == {"not_run"}


def test_verification_unreadable_every_robot_unreadable():
    for bad in ("\x00", "not json", json.dumps({"overall": "PASS"}), json.dumps({"overall": "X", "robots": {}})):
        result = collect_chart(_fleet(**{VERIFICATION_PATH: bad}))
        assert result.verification_state == "unreadable"
        assert result.robots and {r.verdict for r in result.robots} == {"unreadable"}


def test_garbled_artifact_leaves_other_sections_intact():
    baseline = collect_chart(_fleet(**{VERIFICATION_PATH: _verification({"r1": _row("r1")})}))
    garbled = collect_chart(_fleet(**{VERIFICATION_PATH: _verification({"r1": _row("r1")}), BUILD_PATH: "\x00"}))
    assert garbled.build.state == "unreadable"
    assert {p.build.state for p in garbled.packages} == {"unreadable"}
    assert garbled.robots == baseline.robots
    assert garbled.header.fleet_folder == baseline.header.fleet_folder
    assert [p.name for p in garbled.packages] == [p.name for p in baseline.packages]

    garbled_v = collect_chart(_fleet(**{VERIFICATION_PATH: "{"}))
    assert garbled_v.build == baseline.build and garbled_v.packages == baseline.packages


def test_collect_chart_is_pure_and_chart_does_not_import_build_service():
    texts = _fleet()
    assert collect_chart(texts) == collect_chart(dict(texts))
    for path in Path("src/doctor_ros/chart").glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "services.build" not in source and "write_bytes" not in source and "open(" not in source, path


@settings(max_examples=100, deadline=None)
@given(
    rows=st.dictionaries(st.sampled_from(["r1", "r2", "r3", "r4"]), st.sampled_from(_VERDICTS)),
    mode=st.sampled_from(["ok", "missing", "unreadable"]),
)
def test_property_13_verdict_rows_complete_unit_tests_not_run(rows, mode):
    """Feature: 10-patient-chart, Property 13: verdict rows are complete and unit tests are not run.

    **Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**
    """
    texts = _fleet()
    if mode == "ok":
        texts[VERIFICATION_PATH] = _verification({k: _row(k, v) for k, v in rows.items()})
    elif mode == "unreadable":
        texts[VERIFICATION_PATH] = "not json"
    result = collect_chart(texts)
    assert isinstance(result, ChartInputs)
    ids = [r.robot_id for r in result.robots]
    assert ids == sorted(set(ids))
    expected = {"r1", "r2", "r3"} | (set(rows) if mode == "ok" else set())
    assert set(ids) == expected
    for row in result.robots:
        if mode == "missing":
            assert row.verdict == "not_run"
        elif mode == "unreadable":
            assert row.verdict == "unreadable"
        else:
            assert row.verdict == rows.get(row.robot_id, "not_run")
    assert all(p.unit_tests == "not_run" for p in result.packages)
