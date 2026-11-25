"""Git repository adapter with complete pre-mutation snapshots."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Protocol, Sequence

from doctor_ros.domain.models import RepositorySnapshot
from .process import ProcessResult, ProcessRunner


class GitOperationError(RuntimeError):
    """Raised when a Git command cannot complete."""

    def __init__(self, operation: str, result: ProcessResult):
        self.operation = operation
        self.result = result
        detail = result.stderr.strip() or result.stdout.strip() or "no process output"
        super().__init__(f"git {operation} failed ({result.exit_code}): {detail}")


class GitRepositoryAdapter:
    """Invoke Git through a ProcessRunner using argv values only."""

    def __init__(self, root: Path | str, process_runner: ProcessRunner | None = None):
        self._root = Path(root).expanduser().resolve()
        self._runner = process_runner or ProcessRunner()

    @property
    def root(self) -> Path:
        return self._root

    def _run(self, arguments: Sequence[str]) -> ProcessResult:
        result = self._runner.run(("git", *arguments), cwd=str(self._root))
        if not result.succeeded:
            raise GitOperationError(" ".join(arguments), result)
        return result

    def active_branch(self) -> str:
        return self._run(("symbolic-ref", "--quiet", "--short", "HEAD")).stdout.strip()

    def local_branches(self) -> frozenset[str]:
        result = self._run(("for-each-ref", "--format=%(refname:short)", "refs/heads"))
        return frozenset(line.strip() for line in result.stdout.splitlines() if line.strip())

    def head_commit(self, branch: str | None = None) -> str:
        target = branch or "HEAD"
        return self._run(("rev-parse", "--verify", f"{target}^{{commit}}")).stdout.strip()

    def _status(self) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        output = self._run(("status", "--porcelain=v1", "-z", "--untracked-files=all")).stdout
        staged: set[str] = set()
        unstaged: set[str] = set()
        untracked: set[str] = set()
        records = output.split("\0")
        index = 0
        while index < len(records):
            record = records[index]
            index += 1
            if not record:
                continue
            status = record[:2]
            path = record[3:] if len(record) >= 4 else ""
            if status == "??":
                untracked.add(path.replace("\\", "/"))
                continue
            if len(status) >= 1 and status[0] not in (" ", "?"):
                staged.add(path.replace("\\", "/"))
            if len(status) >= 2 and status[1] not in (" ", "?"):
                unstaged.add(path.replace("\\", "/"))
            # With -z, rename/copy records carry the old path as a following token.
            if status[0] in ("R", "C") and index < len(records) and records[index]:
                old_path = records[index].replace("\\", "/")
                index += 1
                staged.add(old_path)
        return tuple(sorted(staged)), tuple(sorted(unstaged)), tuple(sorted(untracked))

    def _tracked_hashes(self) -> dict[str, str]:
        output = self._run(("ls-files", "-z")).stdout
        hashes: dict[str, str] = {}
        for path in (item for item in output.split("\0") if item):
            normalized = path.replace("\\", "/")
            file_path = self._root / Path(normalized)
            if file_path.is_file():
                hashes[normalized] = hashlib.sha256(file_path.read_bytes()).hexdigest()
            else:
                hashes[normalized] = "<missing>"
        return hashes

    def _branch_heads(self) -> dict[str, str]:
        result = self._run(
            ("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
        )
        heads: dict[str, str] = {}
        for line in result.stdout.splitlines():
            name, separator, commit = line.strip().partition(" ")
            if separator and name and commit:
                heads[name] = commit
        return heads

    def snapshot(self) -> RepositorySnapshot:
        staged, unstaged, untracked = self._status()
        return RepositorySnapshot(
            root=self._root,
            active_branch=self.active_branch(),
            local_branches=self.local_branches(),
            head_commit=self.head_commit(),
            staged_paths=staged,
            unstaged_paths=unstaged,
            untracked_paths=untracked,
            tracked_file_hashes=self._tracked_hashes(),
            branch_heads=self._branch_heads(),
        )

    def create_branch(self, name: str, at_commit: str) -> None:
        self._run(("branch", "--end-of-options", name, at_commit))

    def checkout(self, name: str) -> None:
        self._run(("checkout", "--quiet", "--end-of-options", name, "--"))

    def stage(self, paths: Sequence[str]) -> None:
        values = tuple(paths)
        if values:
            self._run(("add", "--", *values))

    def commit(self, message: str) -> str:
        self._run(("commit", "--no-edit", "-m", message))
        return self.head_commit()

    def unstage(self, paths: Sequence[str]) -> None:
        values = tuple(paths)
        if values:
            self._run(("restore", "--staged", "--", *values))

    def restore(self, snapshot: RepositorySnapshot) -> None:
        """Restore refs, check out the original branch, then reset a clean snapshot.

        When the snapshot was clean, the index and tracked files are reset to
        the restored HEAD so staged or committed setup work cannot leak onto
        the original branch. A dirty snapshot's index and files are left alone.
        """
        current = self.local_branches()
        for name, commit in snapshot.branch_heads.items():
            if name not in current or self.head_commit(name) != commit:
                self._run(("update-ref", f"refs/heads/{name}", commit))
        # Move off a branch that setup created before deleting its reference.
        if self.active_branch() != snapshot.active_branch:
            self.checkout(snapshot.active_branch)
        for name in sorted(current - snapshot.local_branches):
            self._run(("update-ref", "-d", f"refs/heads/{name}"))
        if snapshot.is_clean:
            self._run(("reset", "--quiet", "--hard", "HEAD"))

    def is_clean(self) -> bool:
        return not self.dirty_paths()

    def dirty_paths(self) -> tuple[str, ...]:
        staged, unstaged, untracked = self._status()
        return tuple(sorted(set(staged) | set(unstaged) | set(untracked)))

    def add_worktree(self, path: Path | str, commit: str) -> None:
        """Check out ``commit`` detached at ``path``; only ``.git/worktrees`` changes."""
        self._run(("worktree", "add", "--detach", "--", str(path), commit))

    def remove_worktree(self, path: Path | str) -> None:
        """Remove a worktree created by :meth:`add_worktree` and prune its metadata."""
        try:
            self._run(("worktree", "remove", "--force", "--", str(path)))
        finally:
            self._run(("worktree", "prune"))


# The aliases make the adapter discoverable without changing the existing port name.
GitRepositoryAdapterError = GitOperationError
RealGitRepository = GitRepositoryAdapter

__all__ = [
    "GitOperationError",
    "GitRepository",
    "GitRepositoryAdapter",
    "GitRepositoryAdapterError",
    "RealGitRepository",
]


class GitRepository(Protocol):
    """Dependency-injection contract implemented by the real and fake adapters."""

    @property
    def root(self) -> Path: ...

    def snapshot(self) -> RepositorySnapshot: ...
    def active_branch(self) -> str: ...
    def local_branches(self) -> frozenset[str]: ...
    def head_commit(self, branch: str | None = None) -> str: ...
    def create_branch(self, name: str, at_commit: str) -> None: ...
    def checkout(self, name: str) -> None: ...
    def stage(self, paths: Sequence[str]) -> None: ...
    def commit(self, message: str) -> str: ...
    def unstage(self, paths: Sequence[str]) -> None: ...
    def restore(self, snapshot: RepositorySnapshot) -> None: ...
    def is_clean(self) -> bool: ...
    def dirty_paths(self) -> tuple[str, ...]: ...
    def add_worktree(self, path: Path | str, commit: str) -> None: ...
    def remove_worktree(self, path: Path | str) -> None: ...
