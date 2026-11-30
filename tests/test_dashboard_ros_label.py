from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from doctor_ros.dashboard.ros_label import derive_ros_label
from doctor_ros.dashboard.scanner import DiscoveredFleet
from doctor_ros.ports.git_layout import resolve_git_layout
from doctor_ros.ports.process import ProcessResult, ProcessRunner

IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *IDENTITY, *args], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout


def make_repo(path: Path, branch: str = "migrate/ros2", subjects=("migrate: analyze",)) -> DiscoveredFleet:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a", encoding="utf-8")
    git(path, "add", "a.txt")
    git(path, "commit", "-q", "-m", "initial")
    git(path, "branch", branch)
    for number, subject in enumerate(subjects):
        git(path, "checkout", "-q", branch)
        (path / f"f{number}.txt").write_text(str(number), encoding="utf-8")
        git(path, "add", f"f{number}.txt")
        git(path, "commit", "-q", "-m", subject)
    git(path, "checkout", "-q", "main")
    return DiscoveredFleet("id0123456789", path.name, path.resolve())


def write_state(fleet: DiscoveredFleet, text: str | bytes) -> None:
    state = resolve_git_layout(fleet.path).state_path
    state.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        state.write_bytes(text)
    else:
        state.write_text(text, encoding="utf-8")


def snapshot(fleet: DiscoveredFleet):
    return (
        git(fleet.path, "rev-parse", "--abbrev-ref", "HEAD"),
        git(fleet.path, "status", "--porcelain"),
        (fleet.path / ".git" / "index").read_bytes(),
    )


def test_no_state_is_ros1_without_state(tmp_path):
    fleet = make_repo(tmp_path / "f")
    label = derive_ros_label(fleet)
    assert (label.label, label.note, label.branch, label.has_state) == ("ROS 1", None, None, False)


def test_no_git_repository_is_ros1_without_state(tmp_path):
    (tmp_path / "plain").mkdir()
    label = derive_ros_label(DiscoveredFleet("x", "plain", tmp_path / "plain"))
    assert (label.label, label.has_state) == ("ROS 1", False)


@pytest.mark.parametrize("content", [
    "migration_branch: [unclosed\n", "just a string\n", "other: 1\n", "migration_branch: 5\n",
    "migration_branch: '-bad'\n", "migration_branch: 'a..b'\n", b"\xff\xfe\x00bad",
])
def test_unreadable_state_is_ros1_with_note(tmp_path, content):
    fleet = make_repo(tmp_path / "f")
    write_state(fleet, content)
    label = derive_ros_label(fleet)
    assert (label.label, label.note, label.branch, label.has_state) == ("ROS 1", "state unreadable", None, True)


def test_branch_missing_locally_is_ros1_without_note(tmp_path):
    fleet = make_repo(tmp_path / "f")
    write_state(fleet, "migration_branch: migrate/gone\n")
    label = derive_ros_label(fleet)
    assert (label.label, label.note, label.branch, label.has_state) == ("ROS 1", None, "migrate/gone", True)


def test_success_subject_gives_ros2(tmp_path):
    fleet = make_repo(tmp_path / "f", subjects=("migrate: analyze", "migrate: success"))
    write_state(fleet, "migration_branch: migrate/ros2\n")
    before = snapshot(fleet)
    label = derive_ros_label(fleet)
    assert (label.label, label.note, label.branch, label.has_state) == ("ROS 2", None, "migrate/ros2", True)
    assert snapshot(fleet) == before


@pytest.mark.parametrize("subject", ["migrate: success!", "Migrate: success", "x migrate: success", "migrate: successful"])
def test_only_exact_success_subject_counts(tmp_path, subject):
    fleet = make_repo(tmp_path / "f", subjects=(subject,))
    write_state(fleet, "migration_branch: migrate/ros2\n")
    assert derive_ros_label(fleet).label == "ROS 1"


def test_success_only_in_body_does_not_count(tmp_path):
    fleet = make_repo(tmp_path / "f", subjects=("migrate: analyze\n\nmigrate: success",))
    write_state(fleet, "migration_branch: migrate/ros2\n")
    assert derive_ros_label(fleet).label == "ROS 1"


def test_history_failure_is_ros1_with_note(tmp_path):
    fleet = make_repo(tmp_path / "f", subjects=("migrate: success",))
    write_state(fleet, "migration_branch: migrate/ros2\n")

    class FailingLog(ProcessRunner):
        def run(self, argv, **kwargs):
            if "log" in argv:
                return ProcessResult("git", tuple(argv[1:]), exit_code=128, stderr="boom")
            return super().run(argv, **kwargs)

    label = derive_ros_label(fleet, FailingLog())
    assert (label.label, label.note, label.branch) == ("ROS 1", "history unreadable", "migrate/ros2")


def test_only_read_only_git_commands_with_timeout_run(tmp_path):
    fleet = make_repo(tmp_path / "f", subjects=("migrate: success",))
    write_state(fleet, "migration_branch: migrate/ros2\n")
    seen = []

    class Recording(ProcessRunner):
        def run(self, argv, **kwargs):
            seen.append((tuple(argv), kwargs))
            return super().run(argv, **kwargs)

    derive_ros_label(fleet, Recording())
    assert [argv[:2] for argv, _ in seen] == [("git", "rev-parse"), ("git", "log")]
    assert all(kwargs["timeout"] == 10 and kwargs["cwd"] == str(fleet.path) for _, kwargs in seen)
