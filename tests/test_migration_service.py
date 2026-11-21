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
        "robot/setup.py", "robot/launch/robot.launch", "robot/node.py",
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
