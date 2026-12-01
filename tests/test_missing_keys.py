from __future__ import annotations

from types import SimpleNamespace

from hypothesis import given, settings, strategies as st

from doctor_ros.rules.jazzy_rename import RENAME_TABLE
from doctor_ros.services.missing_keys import (
    MissingRosdepKey,
    parse_missing_keys,
    read_workspace_manifests,
)

MANIFESTS = {
    "fleet_nav": frozenset({"dwa_local_planner", "amcl", "roscpp", "foo_lib"}),
    "fleet_sim": frozenset({"gazebo_ros", "foo_lib", "roscpp"}),
    "fleet_msgs": frozenset({"std_msgs"}),
}


def _resolve(stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(stdout=stdout, stderr=stderr)


REAL_STDOUT = (
    "#ROSDEP[roscpp]\n#apt\nros-jazzy-roscpp\n"
    "#ROSDEP[dwa_local_planner]\n#ROSDEP[amcl]\n#ROSDEP[foo_lib]\n"
    "#ROSDEP[gazebo_ros]\nrosdep_resolve_exit=123\n"
)
REAL_STDERR = (
    "WARNING: ROS_PYTHON_VERSION is unset\n"
    "ERROR: no rosdep rule for 'dwa_local_planner'\n"
    "ERROR: no rosdep rule for 'amcl'\n"
    "ERROR: no rosdep rule for 'foo_lib'\n"
    "ERROR: no rosdep rule for 'gazebo_ros'\n"
)


def test_lists_every_missing_key_once_sorted_with_enrichment() -> None:
    result = parse_missing_keys(_resolve(REAL_STDOUT, REAL_STDERR), MANIFESTS)
    assert result is not None
    assert [(m.package, m.rosdep_key) for m in result] == [
        ("fleet_nav", "amcl"),
        ("fleet_nav", "dwa_local_planner"),
        ("fleet_nav", "foo_lib"),
        ("fleet_sim", "foo_lib"),
        ("fleet_sim", "gazebo_ros"),
    ]
    by_pair = {(m.package, m.rosdep_key): m for m in result}
    amcl = by_pair[("fleet_nav", "amcl")]
    assert amcl.ros2_target == RENAME_TABLE["amcl"].ros2_target
    assert amcl.documentation_url == RENAME_TABLE["amcl"].doc_url
    assert amcl.to_dict() == {
        "package": "fleet_nav",
        "rosdep_key": "amcl",
        "ros2_target": "nav2_amcl",
        "documentation_url": RENAME_TABLE["amcl"].doc_url,
    }
    assert by_pair[("fleet_sim", "foo_lib")].to_dict() == {
        "package": "fleet_sim",
        "rosdep_key": "foo_lib",
    }


def test_duplicate_error_lines_and_unquoted_keys() -> None:
    stderr = "ERROR: no rosdep rule for foo_lib\nERROR: no rosdep rule for 'foo_lib'\n"
    result = parse_missing_keys(_resolve("rosdep_resolve_exit=123\n", stderr), MANIFESTS)
    assert [(m.package, m.rosdep_key) for m in result or []] == [
        ("fleet_nav", "foo_lib"),
        ("fleet_sim", "foo_lib"),
    ]


def test_string_input_is_accepted() -> None:
    result = parse_missing_keys(REAL_STDOUT + REAL_STDERR, MANIFESTS)
    assert result is not None and len(result) == 5


def test_empty_keys_output_and_exit_zero_give_empty_list() -> None:
    assert parse_missing_keys(_resolve("rosdep_resolve_exit=0\n"), MANIFESTS) == []
    ok = _resolve("#ROSDEP[roscpp]\n#apt\nros-jazzy-roscpp\nrosdep_resolve_exit=0\n", "WARNING: x\n")
    assert parse_missing_keys(ok, MANIFESTS) == []


def test_other_error_line_is_unparsable() -> None:
    stderr = "ERROR: no rosdep rule for 'amcl'\nERROR: rosdep cache is missing\n"
    assert parse_missing_keys(_resolve("rosdep_resolve_exit=1\n", stderr), MANIFESTS) is None


def test_resolution_error_abort_is_unparsable() -> None:
    stderr = "ERROR: No definition of [foo] for OS version [noble]\n"
    assert parse_missing_keys(_resolve("#ROSDEP[a]\nrosdep_resolve_exit=1\n", stderr), MANIFESTS) is None


def test_nonzero_exit_without_rule_line_is_unparsable() -> None:
    assert parse_missing_keys(_resolve("rosdep_resolve_exit=1\n", "WARNING: x\n"), MANIFESTS) is None


def test_key_declared_by_no_package_is_unparsable() -> None:
    stderr = "ERROR: no rosdep rule for 'ghost_key'\n"
    assert parse_missing_keys(_resolve("rosdep_resolve_exit=123\n", stderr), MANIFESTS) is None


def test_read_workspace_manifests_reads_all_dependency_tags(tmp_path) -> None:
    tags = [
        "depend", "build_depend", "build_export_depend", "exec_depend",
        "buildtool_depend", "test_depend", "doc_depend", "run_depend",
    ]
    deps = "".join(f"<{t}>key_{t}</{t}>" for t in tags)
    pkg = tmp_path / "src" / "a"
    pkg.mkdir(parents=True)
    (pkg / "package.xml").write_text(f"<package><name>a</name>{deps}</package>", encoding="utf-8")
    ignored = tmp_path / "build" / "b"
    ignored.mkdir(parents=True)
    (ignored / "package.xml").write_text("<package><name>b</name><depend>x</depend></package>")
    (tmp_path / "src" / "broken.xml").write_text("<")
    bad = tmp_path / "src" / "c"
    bad.mkdir()
    (bad / "package.xml").write_text("<package>", encoding="utf-8")
    assert read_workspace_manifests(tmp_path) == {"a": frozenset(f"key_{t}" for t in tags)}


_names = st.text(alphabet="abcdefgh_", min_size=1, max_size=6)


@settings(max_examples=100, deadline=None)
@given(
    manifests=st.dictionaries(_names, st.frozensets(_names, max_size=6), min_size=1, max_size=5),
    data=st.data(),
)
def test_missing_keys_list_is_complete_sorted_and_deduplicated(manifests, data) -> None:
    """Feature: 11-jazzy-deps, Property 4: The Missing_Keys_List is complete, sorted and deduplicated

    **Validates: Requirements 7.3, 7.5, 8.7**
    """
    declared = sorted(set().union(*manifests.values()))
    unknown = data.draw(st.sets(st.sampled_from(declared), min_size=1)) if declared else set()
    lines = [f"ERROR: no rosdep rule for '{key}'" for key in unknown]
    lines += lines[:1]  # a repeated line must not duplicate entries
    marker = "rosdep_resolve_exit=123\n" if unknown else "rosdep_resolve_exit=0\n"
    result = parse_missing_keys(_resolve(marker, "\n".join(lines)), manifests)
    if not unknown:
        assert result == []
        return
    expected = sorted(
        (package, key) for package, keys in manifests.items() for key in keys if key in unknown
    )
    assert result is not None
    assert [(m.package, m.rosdep_key) for m in result] == expected
    assert all(isinstance(m, MissingRosdepKey) for m in result)
