from __future__ import annotations

from pathlib import Path

from doctor_ros.domain.models import MigrationRequest, StageContext
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.services.migration import MigrationService


class RecordingGit:
    def __init__(self, root: Path):
        self.root = root
        self.branch = "ros2-jazzy"
        self.branches = {"main", "ros2-jazzy"}
        self.staged: list[tuple[str, ...]] = []
        self.messages: list[str] = []

    def active_branch(self):
        return self.branch

    def local_branches(self):
        return frozenset(self.branches)

    def dirty_paths(self):
        return ()

    def stage(self, paths):
        self.staged.append(tuple(paths))

    def commit(self, message):
        self.messages.append(message)
        return "migration-commit"

    def is_clean(self):
        return True


def test_migration_service_writes_exact_reports_and_in_place_python_source(tmp_path):
    source_path = tmp_path / "src" / "node.py"
    source_path.parent.mkdir()
    source_path.write_text("import rospy\nrospy.init_node('node')\nvalue = rospy.get_param('~name', 'robot')\n", encoding="utf-8")
    git = RecordingGit(tmp_path)
    context = StageContext(tmp_path, "main", "ros2-jazzy", "baseline")

    result = MigrationService(git, FileSystemAdapter(tmp_path)).migrate(MigrationRequest(context, robot_id="robot_1"))

    assert result.committed
    assert result.outcome == "success"
    assert source_path.read_text(encoding="utf-8") == (
        "import rclpy\nrclpy.init()\nnode = rclpy.create_node('node')\n"
        "value = node.declare_parameter('name', 'robot').value\n"
    )
    assert (tmp_path / "migration" / "changes.json").is_file()
    assert (tmp_path / "migration" / "changes.md").is_file()
    assert git.messages == ["migrate: success"]
    assert git.staged == [("migration/changes.json", "migration/changes.md", "src/node.py")]
    assert all(path.startswith("migration/") or path == "src/node.py" for path in git.staged[0])


def test_migration_service_walks_all_supported_inputs_in_stable_order(tmp_path):
    package = tmp_path / "robot"
    (package / "launch").mkdir(parents=True)
    (package / "msg").mkdir()
    (package / "node.py").write_text("import rospy\nvalue = rospy.get_param('~name', 'robot')\n", encoding="utf-8")
    (package / "package.xml").write_text(
        '<package format="2"><name>robot</name><buildtool_depend>catkin</buildtool_depend></package>\n',
        encoding="utf-8",
    )
    (package / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.0)\nfind_package(catkin REQUIRED)\ncatkin_package()\n",
        encoding="utf-8",
    )
    (package / "setup.py").write_text(
        "from setuptools import setup\nfrom catkin_pkg.python_setup import generate_distutils_setup\nd = generate_distutils_setup(packages=['robot'])\nsetup(**d)\n",
        encoding="utf-8",
    )
    (package / "msg" / "Status.msg").write_text("string value\n", encoding="utf-8")
    (package / "launch" / "robot.launch").write_text(
        '<launch><arg name="robot_namespace" default="/robot"/><node pkg="robot" type="node" ns="$(arg robot_namespace)"/></launch>\n',
        encoding="utf-8",
    )
    (tmp_path / "ignored.txt").write_text("must remain untouched\n", encoding="utf-8")

    git = RecordingGit(tmp_path)
    context = StageContext(tmp_path, "main", "ros2-jazzy", "baseline")
    first = MigrationService(git, FileSystemAdapter(tmp_path)).migrate(
        MigrationRequest(context, robot_id="robot_1")
    )

    assert first.committed
    assert first.outcome in {"success", "incomplete"}
    paths = [item["source_path"] for item in first.data["applications"]]
    assert paths == sorted(paths)
    assert {"robot/package.xml", "robot/CMakeLists.txt", "robot/setup.py", "robot/msg/Status.msg", "robot/launch/robot.launch", "robot/node.py"} <= set(paths)
    assert all(item["robot_id"] == "robot_1" for item in first.data["applications"])
    assert all("source_location" in item for item in first.data["applications"])
    assert (tmp_path / "ignored.txt").read_text(encoding="utf-8") == "must remain untouched\n"
    assert set(path for stage in git.staged for path in stage) <= {
        "migration/changes.json", "migration/changes.md", "robot/package.xml", "robot/CMakeLists.txt",
        "robot/setup.py", "robot/launch/robot.launch", "robot/launch/robot.launch.xml", "robot/node.py",
    }


def test_migration_service_repeats_cleanly_without_creating_extra_artifacts(tmp_path):
    source = tmp_path / "src" / "node.py"
    source.parent.mkdir()
    source.write_text("import rospy\n", encoding="utf-8")
    git = RecordingGit(tmp_path)
    context = StageContext(tmp_path, "main", "ros2-jazzy", "baseline")
    service = MigrationService(git, FileSystemAdapter(tmp_path))

    first = service.migrate(MigrationRequest(context, robot_id="robot_1"))
    second = service.migrate(MigrationRequest(context, robot_id="robot_1"))

    assert first.committed and second.committed
    assert second.outcome in {"success", "incomplete"}
    assert sorted(path.relative_to(tmp_path).as_posix() for path in (tmp_path / "migration").rglob("*") if path.is_file()) == [
        "migration/changes.json", "migration/changes.md"
    ]


# --- 12-full-convert, task 2.2: outcome and TODO accounting ---

import tempfile  # noqa: E402

from hypothesis import given, settings, strategies as st  # noqa: E402

from doctor_ros.services.outcome import TODO_MARKER, outcome, scan_todo_markers  # noqa: E402


def _marker_file(index: int, texts: list[str]) -> str:
    return "".join(f"# {TODO_MARKER}: {text}\nx = {number}\n" for number, text in enumerate(texts)) or "x = 0\n"


@settings(max_examples=100, deadline=None)
@given(st.integers(min_value=0, max_value=500))
def test_property_17_outcome_follows_open_count(count):
    # Feature: 12-full-convert, Property 17: Outcome and TODO accounting
    assert outcome(count) == ("success" if count == 0 else "incomplete")


_TEXT = st.from_regex(r"[a-z][a-z ]{0,15}[a-z]", fullmatch=True)


@settings(max_examples=100, deadline=None)
@given(st.data())
def test_property_17_rescan_lists_exactly_the_remaining_markers(data):
    # Feature: 12-full-convert, Property 17: Outcome and TODO accounting
    files = data.draw(st.lists(st.lists(_TEXT, min_size=1, max_size=3), min_size=1, max_size=4))
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for index, texts in enumerate(files):
            (root / f"n{index}.py").write_text(_marker_file(index, texts), encoding="utf-8")
        filesystem = FileSystemAdapter(root)
        before = scan_todo_markers(filesystem)
        assert len(before) == sum(len(texts) for texts in files)

        remaining = []
        for index, texts in enumerate(files):
            keep = [text for text in texts if data.draw(st.booleans())]
            remaining.extend((f"n{index}.py", text) for text in keep)
            (root / f"n{index}.py").write_text(_marker_file(index, keep), encoding="utf-8")
        after = scan_todo_markers(filesystem)

        assert sorted((m.source_path, m.reason.split(": ", 1)[1]) for m in after) == sorted(remaining)
        assert outcome(len(after)) == ("success" if not remaining else "incomplete")


def _migrate(root: Path):
    git = RecordingGit(root)
    context = StageContext(root, "main", "ros2-jazzy", "baseline")
    return MigrationService(git, FileSystemAdapter(root)).migrate(MigrationRequest(context, robot_id="robot_1"))


def test_open_todo_markers_make_migration_incomplete_until_resolved(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text(f"{TODO_MARKER}: check the planner\nkeep\n{TODO_MARKER}: check the map\n", encoding="utf-8")

    first = _migrate(tmp_path)
    assert first.outcome == "incomplete"
    assert first.data["todo_count"] == 2
    assert len(first.data["todos"]) == 2
    assert "Open TODOs: 2" in (tmp_path / "migration" / "changes.md").read_text(encoding="utf-8")

    note.write_text(f"keep\n{TODO_MARKER}: check the map\n", encoding="utf-8")
    second = _migrate(tmp_path)
    assert second.outcome == "incomplete"
    assert second.data["todo_count"] == 1

    note.write_text("keep\n", encoding="utf-8")
    third = _migrate(tmp_path)
    assert third.outcome == "success"
    assert third.data["todo_count"] == 0


def test_rerun_keeps_launch_renames_of_the_first_run(tmp_path):
    import json

    launch = tmp_path / "robot" / "launch"
    launch.mkdir(parents=True)
    (launch / "robot.launch").write_text('<launch><node pkg="robot" type="node"/></launch>\n', encoding="utf-8")
    (launch / "gone.launch").write_text('<launch><node pkg="robot" type="node"/></launch>\n', encoding="utf-8")
    context = StageContext(tmp_path, "main", "ros2-jazzy", "baseline")
    service = MigrationService(RecordingGit(tmp_path), FileSystemAdapter(tmp_path))

    service.migrate(MigrationRequest(context, robot_id="robot_1"))
    (launch / "gone.launch.xml").unlink()  # its output no longer exists, so its rename is dropped
    service.migrate(MigrationRequest(context, robot_id="robot_1"))

    changes = json.loads((tmp_path / "migration" / "changes.json").read_text(encoding="utf-8"))["changes"]
    renames = {item["source_path"]: item["output_path"] for item in changes if item["source_path"] != item["output_path"]}
    assert renames == {"robot/launch/robot.launch": "robot/launch/robot.launch.xml"}


def test_migrate_switches_runner_nodes_off_in_rmf_mode(tmp_path):
    launch = tmp_path / "fleet" / "launch"
    launch.mkdir(parents=True)
    (launch / "robot.launch").write_text(
        '<launch>\n  <node pkg="fleet" type="mission_runner.py" name="mission_runner"/>\n'
        '  <node pkg="fleet" type="watcher.py" name="watcher"/>\n</launch>\n', encoding="utf-8")
    context = StageContext(tmp_path, "main", "ros2-jazzy", "baseline")
    service = MigrationService(RecordingGit(tmp_path), FileSystemAdapter(tmp_path))

    service.migrate(MigrationRequest(context, robot_id="robot_1"))
    text = (launch / "robot.launch.xml").read_text(encoding="utf-8")
    runner = next(line for line in text.splitlines() if "mission_runner" in line)
    watcher = next(line for line in text.splitlines() if "watcher" in line)
    assert 'unless="$(env DOCTOR_ROS_RMF_MODE 0)"' in runner
    assert "unless" not in watcher

    service.migrate(MigrationRequest(context, robot_id="robot_1"))  # a rerun does not add it twice
    assert (launch / "robot.launch.xml").read_text(encoding="utf-8").count("DOCTOR_ROS_RMF_MODE") == 1
