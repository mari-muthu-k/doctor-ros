"""Final F0-F3/F10 checkpoint over both ROS 1 Noetic fixtures."""

from __future__ import annotations

from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess

from doctor_ros.cli import ServiceContainer, main
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.ports.process import ProcessResult
from doctor_ros.services.analysis import AnalysisService
from doctor_ros.services.build import DEFAULT_JAZZY_IMAGE, BuildService
from doctor_ros.services.migration import MigrationService
from doctor_ros.services.scope import ScopeStatusProvider
from doctor_ros.mcp_server import MCPServer


FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "ros1_noetic"
EXPECTED_MIGRATION_FILES = {
    "migration/analysis.json",
    "migration/analysis.md",
    "migration/changes.json",
    "migration/changes.md",
    "migration/fleet/fleet-interface.yaml",
    "migration/migration-state.yaml",
}


class FakeJazzyRuntime:
    """Deterministic fake runtime that models image preparation and both build steps."""

    name = "docker"

    def __init__(self) -> None:
        self.image_inspections: list[str] = []
        self.image_builds: list[tuple[Path, str]] = []
        self.build_calls: list[tuple[str, object, dict[str, str], dict[str, object]]] = []

    def image_present(self, image: str) -> ProcessResult:
        self.image_inspections.append(image)
        return ProcessResult("docker", ("image", "inspect", image), 1, stderr="not present")

    def pull_or_verify(self, image: str) -> ProcessResult:
        return ProcessResult("docker", ("pull", image), 0)

    def build_image(self, dockerfile: Path, image: str) -> ProcessResult:
        self.image_builds.append((Path(dockerfile), image))
        return ProcessResult("docker", ("build", "--tag", image, str(dockerfile)), 0, duration_seconds=0.1)

    def run_build(self, image, layout, env, **kwargs):
        self.build_calls.append((image, layout, dict(env), dict(kwargs)))
        return (
            ProcessResult(
                "docker",
                ("run", image, "bash", "-lc", "source /opt/ros/jazzy/setup.bash && rosdep install --from-paths src --ignore-src -y"),
                0,
                stdout="rosdep ok",
                duration_seconds=0.1,
            ),
            ProcessResult(
                "docker",
                ("run", image, "bash", "-lc", "source /opt/ros/jazzy/setup.bash && colcon build"),
                0,
                stdout="colcon ok",
                duration_seconds=0.2,
            ),
        )


def _git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        ("git", *arguments), cwd=root, text=True, capture_output=True, check=True
    )
    return result.stdout.strip()


def _fixture_repository(tmp_path: Path) -> Path:
    root = tmp_path / "migration-repository"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    source = root / "src"
    source.mkdir()
    for package in ("python_fleet_bot", "cpp_fleet_bot"):
        shutil.copytree(FIXTURE_ROOT / package, source / package)
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "ROS 1 Noetic fixture baseline")
    _git(root, "branch", "-M", "main")
    return root


def _service_factory(runtimes: list[FakeJazzyRuntime]):
    def factory(root: Path) -> ServiceContainer:
        git = GitRepositoryAdapter(root)
        runtime = FakeJazzyRuntime()
        runtimes.append(runtime)
        return ServiceContainer(
            AnalysisService(git),
            MigrationService(git),
            BuildService(git, container_runtime=runtime),
            ScopeStatusProvider(),
        )

    return factory


def _cli_json(root: Path, command: str, factory, capsys, *, expected_codes=(0,)) -> dict:
    # main() is the real argparse/dispatch adapter; the factory only replaces
    # Docker so this checkpoint never requires a host ROS or container runtime.
    code = main([command, "--repository", str(root), "--json"], service_factory=factory)
    output = json.loads(capsys.readouterr().out)
    assert code in expected_codes
    return output


def test_complete_fixture_flow_is_branch_safe_deterministic_and_mcp_callable(tmp_path, capsys):
    root = _fixture_repository(tmp_path)
    source_head = _git(root, "rev-parse", "main")
    source_files = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in (root / "src").rglob("*")
        if path.is_file()
    }
    runtimes: list[FakeJazzyRuntime] = []
    factory = _service_factory(runtimes)

    # Analyze from main: setup creates the recorded branch, and only the exact
    # analysis artifacts plus committed setup state may be generated.
    analyze_output = _cli_json(root, "analyze", factory, capsys)
    assert analyze_output["outcome"] == "success"
    assert analyze_output["migration_branch"] == "ros2-jazzy"
    assert _git(root, "log", "-2", "--format=%s").splitlines() == [
        "analyze: success", "setup: success"
    ]
    assert _git(root, "status", "--porcelain") == ""
    assert {path.relative_to(root).as_posix() for path in (root / "migration").rglob("*") if path.is_file()} == {
        "migration/analysis.json",
        "migration/analysis.md",
        "migration/fleet/fleet-interface.yaml",
        "migration/migration-state.yaml",
    }
    fleet_artifact = (root / "migration/fleet/fleet-interface.yaml").read_text()
    assert "robot_1" in fleet_artifact
    assert "shared_ros_master" in fleet_artifact
    assert "/robot_1" in fleet_artifact

    # The source branch retains its original HEAD and has no generated output.
    _git(root, "checkout", "-q", "main")
    assert _git(root, "rev-parse", "HEAD") == source_head
    assert _git(root, "status", "--porcelain") == ""
    assert not (root / "migration").exists()

    # Migrate from main so StageCommitter must select the recorded branch.
    migrate_output = _cli_json(root, "migrate", factory, capsys, expected_codes=(0, 1))
    assert migrate_output["outcome"] in {"success", "incomplete"}
    assert migrate_output["migration_branch"] == "ros2-jazzy"
    assert _git(root, "log", "-1", "--pretty=%s") == f"migrate: {migrate_output['outcome']}"
    assert _git(root, "status", "--porcelain") == ""
    assert EXPECTED_MIGRATION_FILES <= {
        path.relative_to(root).as_posix() for path in (root / "migration").rglob("*") if path.is_file()
    }
    assert not any(path.relative_to(root).as_posix().startswith("migration/") for path in (root / "src").rglob("*"))

    python_source = (root / "src/python_fleet_bot/scripts/fleet_navigation.py").read_text()
    cpp_source = (root / "src/cpp_fleet_bot/src/fleet_listener.cpp").read_text()
    assert "class FleetNavigation(Node):" in python_source
    assert "super().__init__('fleet_navigation')" in python_source
    # tree-sitter-cpp is a required dependency, so C++ is always parsed.
    assert not any(item["code"] == "cpp_parser_unavailable" for item in migrate_output["diagnostics"])
    assert "#include <rclcpp/rclcpp.hpp>" in cpp_source
    assert "cpp_fleet_bot::msg::RobotStatus status;" in cpp_source
    # Node-structure changes are left for a human/Kiro, so migration is incomplete.
    assert migrate_output["outcome"] == "incomplete"
    assert '<package format="3">' in (root / "src/python_fleet_bot/package.xml").read_text()
    cmake = (root / "src/cpp_fleet_bot/CMakeLists.txt").read_text()
    assert "rosidl_generate_interfaces(${PROJECT_NAME}" in cmake and "catkin" not in cmake
    # Group-level <rosparam load> has no deterministic ROS 2 form: preserved.
    launch_relative = "src/python_fleet_bot/launch/fleet_robot.launch"
    assert (root / launch_relative).read_bytes() == source_files[launch_relative]
    applications = migrate_output["data"]["applications"]
    interface_records = [item for item in applications if item["rule_id"] == "interfaces.rosidl"]
    assert interface_records and all(item["status"] == "unchanged" for item in interface_records)
    # A record only says "changed" when the file's bytes actually changed.
    for item in applications:
        if item["status"] == "changed":
            assert (root / item["source_path"]).read_bytes() != source_files[item["source_path"]], item
    assert migrate_output["data"]["applied_rule_ids"] == sorted(migrate_output["data"]["applied_rule_ids"])
    todo_paths = {todo["source_path"] for todo in migrate_output["data"]["todos"]}
    assert {"src/cpp_fleet_bot/src/fleet_listener.cpp", "src/python_fleet_bot/scripts/fleet_navigation.py", launch_relative} <= todo_paths
    assert all({"rule_id", "source_path", "reason"} <= set(todo) for todo in migrate_output["data"]["todos"])

    # Build from main again. The fake runtime still exercises the real image,
    # layout, artifact policy, stage commit, and build-log orchestration.
    _git(root, "checkout", "-q", "main")
    build_output = _cli_json(root, "build", factory, capsys)
    assert build_output["outcome"] == "success"
    assert build_output["migration_branch"] == "ros2-jazzy"
    assert _git(root, "log", "-1", "--pretty=%s") == "build: success"
    assert _git(root, "status", "--porcelain") == ""

    build_log = json.loads((root / "migration/logs/build.json").read_text())
    assert build_log["runtime"] == "docker"
    assert build_log["image"] == DEFAULT_JAZZY_IMAGE
    assert build_log["layout"]["kind"] == "catkin_workspace"
    assert build_log["container_source_path"] == "/ws/src"
    assert build_log["output_location"]["mode"] == "external_volume"
    assert "rosdep install --from-paths src --ignore-src -y" in build_log["rosdep_command"]
    assert "colcon build" in build_log["colcon_command"]
    assert build_log["automatic_fix_attempts"] == 0
    assert (root / "migration/logs/build.json").is_file()
    assert "apt-get update" in runtimes[-1].image_builds[0][0].read_text()
    assert "rosdep update" in runtimes[-1].image_builds[0][0].read_text()
    assert all(str(root) not in command for command in (build_log["rosdep_command"], build_log["colcon_command"]))

    # All generated files stay inside migration/, while all migrated source
    # replacements remain at their original source paths and are committed.
    expected_after_build = EXPECTED_MIGRATION_FILES | {"migration/logs/build.json"}
    actual_after_build = {
        path.relative_to(root).as_posix() for path in (root / "migration").rglob("*") if path.is_file()
    }
    assert actual_after_build == expected_after_build
    assert any(
        (root / relative).read_bytes() != content
        for relative, content in source_files.items()
        if relative.endswith((".py", ".cpp", ".xml")) or relative.endswith(("package.xml", "CMakeLists.txt"))
    )

    # Repeated migration is a clean, deterministic no-op/equivalent outcome.
    repeat_migrate = _cli_json(root, "migrate", factory, capsys, expected_codes=(0, 1))
    assert repeat_migrate["outcome"] == migrate_output["outcome"]
    assert _git(root, "status", "--porcelain") == ""

    # Exercise the actual local stdio protocol and exact MCP tool surface.
    requests = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "deploy", "arguments": {"repository": str(root), "target": "aws"}},
        }),
    ]) + "\n"
    stream = StringIO()
    assert MCPServer().run(StringIO(requests), stream) == 0
    responses = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert responses[0]["result"]["serverInfo"]["name"] == "doctor-ros-mcp"
    assert [tool["name"] for tool in responses[1]["result"]["tools"]] == [
        "analyze", "migrate", "build", "verify", "fleet_config", "deploy"
    ]
    mcp_deploy = responses[2]["result"]["structuredContent"]
    assert mcp_deploy["outcome"] == "failure"
    assert mcp_deploy["tool"] == "deploy"
    assert "scope_status" not in mcp_deploy
    assert mcp_deploy["diagnostics"][0]["code"] == "deploy_target_unsupported"
    assert _git(root, "status", "--porcelain") == ""

    # The source branch still has the baseline tree and no migration outputs.
    _git(root, "checkout", "-q", "main")
    assert _git(root, "rev-parse", "HEAD") == source_head
    assert _git(root, "status", "--porcelain") == ""
    assert _git(root, "diff", "--name-only", source_head, "--", "src") == ""
    assert not (root / "migration").exists()
    assert not list(root.glob("build"))
    assert not list(root.glob("install"))
    assert not list(root.glob("log"))
