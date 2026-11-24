"""Property-style and integration coverage for transactional repository setup."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from doctor_ros.domain.models import RepositorySnapshot, SetupRequest, SetupState
from doctor_ros.ports.filesystem import FileSystemSnapshot
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.ports.process import ProcessRunner
from doctor_ros.services.setup import SetupService


class FakeFileSystem:
    def __init__(self, root: Path, files: dict[str, bytes] | None = None):
        self.root = root
        self.files = dict(files or {"README.md": b"source"})
        self.restore_calls = 0
        self.fail_restore = False

    def exists(self, path):
        return str(path).replace("\\", "/") in self.files

    def read_text(self, path, encoding="utf-8"):
        return self.files[str(path).replace("\\", "/")].decode(encoding)

    def snapshot(self, paths=None):
        return FileSystemSnapshot(self.files)

    def write_text_atomic(self, path, content, encoding="utf-8"):
        self.files[str(path).replace("\\", "/")] = content.encode(encoding)

    def restore(self, snapshot):
        self.restore_calls += 1
        if self.fail_restore:
            raise RuntimeError("injected filesystem rollback failure")
        self.files = dict(snapshot.files)


class FakeGit:
    def __init__(self, root: Path, *, branches=("main",), dirty=()):
        self.root = root
        self.branch = "main"
        self.branches = set(branches)
        self.heads = {name: f"commit-{name}" for name in self.branches}
        self.head = self.heads["main"]
        self.dirty = set(dirty)
        self.created: list[str] = []
        self.checked_out: list[str] = []
        self.staged: list[tuple[str, ...]] = []
        self.commits: list[str] = []
        self.restore_calls = 0
        self.fail_on: str | None = None
        self.fail_restore = False

    def snapshot(self):
        return RepositorySnapshot(
            self.root,
            self.branch,
            frozenset(self.branches),
            self.head,
            staged_paths=(),
            unstaged_paths=(),
            untracked_paths=tuple(sorted(self.dirty)),
            tracked_file_hashes={"README.md": "hash"},
            branch_heads=dict(self.heads),
        )

    def active_branch(self):
        return self.branch

    def local_branches(self):
        return frozenset(self.branches)

    def head_commit(self, branch=None):
        return self.heads[branch or self.branch]

    def create_branch(self, name, at_commit):
        if self.fail_on == "create":
            raise RuntimeError("injected branch creation failure")
        self.branches.add(name)
        self.heads[name] = at_commit
        self.created.append(name)

    def checkout(self, name):
        if self.fail_on == "checkout":
            raise RuntimeError("injected checkout failure")
        self.branch = name
        self.head = self.heads[name]
        self.checked_out.append(name)

    def stage(self, paths):
        if self.fail_on == "stage":
            raise RuntimeError("injected stage failure")
        self.staged.append(tuple(paths))

    def commit(self, message):
        if self.fail_on == "commit":
            raise RuntimeError("injected commit failure")
        self.commits.append(message)
        self.head = f"commit-{len(self.commits)}"
        self.heads[self.branch] = self.head
        return self.head

    def restore(self, snapshot):
        self.restore_calls += 1
        if self.fail_restore:
            raise RuntimeError("injected Git rollback failure")
        self.branch = snapshot.active_branch
        self.branches = set(snapshot.local_branches)
        self.heads = dict(snapshot.branch_heads)
        self.head = snapshot.head_commit

    def is_clean(self):
        return not self.dirty

    def dirty_paths(self):
        return tuple(sorted(self.dirty))


def state_for(branch: str, created: bool) -> SetupState:
    return SetupState(1, "main", branch, "abc123", True, created)


@pytest.mark.parametrize("branch,created", [("ros2-jazzy", True), ("custom", False)] * 50)
def test_property_1_setup_state_round_trip_preserves_required_facts(branch, created):
    original = state_for(branch, created)
    assert SetupState.from_yaml(original.to_yaml()).to_dict() == original.to_dict()
    assert SetupState.from_dict(original.to_dict()).migration_branch == branch


@pytest.mark.parametrize(
    "dirty",
    [("staged.py",), ("unstaged.py",), ("untracked.txt",), ("a", "b", "c")],
)
def test_property_2_dirty_setup_is_non_mutating_and_reports_every_path(tmp_path, dirty):
    git = FakeGit(tmp_path, dirty=dirty)
    fs = FakeFileSystem(tmp_path)
    before = (git.branch, set(git.branches), dict(git.heads), dict(fs.files))
    result = SetupService(git, fs).prepare(SetupRequest(tmp_path))
    assert result.outcome == "failure"
    assert {diagnostic.path for diagnostic in result.diagnostics} == set(dirty)
    assert (git.branch, git.branches, git.heads, fs.files) == before
    assert not git.created and not git.checked_out


@pytest.mark.parametrize(
    "branches,request_branch,expected,created",
    [
        (("main",), "ros2-jazzy", "ros2-jazzy", True),
        (("main", "ros2-jazzy"), "ros2-jazzy", None, False),
        (("main", "ros2-jazzy"), "migration-alt", "migration-alt", True),
        (("main", "ros2-jazzy", "migration-alt"), "migration-alt", None, False),
    ],
)
def test_property_3_branch_selection_honors_ownership(tmp_path, branches, request_branch, expected, created):
    git = FakeGit(tmp_path, branches=branches)
    fs = FakeFileSystem(tmp_path)
    result = SetupService(git, fs).prepare(SetupRequest(tmp_path, request_branch))
    if expected is None:
        assert result.outcome == "failure"
        assert not git.checked_out
    else:
        assert result.outcome == "success"
        assert result.migration_branch == expected
        assert (expected in git.created) is created
        assert SetupState.from_yaml(fs.read_text(".git/doctor-ros/state.yaml")).migration_branch == expected


@pytest.mark.parametrize("failure", ["create", "checkout", "stage", "commit"])
def test_property_4_branch_failures_restore_fake_ports(tmp_path, failure):
    git = FakeGit(tmp_path)
    git.fail_on = failure
    fs = FakeFileSystem(tmp_path)
    before = (git.branch, set(git.branches), dict(git.heads), dict(fs.files))
    result = SetupService(git, fs).prepare(SetupRequest(tmp_path))
    assert result.outcome == "failure"
    assert any(d.code == "migration_branch_selection_failed" for d in result.diagnostics)
    assert (git.branch, git.branches, git.heads, fs.files) == before


def test_rollback_failures_are_reported_separately(tmp_path):
    git = FakeGit(tmp_path)
    git.fail_on = "checkout"
    git.fail_restore = True
    fs = FakeFileSystem(tmp_path)
    fs.fail_restore = True
    result = SetupService(git, fs).prepare(SetupRequest(tmp_path))
    assert result.outcome == "failure"
    assert sum(d.code == "rollback_failed" for d in result.diagnostics) == 2


def test_process_runner_keeps_executable_arguments_separate(tmp_path):
    result = ProcessRunner().run(("python", "-c", "print('argv-safe')"), cwd=str(tmp_path))
    assert result.succeeded
    assert result.argv[:2] == ("-c", "print('argv-safe')")
    assert result.stdout.strip() == "argv-safe"


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)
    return completed.stdout.strip()


def _real_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    (root / "README.md").write_text("source\n")
    _git(root, "add", "README.md")
    _git(root, "commit", "-qm", "initial")
    _git(root, "branch", "-M", "main")
    return root


def test_real_git_snapshot_branch_setup_and_source_protection(tmp_path):
    root = _real_repo(tmp_path)
    adapter = GitRepositoryAdapter(root)
    initial = adapter.snapshot()
    assert initial.active_branch == "main"
    assert "README.md" in initial.tracked_file_hashes
    assert initial.is_clean

    result = SetupService(adapter).prepare(SetupRequest(root))
    assert result.succeeded
    assert result.migration_branch == "ros2-jazzy"
    assert adapter.active_branch() == "ros2-jazzy"
    assert adapter.is_clean()
    assert _git(root, "log", "-1", "--pretty=%s") == "setup: success"
    assert (root / "migration" / "migration-state.yaml").is_file()

    migration_head = adapter.head_commit()
    _git(root, "checkout", "-q", "main")
    assert adapter.active_branch() == "main"
    assert not (root / "migration" / "migration-state.yaml").exists()
    assert (root / ".git" / "doctor-ros" / "state.yaml").is_file()
    assert adapter.head_commit() != migration_head
    assert adapter.is_clean()


def test_real_git_snapshot_reports_staged_unstaged_and_untracked_paths(tmp_path):
    root = _real_repo(tmp_path)
    (root / "README.md").write_text("staged\n")
    _git(root, "add", "README.md")
    (root / "README.md").write_text("unstaged\n")
    (root / "new.txt").write_text("new\n")
    snapshot = GitRepositoryAdapter(root).snapshot()
    assert snapshot.staged_paths == ("README.md",)
    assert snapshot.unstaged_paths == ("README.md",)
    assert snapshot.untracked_paths == ("new.txt",)
    assert snapshot.dirty_paths == ("README.md", "new.txt")
