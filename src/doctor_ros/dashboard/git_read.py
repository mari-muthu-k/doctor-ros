"""Read migration files from a branch tip without touching the working tree."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from doctor_ros.domain.branches import InvalidBranchName, validate_branch_name
from doctor_ros.ports.process import ProcessResult, ProcessRunner

REPORT = "report.html"
CHART = "patient-chart.html"
MAX_BYTES = 5 * 1024 * 1024
GIT_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class FileInfo:
    status: str  # ok | not_found | too_large | timed_out | branch_unreadable
    size: int | None = None
    short_commit: str | None = None
    branch: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class FileContent:
    info: FileInfo
    text: str | None = None


class GitFileReader:
    def __init__(self, runner: ProcessRunner | None = None):
        self.runner = runner or ProcessRunner()

    def _git(self, cwd: Path, *args: str) -> ProcessResult:
        return self.runner.run(("git", *args), cwd=str(cwd), timeout=GIT_TIMEOUT_SECONDS)

    def stat(self, fleet_path: Path, branch: str, name: str) -> FileInfo:
        try:
            validate_branch_name(branch)
        except InvalidBranchName as exc:
            return FileInfo("branch_unreadable", branch=None, error=str(exc))
        ref = f"refs/heads/{branch}"
        cwd = Path(fleet_path)

        verified = self._git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if verified.timed_out:
            return FileInfo("timed_out", branch=branch, error="git timed out")
        if not verified.succeeded:
            message = verified.stderr.strip() or f"branch {branch} not found"
            return FileInfo("branch_unreadable", branch=branch, error=message)
        short = self._git(cwd, "rev-parse", "--short=7", ref)
        if short.timed_out:
            return FileInfo("timed_out", branch=branch, error="git timed out")
        if not short.succeeded:
            return FileInfo("branch_unreadable", branch=branch, error=short.stderr.strip() or f"branch {branch} not found")
        commit = short.stdout.strip()

        if not name or "/" in name or "\\" in name or name.startswith("."):
            return FileInfo("not_found", None, commit, branch, "file not found on branch")
        sized = self._git(cwd, "cat-file", "-s", f"{ref}:./migration/{name}")
        if sized.timed_out:
            return FileInfo("timed_out", None, commit, branch, "git timed out")
        try:
            size = int(sized.stdout.strip()) if sized.succeeded else None
        except ValueError:
            size = None
        if size is None:
            return FileInfo("not_found", None, commit, branch, "file not found on branch")
        if size > MAX_BYTES:
            return FileInfo("too_large", size, commit, branch, f"file is larger than {MAX_BYTES} bytes")
        return FileInfo("ok", size, commit, branch)

    def read(self, fleet_path: Path, branch: str, name: str) -> FileContent:
        info = self.stat(fleet_path, branch, name)
        if info.status != "ok":
            return FileContent(info, None)
        shown = self._git(Path(fleet_path), "show", f"refs/heads/{branch}:./migration/{name}")
        if shown.timed_out:
            return FileContent(FileInfo("timed_out", None, info.short_commit, branch, "git timed out"), None)
        if not shown.succeeded:
            return FileContent(FileInfo("not_found", None, info.short_commit, branch, "file not found on branch"), None)
        return FileContent(info, shown.stdout)


__all__ = ["CHART", "FileContent", "FileInfo", "GitFileReader", "MAX_BYTES", "REPORT"]
