"""Chart model and shared artifact reader (Feature 10-patient-chart; Requirements 1.3, 7.1, 7.2)."""

from __future__ import annotations

import dataclasses

import pytest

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
    TodoRow,
)
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.services.report import ReportRefresher, read_artifact_text


def _header() -> Header:
    field = HeaderField("ok", "x")
    return Header(field, field, field, HeaderField("not_run"), OverallCondition("in_progress", (StageRow("analyze", "not_run"),)))


def test_model_construction_and_defaults():
    package = PackageChart(
        "pkg",
        PackageBuild("not_run"),
        robots=("r1",),
        conditions=(ConditionRow("rospy", "rospy -> rclpy", "not_diagnosed"),),
        todos=(TodoRow("a.py", "python.x", "check"),),
    )
    inputs = ChartInputs(_header(), (package,), BuildSection("not_run"), (RobotRow("r1", "not_run"),))
    assert inputs.packages[0].unit_tests == "not_run"
    assert inputs.packages[0].todos[0].line is None
    assert inputs.robots[0].packages is None
    assert inputs.verification_state == "not_run"
    assert inputs.header.overall.label == "in_progress"


def test_models_are_frozen():
    row = RobotRow("r1", "PASS")
    with pytest.raises(dataclasses.FrozenInstanceError):
        row.verdict = "FAIL"  # type: ignore[misc]


def test_read_artifact_text_missing_ok_and_unreadable(tmp_path):
    fs = FileSystemAdapter(tmp_path)
    (tmp_path / "ok.txt").write_bytes(b"hello")
    (tmp_path / "bad.txt").write_bytes(b"\xff\xfe\x00")
    assert read_artifact_text(fs, "missing.txt") is None
    assert read_artifact_text(fs, "ok.txt") == "hello"
    assert read_artifact_text(fs, "bad.txt") == "\x00"
    assert ReportRefresher(fs)._text("ok.txt") == "hello"


# --- Task 2.1: header and Overall condition (Requirements 3.1-3.6, 7.1, 7.2) -------------------

import json  # noqa: E402

import yaml  # noqa: E402
from hypothesis import given, settings, strategies as st  # noqa: E402

from doctor_ros.chart.collect import (  # noqa: E402
    REPOSITORY_ROOT_LABEL,
    STAGE_PATHS,
    build_header,
    build_header_fields,
    build_stage_rows,
    clean,
    read_header_texts,
)
from doctor_ros.chart.overall import STAGES, VERDICT_OUTCOME, derive_overall  # noqa: E402
from doctor_ros.report.collect import STATE_PATH  # noqa: E402
from doctor_ros.services.verify import _COMMIT_OUTCOME  # noqa: E402

_BASELINE = "a" * 40


def _rows(**outcomes):
    rows = []
    for stage in STAGES:
        value = outcomes.get(stage)
        rows.append(StageRow(stage, "not_run") if value is None else StageRow(stage, "ok", value))
    return tuple(rows)


def test_derive_overall_examples():
    core = dict(analyze="success", migrate="success", build="success", verify="success")
    assert derive_overall(_rows(**core)) == "healthy"
    assert derive_overall(_rows(**core, deploy="incomplete")) == "healthy"
    assert derive_overall(_rows(**{**core, "build": "failure"})) == "critical"
    assert derive_overall(_rows(**core, deploy="failure")) == "critical"
    assert derive_overall(_rows(analyze="success")) == "in_progress"
    assert derive_overall(_rows(**{**core, "verify": "incomplete"})) == "in_progress"
    unreadable = tuple(StageRow(r.stage, "unreadable") if r.stage == "build" else r for r in _rows(**core))
    assert derive_overall(unreadable) == "in_progress"
    assert derive_overall(()) == "in_progress"


def test_verdict_outcome_matches_verify_commit_outcome():
    assert VERDICT_OUTCOME == _COMMIT_OUTCOME


def test_stage_rows_from_artifacts():
    texts = {
        STAGE_PATHS["analyze"]: json.dumps({"outcome": "success"}),
        STAGE_PATHS["migrate"]: "not json",
        STAGE_PATHS["build"]: json.dumps({"outcome": "failure"}),
        STAGE_PATHS["verify"]: json.dumps({"overall": "PARTIAL", "robots": []}),
        STAGE_PATHS["fleet_config"]: json.dumps({"nothing": 1}),
    }
    rows = {row.stage: row for row in build_stage_rows(texts)}
    assert [r.stage for r in build_stage_rows(texts)] == list(STAGES)
    assert rows["analyze"] == StageRow("analyze", "ok", "success")
    assert rows["migrate"].state == "unreadable"
    assert rows["build"] == StageRow("build", "ok", "failure")
    assert rows["verify"] == StageRow("verify", "ok", "success")
    assert rows["fleet_config"].state == "unreadable"
    assert rows["deploy"].state == "not_run"


def test_header_repository_root_label_and_verbatim_values():
    text = yaml.safe_dump({"source_branch": "main", "migration_branch": "doctor-ros/m", "baseline_commit": _BASELINE,
                           "fleet_prefix": ""})
    folder, migration, source, baseline = build_header_fields(text)
    assert folder.value == REPOSITORY_ROOT_LABEL == "(repository root)"
    assert (migration.value, source.value, baseline.value) == ("doctor-ros/m", "main", _BASELINE)
    folder, *_ = build_header_fields(yaml.safe_dump({"fleet_prefix": "fleet/a"}))
    assert folder == HeaderField("ok", "fleet/a")


def test_header_missing_and_corrupted_fields():
    assert build_header_fields(None) == (HeaderField("not_run"),) * 4
    assert build_header_fields("a: [unclosed") == (HeaderField("unreadable"),) * 4
    assert build_header_fields("\x00") == (HeaderField("unreadable"),) * 4
    text = yaml.safe_dump({"source_branch": "main", "baseline_commit": ["x"]})
    folder, migration, source, baseline = build_header_fields(text)
    assert folder.state == "ok"
    assert migration == HeaderField("unreadable")
    assert source == HeaderField("ok", "main")
    assert baseline == HeaderField("unreadable")


def test_build_header_carries_stage_and_overall(tmp_path):
    fs = FileSystemAdapter(tmp_path)
    (tmp_path / "migration").mkdir()
    (tmp_path / STATE_PATH).write_text(yaml.safe_dump({"baseline_commit": _BASELINE}), encoding="utf-8")
    header = build_header(read_header_texts(fs), stage="build", outcome="success")
    assert header.baseline_commit.value == _BASELINE
    assert (header.current_stage, header.current_outcome) == ("build", "success")
    assert header.overall.label == "in_progress"
    assert [row.stage for row in header.overall.rows] == list(STAGES)


def test_clean_normalizes_redacts_and_bounds():
    assert clean("a\r\nb\rc\x00d\te") == "a\nb\nc\ufffdd\te"
    assert clean("/home/me/repo/x and /home/me", ["/home/me", "/home/me/repo"]) == "<repo>/x and <repo>"
    assert clean("x" * 5000) == "x" * 2000
    assert clean("abc", ["", "zzz"]) == "abc"


_OUTCOME = st.sampled_from(["success", "failure", "incomplete"])
_STATE = st.sampled_from(["ok", "not_run", "unreadable"])


@st.composite
def _stage_rows(draw):
    return tuple(
        StageRow(stage, state, draw(_OUTCOME) if state == "ok" else "")
        for stage in STAGES
        for state in [draw(_STATE)]
    )


@settings(max_examples=100, deadline=None)
@given(_stage_rows())
def test_property_7_overall_condition_derived_from_stage_rows(rows):
    """Feature: 10-patient-chart, Property 7: the Overall condition is derived from the stage rows.

    **Validates: Requirements 3.3, 3.4, 3.6**
    """
    by_stage = {row.stage: row for row in rows}
    if any(row.state == "ok" and row.outcome == "failure" for row in rows):
        expected = "critical"
    elif all(by_stage[s].state == "ok" and by_stage[s].outcome == "success"
             for s in ("analyze", "migrate", "build", "verify")):
        expected = "healthy"
    else:
        expected = "in_progress"
    assert derive_overall(rows) == expected
    # The header keeps the six rows next to the label (3.6).
    texts = {}
    for row in rows:
        path = STAGE_PATHS[row.stage]
        if row.state == "unreadable":
            texts[path] = "\x00"
        elif row.state == "ok" and row.stage == "verify":
            overall = {"success": "PASS", "failure": "FAIL", "incomplete": "UNRESOLVED"}[row.outcome]
            texts[path] = json.dumps({"overall": overall, "robots": {}})
        elif row.state == "ok":
            texts[path] = json.dumps({"outcome": row.outcome})
    header = build_header(texts)
    assert header.overall.rows == rows
    assert header.overall.label == expected


_VALUE = st.text(alphabet=st.characters(min_codepoint=33, max_codepoint=126), min_size=1, max_size=30)
_FIELD_KEYS = ("fleet_prefix", "migration_branch", "source_branch", "baseline_commit")
_MODE = st.sampled_from(["keep", "remove", "corrupt"])


@settings(max_examples=100, deadline=None)
@given(
    values=st.fixed_dictionaries({
        "fleet_prefix": _VALUE, "migration_branch": _VALUE, "source_branch": _VALUE,
        "baseline_commit": st.text(alphabet="0123456789abcdef", min_size=40, max_size=40),
    }),
    modes=st.fixed_dictionaries({key: _MODE for key in _FIELD_KEYS}),
)
def test_property_8_header_values_verbatim_and_independent(values, modes):
    """Feature: 10-patient-chart, Property 8: header values are verbatim and independent.

    **Validates: Requirements 3.1, 3.2, 3.5**
    """
    data = {}
    for key in _FIELD_KEYS:
        if modes[key] == "keep":
            data[key] = values[key]
        elif modes[key] == "corrupt":
            data[key] = [values[key]]
    fields = dict(zip(_FIELD_KEYS, build_header_fields(yaml.safe_dump(data))))
    for key in _FIELD_KEYS:
        if modes[key] == "keep":
            assert fields[key] == HeaderField("ok", values[key])
        elif modes[key] == "corrupt":
            assert fields[key] == HeaderField("unreadable")
        elif key == "fleet_prefix":
            assert fields[key] == HeaderField("ok", REPOSITORY_ROOT_LABEL)
        else:
            assert fields[key] == HeaderField("unreadable")


# --- Task 2.2: packages, conditions, changes and TODO markers (Requirements 4.1-4.6) ---------

from doctor_ros.chart.collect import manifest_paths  # noqa: E402
from doctor_ros.chart.packages import LAUNCH_LABEL, PackageIndex, collect_packages, family_of  # noqa: E402
from doctor_ros.report.collect import ANALYSIS_PATH, CHANGES_PATH  # noqa: E402
from doctor_ros.services.migration import MigrationService  # noqa: E402


def _manifest(name):
    return f"<package><name>{name}</name></package>"


def _texts(manifests, *, changes=None, analysis=None, robots=None, extra_inventory=()):
    """Artifact texts: ``manifests`` maps a directory to a package name (``None`` = no <name>)."""

    texts = {}
    inventory = [{"path": f"{d}/package.xml", "category": "source"} for d in manifests]
    inventory += [{"path": p, "category": "source"} for p in extra_inventory]
    for directory, name in manifests.items():
        texts[f"{directory}/package.xml"] = _manifest(name) if name else "<package/>"
    if analysis is None:
        analysis = {
            "inventory": inventory,
            "fleet_interface": {"robots": [
                {"robot_id": rid, "source_locations": [{"path": p} for p in paths]}
                for rid, paths in (robots or {}).items()
            ]},
        }
    texts[ANALYSIS_PATH] = analysis if isinstance(analysis, str) else json.dumps(analysis)
    if changes is not None:
        texts[CHANGES_PATH] = changes if isinstance(changes, str) else json.dumps(changes)
    return texts


def _changes(changes=(), todos=(), applications=()):
    return {"outcome": "success", "changes": list(changes), "todos": list(todos), "applications": list(applications)}


def _change(path, rule, status="changed", reason=None):
    return {"rule_id": rule, "source_path": path, "output_path": path, "status": status, "reason": reason}


def _app(path, rule, status="changed", reason=None, line=None):
    return {**_change(path, rule, status, reason), "source_location": {"path": path, "line": line, "column": None}}


def _todo(path, rule, reason):
    return {"rule_id": rule, "source_path": path, "reason": reason, "robot_id": None}


def test_family_of_rule_ids():
    assert family_of("python.rospy.node") == "rospy"
    assert family_of("cpp.include.roscpp") == "roscpp"
    assert family_of("metadata.ament_cmake") == "catkin"
    assert family_of("launch.ros2_xml") == "launch"
    assert family_of("interfaces.rosidl") == "interfaces"
    assert family_of("build.dependency.cmake") is None
    assert family_of("migration.parser.unsupported") is None


def test_package_assignment_matches_migration_service(tmp_path):
    files = {
        "src/alpha/package.xml": _manifest("alpha"),
        "src/alpha/nodes/talker.py": "",
        "src/alpha/inner/package.xml": "<broken",
        "src/alpha/inner/a.py": "",
        "src/beta/package.xml": "<package/>",
        "src/beta/launch/x.launch": "",
        "loose.py": "",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    service = object.__new__(MigrationService)
    service.filesystem = FileSystemAdapter(tmp_path)
    paths = sorted(files)
    expected = service._package_names(paths)
    manifests = [p for p in paths if p.endswith("package.xml")]
    index = PackageIndex(manifests, files)
    assert index.assign(paths) == expected
    assert expected["src/alpha/inner/a.py"] == "inner" and expected["src/beta/launch/x.launch"] == "beta"
    assert "loose.py" not in expected


def test_manifest_paths_sorted_unique_and_lenient():
    texts = _texts({"b": "b", "a": "a"}, changes=_changes([_change("a/package.xml", "metadata.package_format_3"),
                                                          _change("a/x.py", "python.rospy.import")]))
    assert manifest_paths(texts) == ("a/package.xml", "b/package.xml")
    assert manifest_paths({ANALYSIS_PATH: "garbage", CHANGES_PATH: "\x00"}) == ()
    assert manifest_paths({}) == ()


def test_changes_missing_every_condition_not_diagnosed():
    texts = _texts({"a": "alpha"}, extra_inventory=["a/n.py", "a/CMakeLists.txt"])
    result = collect_packages(texts)
    assert result.changes_state == "not_run"
    (package,) = result.packages
    assert [c.state for c in package.conditions] == ["not_diagnosed"] * 4
    assert [c.label for c in package.conditions][3] == LAUNCH_LABEL
    assert package.todos == () and package.other_rules == ()


def test_changes_unreadable_every_condition_unreadable():
    for bad in ("\x00", "not json", json.dumps({"outcome": "success"}), json.dumps([1])):
        result = collect_packages(_texts({"a": "alpha"}, changes=bad))
        assert result.changes_state == "unreadable"
        assert [c.state for c in result.packages[0].conditions] == ["unreadable"] * 4


def test_conditions_changes_and_todos_for_a_package():
    changes = _changes(
        changes=[
            _change("a/n.py", "python.rospy.import"),
            _change("a/n.py", "python.rospy.import"),
            _change("a/m.py", "python.rospy.node"),
            _change("a/package.xml", "metadata.package_format_3"),
            _change("a/x.msg", "interfaces.rosidl"),
            _change("a/CMakeLists.txt", "build.dependency.cmake"),
            _change("a/n.py", "python.rospy.node", "todo", "r"),
            _change("zzz/outside.py", "python.rospy.node"),
        ],
        applications=[_app("a/n.py", "python.rospy.node", "todo", "not standalone", line=7),
                      _app("a/package.xml", "metadata.package_format_3"),
                      _app("a/x.msg", "interfaces.rosidl")],
        todos=[_todo("a/n.py", "python.rospy.node", "not standalone"),
               _todo("a/c.cpp", "cpp.x", "line 12: unsupported")],
    )
    result = collect_packages(_texts({"a": "alpha"}, changes=changes))
    assert result.changes_state == "ok"
    (package,) = result.packages
    by_key = {c.key: c for c in package.conditions}
    assert by_key["rospy"].state == "found" and by_key["rospy"].evidence == "records"
    assert by_key["rospy"].changed_files == ("a/m.py", "a/n.py")
    assert by_key["rospy"].rule_counts == (("python.rospy.import", 2), ("python.rospy.node", 1))
    assert by_key["rospy"].total == 3
    assert by_key["roscpp"].state == "found"  # TODO marker record counts as evidence
    assert by_key["roscpp"].total == 0
    assert by_key["catkin"].evidence == "both" and by_key["catkin"].total == 1
    assert by_key["launch"].state == "not_found" and by_key["launch"].label == LAUNCH_LABEL
    assert by_key["interfaces"].state == "found" and by_key["interfaces"].label == "msg/srv"
    assert package.other_rules == (("build.dependency.cmake", 1),)
    assert [(t.path, t.line, t.rule_id, t.text) for t in package.todos] == [
        ("a/c.cpp", 12, "cpp.x", "line 12: unsupported"),
        ("a/n.py", 7, "python.rospy.node", "not standalone"),
    ]


def test_catkin_found_by_manifest_alone_and_no_interfaces_row():
    result = collect_packages(_texts({"a": "alpha"}, changes=_changes()))
    states = {c.key: (c.state, c.evidence) for c in result.packages[0].conditions}
    assert states == {"rospy": ("not_found", "none"), "roscpp": ("not_found", "none"),
                      "catkin": ("found", "manifest"), "launch": ("not_found", "none")}


def test_shared_package_listed_once_with_all_robots():
    manifests = {"r1/shared": "shared", "r2/shared": "shared", "r2/own": "own"}
    robots = {"r2": ["r2/shared/a.py", "r2/own/b.py"], "r1": ["r1/shared/a.py"], "r3": ["elsewhere/x.py"]}
    result = collect_packages(_texts(manifests, changes=_changes(), robots=robots))
    assert [p.name for p in result.packages] == ["own", "shared"]
    assert {p.name: p.robots for p in result.packages} == {"own": ("r2",), "shared": ("r1", "r2")}
    assert result.robot_packages == {"r1": ("shared",), "r2": ("own", "shared"), "r3": None}


def test_no_manifest_gives_no_packages_and_state():
    assert collect_packages({}).packages_state == "not_run"
    assert collect_packages(_texts({}, changes=_changes())).packages_state == "ok"
    assert collect_packages({ANALYSIS_PATH: "nope"}).packages_state == "unreadable"


# Property tests ---------------------------------------------------------------------------

_DIRS = ("p1", "p2", "p3", "p4")
_NAMES = ("alpha", "beta", "gamma")
_RULES = (
    "python.rospy.node", "python.rospy.import", "cpp.include.roscpp", "metadata.ament_cmake",
    "launch.ros2_xml", "interfaces.rosidl", "build.dependency.cmake", "migration.parser.unsupported",
)
_FILES = ("a.py", "b.cpp", "c.launch", "CMakeLists.txt", "d.msg")


@st.composite
def _manifest_set(draw):
    dirs = draw(st.lists(st.sampled_from(_DIRS), min_size=1, max_size=4, unique=True))
    return {d: draw(st.sampled_from(_NAMES)) for d in dirs}


def _paths_strategy(manifests):
    inside = st.tuples(st.sampled_from(sorted(manifests)), st.sampled_from(_FILES)).map(lambda t: f"{t[0]}/{t[1]}")
    return st.one_of(inside, st.just("outside/z.py"))


@settings(max_examples=100, deadline=None)
@given(data=st.data())
def test_property_9_packages_unique_sorted_robots_listed(data):
    """Feature: 10-patient-chart, Property 9: packages are unique, sorted and list their robots.

    **Validates: Requirements 4.1, 4.6, 6.2, 6.3**
    """
    manifests = data.draw(_manifest_set())
    robots = data.draw(st.dictionaries(
        st.sampled_from(("r1", "r2", "r3")), st.lists(_paths_strategy(manifests), max_size=4), min_size=0, max_size=3))
    result = collect_packages(_texts(manifests, changes=_changes(), robots=robots))
    names = [p.name for p in result.packages]
    assert names == sorted(set(manifests.values()))
    root_name = {d: n for d, n in manifests.items()}
    for package in result.packages:
        expected = sorted(
            rid for rid, paths in robots.items()
            if any(p.split("/")[0] in root_name and root_name[p.split("/")[0]] == package.name for p in paths)
        )
        assert package.robots == tuple(expected)
    for rid, paths in robots.items():
        mapped = {root_name[p.split("/")[0]] for p in paths if p.split("/")[0] in root_name}
        assert result.robot_packages[rid] == (tuple(sorted(mapped)) if mapped else None)


@st.composite
def _change_set(draw):
    manifests = draw(_manifest_set())
    path = _paths_strategy(manifests)
    rows = draw(st.lists(st.tuples(path, st.sampled_from(_RULES), st.sampled_from(("changed", "todo", "unchanged"))), max_size=12))
    apps = draw(st.lists(st.tuples(path, st.sampled_from(_RULES)), max_size=6))
    todos = draw(st.lists(st.tuples(path, st.sampled_from(_RULES), st.sampled_from(("why", "line 4: why"))), max_size=6))
    return manifests, rows, apps, todos


def _assigned(manifests, path):
    root = path.split("/")[0]
    return manifests.get(root)


@settings(max_examples=100, deadline=None)
@given(_change_set(), st.sampled_from(("ok", "missing", "unreadable")))
def test_property_10_condition_state_and_reconciling_counts(case, mode):
    """Feature: 10-patient-chart, Property 10: condition state follows changes.json and counts reconcile.

    **Validates: Requirements 4.2, 4.3**
    """
    manifests, rows, apps, todos = case
    changes = _changes(
        changes=[_change(p, r, s, None if s == "changed" else "why") for p, r, s in rows],
        applications=[_app(p, r) for p, r in apps],
        todos=[_todo(p, r, t) for p, r, t in todos],
    )
    payload = {"ok": changes, "missing": None, "unreadable": "{not json"}[mode]
    result = collect_packages(_texts(manifests, changes=payload, extra_inventory=[f"{d}/CMakeLists.txt" for d in manifests]))
    assert [p.name for p in result.packages] == sorted(set(manifests.values()))
    for package in result.packages:
        assert [c.label for c in package.conditions[:4]] == [
            "rospy -> rclpy", "roscpp -> rclcpp", "catkin -> ament", LAUNCH_LABEL]
        if mode != "ok":
            want = "not_diagnosed" if mode == "missing" else "unreadable"
            assert [c.state for c in package.conditions] == [want] * 4
            assert all(c.total == 0 and c.evidence == "none" for c in package.conditions)
            continue
        keys = {f for f in ("rospy", "roscpp", "catkin", "launch", "interfaces")
                if any(_assigned(manifests, p) == package.name and family_of(r) == f for p, r in apps)
                or any(_assigned(manifests, p) == package.name and family_of(r) == f for p, r, _ in todos)}
        keys.add("catkin")
        for row in package.conditions:
            assert (row.state == "found") == (row.key in keys)
            assert row.total == sum(n for _, n in row.rule_counts)
        assert {c.key for c in package.conditions} >= {"rospy", "roscpp", "catkin", "launch"}
        changed_rows = [r for p, r, s in rows if s == "changed" and _assigned(manifests, p) == package.name]
        # Rows from several directories of one shared package name merge into one diagnosis.
        shown = {c.key for c in package.conditions}
        assert shown >= {"rospy", "roscpp", "catkin", "launch"}
        total = sum(c.total for c in package.conditions) + sum(n for _, n in package.other_rules)
        assert total == len(changed_rows)
        assert sum(n for _, n in package.other_rules) == sum(1 for r in changed_rows if family_of(r) is None)
        for row in package.conditions:
            assert row.total == sum(1 for r in changed_rows if family_of(r) == row.key)


@settings(max_examples=100, deadline=None)
@given(_change_set())
def test_property_11_every_todo_marker_listed(case):
    """Feature: 10-patient-chart, Property 11: every TODO marker of a package is listed.

    **Validates: Requirements 4.4**
    """
    manifests, _rows_, _apps, todos = case
    changes = _changes(todos=[_todo(p, r, t) for p, r, t in todos])
    result = collect_packages(_texts(manifests, changes=changes))
    for package in result.packages:
        expected = sorted(
            ((p, 4 if t.startswith("line") else None, r, t)
             for p, r, t in todos if _assigned(manifests, p) == package.name),
            key=repr,
        )
        shown = sorted(((t.path, t.line, t.rule_id, t.text) for t in package.todos), key=repr)
        assert shown == expected
        assert len(package.todos) == len(expected)


# --- Task 5.1: a broken artifact affects only its own sections (Property 14) -------------------

import re  # noqa: E402

from doctor_ros.chart import render_chart  # noqa: E402
from doctor_ros.chart.collect import collect_chart  # noqa: E402
from doctor_ros.report.collect import BUILD_PATH, VERIFICATION_PATH  # noqa: E402


def _p14_texts():
    manifests = {"src/alpha": "alpha", "src/beta": "beta"}
    changes = _changes(
        changes=[_change("src/alpha/package.xml", "metadata.package_format_3"),
                 _change("src/beta/package.xml", "metadata.package_format_3"),
                 _change("src/alpha/n.py", "python.rospy.node"),
                 _change("src/beta/b.cpp", "cpp.include.roscpp"),
                 _change("src/beta/l.launch", "launch.ros2_xml")],
        applications=[_app("src/alpha/n.py", "python.rospy.node", "todo", "not standalone", line=3)],
        todos=[_todo("src/alpha/n.py", "python.rospy.node", "not standalone"),
               _todo("src/beta/b.cpp", "cpp.x", "line 9: unsupported")],
    )
    texts = _texts(manifests, changes=changes,
                   robots={"r1": ["src/alpha/n.py"], "r2": ["src/alpha/n.py", "src/beta/b.cpp"]},
                   extra_inventory=["src/alpha/n.py", "src/beta/b.cpp", "src/beta/l.launch"])
    texts[STATE_PATH] = yaml.safe_dump({"source_branch": "main", "migration_branch": "doctor-ros/m",
                                        "baseline_commit": _BASELINE, "fleet_prefix": ""})
    texts[BUILD_PATH] = json.dumps({"outcome": "failure", "colcon": {
        "stdout": "Finished <<< alpha [1s]\nFailed <<< beta [1s]\n", "stderr": "--- stderr: beta\nboom\n---\n"}})
    texts[VERIFICATION_PATH] = json.dumps({"overall": "FAIL", "robots": {
        "r1": {"robot_id": "r1", "overall": "PASS"}, "r2": {"robot_id": "r2", "overall": "FAIL"}}})
    texts[STAGE_PATHS["fleet_config"]] = json.dumps({"outcome": "success"})
    texts[STAGE_PATHS["deploy"]] = json.dumps({"outcome": "incomplete"})
    return texts


def _views(chart):
    return {
        "header_fields": (chart.header.fleet_folder, chart.header.migration_branch,
                          chart.header.source_branch, chart.header.baseline_commit),
        "stage_rows": {r.stage: r for r in chart.header.overall.rows},
        "pkg_names": [p.name for p in chart.packages],
        "pkg_static": {p.name: (p.manifest_path, p.conditions, p.other_rules, p.todos) for p in chart.packages},
        "pkg_robots": {p.name: p.robots for p in chart.packages},
        "pkg_build": {p.name: p.build for p in chart.packages},
        "build": chart.build,
        "verdicts": {r.robot_id: r.verdict for r in chart.robots},
        "robot_packages": {r.robot_id: r.packages for r in chart.robots},
        "verification_state": chart.verification_state,
        "changes_state": chart.changes_state,
    }


_ALL = {"header_fields", "stage_rows", "pkg_names", "pkg_static", "pkg_robots", "pkg_build", "build",
        "verdicts", "robot_packages", "verification_state", "changes_state"}
# artifact path -> (stage whose row it feeds, collected views that depend on it, rendered sections that do)
_DEPENDENTS = {
    STATE_PATH: (None, {"header_fields"}, {"header"}),
    ANALYSIS_PATH: ("analyze", {"stage_rows", "pkg_robots", "robot_packages"}, {"header", "overall", "diagnoses", "tests"}),
    CHANGES_PATH: ("migrate", {"stage_rows", "pkg_static", "changes_state"}, {"header", "overall", "diagnoses"}),
    BUILD_PATH: ("build", {"stage_rows", "pkg_build", "build"}, {"header", "overall", "diagnoses", "build"}),
    VERIFICATION_PATH: ("verify", {"stage_rows", "verdicts", "verification_state"}, {"header", "overall", "tests"}),
    STAGE_PATHS["fleet_config"]: ("fleet_config", {"stage_rows"}, {"header", "overall"}),
    STAGE_PATHS["deploy"]: ("deploy", {"stage_rows"}, {"header", "overall"}),
}


def _sections(html):
    parts = re.split(r'<h2 id="(\w+)">', html.split("</body>")[0])
    return dict(zip(parts[1::2], parts[2::2]))


def _without_stage(rows, stage):
    return {name: row for name, row in rows.items() if name != stage}


@settings(max_examples=100, deadline=None)
@given(path=st.sampled_from(sorted(_DEPENDENTS)),
       mode=st.sampled_from(("missing", "garbage", "text")),
       text=st.text(max_size=60))
def test_property_14_broken_artifact_affects_only_its_own_sections(path, mode, text):
    """Feature: 10-patient-chart, Property 14: a broken artifact affects only its own sections.

    **Validates: Requirements 4.5, 5.6, 6.5, 7.1, 7.2**
    """
    base_texts = _p14_texts()
    broken = dict(base_texts)
    if mode == "missing":
        del broken[path]
    else:
        broken[path] = "\x00" if mode == "garbage" else text
    base, other = collect_chart(base_texts), collect_chart(broken)
    stage, dependent, rendered = _DEPENDENTS[path]
    base_views, other_views = _views(base), _views(other)
    for name in _ALL - dependent:
        assert other_views[name] == base_views[name], name
    if stage is not None:
        assert _without_stage(other_views["stage_rows"], stage) == _without_stage(base_views["stage_rows"], stage)
    if path == CHANGES_PATH:
        assert other_views["pkg_names"] == base_views["pkg_names"]
    base_html, other_html = _sections(render_chart(base, None)), _sections(render_chart(other, None))
    for name in set(base_html) - rendered:
        assert other_html[name] == base_html[name], name
    # The dependent sections show not run (missing) or unreadable (garbled).
    state = "not_run" if mode == "missing" else "unreadable"
    if mode == "text":
        return
    if path == STATE_PATH:
        assert {f.state for f in other_views["header_fields"]} == {state}
    elif path == ANALYSIS_PATH:
        assert all(p.robots == () for p in other.packages)
        assert all(r.packages is None for r in other.robots)
    elif path == CHANGES_PATH:
        assert other.changes_state == state
        assert {c.state for p in other.packages for c in p.conditions} == {"not_diagnosed" if mode == "missing" else "unreadable"}
    elif path == BUILD_PATH:
        assert other.build.state == state and {p.build.state for p in other.packages} == {state}
    elif path == VERIFICATION_PATH:
        assert other.verification_state == state and {r.verdict for r in other.robots} == {state}
    else:
        assert other_views["stage_rows"][stage].state == state
