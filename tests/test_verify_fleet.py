"""verify_fleet.py pure functions, the build verdict, and vendored-source container steps."""

from __future__ import annotations

import importlib.util
import json
import tempfile
from importlib.resources import files
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from doctor_ros.data.vendored_sources import SOURCE_TABLE
from doctor_ros.domain.models import BuildConfiguration, BuildRequest
from doctor_ros.ports.containers import BuildRun, DockerRuntime
from doctor_ros.ports.process import ProcessResult
from doctor_ros.services.build import (
    BuildService,
    parse_verify_report,
    verification_diagnostics,
    verification_failures,
    verification_passed,
)
from test_build import ContainerRecordingRunner, FakeGit, FakeRuntime, WorkspaceLayoutDetector, context, package

_SCRIPT = Path(str(files("doctor_ros").joinpath("data", "verify_fleet.py")))
_spec = importlib.util.spec_from_file_location("verify_fleet", _SCRIPT)
verify_fleet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify_fleet)


def _names(hits):
    return [(hit["line"], hit["reference"]) for hit in hits]


def test_python_scan_finds_imports_and_ignores_tf2_and_comments():
    text = (
        "import rospy\n"
        "import tf2_ros, tf\n"
        "from actionlib import SimpleActionClient\n"
        "from tf.transformations import euler_from_quaternion\n"
        "from tf2_msgs.msg import TFMessage\n"
        "# import rospy\n"
        "x = 'rospy'  # tf\n"
    )
    assert _names(verify_fleet.scan_banned_references(text, "python")) == [
        (1, "rospy"), (2, "tf"), (3, "actionlib"), (4, "tf"),
    ]


def test_manifest_cmake_and_launch_scans():
    manifest = "<package>\n<!-- <depend>rospy</depend> -->\n<depend>tf</depend>\n<depend>tf2_ros</depend>\n</package>\n"
    assert _names(verify_fleet.scan_banned_references(manifest, "package_xml")) == [(3, "tf")]
    cmake = "find_package(catkin REQUIRED COMPONENTS rospy tf2 tf)  # actionlib\n"
    assert _names(verify_fleet.scan_banned_references(cmake, "cmake")) == [(1, "rospy"), (1, "tf")]
    launch = '<launch>\n<node pkg="tf" exec="x"/>\n<node pkg="tf2_ros" exec="y"/>\n</launch>\n'
    assert _names(verify_fleet.scan_banned_references(launch, "launch")) == [(2, "tf")]


def test_compile_files_collects_every_failure(tmp_path):
    good = tmp_path / "good.py"
    good.write_text("x = 1\n", encoding="utf-8")
    bad_one = tmp_path / "bad_one.py"
    bad_one.write_text("def f(:\n", encoding="utf-8")
    bad_two = tmp_path / "bad_two.py"
    bad_two.write_text("x = (\n", encoding="utf-8")
    failures = verify_fleet.compile_files([str(good), str(bad_one), str(bad_two)])
    assert [item["path"] for item in failures] == [str(bad_one), str(bad_two)]
    assert all(item["error"] for item in failures)


def test_verify_excludes_vendored_and_build_dirs(tmp_path):
    fleet = tmp_path / "src" / "fleet_pkg"
    fleet.mkdir(parents=True)
    (fleet / "package.xml").write_text("<package><name>fleet_pkg</name><depend>rospy</depend></package>", encoding="utf-8")
    (fleet / "node.py").write_text("import rospy\n", encoding="utf-8")
    vendored = tmp_path / "src" / "vendored_pkg"
    vendored.mkdir()
    (vendored / "package.xml").write_text("<package><name>vendored_pkg</name></package>", encoding="utf-8")
    (vendored / "bad.py").write_text("def f(:\n", encoding="utf-8")
    report = verify_fleet.verify(str(tmp_path / "src"), None, ["vendored_pkg"])
    assert report["fleet_packages"] == ["fleet_pkg"]
    assert report["py_compile"]["failures"] == []
    assert sorted(item["path"] for item in report["banned_references"]["failures"]) == [
        str(fleet / "node.py"), str(fleet / "package.xml"),
    ]
    assert report["failure_count"] == 2


def test_launch_parse_reports_errors_when_ros_launch_is_available(tmp_path):
    pytest.importorskip("launch")
    broken = tmp_path / "broken.launch.xml"
    broken.write_text("<launch><node", encoding="utf-8")
    failures, _ = verify_fleet.load_launch_files([str(broken)])
    assert [item["path"] for item in failures] == [str(broken)] and failures[0]["error"]


def test_verdict_requires_colcon_zero_and_all_checks_clean():
    clean = {"py_compile": [], "banned_references": [], "launch_parse": [], "rosdep": []}
    assert verification_passed(0, clean)
    assert not verification_passed(1, clean)
    assert not verification_passed(None, clean)
    for check in clean:
        assert not verification_passed(0, {**clean, check: [{"path": "x"}]})


def test_report_parse_and_diagnostics_list_every_offender():
    report = {
        "py_compile": {"failures": [{"path": "a.py", "line": 3, "error": "SyntaxError: bad"}]},
        "banned_references": {"failures": [{"path": "b.py", "line": 1, "reference": "rospy", "text": "import rospy"}]},
        "launch_parse": {"failures": [{"path": "c.launch.xml", "error": "boom"}]},
    }
    parsed = parse_verify_report("noise\n" + json.dumps(report) + "\n")
    failures = verification_failures(parsed, [{"package": "pkg", "rosdep_key": "ghost"}])
    diagnostics = verification_diagnostics(failures)
    assert [item.path for item in diagnostics[:3]] == ["a.py", "b.py", "c.launch.xml"]
    assert "a.py:3" in diagnostics[0].message and "b.py:1" in diagnostics[1].message
    assert diagnostics[3].configured_value == "ghost" and diagnostics[3].cause == "pkg"
    assert parse_verify_report("not json") is None


@pytest.mark.parametrize("fail_on, step", [("git clone", "clone"), ("--detach 7161", "checkout"), ("cp ", "overlay")])
def test_vendored_failure_stops_before_rosdep_and_colcon(tmp_path, fail_on, step):
    package(tmp_path)
    runner = ContainerRecordingRunner()
    original = runner.run

    def run(argv, **kwargs):
        if fail_on == "cp " and argv[1] == "cp":
            runner.calls.append((tuple(argv), kwargs))
            from doctor_ros.ports.process import ProcessResult
            return ProcessResult(argv[0], tuple(argv[1:]), 1, stderr="cp failed")
        return original(argv, **kwargs)

    runner.run = run
    runner.fail_on = fail_on if fail_on != "cp " else None
    result = DockerRuntime(runner).run_build(
        "custom:jazzy", WorkspaceLayoutDetector(tmp_path).detect(tmp_path), {}, workspace_mount=tmp_path,
        vendored=(SOURCE_TABLE["aws_robomaker_hospital_world"],),
    )
    assert result.vendor_failure["package"] == "aws_robomaker_hospital_world"
    assert result.vendor_failure["step"] == step
    commands = " ".join(call[0][-1] for call in runner.calls)
    assert "rosdep install" not in commands and "colcon build" not in commands
    assert runner.calls[-1][0][1] == "rm"


# ---- Property 15: Scan finds banned references -------------------------------------

_BAD = {
    "python": [("import rospy", "rospy"), ("from actionlib import SimpleActionClient", "actionlib"),
               ("import tf", "tf"), ("from tf.transformations import quaternion_from_euler", "tf")],
    "package_xml": [("<depend>rospy</depend>", "rospy"), ("<build_depend>tf</build_depend>", "tf"),
                    ("<exec_depend>actionlib</exec_depend>", "actionlib")],
    "cmake": [("find_package(catkin REQUIRED COMPONENTS rospy)", "rospy"),
              ("find_package(catkin REQUIRED COMPONENTS tf)", "tf"),
              ("find_package(catkin REQUIRED COMPONENTS actionlib)", "actionlib")],
    "launch": [('<node pkg="rospy" exec="x"/>', "rospy"), ('<node pkg="tf" exec="y"/>', "tf"),
               ('<node pkg="actionlib" exec="z"/>', "actionlib")],
}
_CLEAN = {
    "python": ["import os", "import tf2_ros", "from tf2_msgs.msg import TFMessage", "x = 1", "# import rospy"],
    "package_xml": ["<depend>tf2_ros</depend>", "<depend>tf2_msgs</depend>", "<depend>std_msgs</depend>"],
    "cmake": ["find_package(tf2_ros REQUIRED)", "find_package(tf2_msgs REQUIRED)", "# find_package(rospy)"],
    "launch": ['<node pkg="tf2_ros" exec="a"/>', '<node pkg="nav2_amcl" exec="amcl"/>', "<!-- pkg=\"tf\" -->"],
}
_FILES = {
    "python": ("node.py", [], []),
    "package_xml": ("package.xml", ["<package>", "<name>fleet_pkg</name>"], ["</package>"]),
    "cmake": ("CMakeLists.txt", ["project(fleet_pkg)"], []),
    "launch": ("launch/run.launch.xml", ["<launch>"], ["</launch>"]),
}


def _lines(kind):
    return st.lists(
        st.one_of(
            st.sampled_from(_CLEAN[kind]).map(lambda text: (text, None)),
            st.sampled_from(_BAD[kind]),
        ),
        max_size=8,
    )


@settings(max_examples=100, deadline=None)
@given(st.fixed_dictionaries({kind: _lines(kind) for kind in _FILES}))
def test_property_15_scan_finds_exactly_the_injected_references(generated):
    # Feature: 12-full-convert, Property 15: Scan finds banned references
    # **Validates: Requirements 7.2, 7.3**
    with tempfile.TemporaryDirectory() as scratch:
        package_dir = Path(scratch) / "src" / "fleet_pkg"
        expected = set()
        for kind, (name, head, tail) in _FILES.items():
            path = package_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            body = [text for text, _ in generated[kind]]
            path.write_text("\n".join(head + body + tail) + "\n", encoding="utf-8")
            for index, (_, reference) in enumerate(generated[kind]):
                if reference:
                    expected.add((str(path), len(head) + index + 1, reference))
            direct = verify_fleet.scan_banned_references(path.read_text(encoding="utf-8"), kind)
            assert {(len(head) + i + 1, r) for i, (_, r) in enumerate(generated[kind]) if r} == {
                (hit["line"], hit["reference"]) for hit in direct
            }
        report = verify_fleet.verify(str(Path(scratch) / "src"), None, ())
        found = {
            (item["path"], item["line"], item["reference"])
            for item in report["banned_references"]["failures"]
        }
        assert found == expected
        assert (report["banned_references"]["failures"] == []) == (not expected)


# ---- Property 16: Verification verdict ---------------------------------------------


def _report(py, banned, launch):
    return {
        "py_compile": {"failures": [{"path": p, "line": 1, "error": "SyntaxError"} for p in py]},
        "banned_references": {"failures": [
            {"path": p, "line": 2, "reference": "rospy", "text": "import rospy"} for p in banned
        ]},
        "launch_parse": {"failures": [{"path": p, "error": "boom"} for p in launch]},
    }


class VerdictRuntime(FakeRuntime):
    """Fake container: one scripted colcon exit, verify report, resolve output and vendor step."""

    def __init__(self, *, colcon=0, report=None, keys=(), vendor_failure=None):
        super().__init__()
        self.colcon_exit = colcon
        self.report = report
        self.keys = tuple(keys)
        self.vendor_failure = vendor_failure

    def run_build(self, image, layout, env, **kwargs):
        self.build_calls.append((image, layout, dict(env), kwargs))
        errors = "".join(f"ERROR: no rosdep rule for '{key}'\n" for key in self.keys)
        resolve = ProcessResult(
            "docker", ("exec", "resolve"), 0,
            stdout=f"rosdep_resolve_exit={1 if self.keys else 0}\n", stderr=errors,
        )
        if self.vendor_failure is not None:
            return BuildRun(
                ProcessResult("docker", ("exec", "rosdep"), None, stderr="skipped"),
                ProcessResult("docker", ("exec", "colcon"), None, stderr="skipped"),
                resolve,
                vendor_failure=self.vendor_failure,
            )
        verify = None
        if self.colcon_exit == 0 and self.report is not None:
            verify = ProcessResult("docker", ("exec", "verify"), 0, stdout="noise\n" + json.dumps(self.report) + "\n")
        return BuildRun(
            ProcessResult("docker", ("exec", "rosdep"), 0),
            ProcessResult("docker", ("exec", "colcon"), self.colcon_exit, stderr="compiler error" if self.colcon_exit else ""),
            resolve,
            verify=verify,
        )


def _run_build_service(root, runtime, depends=(), exec_depends=()):
    manifest = "".join(f"<depend>{name}</depend>" for name in depends)
    manifest += "".join(f"<exec_depend>{name}</exec_depend>" for name in exec_depends)
    (root / "package.xml").write_text(
        f'<package format="2"><name>robot</name>{manifest}</package>\n', encoding="utf-8"
    )
    return BuildService(FakeGit(root), container_runtime=runtime).build(
        BuildRequest(context(root), BuildConfiguration("docker", "custom:jazzy", root))
    )


def _paths(diagnostics):
    return {item.path for item in diagnostics if item.path} | {
        item.configured_value for item in diagnostics if item.code == "unresolved_rosdep_key"
    }


@settings(max_examples=100, deadline=None)
@given(
    colcon=st.sampled_from([0, 1, 2]),
    py=st.integers(0, 2), banned=st.integers(0, 2), launch=st.integers(0, 2), keys=st.integers(0, 2),
)
def test_property_16_verdict_is_success_only_when_everything_is_clean(colcon, py, banned, launch, keys):
    # Feature: 12-full-convert, Property 16: Verification verdict
    # **Validates: Requirements 7.1, 7.4, 7.5, 7.6, 7.7, 7.8, 7.9**
    failing = {
        "py": [f"/ws/src/robot/py{i}.py" for i in range(py)],
        "banned": [f"/ws/src/robot/banned{i}.py" for i in range(banned)],
        "launch": [f"/ws/src/robot/l{i}.launch.xml" for i in range(launch)],
        "keys": [f"ghost_key_{i}" for i in range(keys)],
    }
    clean = not (py or banned or launch or keys)
    counts = {
        "py_compile": [{"path": p} for p in failing["py"]],
        "banned_references": [{"path": p} for p in failing["banned"]],
        "launch_parse": [{"path": p} for p in failing["launch"]],
        "rosdep": [{"rosdep_key": k} for k in failing["keys"]],
    }
    assert verification_passed(colcon, counts) == (colcon == 0 and clean)

    with tempfile.TemporaryDirectory() as scratch:
        runtime = VerdictRuntime(
            colcon=colcon, report=_report(failing["py"], failing["banned"], failing["launch"]),
            keys=failing["keys"],
        )
        result = _run_build_service(Path(scratch), runtime, exec_depends=failing["keys"])
    assert (result.outcome == "success") == (colcon == 0 and clean)
    if colcon == 0:
        # With a non-zero colcon exit nothing is verified; the colcon failure is the diagnostic.
        listed = _paths(result.diagnostics)
        assert set(failing["py"] + failing["banned"] + failing["launch"] + failing["keys"]) <= listed
    else:
        assert any(item.code == "build_process_failed" or "unsupported" in item.code for item in result.diagnostics)


@pytest.mark.parametrize("check, code, path", [
    ("py", "fleet_py_compile_failed", "/ws/src/robot/bad.py"),
    ("banned", "fleet_banned_reference", "/ws/src/robot/node.py"),
    ("launch", "fleet_launch_parse_failed", "/ws/src/robot/run.launch.xml"),
])
def test_each_failing_check_fails_the_build_and_names_its_path(tmp_path, check, code, path):
    report = _report([path] * (check == "py"), [path] * (check == "banned"), [path] * (check == "launch"))
    result = _run_build_service(tmp_path, VerdictRuntime(report=report))
    assert result.outcome == "failure"
    assert [(item.code, item.path) for item in result.diagnostics] == [(code, path)]
    payload = json.loads((tmp_path / "migration/logs/build.json").read_text(encoding="utf-8"))
    assert payload["verification"]["status"] == "failed"


def test_unresolved_exec_key_fails_the_build_naming_key_and_package(tmp_path):
    runtime = VerdictRuntime(report=_report([], [], []), keys=["ghost_lib"])
    result = _run_build_service(tmp_path, runtime, exec_depends=["ghost_lib"])
    assert result.outcome == "failure"
    unresolved = [item for item in result.diagnostics if item.code == "unresolved_rosdep_key"]
    assert [(item.configured_value, item.cause) for item in unresolved] == [("ghost_lib", "robot")]


def test_nonzero_colcon_fails_without_running_verification(tmp_path):
    result = _run_build_service(tmp_path, VerdictRuntime(colcon=3, report=_report([], [], [])))
    assert result.outcome == "failure"
    assert any(item.code == "build_process_failed" for item in result.diagnostics)
    assert not any(item.code.startswith("fleet_") for item in result.diagnostics)


def test_clean_report_succeeds_and_counts_vendored_package_as_workspace(tmp_path):
    vendored = "aws_robomaker_hospital_world"
    runtime = VerdictRuntime(report=_report([], [], []), keys=[vendored])
    result = _run_build_service(tmp_path, runtime, depends=[vendored])
    assert result.outcome == "success" and result.committed
    assert [item.name for item in runtime.build_calls[0][3]["vendored"]] == [vendored]
    payload = json.loads((tmp_path / "migration/logs/build.json").read_text(encoding="utf-8"))
    assert payload["verification"]["status"] == "passed"
    assert payload["vendored_packages"][0]["name"] == vendored


def test_clean_report_without_vendored_packages_succeeds(tmp_path):
    result = _run_build_service(tmp_path, VerdictRuntime(report=_report([], [], [])))
    assert result.outcome == "success"
    assert not any(key.startswith("vendored") for key in result.data)


def test_missing_verify_report_is_not_a_success(tmp_path):
    result = _run_build_service(tmp_path, VerdictRuntime(report="not a report"))
    assert result.outcome == "failure"
    assert any(item.code == "fleet_verification_unavailable" for item in result.diagnostics)


def test_vendored_failure_diagnostic_names_package_and_step(tmp_path):
    failure = {
        "package": "aws_robomaker_hospital_world", "step": "clone",
        "process": ProcessResult("docker", ("exec", "git"), 128, stderr="fatal: unable to access"),
    }
    runtime = VerdictRuntime(vendor_failure=failure)
    result = _run_build_service(tmp_path, runtime, depends=["aws_robomaker_hospital_world"])
    assert result.outcome == "failure"
    diagnostic = next(item for item in result.diagnostics if item.code == "vendored_package_failed")
    assert "aws_robomaker_hospital_world" in diagnostic.message and "clone" in diagnostic.message
    assert diagnostic.configured_value == "aws_robomaker_hospital_world"
    assert "fatal: unable to access" in diagnostic.cause
