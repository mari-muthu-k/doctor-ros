"""Overall condition of the migration, derived from the six stage rows."""

from __future__ import annotations

from typing import Iterable

from doctor_ros.chart.model import Healthiness, StageRow

STAGES = ("analyze", "migrate", "build", "verify", "fleet_config", "deploy")
REQUIRED_STAGES = ("analyze", "migrate", "build", "verify")
STAGE_OUTCOMES = ("success", "failure", "incomplete")

# Same table as ``_COMMIT_OUTCOME`` in ``services/verify.py`` (a parity test pins it).
VERDICT_OUTCOME = {"FAIL": "failure", "UNRESOLVED": "incomplete", "PARTIAL": "success", "PASS": "success"}


def derive_overall(stage_rows: Iterable[StageRow]) -> Healthiness:
    """``critical`` when a stage that ran failed, ``healthy`` when the four core stages succeeded."""

    rows = {row.stage: row for row in stage_rows}
    if any(row.state == "ok" and row.outcome == "failure" for row in rows.values()):
        return "critical"
    if all(
        stage in rows and rows[stage].state == "ok" and rows[stage].outcome == "success"
        for stage in REQUIRED_STAGES
    ):
        return "healthy"
    return "in_progress"


__all__ = ["REQUIRED_STAGES", "STAGES", "STAGE_OUTCOMES", "VERDICT_OUTCOME", "derive_overall"]
