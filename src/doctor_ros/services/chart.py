"""Regenerate ``migration/patient-chart.html`` for every stage commit.

Modelled on :class:`doctor_ros.services.report.ReportRefresher`. A chart problem
never changes the stage outcome: the previous chart is restored and
``chart_refresh_failed`` is returned to the caller.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from doctor_ros.chart.collect import (
    ANALYSIS_PATH,
    BUILD_PATH,
    CHANGES_PATH,
    DEPLOY_STATUS_PATH,
    FLEET_CONFIG_STATUS_PATH,
    STATE_PATH,
    VERIFICATION_PATH,
    collect_chart,
    manifest_paths,
)
from doctor_ros.chart.render import render_chart
from doctor_ros.domain.paths import ArtifactPolicy
from doctor_ros.ports.filesystem import FileSystem
from doctor_ros.resources import read_logo_svg
from doctor_ros.services.report import ReportOutcome, read_artifact_text

CHART_PATH = "migration/patient-chart.html"
CHART_INPUT_PATHS = (
    STATE_PATH,
    ANALYSIS_PATH,
    CHANGES_PATH,
    BUILD_PATH,
    VERIFICATION_PATH,
    FLEET_CONFIG_STATUS_PATH,
    DEPLOY_STATUS_PATH,
)


def _redaction_roots(filesystem: FileSystem, build_text: str | None) -> tuple[str, ...]:
    roots: list[str] = []
    try:
        root = Path(filesystem.root)
        roots += [root.as_posix(), str(root)]
    except Exception:
        pass
    try:
        data = json.loads(build_text) if build_text else None
        mount = data.get("workspace_mount") if isinstance(data, dict) else None
        if isinstance(mount, str) and mount:
            roots += [mount, mount.replace("\\", "/")]
    except Exception:
        pass
    try:
        home = Path.home()
        roots += [home.as_posix(), str(home)]
    except Exception:
        pass
    return tuple(dict.fromkeys(item for item in roots if item))


class ChartRefresher:
    def __init__(self, filesystem: FileSystem, policy: ArtifactPolicy | None = None, *, renderer: Any = None):
        self.filesystem = filesystem
        self.policy = policy or ArtifactPolicy()
        self.renderer = renderer or self._default_renderer

    def _text(self, path: str) -> str | None:
        return read_artifact_text(self.filesystem, path)

    def _previous(self) -> bytes | None:
        try:
            return self.filesystem.read_bytes(CHART_PATH) if self.filesystem.is_file(CHART_PATH) else None
        except (OSError, ValueError):
            return None

    def _default_renderer(self, texts: dict[str, str | None], stage: str, outcome: str) -> str:
        try:
            logo = read_logo_svg()
        except Exception:
            logo = None
        roots = _redaction_roots(self.filesystem, texts.get(BUILD_PATH))
        return render_chart(collect_chart(texts, stage=stage, outcome=outcome, redactions=roots), logo)

    def refresh(self, stage: str, outcome: str) -> ReportOutcome:
        path = self.policy.validate("chart", CHART_PATH)
        previous = self._previous()
        try:
            texts = {item: self._text(item) for item in CHART_INPUT_PATHS}
            for manifest in manifest_paths(texts):
                texts[manifest] = self._text(manifest)
            content = str(self.renderer(texts, stage, outcome)).encode("utf-8")
        except Exception as exc:
            return ReportOutcome(path, False, "chart_refresh_failed", f"render: {exc}", previous)
        if content == previous:
            return ReportOutcome(path, False, previous=previous)
        try:
            self.filesystem.write_bytes_atomic(path, content)
        except Exception as exc:
            failed = ReportOutcome(path, False, "chart_refresh_failed", f"write: {exc}", previous)
            self.restore(failed)
            return failed
        return ReportOutcome(path, True, previous=previous)

    def restore(self, outcome: ReportOutcome) -> None:
        """Put the previous chart back, or remove a chart that did not exist before."""

        try:
            if outcome.previous is None:
                self.filesystem.remove(outcome.path)
            else:
                self.filesystem.write_bytes_atomic(outcome.path, outcome.previous)
        except Exception:
            pass


__all__ = ["CHART_INPUT_PATHS", "CHART_PATH", "ChartRefresher"]
