"""Bug condition exploration tests for defect A: Git layout resolution.

Spec: .kiro/specs/9-example-fleet-run-fixes (task 1). These tests describe the
expected ``GitLayout`` behavior and are expected to FAIL on unfixed code, where
``doctor_ros.domain.layout`` and ``doctor_ros.ports.git_layout`` do not exist.

**Validates: Requirements 2.5, 2.7, 2.8, 2.10**
"""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)
    return completed.stdout.strip()


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    root = tmp_path / name
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    (root / "README.md").write_text("source\n")
    _git(root, "add", "README.md")
    _git(root, "commit", "-qm", "initial")
    _git(root, "branch", "-M", "main")
    return root


def _resolve():
    from doctor_ros.ports.git_layout import RepositoryNotFound, resolve_git_layout

    return resolve_git_layout, RepositoryNotFound


def test_top_level_fleet_has_empty_prefix_and_legacy_state_path(tmp_path):
    resolve_git_layout, _ = _resolve()
    root = _repo(tmp_path)
    layout = resolve_git_layout(root)
    assert layout.top_level.resolve() == root.resolve()
    assert layout.prefix == ""
    assert not layout.is_subfolder
    assert layout.state_path.resolve() == (root / ".git" / "doctor-ros" / "state.yaml").resolve()
    assert layout.leftover_git_dir is None


def test_subfolder_fleet_has_prefix_and_state_under_real_git_dir(tmp_path):
    resolve_git_layout, _ = _resolve()
    root = _repo(tmp_path)
    fleet = root / "my_fleet"
    fleet.mkdir()
    layout = resolve_git_layout(fleet)
    assert layout.top_level.resolve() == root.resolve()
    assert layout.prefix == "my_fleet"
    assert layout.is_subfolder
    state_path = layout.state_path.resolve()
    assert (root / ".git" / "doctor-ros" / "fleets").resolve() in state_path.parents
    assert fleet.resolve() not in state_path.parents


def test_nested_prefix_uses_forward_slashes(tmp_path):
    resolve_git_layout, _ = _resolve()
    root = _repo(tmp_path)
    fleet = root / "a" / "b"
    fleet.mkdir(parents=True)
    assert resolve_git_layout(fleet).prefix == "a/b"


def test_fleet_key_is_stable_and_distinct_for_similar_prefixes(tmp_path):
    resolve_git_layout, _ = _resolve()
    root = _repo(tmp_path)
    (root / "a" / "b").mkdir(parents=True)
    (root / "a__b").mkdir()
    first = resolve_git_layout(root / "a" / "b")
    second = resolve_git_layout(root / "a__b")
    assert first.fleet_key == resolve_git_layout(root / "a" / "b").fleet_key
    assert first.fleet_key != second.fleet_key


def test_linked_worktree_shares_state_area_through_common_dir(tmp_path):
    resolve_git_layout, _ = _resolve()
    root = _repo(tmp_path)
    (root / "fleet").mkdir()
    (root / "fleet" / "x.txt").write_text("x\n")
    _git(root, "add", "fleet/x.txt")
    _git(root, "commit", "-qm", "fleet")
    worktree = tmp_path / "wt"
    _git(root, "worktree", "add", "--detach", str(worktree), "HEAD")
    layout = resolve_git_layout(worktree / "fleet")
    assert layout.prefix == "fleet"
    assert layout.common_dir.resolve() == (root / ".git").resolve()
    assert (root / ".git").resolve() in layout.state_path.resolve().parents


def test_leftover_git_folder_is_not_a_repo_and_is_reported(tmp_path):
    resolve_git_layout, _ = _resolve()
    root = _repo(tmp_path)
    fleet = root / "fleet"
    leftover = fleet / ".git" / "doctor-ros"
    leftover.mkdir(parents=True)
    (leftover / "state.yaml").write_text("schema_version: 1\n")
    layout = resolve_git_layout(fleet)
    assert layout.top_level.resolve() == root.resolve()
    assert layout.prefix == "fleet"
    assert layout.leftover_git_dir is not None
    assert Path(layout.leftover_git_dir).resolve() == (fleet / ".git").resolve()
    assert (leftover / "state.yaml").read_text() == "schema_version: 1\n"


def test_leftover_git_folder_without_enclosing_repo_is_missing_repository(tmp_path, monkeypatch):
    resolve_git_layout, repository_not_found = _resolve()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    fleet = tmp_path / "plain" / "fleet"
    (fleet / ".git" / "doctor-ros").mkdir(parents=True)
    with pytest.raises(repository_not_found):
        resolve_git_layout(fleet)


def test_folder_outside_any_repo_is_missing_repository(tmp_path, monkeypatch):
    resolve_git_layout, repository_not_found = _resolve()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(repository_not_found):
        resolve_git_layout(plain)


def test_nested_real_repo_is_its_own_top_level(tmp_path):
    resolve_git_layout, _ = _resolve()
    outer = _repo(tmp_path)
    inner = outer / "inner"
    inner.mkdir()
    _git(inner, "init", "-q")
    layout = resolve_git_layout(inner)
    assert layout.top_level.resolve() == inner.resolve()
    assert layout.prefix == ""
    assert not layout.is_subfolder


def test_is_leftover_git_dir_requires_doctor_ros_and_no_real_git_data(tmp_path):
    from doctor_ros.domain.layout import is_leftover_git_dir

    only_state = tmp_path / "a"
    (only_state / "doctor-ros").mkdir(parents=True)
    assert is_leftover_git_dir(only_state)

    real = tmp_path / "b"
    (real / "doctor-ros").mkdir(parents=True)
    (real / "HEAD").write_text("ref: refs/heads/main\n")
    assert not is_leftover_git_dir(real)

    assert not is_leftover_git_dir(tmp_path / "missing")
