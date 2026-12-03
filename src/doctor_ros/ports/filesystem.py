"""Repository-rooted filesystem adapter with atomic writes and rollback snapshots."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Mapping, Protocol


@dataclass(frozen=True)
class FileSystemSnapshot:
    """Bytes for workspace files, including Doctor ROS's local state directory."""

    files: Mapping[str, bytes]
    # ``None`` covers the whole workspace; otherwise only these paths are
    # restored, and a listed path missing from ``files`` did not exist.
    paths: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "files", dict(self.files))
        if self.paths is not None:
            object.__setattr__(self, "paths", tuple(self.paths))


class FileSystemAdapter:
    def __init__(self, root: Path | str):
        self._root = Path(root).expanduser().resolve()

    @property
    def root(self) -> Path:
        return self._root

    def _resolve(self, path: str | Path) -> Path:
        candidate = Path(path)
        if candidate.is_absolute():
            resolved = candidate.resolve(strict=False)
        else:
            resolved = (self._root / candidate).resolve(strict=False)
        try:
            resolved.relative_to(self._root)
        except ValueError as exc:
            raise ValueError(f"path escapes repository root: {path}") from exc
        return resolved

    def _relative(self, path: Path) -> str:
        return path.relative_to(self._root).as_posix()

    def exists(self, path: str | Path) -> bool:
        return self._resolve(path).exists()

    def is_file(self, path: str | Path) -> bool:
        return self._resolve(path).is_file()

    def is_dir(self, path: str | Path) -> bool:
        return self._resolve(path).is_dir()

    def read_text(self, path: str | Path, encoding: str = "utf-8") -> str:
        return self._resolve(path).read_text(encoding=encoding)

    def read_bytes(self, path: str | Path) -> bytes:
        return self._resolve(path).read_bytes()

    def _write_atomic(self, path: str | Path, content: bytes) -> None:
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        # mkstemp creates the file 0600; keep the mode of the file being replaced (an executable
        # script stays executable), and give a new file the usual 0644.
        try:
            mode = target.stat().st_mode & 0o777
        except OSError:
            mode = 0o644
        fd, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.chmod(temporary_name, mode)
            except OSError:
                pass
            os.replace(temporary_name, target)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)

    def write_text_atomic(self, path: str | Path, content: str, encoding: str = "utf-8") -> None:
        self._write_atomic(path, content.encode(encoding))

    def write_bytes_atomic(self, path: str | Path, content: bytes) -> None:
        self._write_atomic(path, content)

    def mkdir(self, path: str | Path) -> None:
        self._resolve(path).mkdir(parents=True, exist_ok=True)

    def remove(self, path: str | Path) -> None:
        """Delete one file inside the root; a missing file is not an error.

        Parent directories left empty by the deletion are removed as well, up
        to (never including) the root, so Git checkouts leave no empty trees.
        """

        target = self._resolve(path)
        if target.is_dir():
            raise IsADirectoryError(f"remove only deletes files: {path}")
        if target.exists():
            target.unlink()
        parent = target.parent
        while parent != self._root and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent

    def walk(self, path: str | Path = ".") -> Iterator[Path]:
        start = self._resolve(path)
        if not start.exists():
            return iter(())
        return iter(sorted(
            (item.relative_to(self._root) for item in start.rglob("*") if item.is_file()),
            key=lambda item: item.as_posix(),
        ))

    def _snapshot_files(self) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        for item in self._root.rglob("*"):
            if not item.is_file():
                continue
            relative = self._relative(item)
            if relative == ".git" or (relative.startswith(".git/") and not relative.startswith(".git/doctor-ros/")):
                continue
            files[relative] = item.read_bytes()
        return files

    def snapshot(self, paths: Iterable[str | Path] | None = None) -> FileSystemSnapshot:
        if paths is None:
            return FileSystemSnapshot(self._snapshot_files())
        scope = tuple(self._relative(self._resolve(path)) for path in paths)
        files = {
            relative: self._resolve(relative).read_bytes()
            for relative in scope
            if self._resolve(relative).is_file()
        }
        return FileSystemSnapshot(files, paths=scope)

    def restore(self, snapshot: FileSystemSnapshot) -> None:
        if snapshot.paths is not None:
            for relative in snapshot.paths:
                if relative in snapshot.files:
                    self._write_atomic(relative, snapshot.files[relative])
                else:
                    target = self._resolve(relative)
                    if target.is_file():
                        target.unlink()
            return
        expected = set(snapshot.files)
        current = {
            self._relative(item)
            for item in self._root.rglob("*")
            if item.is_file()
            and not (
                self._relative(item).startswith(".git/")
                and not self._relative(item).startswith(".git/doctor-ros/")
            )
        }
        for relative in sorted(current - expected):
            self._resolve(relative).unlink()
        for relative, content in snapshot.files.items():
            self._write_atomic(relative, content)


class FileSystem(Protocol):
    @property
    def root(self) -> Path: ...

    def exists(self, path: str | Path) -> bool: ...
    def is_file(self, path: str | Path) -> bool: ...
    def is_dir(self, path: str | Path) -> bool: ...
    def read_text(self, path: str | Path, encoding: str = "utf-8") -> str: ...
    def read_bytes(self, path: str | Path) -> bytes: ...
    def write_text_atomic(self, path: str | Path, content: str, encoding: str = "utf-8") -> None: ...
    def write_bytes_atomic(self, path: str | Path, content: bytes) -> None: ...
    def mkdir(self, path: str | Path) -> None: ...
    def remove(self, path: str | Path) -> None: ...
    def walk(self, path: str | Path = ".") -> Iterator[Path]: ...
    def snapshot(self, paths: Iterable[str | Path] | None = None) -> FileSystemSnapshot: ...
    def restore(self, snapshot: FileSystemSnapshot) -> None: ...


RealFileSystem = FileSystemAdapter

__all__ = ["FileSystem", "FileSystemAdapter", "FileSystemSnapshot", "RealFileSystem"]
