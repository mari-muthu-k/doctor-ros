"""Regenerate ``migration/report.html`` for every stage commit.

:class:`StageCommitter` calls :meth:`ReportRefresher.refresh` just before it
commits the outcome of ``analyze``, ``migrate``, ``build``, ``verify``,
``fleet_config`` or ``deploy``, so the report travels in that stage's own
commit and shows that outcome. A report problem never changes the stage
outcome: the previous report is restored and ``report_refresh_failed`` is
recorded in the stage result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from doctor_ros.domain.paths import ArtifactPolicy
from doctor_ros.ports.filesystem import FileSystem
from doctor_ros.report.collect import INPUT_PATHS, collect
from doctor_ros.report.render import render

REPORT_PATH = ArtifactPolicy.REPORT_PATH
_UNREADABLE = "\x00"  # never parses as JSON or YAML, so the section shows as unreadable


def read_artifact_text(filesystem: FileSystem, path: str) -> str | None:
    """Return the file text, ``None`` when missing, or the unparsable sentinel when unreadable."""

    try:
        if not filesystem.is_file(path):
            return None
        return filesystem.read_bytes(path).decode("utf-8")
    except UnicodeDecodeError:
        return _UNREADABLE
    except (OSError, ValueError):
        return _UNREADABLE


@dataclass(frozen=True)
class ReportOutcome:
    path: str
    changed: bool
    code: str | None = None
    cause: str | None = None
    previous: bytes | None = None

    @property
    def failed(self) -> bool:
        return self.code is not None

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "changed": self.changed, "code": self.code, "cause": self.cause}


class ReportRefresher:
    def __init__(self, filesystem: FileSystem, policy: ArtifactPolicy | None = None, *, renderer: Any = None):
        self.filesystem = filesystem
        self.policy = policy or ArtifactPolicy()
        self.renderer = renderer or (lambda texts, stage, outcome: render(collect(texts, stage=stage, outcome=outcome)))

    def _text(self, path: str) -> str | None:
        return read_artifact_text(self.filesystem, path)

    def _previous(self) -> bytes | None:
        try:
            return self.filesystem.read_bytes(REPORT_PATH) if self.filesystem.is_file(REPORT_PATH) else None
        except (OSError, ValueError):
            return None

    def refresh(self, stage: str, outcome: str) -> ReportOutcome:
        path = self.policy.validate("report", REPORT_PATH)
        previous = self._previous()
        try:
            texts = {item: self._text(item) for item in INPUT_PATHS}
            content = str(self.renderer(texts, stage, outcome)).encode("utf-8")
        except Exception as exc:
            return ReportOutcome(path, False, "report_refresh_failed", f"render: {exc}", previous)
        if content == previous:
            return ReportOutcome(path, False, previous=previous)
        try:
            self.filesystem.write_bytes_atomic(path, content)
        except Exception as exc:
            failed = ReportOutcome(path, False, "report_refresh_failed", f"write: {exc}", previous)
            self.restore(failed)
            return failed
        return ReportOutcome(path, True, previous=previous)

    def restore(self, outcome: ReportOutcome) -> None:
        """Put the previous report back, or remove a report that did not exist before."""

        try:
            if outcome.previous is None:
                self.filesystem.remove(outcome.path)
            else:
                self.filesystem.write_bytes_atomic(outcome.path, outcome.previous)
        except Exception:
            pass


__all__ = ["REPORT_PATH", "ReportOutcome", "ReportRefresher", "read_artifact_text"]
