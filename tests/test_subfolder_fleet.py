"""Bug condition exploration tests for defect A: a fleet in a subfolder of a Git repo.

Spec: .kiro/specs/9-example-fleet-run-fixes (task 1). Real Git repositories under
``tmp_path`` and the public MCP and CLI entry points are used. These tests are
expected to FAIL on unfixed code (stray ``<fleet>/.git``, ``stage_failed`` with a
pathspec error, leftover state read, no confirmation step).

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.10, 2.11**
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess

import pytest

from doctor_ros import cli
from doctor_ros.domain.models import SetupState
from doctor_ros.mcp_server import dispatch_tool

CONFIRMATION = "subfolder_confirmation_required"

SCRIPT = (
    "import rospy\n"
    "from std_msgs.msg import String\n"
    "rospy.init_node('monitor')\n"
    "rospy.Subscriber('/status', String, lambda msg: None)\n"
)


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)
    return completed.stdout.strip()


def _repo_with_fleets(tmp_path: Path, name: str = "repo", fleets=("fleet",)) -> Path:
    root = tmp_path / name
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    (root / "README.md").write_text("source\n")
    for fleet in fleets:
        (root / fleet).mkdir()
        (root / fleet / "fleet_monitor.py").write_text(SCRIPT)
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "initial")
    _git(root, "branch", "-M", "main")
    return root


def _repo_state(root: Path) -> tuple[str, str, str]:
    return (
        _git(root, "branch", "--list", "--format=%(refname:short)"),
        _git(root, "status", "--porcelain", "--untracked-files=all"),
        _git(root, "rev-parse", "HEAD"),
    )


def _codes(payload) -> list[str]:
    return [item.get("code") for item in payload.get("diagnostics", [])]


def _analyze(fleet: Path, **extra):
    return dispatch_tool("analyze", {"repository": str(fleet), **extra})


def _state_files(root: Path) -> list[Path]:
    base = root / ".git" / "doctor-ros"
    return sorted(base.rglob("state.yaml")) if base.exists() else []


def test_mcp_unconfirmed_subfolder_changes_nothing_and_asks_for_confirmation(tmp_path):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"
    before = _repo_state(root)

    payload = _analyze(fleet)

    assert payload["outcome"] == CONFIRMATION, payload
    assert payload["completed"] is False
    data = payload["data"]
    assert Path(data["git_top_level"]).resolve() == root.resolve()
    assert data["fleet_prefix"] == "fleet"
    assert data["proposed_migration_branch"] == "ros2-jazzy"
    assert not (fleet / ".git").exists(), "stray fleet/.git was created"
    assert _repo_state(root) == before
    assert not (fleet / "migration").exists()


def test_mcp_confirmed_subfolder_commits_only_fleet_paths_and_keeps_state_in_real_git_dir(tmp_path):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"
    (root / "outside.txt").write_text("not part of the fleet\n")

    first = _analyze(fleet)
    assert first["outcome"] == CONFIRMATION, first
    payload = _analyze(fleet, confirm_subfolder=True)

    assert "stage_failed" not in _codes(payload), payload
    assert payload["outcome"] in ("success", "incomplete"), payload
    assert not (fleet / ".git").exists(), "stray fleet/.git was created"
    changed = _git(root, "diff", "--name-only", "main..ros2-jazzy").splitlines()
    assert changed, "no artifacts were committed"
    assert all(name.startswith("fleet/") for name in changed), changed
    assert "migration/analysis.json" not in changed
    assert (fleet / "migration" / "analysis.json").is_file()
    assert _git(root, "status", "--porcelain", "--untracked-files=all", "--", "fleet") == ""
    assert "?? outside.txt" in _git(root, "status", "--porcelain", "--untracked-files=all")
    states = _state_files(root)
    assert states and all("fleets" in item.parts for item in states), states


def test_confirmed_subfolder_is_not_asked_again_on_rerun(tmp_path):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"
    assert _analyze(fleet)["outcome"] == CONFIRMATION
    _analyze(fleet, confirm_subfolder=True)

    rerun = _analyze(fleet)

    assert rerun["outcome"] != CONFIRMATION, rerun
    assert not (fleet / ".git").exists()


def test_record_of_a_deleted_migration_branch_is_backed_up_and_setup_starts_fresh(tmp_path):
    from datetime import date

    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"
    assert _analyze(fleet)["outcome"] == CONFIRMATION
    _analyze(fleet, confirm_subfolder=True)
    (record,) = [path.parent for path in _state_files(root)]
    _git(root, "checkout", "-q", "main")
    _git(root, "branch", "-D", "ros2-jazzy")

    payload = _analyze(fleet)

    assert "migration_branch_missing" not in _codes(payload), payload
    assert payload["outcome"] in ("success", "incomplete"), payload
    backup = root / ".git" / "doctor-ros-backup" / f"{record.name}-{date.today().isoformat()}"
    assert (backup / "state.yaml").is_file()
    assert "ros2-jazzy" in _git(root, "branch", "--list", "--format=%(refname:short)").splitlines()
    assert [path.parent.name for path in _state_files(root)] == [record.name]
    note = payload["data"]["stale_record_moved"]
    assert "\n" not in note and "ros2-jazzy" in note and backup.name in note


def test_second_subfolder_asks_once_and_conflicts_with_first_fleets_branch(tmp_path):
    root = _repo_with_fleets(tmp_path, fleets=("fleet_a", "fleet_b"))
    fleet_a, fleet_b = root / "fleet_a", root / "fleet_b"
    assert _analyze(fleet_a)["outcome"] == CONFIRMATION
    first = _analyze(fleet_a, confirm_subfolder=True)
    assert first["migration_branch"] == "ros2-jazzy", first

    # Fleet B still asks once, even though fleet A was confirmed.
    ask = _analyze(fleet_b)
    assert ask["outcome"] == CONFIRMATION, ask

    # Active branch is fleet A's migration branch: setup refuses and changes nothing.
    before = _repo_state(root)
    refused = _analyze(fleet_b, confirm_subfolder=True)
    assert refused["outcome"] != "success", refused
    assert "migration_branch_selection_required" in _codes(refused), refused
    assert _repo_state(root) == before

    # From the source branch the default branch name belongs to fleet A: conflict names the owner.
    _git(root, "checkout", "-q", "main")
    conflict = _analyze(fleet_b, confirm_subfolder=True)
    assert "migration_branch_selection_required" in _codes(conflict), conflict
    assert conflict["data"]["owner_fleet_prefix"] == "fleet_a"

    # A different branch name works and gets its own state record.
    other = _analyze(fleet_b, confirm_subfolder=True, branch="ros2-jazzy-b")
    assert other["migration_branch"] == "ros2-jazzy-b", other
    assert len(_state_files(root)) == 2
    assert not (fleet_a / ".git").exists() and not (fleet_b / ".git").exists()


def test_leftover_git_folder_is_not_read_named_in_message_and_never_deleted(tmp_path):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"
    leftover = fleet / ".git"
    (leftover / "doctor-ros").mkdir(parents=True)
    stale = SetupState(1, "main", "stale-branch", "abc123", True, True).to_yaml()
    (leftover / "doctor-ros" / "state.yaml").write_text(stale)
    before = _repo_state(root)

    payload = _analyze(fleet)

    assert payload["outcome"] == CONFIRMATION, payload
    assert payload.get("migration_branch") != "stale-branch"
    serialized = json.dumps(payload)
    # json.dumps escapes Windows backslashes, so compare against the escaped form too.
    assert (
        str(leftover) in serialized
        or leftover.as_posix() in serialized
        or json.dumps(str(leftover))[1:-1] in serialized
    )
    assert Path(payload["data"]["leftover_git_dir"]).resolve() == leftover.resolve()
    assert _repo_state(root) == before

    confirmed = _analyze(fleet, confirm_subfolder=True)
    assert confirmed["migration_branch"] == "ros2-jazzy", confirmed
    assert (leftover / "doctor-ros" / "state.yaml").read_text() == stale
    assert sorted(item.name for item in leftover.iterdir()) == ["doctor-ros"]


def _run_cli(capsys, *argv: str) -> tuple[int, dict]:
    code = cli.main(["--json", *argv])
    out = capsys.readouterr().out.strip().splitlines()
    return code, json.loads(out[-1])


def test_cli_non_interactive_without_yes_returns_confirmation_and_changes_nothing(tmp_path, capsys):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"
    before = _repo_state(root)

    code, payload = _run_cli(capsys, "analyze", "--repository", str(fleet))

    assert payload["outcome"] == CONFIRMATION, payload
    assert code == 1
    assert _repo_state(root) == before
    assert not (fleet / ".git").exists()


def test_cli_yes_proceeds_without_prompting(tmp_path, capsys):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"

    _code, payload = _run_cli(capsys, "analyze", "--repository", str(fleet), "--yes")

    assert payload["outcome"] in ("success", "incomplete"), payload
    assert "stage_failed" not in _codes(payload)
    assert not (fleet / ".git").exists()
    assert _git(root, "branch", "--show-current") == "ros2-jazzy"


def test_cli_yes_before_the_subcommand_proceeds_without_prompting(tmp_path, capsys):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"

    code = cli.main(["--json", "--yes", "--repository", str(fleet), "analyze"])
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])

    assert payload["outcome"] in ("success", "incomplete"), payload
    assert code in (0, 1)
    assert _git(root, "branch", "--show-current") == "ros2-jazzy"


class _FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_cli_interactive_prompt_accepts_y_and_proceeds(tmp_path, capsys, monkeypatch):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"
    monkeypatch.setattr("sys.stdin", _FakeTty("y\n"))

    cli.main(["analyze", "--repository", str(fleet)])
    captured = capsys.readouterr()

    assert "[y/N]" in captured.err
    assert "Fleet prefix: fleet" in captured.err
    assert captured.out.startswith("analyze: ")
    assert "subfolder_confirmation_required" not in captured.out
    assert _git(root, "branch", "--show-current") == "ros2-jazzy"
    assert not (fleet / ".git").exists()


def test_cli_interactive_prompt_declined_changes_nothing_and_exits_1(tmp_path, capsys, monkeypatch):
    root = _repo_with_fleets(tmp_path)
    fleet = root / "fleet"
    before = _repo_state(root)
    monkeypatch.setattr("sys.stdin", _FakeTty("\n"))

    code = cli.main(["analyze", "--repository", str(fleet)])
    captured = capsys.readouterr()

    assert code == 1
    assert "[y/N]" in captured.err
    assert "analyze: subfolder_confirmation_required" in captured.out
    assert _repo_state(root) == before
    assert not (fleet / ".git").exists()


def test_cli_json_never_prompts_even_on_a_tty(tmp_path, capsys, monkeypatch):
    root = _repo_with_fleets(tmp_path)
    before = _repo_state(root)
    monkeypatch.setattr("sys.stdin", _FakeTty("y\n"))

    code, payload = _run_cli(capsys, "analyze", "--repository", str(root / "fleet"))

    assert code == 1 and payload["outcome"] == CONFIRMATION
    assert _repo_state(root) == before


def test_cli_and_mcp_agree_on_confirmation_outcome(tmp_path, capsys):
    mcp_root = _repo_with_fleets(tmp_path, "mcp_repo")
    cli_root = _repo_with_fleets(tmp_path, "cli_repo")

    mcp_payload = _analyze(mcp_root / "fleet")
    _code, cli_payload = _run_cli(capsys, "analyze", "--repository", str(cli_root / "fleet"))

    assert mcp_payload["outcome"] == cli_payload["outcome"] == CONFIRMATION
    assert _codes(mcp_payload) == _codes(cli_payload) == [CONFIRMATION]
    assert mcp_payload["data"]["fleet_prefix"] == cli_payload["data"]["fleet_prefix"] == "fleet"


def test_missing_repository_is_identical_in_cli_and_mcp(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = tmp_path / "plain"
    plain.mkdir()

    mcp_payload = _analyze(plain)
    _code, cli_payload = _run_cli(capsys, "analyze", "--repository", str(plain))

    assert _codes(mcp_payload) == _codes(cli_payload) == ["missing_repository"]
    assert mcp_payload["diagnostics"][0]["message"] == cli_payload["diagnostics"][0]["message"]
    assert not (plain / ".git").exists()


def test_mcp_leftover_without_enclosing_repo_is_missing_repository(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    fleet = tmp_path / "plain" / "fleet"
    (fleet / ".git" / "doctor-ros").mkdir(parents=True)

    payload = _analyze(fleet)

    assert _codes(payload) == ["missing_repository"], payload


# --- Requirement 2.8 for a fleet in a subfolder (spec task 2, extra coverage) ---------------
# Real Git adapter on ``<repo>/fleet``; container runtimes are fakes. Expected to FAIL on
# unfixed code (baseline worktree root, build .gitignore lookup, stage pathspecs).
#
# **Validates: Requirements 2.8**

from doctor_ros.domain.baseline import EndpointInfo, GoalOutcome, RosGraph  # noqa: E402
from doctor_ros.domain.deploy import DeployRequest  # noqa: E402
from doctor_ros.domain.fleet_profile import FleetConfigRequest  # noqa: E402
from doctor_ros.domain.models import (  # noqa: E402
    BuildConfiguration,
    BuildRequest,
    InterfaceEndpoint,
    RobotInterface,
    SourceLocation,
    StageContext,
)
from doctor_ros.ports.filesystem import FileSystemAdapter  # noqa: E402
from doctor_ros.ports.git import GitRepositoryAdapter  # noqa: E402
from doctor_ros.ports.ros import BaselineObservation  # noqa: E402
from doctor_ros.services.baseline import BaselineService  # noqa: E402
from doctor_ros.services.build import BuildService  # noqa: E402
from doctor_ros.services.deploy import DeployService  # noqa: E402
from doctor_ros.services.fleet_config import FleetConfigService  # noqa: E402
from doctor_ros.services.report import REPORT_PATH, ReportRefresher  # noqa: E402
from doctor_ros.services.staging import StageCommitter  # noqa: E402
from fakes.deploy import write_deploy_repo  # noqa: E402
from fakes.fleet import write_fleet_repo  # noqa: E402
from fakes.verify import FakeBaselineRecorder, RecordingRuntime  # noqa: E402
from test_build import FakeRuntime as FakeBuildRuntime  # noqa: E402


def _commit_all_on_migration_branch(root: Path) -> str:
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    (root / "README.md").write_text("source\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "initial")
    _git(root, "branch", "-M", "main")
    baseline = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-qb", "ros2-jazzy")
    return baseline


def _init_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    return root


def _files_in_head_commit(root: Path) -> list[str]:
    return _git(root, "show", "--name-only", "--pretty=format:", "HEAD").splitlines()


def test_baseline_worktree_workspace_is_the_fleet_folder_inside_the_worktree(tmp_path):
    root = _init_repo(tmp_path)
    fleet = root / "fleet"
    (fleet / "launch").mkdir(parents=True)
    (fleet / "package.xml").write_text("<package><name>fleet_bot</name></package>\n")
    (fleet / "launch" / "fleet.launch").write_text("<launch/>\n")
    baseline = _commit_all_on_migration_branch(root)
    seen = {}

    def observe(plan):
        seen["worktree_name"] = plan.worktree.name
        seen["has_package"] = (plan.worktree / "package.xml").is_file()
        seen["layout"] = plan.layout
        graph = RosGraph(frozenset({"/n"}), {}, {}, {})
        return BaselineObservation(graph, None, (GoalOutcome("g", 1, True, 1.0, 1.0),), log_text="ok\n")

    recorder = FakeBaselineRecorder(observe)
    service = BaselineService(
        GitRepositoryAdapter(fleet), FileSystemAdapter(fleet),
        recorder=recorder, container_runtime=RecordingRuntime(),
    )
    location = SourceLocation("node.py", 1, 1)
    robot = RobotInterface("robot_1", endpoints=(
        InterfaceEndpoint("topic", "battery", "std_msgs/Bool", {}, "robot_1", "robot", location),
    ))

    service.record(StageContext(fleet, "main", "ros2-jazzy", baseline), robot, analysis={"inventory": []})

    assert seen["worktree_name"] == "fleet", seen
    assert seen["has_package"] is True, seen
    assert seen["layout"] is not None and seen["layout"].kind == "single_package", seen


def test_build_reads_gitignore_from_the_git_top_level_for_a_subfolder_fleet(tmp_path):
    root = _init_repo(tmp_path)
    fleet = root / "fleet"
    fleet.mkdir()
    (fleet / "package.xml").write_text('<package format="2"><name>robot</name></package>\n')
    (root / ".gitignore").write_text("build/\ninstall/\nlog/\n")
    _commit_all_on_migration_branch(root)
    runtime = FakeBuildRuntime()

    result = BuildService(GitRepositoryAdapter(fleet), container_runtime=runtime).build(
        BuildRequest(
            StageContext(fleet, "main", "ros2-jazzy", "baseline"),
            BuildConfiguration("docker", "custom:jazzy", fleet, output_mode="gitignored_paths"),
        )
    )

    assert not any("gitignored_paths requires" in d.message for d in result.diagnostics), result.diagnostics
    assert "stage_failed" not in _codes(result.to_dict()), result.diagnostics
    assert result.outcome == "success", result.diagnostics
    assert runtime.build_calls and runtime.build_calls[0][3]["output_mode"] == "gitignored_paths"
    assert all(name.startswith("fleet/") for name in _files_in_head_commit(root))


def test_fleet_config_outputs_are_committed_under_the_fleet_prefix(tmp_path):
    root = _init_repo(tmp_path)
    fleet = write_fleet_repo(root / "fleet")
    _commit_all_on_migration_branch(root)
    (root / "outside.txt").write_text("not part of the fleet\n")

    service = FleetConfigService(GitRepositoryAdapter(fleet))
    result = service.fleet_config(FleetConfigRequest(
        StageContext(fleet, "main", "ros2-jazzy", "baseline"), ("docs/fleet.xlsx",),
    ))

    assert "stage_failed" not in {d.code for d in result.diagnostics}, result.diagnostics
    assert result.outcome == "success" and result.committed, result.diagnostics
    committed = _files_in_head_commit(root)
    assert "fleet/migration/fleet/fleet-config.json" in committed, committed
    assert all(name.startswith("fleet/") for name in committed), committed
    assert "?? outside.txt" in _git(root, "status", "--porcelain", "--untracked-files=all")


def test_deploy_outputs_are_committed_under_the_fleet_prefix(tmp_path):
    root = _init_repo(tmp_path)
    stacks = {"alpha": "ros1_move_base", "bravo": "ros1_move_base"}
    fleet = write_deploy_repo(root / "fleet", stacks, {"alpha": "PASS", "bravo": "PASS"})
    _commit_all_on_migration_branch(root)

    result = DeployService(GitRepositoryAdapter(fleet)).deploy(
        DeployRequest(StageContext(fleet, "main", "ros2-jazzy", "baseline"), "site")
    )

    assert "stage_failed" not in {d.code for d in result.diagnostics}, result.diagnostics
    assert result.outcome == "success" and result.committed, result.diagnostics
    committed = _files_in_head_commit(root)
    assert "fleet/migration/deploy/deploy.json" in committed, committed
    assert all(name.startswith("fleet/") for name in committed), committed


def test_report_is_written_and_committed_under_the_fleet_prefix(tmp_path):
    root = _init_repo(tmp_path)
    fleet = root / "fleet"
    fleet.mkdir()
    (fleet / "package.xml").write_text("<package><name>fleet_bot</name></package>\n")
    _commit_all_on_migration_branch(root)
    committer = StageCommitter(
        GitRepositoryAdapter(fleet), report_refresher=ReportRefresher(FileSystemAdapter(fleet))
    )

    result = committer.commit(StageContext(fleet, "main", "ros2-jazzy", "baseline"), "deploy", "failure")

    assert result.committed, result.diagnostics
    assert result.data["report"]["code"] is None, result.data["report"]
    assert (fleet / REPORT_PATH).is_file()
    tracked = _git(root, "ls-files").splitlines()
    assert f"fleet/{REPORT_PATH}" in tracked, tracked
    assert _git(root, "status", "--porcelain", "--untracked-files=all", "--", "fleet") == ""
