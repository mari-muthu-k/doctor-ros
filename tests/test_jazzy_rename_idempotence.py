"""Second-run idempotence of migrate with the Rename_Table (task 2.4)."""
from __future__ import annotations

import json
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.rules.jazzy_rename import RENAME_TABLE
from doctor_ros.rules.metadata_rules import convert_cmake, convert_package_xml
from test_jazzy_rename_migrate import CMAKE_RULE, PACKAGE_RULE, _cmake, _migrate, _package_xml

TABLE_NAMES = sorted(RENAME_TABLE)
OTHER_NAMES = st.from_regex(r"[a-z][a-z0-9_]{0,15}", fullmatch=True).filter(
    lambda name: name not in RENAME_TABLE and name not in {"catkin", "ament_cmake", "gazebo_plugins"}
)
MIXED_NAMES = st.lists(st.one_of(st.sampled_from(TABLE_NAMES), OTHER_NAMES), max_size=12)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and "migration" not in p.relative_to(root).parts
    }


def _rename_change_count(root: Path) -> int:
    data = json.loads((root / "migration" / "changes.json").read_text(encoding="utf-8"))
    return sum(1 for c in data["changes"] if c["rule_id"] in (PACKAGE_RULE, CMAKE_RULE))


def test_service_second_migrate_run_changes_no_file_and_records_no_rename(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "package.xml").write_text(
        _package_xml("roscpp", "amcl", "navfn", "std_msgs", "dwa_local_planner", "zeta"), encoding="utf-8"
    )
    (pkg / "CMakeLists.txt").write_text(_cmake("amcl", "navfn", "std_msgs", "zeta"), encoding="utf-8")

    _migrate(tmp_path)
    assert _rename_change_count(tmp_path) > 0
    after_first = _snapshot(tmp_path)

    _migrate(tmp_path)  # fresh RecordingGit per call
    assert _snapshot(tmp_path) == after_first
    assert _rename_change_count(tmp_path) == 0


@settings(max_examples=100, deadline=None)
@given(names=MIXED_NAMES, tag=st.sampled_from(["depend", "build_depend", "exec_depend"]))
def test_second_migrate_pass_changes_nothing(names, tag):
    """Feature: 11-jazzy-deps, Property 3: A second migrate run changes nothing

    **Validates: Requirements 5.5, 8.6, 8.11**
    """
    first_pkg = convert_package_xml(_package_xml(*names, tag=tag))
    second_pkg = convert_package_xml(first_pkg.content)
    assert second_pkg.content == first_pkg.content
    assert [c for c in second_pkg.extra_changes if c.rule_id == PACKAGE_RULE] == []

    first_cmake = convert_cmake(_cmake(*names), package_name="demo")
    second_cmake = convert_cmake(first_cmake.content, package_name="demo")
    assert second_cmake.content == first_cmake.content
    assert [c for c in second_cmake.extra_changes if c.rule_id == CMAKE_RULE] == []
