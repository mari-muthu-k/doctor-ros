"""Build log parsing (Feature 10-patient-chart; Requirements 5.1-5.6)."""
from __future__ import annotations

import json
from pathlib import Path

from hypothesis import given, settings, strategies as st

from doctor_ros.chart.buildlog import MAX_ERROR_LINES, MAX_TEXT, parse_build
from doctor_ros.chart.model import PackageBuild, PackageChart

GOLDEN = Path(__file__).parent / "fixtures" / "build" / "colcon-one-failed.log"


def _build_json(stdout: str = "", stderr: str = "", outcome: str = "failure", diagnostics=()) -> str:
    return json.dumps({
        "outcome": outcome,
        "colcon": {"stdout": stdout, "stderr": stderr},
        "diagnostics": list(diagnostics),
    })


def test_golden_sample_per_package():
    text = GOLDEN.read_text(encoding="utf-8")
    result = parse_build(_build_json(stdout=text))
    assert result.section.mode == "per_package"
    assert result.for_package("hospital_msgs") == PackageBuild("passed", "package")
    nav = result.for_package("hospital_nav")
    assert nav.state == "failed" and nav.scope == "package"
    assert nav.error_text.startswith("CMake Error at CMakeLists.txt:12")
    assert "nav2_core-config.cmake" in nav.error_text and "---" not in nav.error_text
    assert result.for_package("hospital_mission").state == "not_run"  # Aborted
    assert result.for_package("unlisted").state == "not_run"


def test_apply_fills_packages():
    result = parse_build(_build_json(stdout=GOLDEN.read_text(encoding="utf-8")))
    packages = (PackageChart("hospital_nav", PackageBuild("not_run")),)
    assert result.apply(packages)[0].build.state == "failed"


def test_overall_mode_failure_uses_stderr_tail_then_diagnostic():
    stderr = "\n".join(f"line {i}" for i in range(30))
    result = parse_build(_build_json(stderr=stderr))
    build = result.for_package("any")
    assert (build.state, build.scope) == ("failed", "overall")
    assert build.error_text.splitlines() == [f"line {i}" for i in range(10, 30)]
    diag = parse_build(_build_json(diagnostics=[{"code": "x", "cause": "rosdep broke"}], outcome="failure"))
    assert diag.for_package("any").error_text == "rosdep broke"


def test_overall_outcomes():
    assert parse_build(_build_json(outcome="success")).for_package("p").state == "passed"
    assert parse_build(_build_json(outcome="incomplete")).for_package("p").state == "not_run"


def test_missing_and_unreadable():
    assert parse_build(None).for_package("p") == PackageBuild("not_run")
    assert parse_build(None).section.state == "not_run"
    for bad in ("{not json", "[]", json.dumps({"colcon": {}})):
        result = parse_build(bad)
        assert result.section.state == "unreadable"
        assert result.for_package("p").state == "unreadable"


def test_error_text_is_bounded():
    block = "\n".join(f"{i} " + "x" * 200 for i in range(100))
    out = f"--- stderr: p\n{block}\n---\nFailed <<< p [1s, exited with code 2]\n"
    text = parse_build(_build_json(stdout=out)).for_package("p").error_text
    assert len(text) <= MAX_TEXT and len(text.splitlines()) <= MAX_ERROR_LINES


_names = st.text(alphabet="abcdefghij_", min_size=1, max_size=6)


@settings(max_examples=100, deadline=None)
@given(
    results=st.dictionaries(_names, st.sampled_from(["Finished", "Failed"]), max_size=6),
    extra=st.lists(_names, max_size=4),
    outcome=st.sampled_from(["success", "failure", "incomplete"]),
)
def test_property_12_build_results_match_status_lines(results, extra, outcome):
    """Feature: 10-patient-chart, Property 12: build results match colcon status lines.

    **Validates: Requirements 5.1, 5.2, 5.3, 5.4**
    """
    lines = [f"Starting >>> {n}" for n in results]
    lines += [f"{word:<8} <<< {n} [1.0s]" for n, word in results.items()]
    parsed = parse_build(_build_json(stdout="\n".join(lines), outcome=outcome))
    if results:
        assert parsed.section.mode == "per_package"
        for name, word in results.items():
            expected = "passed" if word == "Finished" else "failed"
            assert parsed.for_package(name).state == expected
        for name in extra:
            if name not in results:
                assert parsed.for_package(name).state == "not_run"
    else:
        assert parsed.section.mode == "overall"
        expected = {"success": "passed", "failure": "failed"}.get(outcome, "not_run")
        for name in extra or ["p"]:
            build = parsed.for_package(name)
            assert (build.state, build.scope) == (expected, "overall")
