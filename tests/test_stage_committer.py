from __future__ import annotations

from pathlib import Path

import pytest

from doctor_ros.domain.models import RepositorySnapshot, SetupState, StageContext
from doctor_ros.ports.filesystem import FileSystemSnapshot
from doctor_ros.services.staging import StageCommitter, StageContextError, StageContextLoader


class FakeFileSystem:
    def __init__(self, root: Path, files: dict[str, bytes]):
        self.root = root
        self.files = dict(files)

    def exists(self, path):
        return str(path).replace("\\", "/") in self.files

    def read_text(self, path, encoding="utf-8"):
        return self.files[str(path).replace("\\", "/")].decode(encoding)

    def snapshot(self, paths=None):
        return FileSystemSnapshot(self.files)


class FakeGit:
    def __init__(self, root: Path, *, branch="main", dirty=(), fail=None):
        self.root = root
        self.branch = branch
        self.branches = {"main", "ros2-jazzy"}
        self.heads = {name: f"head-{name}" for name in self.branches}
        self.dirty = set(dirty)
        self.fail = fail
        self.checked_out: list[str] = []
        self.staged: list[tuple[str, ...]] = []
        self.commits: list[str] = []
        self.clean_after_commit = True

    def snapshot(self):
        return RepositorySnapshot(
            self.root,
            self.branch,
            frozenset(self.branches),
            self.head_commit(),
            untracked_paths=tuple(sorted(self.dirty)),
            branch_heads=self.heads,
        )

    def active_branch(self):
        return self.branch

    def local_branches(self):
        return frozenset(self.branches)

    def head_commit(self, branch=None):
        return self.heads[branch or self.branch]

    def checkout(self, name):
        if self.fail == "checkout":
            raise RuntimeError("checkout failed")
        self.branch = name
        self.checked_out.append(name)

    def create_branch(self, name, at_commit):
        raise AssertionError("stage commits must not create branches")

    def stage(self, paths):
        if self.fail == "stage":
            raise RuntimeError("stage failed")
        self.staged.append(tuple(paths))

    def commit(self, message):
        if self.fail == "commit":
            raise RuntimeError("commit failed")
        self.commits.append(message)
        self.heads[self.branch] = f"commit-{len(self.commits)}"
        if self.clean_after_commit:
            self.dirty.clear()
        return self.heads[self.branch]

    def restore(self, snapshot):
        raise AssertionError("stage commits must not restore or discard work")

    def dirty_paths(self):
        return tuple(sorted(self.dirty))

    def is_clean(self):
        if self.fail == "clean-check":
            raise RuntimeError("clean check failed")
        return not self.dirty


def context(root: Path) -> StageContext:
    return StageContext(root, "main", "ros2-jazzy", "baseline")


def state_text() -> str:
    return SetupState(1, "main", "ros2-jazzy", "baseline", True, True).to_yaml()


def test_stage_context_loader_reads_and_validates_authoritative_state(tmp_path):
    fs = FakeFileSystem(tmp_path, {".git/doctor-ros/state.yaml": state_text().encode()})
    loaded = StageContextLoader(fs).load()
    assert loaded == context(tmp_path)

    invalid = FakeFileSystem(
        tmp_path,
        {".git/doctor-ros/state.yaml": state_text().replace("clean_working_tree: true", "clean_working_tree: false").encode()},
    )
    with pytest.raises(StageContextError, match="clean working tree"):
        StageContextLoader(invalid).load()


def test_committer_checks_out_recorded_branch_when_source_tree_is_clean(tmp_path):
    git = FakeGit(tmp_path)
    result = StageCommitter(git).commit(
        context(tmp_path),
        "analyze",
        "success",
        (tmp_path / "migration" / "analysis.json",),
    )
    assert result.succeeded
    assert git.checked_out == ["ros2-jazzy"]
    assert git.staged == [("migration/analysis.json",)]
    assert git.commits == ["analyze: success"]
    assert git.branch == "ros2-jazzy"


def test_committer_includes_pending_changes_already_on_migration_branch(tmp_path):
    git = FakeGit(tmp_path, branch="ros2-jazzy", dirty=("pending-fix.py",))
    result = StageCommitter(git).commit(
        context(tmp_path), "analyze", "success", ("migration/analysis.json",)
    )
    assert result.succeeded
    assert git.checked_out == []
    assert git.staged == [("migration/analysis.json", "pending-fix.py")]
    assert git.commits == ["analyze: success"]


def test_dirty_source_branch_rejects_switch_without_mutation(tmp_path):
    git = FakeGit(tmp_path, dirty=("src/changed.py",))
    result = StageCommitter(git).commit(
        context(tmp_path), "migrate", "failure", ("migration/changes.json",)
    )
    assert result.outcome == "failure"
    assert {diagnostic.path for diagnostic in result.diagnostics} == {"src/changed.py"}
    assert not git.checked_out
    assert not git.staged
    assert not git.commits


def test_artifact_policy_allows_migration_sources_but_rejects_other_outputs(tmp_path):
    git = FakeGit(tmp_path, branch="ros2-jazzy")
    allowed = StageCommitter(git).commit(
        context(tmp_path),
        "migrate",
        "incomplete",
        ("migration/changes.md",),
        source_paths=("src/node.py",),
    )
    assert allowed.succeeded is False
    assert allowed.outcome == "incomplete"
    assert git.staged == [("migration/changes.md", "src/node.py")]
    assert git.commits == ["migrate: incomplete"]

    rejected = StageCommitter(git).commit(
        context(tmp_path), "analyze", "success", ("reports/analysis.json",)
    )
    assert rejected.outcome == "failure"
    assert rejected.diagnostics[0].code == "artifact_policy_violation"
    assert len(git.commits) == 1


@pytest.mark.parametrize("stage,outcome", [("analyze", "success"), ("migrate", "failure"), ("build", "incomplete")])
def test_stage_and_outcome_are_named_in_commit_message(tmp_path, stage, outcome):
    git = FakeGit(tmp_path, branch="ros2-jazzy")
    artifact = {
        "analyze": "migration/analysis.md",
        "migrate": "migration/changes.md",
        "build": "migration/logs/build.json",
    }[stage]
    result = StageCommitter(git).commit(context(tmp_path), stage, outcome, (artifact,))
    assert result.outcome == outcome
    assert git.commits[-1] == f"{stage}: {outcome}"
    assert git.branch == "ros2-jazzy"


def test_commit_failure_preserves_staged_artifacts_and_does_not_reset(tmp_path):
    git = FakeGit(tmp_path, branch="ros2-jazzy", fail="commit")
    result = StageCommitter(git).commit(
        context(tmp_path), "build", "failure", ("migration/logs/build.json",)
    )
    assert result.outcome == "failure"
    assert result.diagnostics[0].code == "commit_failed"
    assert git.staged == [("migration/logs/build.json",)]
    assert not git.commits


def test_post_commit_clean_tree_is_required_and_failure_artifacts_remain(tmp_path):
    git = FakeGit(tmp_path, branch="ros2-jazzy")
    git.clean_after_commit = False
    git.dirty.add("migration/logs/build.json")
    result = StageCommitter(git).commit(
        context(tmp_path), "build", "success", ("migration/logs/build.json",)
    )
    assert result.outcome == "failure"
    assert result.diagnostics[0].code == "post_commit_dirty"
    assert git.commits == ["build: success"]
    assert git.dirty == {"migration/logs/build.json"}


def test_missing_recorded_branch_refuses_commit_to_source_or_other_branch(tmp_path):
    git = FakeGit(tmp_path, branch="main")
    git.branches.remove("ros2-jazzy")
    result = StageCommitter(git).commit(
        context(tmp_path), "analyze", "success", ("migration/analysis.md",)
    )
    assert result.outcome == "failure"
    assert result.diagnostics[0].code == "migration_branch_missing"
    assert not git.commits


def test_verify_rejects_unrelated_pending_migration_branch_work(tmp_path):
    git = FakeGit(tmp_path, branch="ros2-jazzy", dirty=("README.md",))

    result = StageCommitter(git).commit(
        context(tmp_path), "verify", "success", ("migration/verification.json",)
    )

    assert result.outcome == "failure"
    assert result.diagnostics[0].code == "artifact_policy_violation"
    assert not git.staged
    assert not git.commits


def test_build_includes_pending_migration_branch_source_fix(tmp_path):
    git = FakeGit(tmp_path, branch="ros2-jazzy", dirty=("src/fix.py",))

    result = StageCommitter(git).commit(
        context(tmp_path), "build", "success", ("migration/logs/build.json",)
    )

    assert result.succeeded
    assert git.staged == [("migration/logs/build.json", "src/fix.py")]
    assert git.commits == ["build: success"]
