"""Git repository adapter with complete pre-mutation snapshots."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Protocol, Sequence

from doctor_ros.domain.branches import validate_branch_name
from doctor_ros.domain.layout import GitLayout
from doctor_ros.domain.models import RepositorySnapshot
from .git_layout import resolve_git_layout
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
        self._layout: GitLayout | None = None

    @property
    def root(self) -> Path:
        return self._root

    @property
    def layout(self) -> GitLayout:
        """Git top level, prefix and directories of the fleet folder (cached)."""
        if self._layout is None:
            self._layout = resolve_git_layout(self._root, self._runner)
        return self._layout

    def _prefix(self) -> str:
        return self.layout.prefix

    def fleet_path_in(self, worktree: Path | str) -> Path:
        """Fleet folder inside a worktree of the same repository."""
        prefix = self._prefix()
        return Path(worktree) / prefix if prefix else Path(worktree)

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
        output = self._run(
            ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", ".")
        ).stdout
        marker = f"{self._prefix()}/" if self._prefix() else ""

        def relative(raw: str) -> str | None:
            value = raw.replace("\\", "/")
            if not marker:
                return value
            return value[len(marker) :] if value.startswith(marker) else None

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
            local = relative(path)
            if status == "??":
                if local is not None:
                    untracked.add(local)
                continue
            if local is not None and len(status) >= 1 and status[0] not in (" ", "?"):
                staged.add(local)
            if local is not None and len(status) >= 2 and status[1] not in (" ", "?"):
                unstaged.add(local)
            # With -z, rename/copy records carry the old path as a following token.
            if status[0] in ("R", "C") and index < len(records) and records[index]:
                old_path = relative(records[index])
                index += 1
                if old_path is not None:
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
        # git 2.34 reads --end-of-options as a reference here, so validate the name instead.
        validate_branch_name(name)
        self._run(("checkout", "--quiet", name, "--"))

    def stage(self, paths: Sequence[str]) -> None:
        values = tuple(paths)
        if values:
            self._run(("add", "--", *values))
            executables = tuple(value for value in values if _has_shebang(self._root / value))
            if executables:
                # Scripts run as programs (ros2 run, --symlink-install) need the executable bit.
                # A Windows checkout (core.filemode=false) never records it, so set it in the index.
                for value in executables:
                    _make_executable(self._root / value)
                self._run(("update-index", "--chmod=+x", "--", *executables))

    def commit(self, message: str) -> str:
        arguments: tuple[str, ...] = ("commit", "--no-edit", "-m", message)
        if self._prefix() and self._staged_outside_fleet():
            # Only the fleet folder is committed, even if the user staged other files. A pathspec
            # commit re-reads the work tree, so with core.filemode=false it drops the +x bits set
            # by stage(); that is why the plain index commit is used whenever it is safe.
            arguments = (*arguments, "--", ".")
        try:
            self._run(arguments)
        except GitOperationError as error:
            # A rerun that rewrites identical reports has nothing new to record.
            output = f"{error.result.stdout}\n{error.result.stderr}"
            if "nothing to commit" not in output and "nothing added to commit" not in output:
                raise
        return self.head_commit()

    def _staged_outside_fleet(self) -> bool:
        """Whether the index holds changes outside the fleet folder (or the check failed)."""
        try:
            # Paths are relative to the Git top level; ":/" covers the whole repository.
            output = self._run(("diff", "--cached", "--name-only", "-z", "--", ":/")).stdout
        except GitOperationError:
            return True  # keep the pathspec commit, which never records outside files
        marker = f"{self._prefix()}/"
        return any(path and not path.replace("\\", "/").startswith(marker) for path in output.split("\0"))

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
            if self._prefix():
                # Keep changes outside the fleet folder.
                self._run(("reset", "--quiet", "HEAD", "--", "."))
                self._run(("checkout", "HEAD", "--", "."))
            else:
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


def layout_of(git: object) -> GitLayout:
    """Layout of a Git port; fakes without one count as top-level fleets."""
    layout = getattr(git, "layout", None)
    if isinstance(layout, GitLayout):
        return layout
    root = Path(getattr(git, "root")).resolve()
    return GitLayout(
        fleet_root=root, top_level=root, prefix="", git_dir=root / ".git", common_dir=root / ".git"
    )


# The aliases make the adapter discoverable without changing the existing port name.
GitRepositoryAdapterError = GitOperationError
RealGitRepository = GitRepositoryAdapter

__all__ = [
    "GitOperationError",
    "GitRepository",
    "GitRepositoryAdapter",
    "GitRepositoryAdapterError",
    "RealGitRepository",
    "layout_of",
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
    def fleet_path_in(self, worktree: Path | str) -> Path: ...


def _has_shebang(path: Path) -> bool:
    """A regular file that starts with ``#!`` (a script meant to run as a program)."""
    try:
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            return stream.read(2) == b"#!"
    except OSError:
        return False


def _make_executable(path: Path) -> None:
    try:
        mode = path.stat().st_mode
        path.chmod(mode | ((mode & 0o444) >> 2))
    except OSError:
        pass  # the index bit is what the commit records
