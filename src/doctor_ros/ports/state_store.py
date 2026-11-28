"""Where the authoritative setup state lives."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Protocol

from doctor_ros.domain.layout import GitLayout

from .filesystem import FileSystem
from .git_layout import RepositoryNotFound

LEGACY_STATE_PATH = ".git/doctor-ros/state.yaml"


class StateStore(Protocol):
    @property
    def display_path(self) -> str: ...

    def exists(self) -> bool: ...
    def read_text(self) -> str: ...
    def write_text_atomic(self, text: str) -> None: ...
    def snapshot(self) -> bytes | None: ...
    def restore(self, snapshot: bytes | None) -> None: ...


class GitStateStore:
    """State file under the real Git directory, keyed by fleet folder."""

    def __init__(self, layout: GitLayout):
        self._layout = layout

    @property
    def layout(self) -> GitLayout:
        return self._layout

    @property
    def path(self) -> Path:
        return self._layout.state_path

    @property
    def display_path(self) -> str:
        return str(self.path)

    def exists(self) -> bool:
        return self.path.is_file()

    def read_text(self) -> str:
        return self.path.read_text(encoding="utf-8")

    def write_text_atomic(self, text: str) -> None:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(text.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def snapshot(self) -> bytes | None:
        return self.path.read_bytes() if self.path.is_file() else None

    def restore(self, snapshot: bytes | None) -> None:
        if snapshot is None:
            if self.path.is_file():
                self.path.unlink()
            return
        self.write_text_atomic(snapshot.decode("utf-8"))


class FilesystemStateStore:
    """Legacy behavior: ``.git/doctor-ros/state.yaml`` through the FileSystem port."""

    def __init__(self, filesystem: FileSystem, path: str = LEGACY_STATE_PATH):
        self._filesystem = filesystem
        self._path = path

    @property
    def display_path(self) -> str:
        return self._path

    def exists(self) -> bool:
        return self._filesystem.exists(self._path)

    def read_text(self) -> str:
        return self._filesystem.read_text(self._path)

    def write_text_atomic(self, text: str) -> None:
        self._filesystem.write_text_atomic(self._path, text)

    def snapshot(self) -> bytes | None:
        if not self._filesystem.is_file(self._path):
            return None
        return self._filesystem.read_bytes(self._path)

    def restore(self, snapshot: bytes | None) -> None:
        if snapshot is None:
            self._filesystem.remove(self._path)
        else:
            self._filesystem.write_bytes_atomic(self._path, snapshot)


def state_store_for(git: Any, filesystem: FileSystem) -> StateStore:
    """Pick the store for a Git adapter; fakes without a layout keep legacy behavior."""
    try:
        layout = getattr(git, "layout", None) if git is not None else None
    except RepositoryNotFound:
        layout = None
    if isinstance(layout, GitLayout):
        return GitStateStore(layout)
    return FilesystemStateStore(filesystem)


__all__ = [
    "FilesystemStateStore",
    "GitStateStore",
    "LEGACY_STATE_PATH",
    "StateStore",
    "state_store_for",
]
