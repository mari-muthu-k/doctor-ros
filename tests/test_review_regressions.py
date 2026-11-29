"""Regression tests for the PR #3 review findings (H1, M2-M6)."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess

import pytest

from doctor_ros.domain.models import SetupRequest
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.setup import SetupService


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ("git", *args), cwd=root, capture_output=True, check=True, encoding="utf-8"
    )
    return completed.stdout.strip()


def _real_repo(tmp_path: Path, name: str = "repo") -> Path:
    root = tmp_path / name
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    _git(root, "config", "core.autocrlf", "false")
    (root / "README.md").write_text("source\n")
    _git(root, "add", "README.md")
    _git(root, "commit", "-qm", "initial")
    _git(root, "branch", "-M", "main")
    return root


def _install_failing_pre_commit(root: Path) -> Path:
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_bytes(b"#!/bin/sh\nexit 1\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return hook


# --- H1: setup rollback restores a clean repository -------------------------


def test_h1_failed_setup_commit_leaves_clean_source_branch(tmp_path):
    root = _real_repo(tmp_path)
    baseline = _git(root, "rev-parse", "HEAD")
    hook = _install_failing_pre_commit(root)

    result = SetupService(GitRepositoryAdapter(root)).prepare(SetupRequest(root))

    assert result.outcome == "failure"
    assert any(d.code == "migration_branch_selection_failed" for d in result.diagnostics)
    assert not any(d.code == "rollback_failed" for d in result.diagnostics)
    assert _git(root, "status", "--porcelain") == ""
    assert _git(root, "branch", "--show-current") == "main"
    assert _git(root, "rev-parse", "HEAD") == baseline
    assert _git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads") == "main"

    # AC1.3: a later setup is not rejected as dirty.
    hook.unlink()
    retry = SetupService(GitRepositoryAdapter(root)).prepare(SetupRequest(root))
    assert retry.outcome == "success", [d.code for d in retry.diagnostics]
    assert retry.migration_branch == "ros2-jazzy"


def test_h1_restore_after_commit_on_checked_out_branch_matches_head(tmp_path):
    root = _real_repo(tmp_path)
    adapter = GitRepositoryAdapter(root)
    snapshot = adapter.snapshot()
    (root / "README.md").write_text("changed\n")
    (root / "added.txt").write_text("added\n")
    _git(root, "add", "README.md", "added.txt")
    _git(root, "commit", "-qm", "moved")

    adapter.restore(snapshot)

    assert _git(root, "rev-parse", "HEAD") == snapshot.head_commit
    assert _git(root, "status", "--porcelain", "--untracked-files=all") == ""
    assert (root / "README.md").read_text() == "source\n"


# --- M2: shared branch-name validation and option-safe git argv -------------

from doctor_ros.domain.branches import InvalidBranchName, validate_branch_name  # noqa: E402


BRANCH_CASES = (
    "ros2-jazzy", "feature/ros2", "team/a.b", "v1_2", "-f", "--force", "a b", "a..b",
    "a/", "a.", "a.lock", "a/.hidden", ".hidden", "a//b", "a~b", "a^b", "a:b", "a?b",
    "a*b", "a[b", "a\\b", "a@{b", "a\tb", "", " ", "x\x7fy",
)


def test_m2_validator_rejects_head_shorthand():
    # ``git check-ref-format --branch @`` expands ``@`` to HEAD; it is never a branch name.
    with pytest.raises(InvalidBranchName):
        validate_branch_name("@")


@pytest.mark.parametrize("name", BRANCH_CASES)
def test_m2_validator_matches_git_check_ref_format(tmp_path, name):
    git_ok = subprocess.run(
        ("git", "check-ref-format", "--branch", name), cwd=tmp_path, capture_output=True
    ).returncode == 0 and not name.startswith("-")
    try:
        validate_branch_name(name)
        ours = True
    except InvalidBranchName:
        ours = False
    assert ours is git_ok


class _RecordingAnalysis:
    def __init__(self):
        self.calls = []

    def analyze(self, request):
        self.calls.append(request)
        raise AssertionError("analysis must not run for an invalid branch")


def test_m2_mcp_analyze_rejects_option_branch_before_service_call(tmp_path):
    from doctor_ros.mcp_server import MCPError, ServiceContainer, dispatch_tool

    analysis = _RecordingAnalysis()
    container = ServiceContainer(analysis, None, None, None)
    with pytest.raises(MCPError) as error:
        dispatch_tool("analyze", {"repository": str(tmp_path), "branch": "-f"}, container)
    assert error.value.code == -32602
    assert error.value.data == {"code": "invalid_branch"}
    assert analysis.calls == []


def test_m2_cli_analyze_rejects_option_branch_before_service_call(tmp_path, capsys):
    from doctor_ros.cli import ServiceContainer, main

    analysis = _RecordingAnalysis()
    code = main(
        ["analyze", "--repository", str(tmp_path), "--branch=-f", "--json"],
        services=ServiceContainer(analysis, None, None, None),
    )
    assert code != 0
    assert "invalid_branch" in capsys.readouterr().out
    assert analysis.calls == []


def test_m2_real_mcp_analyze_with_option_branch_changes_nothing(tmp_path):
    from doctor_ros.mcp_server import MCPError, dispatch_tool

    root = _real_repo(tmp_path)
    _git(root, "branch", "ros2-jazzy")
    before = (
        _git(root, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads"),
        _git(root, "rev-parse", "HEAD"),
    )
    with pytest.raises(MCPError):
        dispatch_tool("analyze", {"repository": str(root), "branch": "-f"})
    after = (
        _git(root, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads"),
        _git(root, "rev-parse", "HEAD"),
    )
    assert after == before
    assert _git(root, "status", "--porcelain") == ""


def test_m2_setup_service_rejects_invalid_branch_without_git_calls(tmp_path):
    class NoGit:
        root = tmp_path

        def __getattr__(self, name):
            raise AssertionError(f"git.{name} must not be called")

    class NoFs:
        root = tmp_path

        def __getattr__(self, name):
            raise AssertionError(f"filesystem.{name} must not be called")

    result = SetupService(NoGit(), NoFs()).prepare(SetupRequest(tmp_path, "-f"))
    assert result.outcome == "failure"
    assert [d.code for d in result.diagnostics] == ["invalid_branch"]


def test_m2_git_adapter_never_parses_branch_as_option(tmp_path):
    from doctor_ros.ports.git import GitOperationError

    root = _real_repo(tmp_path)
    adapter = GitRepositoryAdapter(root)
    head = adapter.head_commit()
    with pytest.raises(GitOperationError):
        adapter.create_branch("-f", head)
    from doctor_ros.domain.branches import InvalidBranchName

    with pytest.raises(InvalidBranchName):
        adapter.checkout("-f")
    assert adapter.local_branches() == frozenset({"main"})

    adapter.create_branch("feature/ros2", head)
    adapter.checkout("feature/ros2")
    assert adapter.active_branch() == "feature/ros2"


# --- E (spec 9-example-fleet-run-fixes): git 2.34 rejects --end-of-options on checkout ---
# Expected to FAIL on unfixed code. **Validates: Requirements 2.18**


class _Git234Runner:
    """Delegates to real git but fails ``checkout --end-of-options`` like git 2.34."""

    def __init__(self):
        from doctor_ros.ports.process import ProcessResult, ProcessRunner

        self._real = ProcessRunner()
        self._result = ProcessResult
        self.checkouts: list[tuple[str, ...]] = []

    def run(self, argv, **kwargs):
        values = tuple(argv)
        if values[:2] == ("git", "checkout"):
            self.checkouts.append(values[1:])
            if "--end-of-options" in values:
                return self._result(
                    "git", values[1:], exit_code=128,
                    stderr="fatal: only one reference expected, 2 given.\n",
                )
        return self._real.run(argv, **kwargs)


def test_e_checkout_does_not_use_end_of_options(tmp_path):
    root = _real_repo(tmp_path)
    runner = _Git234Runner()
    adapter = GitRepositoryAdapter(root, runner)
    adapter.create_branch("ros2-jazzy", adapter.head_commit())

    adapter.checkout("ros2-jazzy")

    assert runner.checkouts == [("checkout", "--quiet", "ros2-jazzy", "--")]
    assert adapter.active_branch() == "ros2-jazzy"


def test_e_setup_succeeds_on_git_234_checkout(tmp_path):
    root = _real_repo(tmp_path)

    result = SetupService(GitRepositoryAdapter(root, _Git234Runner())).prepare(SetupRequest(root))

    assert result.outcome == "success", result
    assert _git(root, "branch", "--show-current") == "ros2-jazzy"


# --- M3: an explicit state file must match the authoritative state ----------

from dataclasses import replace  # noqa: E402

from doctor_ros.domain.models import SetupState  # noqa: E402
from doctor_ros.ports.filesystem import FileSystemAdapter  # noqa: E402
from doctor_ros.services.staging import StageContextError, StageContextLoader  # noqa: E402


def _set_up_repo(tmp_path: Path) -> tuple[Path, SetupState]:
    root = _real_repo(tmp_path)
    result = SetupService(GitRepositoryAdapter(root)).prepare(SetupRequest(root))
    assert result.outcome == "success"
    state = SetupState.from_yaml((root / ".git/doctor-ros/state.yaml").read_text(encoding="utf-8"))
    return root, state


def _hostile_state_file(tmp_path: Path, state: SetupState) -> Path:
    hostile = replace(state, source_branch=state.migration_branch, migration_branch="main")
    path = tmp_path / "hostile-state.yaml"
    path.write_text(hostile.to_yaml(), encoding="utf-8")
    return path


def _repo_facts(root: Path) -> tuple[str, str, str]:
    return (
        _git(root, "branch", "--show-current"),
        _git(root, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads"),
        _git(root, "status", "--porcelain"),
    )


def test_m3_cli_rejects_state_file_naming_another_branch(tmp_path, capsys):
    from doctor_ros.cli import main

    root, state = _set_up_repo(tmp_path)
    hostile = _hostile_state_file(tmp_path, state)
    before = _repo_facts(root)
    code = main(["migrate", "--repository", str(root), "--state", str(hostile), "--json"])
    assert code != 0
    assert "invalid_stage_context" in capsys.readouterr().out
    assert _repo_facts(root) == before


def test_m3_mcp_rejects_state_file_naming_another_branch(tmp_path):
    from doctor_ros.mcp_server import MCPError, dispatch_tool

    root, state = _set_up_repo(tmp_path)
    hostile = _hostile_state_file(tmp_path, state)
    before = _repo_facts(root)
    with pytest.raises(MCPError) as error:
        dispatch_tool("migrate", {"repository": str(root), "state": str(hostile)})
    assert error.value.code == -32602
    assert error.value.data == {"code": "invalid_stage_context"}
    assert _repo_facts(root) == before


def test_m3_matching_state_file_is_accepted_by_cli_and_mcp(tmp_path):
    from doctor_ros import cli, mcp_server

    root, state = _set_up_repo(tmp_path)
    copy = tmp_path / "copy-state.yaml"
    copy.write_text(state.to_yaml(), encoding="utf-8")
    expected = StageContextLoader(FileSystemAdapter(root)).load(root)
    assert cli._load_context(root, copy) == expected
    assert mcp_server._load_context(root, str(copy)) == expected


@pytest.mark.parametrize(
    "change",
    [{"clean_working_tree": False}, {"setup_outcome": "failure"}, {"baseline_commit": "0" * 40}],
)
def test_m3_loader_rejects_unclean_failed_or_mismatched_override(tmp_path, change):
    root, state = _set_up_repo(tmp_path)
    loader = StageContextLoader(FileSystemAdapter(root))
    with pytest.raises(StageContextError):
        loader.load_with_override(root, replace(state, **change).to_yaml())


# --- M4: subprocess output is decoded as UTF-8 without raising --------------

import sys  # noqa: E402

from doctor_ros.ports.process import ProcessRunner  # noqa: E402


def test_m4_undecodable_stdout_does_not_raise():
    script = "import sys; sys.stdout.buffer.write(b'\\xff\\x81 ok \\xc3\\x9c\\n')"
    result = ProcessRunner().run((sys.executable, "-c", script))
    assert result.succeeded
    assert isinstance(result.stdout, str)
    assert "ok" in result.stdout
    assert "\u00dc" in result.stdout


def test_m4_timeout_with_undecodable_output_does_not_raise():
    script = (
        "import sys, time; sys.stdout.buffer.write(b'\\xff\\x81 partial\\n'); "
        "sys.stdout.flush(); time.sleep(30)"
    )
    result = ProcessRunner().run((sys.executable, "-c", script), timeout=2)
    assert result.timed_out
    assert isinstance(result.stdout, str)
    assert isinstance(result.stderr, str)


def test_m4_non_ascii_tracked_paths_round_trip_through_git_adapter(tmp_path):
    root = _real_repo(tmp_path)
    names = ("\u00dc.py", "\u00c1.py")
    for name in names:
        (root / name).write_text("x = 1\n", encoding="utf-8")
    _git(root, "add", "--", *names)
    _git(root, "commit", "-qm", "non-ascii")
    for name in names:
        (root / name).write_text("x = 2\n", encoding="utf-8")

    adapter = GitRepositoryAdapter(root)
    snapshot = adapter.snapshot()
    for name in names:
        assert name in snapshot.unstaged_paths
        assert snapshot.tracked_file_hashes[name] != "<missing>"
    assert set(names) <= set(adapter.dirty_paths())

    adapter.stage(names)
    staged = subprocess.run(
        ("git", "diff", "--cached", "--name-only", "-z"),
        cwd=root, capture_output=True, check=True,
    ).stdout.decode("utf-8").split("\0")
    assert set(names) <= set(staged)


# --- M5: UTF-8 stdio and byte-accurate Content-Length framing ---------------

import io  # noqa: E402
import json  # noqa: E402

from doctor_ros.mcp_server import MCPServer  # noqa: E402


def _framed(message: dict) -> bytes:
    body = json.dumps(message, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body


def _read_framed(data: bytes) -> list[dict]:
    messages = []
    while data:
        header, _, rest = data.partition(b"\r\n\r\n")
        length = int(header.split(b":", 1)[1])
        messages.append(json.loads(rest[:length].decode("utf-8")))
        data = rest[length:]
    return messages


def test_m5_framed_non_ascii_body_is_read_by_bytes():
    first = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"note": "Jos\u00e9 \u00fc \u2713"}}
    second = {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}}
    output = io.BytesIO()
    MCPServer().run(io.BytesIO(_framed(first) + _framed(second)), output)
    responses = _read_framed(output.getvalue())
    assert [item["id"] for item in responses] == [1, 2]
    assert all(item["result"] == {} for item in responses)


def test_m5_framed_input_through_text_stream_with_buffer():
    first = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"note": "\u00e9\u00e9\u00e9"}}
    second = {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}}
    stdin = io.TextIOWrapper(io.BytesIO(_framed(first) + _framed(second)), encoding="latin-1")
    raw_out = io.BytesIO()
    stdout = io.TextIOWrapper(raw_out, encoding="latin-1", write_through=True)
    MCPServer().run(stdin, stdout)
    stdout.flush()
    assert [item["id"] for item in _read_framed(raw_out.getvalue())] == [1, 2]


def test_m5_in_memory_text_streams_still_work():
    output = io.StringIO()
    MCPServer().run(io.StringIO('{"jsonrpc":"2.0","id":7,"method":"ping"}\n'), output)
    assert json.loads(output.getvalue()) == {"id": 7, "jsonrpc": "2.0", "result": {}}


def test_m5_stdio_server_decodes_utf8_regardless_of_locale(tmp_path):
    missing = tmp_path / "Jos\u00e9-missing"
    request = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "analyze", "arguments": {"repository": str(missing)}},
    }
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    env["PYTHONIOENCODING"] = "latin-1"
    env["PYTHONUTF8"] = "0"
    completed = subprocess.run(
        [sys.executable, "-m", "doctor_ros.mcp_server"],
        cwd=tmp_path, env=env, capture_output=True, check=False,
        input=(json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"),
    )
    assert completed.returncode == 0, completed.stderr
    response = json.loads(completed.stdout.decode("utf-8").splitlines()[0])
    assert response["error"]["code"] == -32602
    assert "Jos\u00e9-missing" in response["error"]["message"]


# --- M6: setup snapshots and restores only the files it writes ---------------


def test_m6_scoped_snapshot_and_restore_touch_only_requested_paths(tmp_path):
    fs = FileSystemAdapter(tmp_path)
    (tmp_path / "existing.txt").write_bytes(b"original")
    (tmp_path / "other.bin").write_bytes(b"\0" * 1024)
    other_mtime = (tmp_path / "other.bin").stat().st_mtime_ns

    snapshot = fs.snapshot(paths=("existing.txt", "created/later.txt"))
    assert dict(snapshot.files) == {"existing.txt": b"original"}

    fs.write_text_atomic("existing.txt", "changed")
    fs.write_text_atomic("created/later.txt", "new")
    (tmp_path / "unrelated-new.txt").write_text("keep me")
    fs.restore(snapshot)

    assert (tmp_path / "existing.txt").read_bytes() == b"original"
    assert not (tmp_path / "created/later.txt").exists()
    assert (tmp_path / "unrelated-new.txt").read_text() == "keep me"
    assert (tmp_path / "other.bin").stat().st_mtime_ns == other_mtime


def test_m6_unscoped_snapshot_keeps_full_tree_behavior(tmp_path):
    fs = FileSystemAdapter(tmp_path)
    (tmp_path / "a.txt").write_text("a")
    snapshot = fs.snapshot()
    (tmp_path / "b.txt").write_text("b")
    fs.restore(snapshot)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]


def test_m6_failed_setup_snapshots_only_state_paths_and_keeps_ignored_files(tmp_path):
    root = _real_repo(tmp_path)
    (root / ".gitignore").write_text("build/\n")
    _git(root, "add", ".gitignore")
    _git(root, "commit", "-qm", "ignore build")
    ignored = root / "build" / "large.bag"
    ignored.parent.mkdir()
    ignored.write_bytes(b"\1" * 4096)
    ignored_mtime = ignored.stat().st_mtime_ns
    readme_mtime = (root / "README.md").stat().st_mtime_ns
    _install_failing_pre_commit(root)

    class SpyFileSystem(FileSystemAdapter):
        snapshot_scopes: list = []

        def snapshot(self, paths=None):
            self.snapshot_scopes.append(None if paths is None else tuple(paths))
            return super().snapshot(paths=paths)

    fs = SpyFileSystem(root)
    result = SetupService(GitRepositoryAdapter(root), fs).prepare(SetupRequest(root))

    assert result.outcome == "failure"
    assert not any(d.code == "rollback_failed" for d in result.diagnostics)
    assert fs.snapshot_scopes == [(SetupService.STATE_PATH, SetupService.COMMITTED_STATE_PATH)]
    assert ignored.read_bytes() == b"\1" * 4096
    assert ignored.stat().st_mtime_ns == ignored_mtime
    assert (root / "README.md").stat().st_mtime_ns == readme_mtime
    assert not (root / SetupService.STATE_PATH).exists()
    assert not (root / SetupService.COMMITTED_STATE_PATH).exists()
    assert _git(root, "status", "--porcelain") == ""
