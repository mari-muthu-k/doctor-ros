"""Frozen data model of the patient chart (``migration/patient-chart.html``).

The collector builds a :class:`ChartInputs`; the renderer only reads it. State
values form closed vocabularies so every state has a text label.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SectionState = Literal["ok", "not_run", "unreadable"]
BuildState = Literal["passed", "failed", "not_run", "unreadable"]
Verdict = Literal["PASS", "PARTIAL", "FAIL", "UNRESOLVED", "not_run", "unreadable"]
Healthiness = Literal["healthy", "critical", "in_progress"]
ConditionState = Literal["found", "not_found", "not_diagnosed", "unreadable"]
Evidence = Literal["records", "manifest", "both", "none"]
BuildMode = Literal["per_package", "overall", "none"]


@dataclass(frozen=True)
class HeaderField:
    state: SectionState
    value: str = ""


@dataclass(frozen=True)
class StageRow:
    stage: str
    state: SectionState
    outcome: str = ""  # success | failure | incomplete | ""


@dataclass(frozen=True)
class OverallCondition:
    label: Healthiness
    rows: tuple[StageRow, ...] = ()


@dataclass(frozen=True)
class Header:
    fleet_folder: HeaderField
    migration_branch: HeaderField
    source_branch: HeaderField
    baseline_commit: HeaderField
    overall: OverallCondition
    current_stage: str | None = None
    current_outcome: str | None = None


@dataclass(frozen=True)
class ConditionRow:
    key: str
    label: str
    state: ConditionState
    evidence: Evidence = "none"
    changed_files: tuple[str, ...] = ()
    rule_counts: tuple[tuple[str, int], ...] = ()
    total: int = 0


@dataclass(frozen=True)
class TodoRow:
    path: str
    rule_id: str
    text: str
    line: int | None = None


@dataclass(frozen=True)
class PackageBuild:
    state: BuildState
    scope: Literal["package", "overall"] = "package"
    error_text: str = ""


@dataclass(frozen=True)
class PackageChart:
    name: str
    build: PackageBuild
    manifest_path: str = ""
    robots: tuple[str, ...] = ()
    conditions: tuple[ConditionRow, ...] = ()
    other_rules: tuple[tuple[str, int], ...] = ()
    todos: tuple[TodoRow, ...] = ()
    unit_tests: Literal["not_run"] = "not_run"


@dataclass(frozen=True)
class BuildSection:
    state: SectionState
    mode: BuildMode = "none"
    overall: BuildState = "not_run"
    overall_error: str = ""


@dataclass(frozen=True)
class RobotRow:
    robot_id: str
    verdict: Verdict
    packages: tuple[str, ...] | None = None  # None renders "not known"


@dataclass(frozen=True)
class ChartInputs:
    header: Header
    packages: tuple[PackageChart, ...] = ()
    build: BuildSection = BuildSection("not_run")
    robots: tuple[RobotRow, ...] = ()
    packages_state: SectionState = "not_run"
    changes_state: SectionState = "not_run"
    verification_state: SectionState = "not_run"


__all__ = [
    "BuildSection",
    "BuildState",
    "ChartInputs",
    "ConditionRow",
    "ConditionState",
    "Header",
    "HeaderField",
    "Healthiness",
    "OverallCondition",
    "PackageBuild",
    "PackageChart",
    "RobotRow",
    "SectionState",
    "StageRow",
    "TodoRow",
    "Verdict",
]
