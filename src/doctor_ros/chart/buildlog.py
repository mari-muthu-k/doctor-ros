"""Parse colcon status lines from ``migration/logs/build.json`` for the patient chart.

``build.json`` holds the latest run under ``colcon`` (``stdout``, ``stderr``, written by
``BuildService._process_data``), an ``outcome`` string and a ``diagnostics`` list.
"""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from doctor_ros.chart.model import BuildSection, BuildState, PackageBuild, PackageChart
from doctor_ros.report.collect import _json

MAX_ERROR_LINES = 40
MAX_TEXT = 2000
TAIL_LINES = 20

_STATUS = re.compile(r"^(Finished|Failed|Aborted)\s+<<<\s+(\S+)", re.MULTILINE)
_STATE = {"Finished": "passed", "Failed": "failed", "Aborted": "not_run"}
_OUTCOME_STATE = {"success": "passed", "failure": "failed"}


@dataclass(frozen=True)
class BuildResults:
    """Section plus per-package results; ``states`` and ``errors`` are empty unless per package."""

    section: BuildSection
    states: Mapping[str, BuildState] = field(default_factory=dict)
    errors: Mapping[str, str] = field(default_factory=dict)

    def for_package(self, name: str) -> PackageBuild:
        mode = self.section.mode
        if self.section.state == "unreadable":
            return PackageBuild("unreadable")
        if mode == "none":
            return PackageBuild("not_run")
        if mode == "overall":
            error = self.section.overall_error if self.section.overall == "failed" else ""
            return PackageBuild(self.section.overall, "overall", error)
        state = self.states.get(name, "not_run")
        return PackageBuild(state, "package", self.errors.get(name, "") if state == "failed" else "")

    def apply(self, packages: Sequence[PackageChart]) -> tuple[PackageChart, ...]:
        return tuple(dataclasses.replace(pkg, build=self.for_package(pkg.name)) for pkg in packages)


def parse_status_lines(text: str) -> dict[str, BuildState]:
    """Map package name to its state; the last status line of a package wins."""

    return {match.group(2): _STATE[match.group(1)] for match in _STATUS.finditer(text)}


def _bound(text: str, redactions: Sequence[str]) -> str:
    from doctor_ros.chart.collect import clean  # lazy: collect imports this module's callers

    lines = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n").split("\n")
    return clean("\n".join(lines[:MAX_ERROR_LINES]), redactions, MAX_TEXT)


def stderr_block(text: str, package: str) -> str:
    """Lines between ``--- stderr: <package>`` and the closing ``---``; empty when absent."""

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    header = f"--- stderr: {package}"
    for index, line in enumerate(lines):
        if line.rstrip() == header:
            block: list[str] = []
            for body in lines[index + 1:]:
                if body.rstrip() == "---":
                    break
                block.append(body)
            return "\n".join(block).strip("\n")
    return ""


def _fallback_text(stderr: str, diagnostics: Any) -> str:
    tail = [line for line in stderr.replace("\r\n", "\n").split("\n")]
    tail = "\n".join(tail[-TAIL_LINES:]).strip("\n") if stderr.strip() else ""
    if tail:
        return tail
    if isinstance(diagnostics, (list, tuple)):
        for item in diagnostics:
            if isinstance(item, Mapping):
                cause = item.get("cause")
                if isinstance(cause, str) and cause.strip():
                    return cause
    return ""


def parse_build(text: str | None, redactions: Sequence[str] = ()) -> BuildResults:
    """Parse ``build.json`` text. Never raises."""

    if text is None:
        return BuildResults(BuildSection("not_run"))
    try:
        data = _json(text)
        outcome = data.get("outcome")
        if not isinstance(outcome, str):
            raise ValueError("outcome is missing")
    except Exception:
        return BuildResults(BuildSection("unreadable", "none", "unreadable"))

    colcon = data.get("colcon")
    colcon = colcon if isinstance(colcon, Mapping) else {}
    stdout = colcon.get("stdout") if isinstance(colcon.get("stdout"), str) else ""
    stderr = colcon.get("stderr") if isinstance(colcon.get("stderr"), str) else ""
    fallback = _bound(_fallback_text(stderr, data.get("diagnostics")), redactions)
    overall: BuildState = _OUTCOME_STATE.get(outcome, "not_run")  # type: ignore[assignment]

    states = parse_status_lines(f"{stdout}\n{stderr}")
    if not states:
        section = BuildSection("ok", "overall", overall, fallback if overall == "failed" else "")
        return BuildResults(section)

    errors: dict[str, str] = {}
    for name, state in states.items():
        if state == "failed":
            block = stderr_block(f"{stdout}\n{stderr}", name)
            errors[name] = _bound(block, redactions) if block else fallback
    section = BuildSection("ok", "per_package", overall, fallback if overall == "failed" else "")
    return BuildResults(section, states, errors)


__all__ = [
    "MAX_ERROR_LINES",
    "MAX_TEXT",
    "BuildResults",
    "parse_build",
    "parse_status_lines",
    "stderr_block",
]
