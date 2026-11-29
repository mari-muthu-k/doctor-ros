"""Where a fleet folder sits inside its Git repository."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

_REAL_GIT_DATA = ("HEAD", "objects", "refs")


def is_leftover_git_dir(path: Path | str) -> bool:
    """True for a ``.git`` folder holding ``doctor-ros`` and no real Git data."""
    candidate = Path(path)
    try:
        if not candidate.is_dir():
            return False
        if not (candidate / "doctor-ros").exists():
            return False
        return not any((candidate / name).exists() for name in _REAL_GIT_DATA)
    except OSError:
        return False


@dataclass(frozen=True)
class GitLayout:
    """Git top level, fleet prefix and Git directories for one fleet folder."""

    fleet_root: Path
    top_level: Path
    prefix: str
    git_dir: Path
    common_dir: Path
    leftover_git_dir: Path | None = None

    @property
    def is_subfolder(self) -> bool:
        return self.prefix != ""

    @property
    def fleet_key(self) -> str:
        slug = re.sub(r"[^A-Za-z0-9._-]", "_", self.prefix.replace("/", "__"))
        digest = hashlib.sha256(self.prefix.encode("utf-8")).hexdigest()[:8]
        return f"{slug}-{digest}"

    @property
    def state_path(self) -> Path:
        base = self.common_dir / "doctor-ros"
        if not self.is_subfolder:
            return base / "state.yaml"
        return base / "fleets" / self.fleet_key / "state.yaml"


__all__ = ["GitLayout", "is_leftover_git_dir"]
