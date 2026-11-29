"""End-to-end test of the patient chart on a ``my_hospital_fleet``-shaped repository.

Feature 10-patient-chart, task 5.2. Real ``analyze`` and ``migrate`` run through
``create_service_bundle`` on a temporary Git repository; the chart is then read
back with an HTML parser and compared with ``migration/changes.json`` and the
fixture.

**Validates: Requirements 1.1, 1.3, 1.6, 2.3, 4.2, 4.3, 4.4, 4.6, 8.4, 8.5**
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from doctor_ros.domain.models import AnalysisRequest, MigrationRequest
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.staging import StageContextLoader
from doctor_ros.services.wiring import create_service_bundle
from doctor_ros.ports.state_store import state_store_for

from test_compose_robots import HOSPITAL_COMPOSE, HOSPITAL_LAUNCH, MISSION_SCRIPT, MONITOR_SCRIPT

CHART = "migration/patient-chart.html"
REPORT = "migration/report.html"
LAUNCH_LABEL = "XML launch (ROS 1) -> ROS 2 launch (XML)"

HOSPITAL_PACKAGE_XML = """\
<?xml version="1.0"?>
<package format="2">
  <name>my_hospital_fleet</name>
  <version>0.2.0</version>
  <description>Hospital fleet</description>
  <maintainer email="a@example.test">A</maintainer>
  <license>MIT</license>
  <buildtool_depend>catkin</buildtool_depend>
  <exec_depend>rospy</exec_depend>
  <exec_depend>std_msgs</exec_depend>
</package>
"""

HOSPITAL_CMAKE = """\
cmake_minimum_required(VERSION 3.0.2)
project(my_hospital_fleet)
find_package(catkin REQUIRED)
catkin_package()
catkin_install_python(PROGRAMS scripts/mission_runner.py scripts/fleet_monitor.py
  DESTINATION ${CATKIN_PACKAGE_BIN_DESTINATION})
"""

NAV_PACKAGE_XML = """\
<?xml version="1.0"?>
<package format="2">
  <name>fleet_nav</name>
  <version>0.1.0</version>
  <description>Navigation helpers</description>
  <maintainer email="a@example.test">A</maintainer>
  <license>MIT</license>
  <buildtool_depend>catkin</buildtool_depend>
  <depend>roscpp</depend>
  <depend>std_msgs</depend>
  <build_depend>message_generation</build_depend>
  <exec_depend>message_runtime</exec_depend>
</package>
"""

NAV_CMAKE = """\
cmake_minimum_required(VERSION 3.0.2)
project(fleet_nav)
find_package(catkin REQUIRED COMPONENTS roscpp std_msgs message_generation)
add_message_files(FILES Alert.msg)
generate_messages(DEPENDENCIES std_msgs)
catkin_package(CATKIN_DEPENDS roscpp std_msgs message_runtime)
add_executable(nav_node src/nav_node.cpp)
target_link_libraries(nav_node ${catkin_LIBRARIES})
"""

NAV_NODE = """\
#include <ros/ros.h>
#include <std_msgs/String.h>

void callback(const std_msgs::String::ConstPtr& msg) {
  ROS_INFO("heard %s", msg->data.c_str());
}

int main(int argc, char** argv) {
  ros::init(argc, argv, "nav_node");
  ros::NodeHandle nh;
  ros::Subscriber sub = nh.subscribe("alerts", 10, callback);
  ros::spin();
  return 0;
}
"""

NAV_FILES = {
    "src/fleet_nav/package.xml": NAV_PACKAGE_XML,
    "src/fleet_nav/CMakeLists.txt": NAV_CMAKE,
    "src/fleet_nav/src/nav_node.cpp": NAV_NODE,
    "src/fleet_nav/msg/Alert.msg": "string text\nuint8 level\n",
    "src/fleet_nav/config/nav_params.yaml": "nav_node:\n  max_speed: 0.5\n",
}

FIXTURE_FILES = {
    "docker-compose.yaml": HOSPITAL_COMPOSE,
    "src/my_hospital_fleet/package.xml": HOSPITAL_PACKAGE_XML,
    "src/my_hospital_fleet/CMakeLists.txt": HOSPITAL_CMAKE,
    "src/my_hospital_fleet/robot.launch": HOSPITAL_LAUNCH,
    "src/my_hospital_fleet/scripts/mission_runner.py": MISSION_SCRIPT,
    "src/my_hospital_fleet/scripts/fleet_monitor.py": MONITOR_SCRIPT,
    **NAV_FILES,
}

_DATES = {"GIT_AUTHOR_DATE": "2024-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2024-01-01T00:00:00Z"}


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ("git", *args), cwd=root, text=True, capture_output=True, check=True, env={**os.environ, **_DATES}
    )
    return done.stdout.strip()


def _make_repo(base: Path) -> Path:
    root = base / "repo"
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    for relative, content in FIXTURE_FILES.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    _git(root, "branch", "-M", "main")
    return root


def _bundle(root: Path, *, chart: bool = True) -> dict:
    bundle = create_service_bundle(GitRepositoryAdapter(root))
    if not chart:
        bundle["analysis"].stage_committer.chart_refresher = None
    return bundle


def _run_analyze(root: Path, bundle: dict):
    result = bundle["analysis"].analyze(AnalysisRequest(root))
    # MONITOR_SCRIPT has a topic that is not a string literal, so analyze reports "incomplete"
    # (an expected, committed outcome, as for the real example fleet).
    assert result.outcome in ("success", "incomplete") and result.committed, result
    return result


def _run_migrate(root: Path, bundle: dict):
    filesystem = FileSystemAdapter(root)
    loader = StageContextLoader(filesystem, state_store_for(GitRepositoryAdapter(root), filesystem))
    result = bundle["migration"].migrate(MigrationRequest(loader.load(root)))
    assert result.committed, result
    return result


def _flow(base: Path, *, chart: bool = True) -> Path:
    root = _make_repo(base)
    bundle = _bundle(root, chart=chart)
    _run_analyze(root, bundle)
    _run_migrate(root, bundle)
    return root


# --- HTML parsing -------------------------------------------------------------------------


class ChartPage(HTMLParser):
    """Collects sections (by heading id), their tables, paragraphs and every URL-like attribute."""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str, str | None]] = []
        self.style = ""
        self.sections: dict[str, dict] = {}
        self.titles: dict[str, str] = {}
        self._section: dict | None = None
        self._heading: str | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._para: list[str] | None = None
        self._in_style = False
        self._table: list[list[str]] | None = None
        self._heading_text: list[str] = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        for name, value in attrs:
            self.attrs.append((tag, name, value))
        attr = dict(attrs)
        if tag in ("h2", "h3") and attr.get("id"):
            self._section = {"tables": [], "paras": []}
            self.sections[attr["id"]] = self._section
            self._heading = attr["id"]
            self._heading_text = []
        elif tag == "table":
            self._table = []
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
        elif tag == "p":
            self._para = []
        elif tag == "style":
            self._in_style = True

    def handle_endtag(self, tag):
        if tag in ("h2", "h3") and self._heading:
            self.titles[self._heading] = "".join(self._heading_text).strip()
            self._heading = None
        elif tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._table is not None and self._row is not None:
            self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._section is not None and self._table is not None:
            self._section["tables"].append(self._table)
            self._table = None
        elif tag == "p" and self._section is not None and self._para is not None:
            self._section["paras"].append(" ".join("".join(self._para).split()))
            self._para = None
        elif tag == "style":
            self._in_style = False

    def handle_data(self, data):
        if self._in_style:
            self.style += data
        if self._heading is not None:
            self._heading_text.append(data)
        if self._cell is not None:
            self._cell.append(data)
        if self._para is not None:
            self._para.append(data)

    def package(self, name: str) -> dict:
        for key, title in self.titles.items():
            if key.startswith("pkg-") and title == name:
                return self.sections[key]
        raise AssertionError(f"no diagnosis section for {name}: {self.titles}")

    def package_names(self) -> list[str]:
        return [t for k, t in self.titles.items() if k.startswith("pkg-")]


def _page(root: Path) -> ChartPage:
    return ChartPage((root / CHART).read_text(encoding="utf-8"))


def _conditions(section: dict) -> dict[str, list[str]]:
    table = section["tables"][0]
    assert table[0][:2] == ["Condition", "State"]
    return {row[0]: row for row in table[1:]}


def _todo_rows(section: dict) -> list[list[str]]:
    for table in section["tables"][1:]:
        if table[0][0] == "File":
            return table[1:]
    return []


def _split(cell: str) -> list[str]:
    return [item for item in cell.split(", ") if item and item != "-"]


# --- Expected values, derived from changes.json and the fixture ---------------------------


def _package_of(path: str) -> str | None:
    for prefix, name in (("src/my_hospital_fleet/", "my_hospital_fleet"), ("src/fleet_nav/", "fleet_nav")):
        if path.startswith(prefix):
            return name
    return None


def _changes(root: Path) -> dict:
    return json.loads((root / "migration" / "changes.json").read_text(encoding="utf-8"))


def _expected(root: Path, package: str) -> dict:
    """Per-package expectations computed straight from ``changes.json``."""

    data = _changes(root)
    files: dict[str, set[str]] = {}
    counts: dict[str, dict[str, int]] = {}
    for row in data["changes"]:
        if row["status"] == "changed" and _package_of(row["source_path"]) == package:
            family = row["rule_id"].split(".")[0]
            files.setdefault(family, set()).add(row["source_path"])
            counts.setdefault(family, {}).setdefault(row["rule_id"], 0)
            counts[family][row["rule_id"]] += 1
    todos = [t for t in data["todos"] if _package_of(t["source_path"]) == package]
    return {"files": files, "counts": counts, "todos": todos}


FAMILY_OF_LABEL = {
    "rospy -> rclpy": "python",
    "roscpp -> rclcpp": "cpp",
    "catkin -> ament": "metadata",
    LAUNCH_LABEL: "launch",
    "msg/srv": "interfaces",
}


def _records_families(root: Path, package: str) -> set[str]:
    data = _changes(root)
    found = set()
    for item in data["applications"]:
        path = item.get("source_path") or item["source_location"]["path"]
        if _package_of(path) == package:
            found.add(item["rule_id"].split(".")[0])
    for item in data["todos"]:
        if _package_of(item["source_path"]) == package:
            found.add(item["rule_id"].split(".")[0])
    return found


# --- Fixtures -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated(tmp_path_factory) -> Path:
    return _flow(tmp_path_factory.mktemp("chart-e2e"))


# --- Tests --------------------------------------------------------------------------------


def test_chart_has_one_diagnosis_per_package_in_name_order(migrated):
    page = _page(migrated)
    assert page.package_names() == ["fleet_nav", "my_hospital_fleet"]


@pytest.mark.parametrize("package", ["fleet_nav", "my_hospital_fleet"])
def test_conditions_files_rules_and_counts_match_changes_json(migrated, package):
    section = _page(migrated).package(package)
    expected = _expected(migrated, package)
    families = _records_families(migrated, package)
    rows = _conditions(section)

    assert list(rows)[:4] == ["rospy -> rclpy", "roscpp -> rclcpp", "catkin -> ament", LAUNCH_LABEL]
    for label, row in rows.items():
        family = FAMILY_OF_LABEL[label]
        # row: Condition, State, Evidence, Changed files, Rules applied, Changes
        found = family in families or (family == "metadata" and label == "catkin -> ament")
        assert row[1] == ("found" if found else "not found"), (label, row)
        assert set(_split(row[3])) == expected["files"].get(family, set()), (label, row)
        shown_rules = dict(item.split(": ") for item in row[4].split("; ") if item != "-")
        assert {k: int(v) for k, v in shown_rules.items()} == expected["counts"].get(family, {}), (label, row)
        assert int(row[5]) == sum(expected["counts"].get(family, {}).values()), (label, row)
    if "interfaces" not in families:
        assert "msg/srv" not in rows
    else:
        assert rows["msg/srv"][1] == "found"


def test_fixture_specific_conditions(migrated):
    page = _page(migrated)
    hospital = _conditions(page.package("my_hospital_fleet"))
    nav = _conditions(page.package("fleet_nav"))

    assert hospital["rospy -> rclpy"][1] == "found"
    assert hospital["roscpp -> rclcpp"][1] == "not found"
    assert hospital["catkin -> ament"][1] == "found"
    assert nav["roscpp -> rclcpp"][1] == "found"
    assert nav["rospy -> rclpy"][1] == "not found"
    assert nav["catkin -> ament"][1] == "found"
    # The hospital scripts are the only Python files, and both are rewritten.
    assert set(_split(hospital["rospy -> rclpy"][3])) <= {
        "src/my_hospital_fleet/scripts/mission_runner.py",
        "src/my_hospital_fleet/scripts/fleet_monitor.py",
    }
    assert _split(hospital["rospy -> rclpy"][3])
    assert int(hospital["rospy -> rclpy"][5]) > 0
    assert _split(nav["roscpp -> rclcpp"][3]) == ["src/fleet_nav/src/nav_node.cpp"]


@pytest.mark.parametrize("package", ["fleet_nav", "my_hospital_fleet"])
def test_open_todo_markers_match_changes_json(migrated, package):
    section = _page(migrated).package(package)
    todos = _expected(migrated, package)["todos"]

    assert f"Open TODO markers: {len(todos)}" in section["paras"]
    shown = _todo_rows(section)
    assert len(shown) == len(todos)

    # Lines known to changes.json: the todo applications' source_location.line (Python), or the
    # "line N:" prefix of the reason (C++). Compare the multiset of (file, rule, text, line).
    applications = [
        a for a in _changes(migrated)["applications"]
        if a["status"] == "todo" and _package_of(a["source_path"]) == package
    ]
    expected = []
    for a in applications:
        line = a["source_location"]["line"]
        prefix = re.match(r"line (\d+):", a["reason"])
        if line is None and prefix:
            line = int(prefix.group(1))
        expected.append((a["source_path"], "-" if line is None else str(line), a["rule_id"], a["reason"]))
    assert sorted(tuple(row) for row in shown) == sorted(expected)
    assert sorted((r[0], r[2], r[3]) for r in shown) == sorted(
        (t["source_path"], t["rule_id"], t["reason"]) for t in todos
    )


def test_robots_are_listed_on_each_package(migrated):
    page = _page(migrated)
    robots = {"linen_bot", "meal_bot", "waste_bot"}
    for name in ("my_hospital_fleet", "fleet_nav"):
        text = " ".join(page.package(name)["paras"])
        listed = {r for r in robots if r in text}
        assert listed == robots, (name, text)


def test_chart_is_in_the_stage_commit_next_to_the_report(migrated):
    names = _git(migrated, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert CHART in names and REPORT in names
    assert _git(migrated, "log", "-1", "--format=%s").startswith("migrate")
    assert _git(migrated, "status", "--porcelain", "--", CHART, REPORT) == ""
    assert _git(migrated, "show", f"HEAD:{CHART}") == (migrated / CHART).read_text(encoding="utf-8").strip()


def test_header_shows_migration_branch_and_full_baseline_commit(migrated):
    page = _page(migrated)
    header = {row[0]: row[1] for row in page.sections["header"]["tables"][0][1:]}
    state = (migrated / "migration" / "migration-state.yaml").read_text(encoding="utf-8")
    baseline = re.search(r"baseline_commit:\s*([0-9a-f]{40})", state)
    assert baseline
    assert header["Baseline commit"] == baseline.group(1) == _git(migrated, "rev-parse", "main")
    assert header["Migration branch"] == _git(migrated, "branch", "--show-current")
    assert header["Source branch"] == "main"
    assert header["Current stage"] == f"migrate ({_changes(migrated)['outcome']})"


def test_chart_has_no_script_and_no_external_reference(migrated):
    text = (migrated / CHART).read_text(encoding="utf-8")
    page = ChartPage(text)
    assert "script" not in page.tags and "link" not in page.tags
    for tag, name, value in page.attrs:
        if name in ("src", "href"):
            assert value is not None and value.startswith("#"), (tag, name, value)
        assert name not in ("onload", "onclick", "onerror")
    assert "url(" not in page.style.lower() and "@import" not in page.style.lower()
    assert "url(" not in text.lower() and "@import" not in text.lower()
    assert not re.search(r"""(?:src|href)\s*=\s*["']?\s*(?:https?:)?//""", text, re.IGNORECASE)


def test_two_fresh_runs_give_byte_identical_chart_and_report(tmp_path):
    first = _flow(tmp_path / "a")
    second = _flow(tmp_path / "b")
    assert (first / CHART).read_bytes() == (second / CHART).read_bytes()
    assert (first / REPORT).read_bytes() == (second / REPORT).read_bytes()
    assert b"\r" not in (first / CHART).read_bytes()
    assert str(first).encode() not in (first / CHART).read_bytes()


def test_report_is_byte_identical_with_and_without_the_chart(tmp_path):
    with_chart = _flow(tmp_path / "with")
    without = _flow(tmp_path / "without", chart=False)
    assert (with_chart / REPORT).read_bytes() == (without / REPORT).read_bytes()
    assert not (without / CHART).exists()
    assert CHART in _git(with_chart, "show", "--name-only", "--format=", "HEAD").splitlines()


def test_every_condition_is_not_diagnosed_yet_after_analyze_only(tmp_path):
    root = _make_repo(tmp_path)
    _run_analyze(root, _bundle(root))

    assert not (root / "migration" / "changes.json").exists()
    assert CHART in _git(root, "show", "--name-only", "--format=", "HEAD").splitlines()
    page = _page(root)
    assert page.package_names() == ["fleet_nav", "my_hospital_fleet"]
    for name in page.package_names():
        rows = _conditions(page.package(name))
        assert set(rows) == {"rospy -> rclpy", "roscpp -> rclcpp", "catkin -> ament", LAUNCH_LABEL}
        assert {row[1] for row in rows.values()} == {"not diagnosed yet"}, (name, rows)
