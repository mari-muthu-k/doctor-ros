"""Resolve the Git layout of a fleet folder."""

from __future__ import annotations

from pathlib import Path

from doctor_ros.domain.layout import GitLayout, is_leftover_git_dir

from .process import ProcessRunner


class RepositoryNotFound(Exception):
    """The folder is not inside a Git repository."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        super().__init__(f"repository root is not a Git repository: {self.path}")


def resolve_git_layout(fleet_root: Path | str, runner: ProcessRunner | None = None) -> GitLayout:
    root = Path(fleet_root).resolve()
    runner = runner or ProcessRunner()
    result = runner.run(
        (
            "git",
            "rev-parse",
            "--show-toplevel",
            "--show-prefix",
            "--git-dir",
            "--git-common-dir",
        ),
        cwd=str(root),
    )
    if not result.succeeded:
        raise RepositoryNotFound(root)
    lines = result.stdout.split("\n")
    if len(lines) < 4:
        raise RepositoryNotFound(root)
    top_level, prefix, git_dir, common_dir = (line.rstrip("\r") for line in lines[:4])
    if not top_level:
        raise RepositoryNotFound(root)

    def absolute(value: str) -> Path:
        path = Path(value)
        return (path if path.is_absolute() else root / path).resolve()

    leftover = root / ".git"
    return GitLayout(
        fleet_root=root,
        top_level=Path(top_level).resolve(),
        prefix=prefix.strip("/"),
        git_dir=absolute(git_dir),
        common_dir=absolute(common_dir),
        leftover_git_dir=leftover if is_leftover_git_dir(leftover) else None,
    )


__all__ = ["RepositoryNotFound", "resolve_git_layout"]
