from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from doctor_ros.dashboard.git_read import CHART, MAX_BYTES, REPORT, GitFileReader
from doctor_ros.ports.process import ProcessResult, ProcessRunner

IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *IDENTITY, *args], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("a", encoding="utf-8")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "initial")
    return root


def commit_file(root: Path, branch: str, relative: str, data: bytes) -> None:
    git(root, "checkout", "-q", "-B", branch, "main")
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    git(root, "add", relative)
    git(root, "commit", "-q", "-m", "add file")
    git(root, "checkout", "-q", "main")


def snapshot(root: Path):
    return (
        git(root, "rev-parse", "--abbrev-ref", "HEAD"),
        git(root, "status", "--porcelain"),
        (root / ".git" / "index").read_bytes(),
    )


def test_constants():
    assert (REPORT, CHART) == ("report.html", "patient-chart.html")


def test_content_comes_from_another_branch_tip_with_short_hash(repo):
    commit_file(repo, "migrate/ros2", "migration/report.html", b"<h1>report</h1>")
    before = snapshot(repo)
    result = GitFileReader().read(repo, "migrate/ros2", REPORT)
    assert result.text == "<h1>report</h1>"
    assert (result.info.status, result.info.size, result.info.branch) == ("ok", 15, "migrate/ros2")
    assert result.info.short_commit == git(repo, "rev-parse", "--short=7", "migrate/ros2").strip()
    assert len(result.info.short_commit) == 7
    assert not (repo / "migration").exists()
    assert snapshot(repo) == before


def test_missing_file_is_not_found(repo):
    commit_file(repo, "migrate/ros2", "migration/report.html", b"x")
    result = GitFileReader().read(repo, "migrate/ros2", CHART)
    assert result.text is None and result.info.status == "not_found"
    assert result.info.short_commit is not None


def test_missing_branch_is_branch_unreadable(repo):
    result = GitFileReader().read(repo, "migrate/none", REPORT)
    assert result.text is None
    assert result.info.status == "branch_unreadable" and "migrate/none" in result.info.error


def test_invalid_branch_name_is_branch_unreadable_and_runs_no_git(repo):
    class Spy(ProcessRunner):
        def run(self, argv, **kwargs):
            raise AssertionError("git must not run")

    info = GitFileReader(Spy()).stat(repo, "--upload-pack=x", REPORT)
    assert info.status == "branch_unreadable"


@pytest.mark.parametrize("extra,status", [(0, "ok"), (1, "too_large")])
def test_size_limit_boundary(repo, extra, status):
    commit_file(repo, "migrate/ros2", "migration/report.html", b"a" * (MAX_BYTES + extra))
    reader = GitFileReader()
    assert reader.stat(repo, "migrate/ros2", REPORT).status == status
    content = reader.read(repo, "migrate/ros2", REPORT)
    assert (content.text is None) == (status == "too_large")
    assert content.info.size == MAX_BYTES + extra


def test_too_large_file_is_never_read(repo):
    commit_file(repo, "migrate/ros2", "migration/report.html", b"a" * (MAX_BYTES + 1))
    seen = []

    class Recording(ProcessRunner):
        def run(self, argv, **kwargs):
            seen.append(tuple(argv))
            return super().run(argv, **kwargs)

    GitFileReader(Recording()).read(repo, "migrate/ros2", REPORT)
    assert not any("show" in argv for argv in seen)


def test_subfolder_fleet_reads_its_own_migration_folder(repo):
    commit_file(repo, "migrate/ros2", "fleet/migration/report.html", b"sub")
    commit_file(repo, "migrate/other", "migration/report.html", b"top")
    (repo / "fleet").mkdir(exist_ok=True)
    assert GitFileReader().read(repo / "fleet", "migrate/ros2", REPORT).text == "sub"
    assert GitFileReader().read(repo / "fleet", "migrate/other", REPORT).info.status == "not_found"


@pytest.mark.parametrize("stage", ["rev-parse", "cat-file", "show"])
def test_timeout_is_reported(repo, stage):
    commit_file(repo, "migrate/ros2", "migration/report.html", b"x")

    class Slow(ProcessRunner):
        def run(self, argv, **kwargs):
            assert kwargs["timeout"] == 10
            if argv[1] == stage:
                return ProcessResult("git", tuple(argv[1:]), timed_out=True)
            return super().run(argv, **kwargs)

    result = GitFileReader(Slow()).read(repo, "migrate/ros2", REPORT)
    assert result.text is None and result.info.status == "timed_out"


def test_only_read_only_git_commands_run(repo):
    commit_file(repo, "migrate/ros2", "migration/report.html", b"x")
    seen = []

    class Recording(ProcessRunner):
        def run(self, argv, **kwargs):
            seen.append(argv[1])
            return super().run(argv, **kwargs)

    GitFileReader(Recording()).read(repo, "migrate/ros2", REPORT)
    assert set(seen) <= {"rev-parse", "cat-file", "show"}
