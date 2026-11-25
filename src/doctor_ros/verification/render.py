"""Deterministic rendering of migration/verification.md and migration/verification.json."""

from __future__ import annotations

import json

from doctor_ros.domain.verification import VerificationReport


def render_json(report: VerificationReport) -> str:
    return json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n"


def load_report(text: str | None) -> VerificationReport | None:
    if not text:
        return None
    try:
        return VerificationReport.from_dict(json.loads(text))
    except (TypeError, ValueError, KeyError):
        return None


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_markdown(report: VerificationReport) -> str:
    lines = [
        "# Verification",
        "",
        f"- Overall verdict: **{report.overall}**"
        + (f" (decided by {', '.join(report.deciding_robots)})" if report.deciding_robots else ""),
        f"- Migration branch: `{report.migration_branch}`",
        f"- Baseline commit: `{report.baseline_commit}`",
        f"- Build log: `{report.build_log.get('path', '')}` ({report.build_log.get('outcome', 'missing')})",
        "",
        "Verdict precedence: FAIL > UNRESOLVED > PARTIAL > PASS. UNRESOLVED means a check could not be "
        "evaluated; it is never shown as PASS.",
        "",
        "| Robot | Overall | Replay | Graph | QoS | Scenario | Deciding checks | Attempt | Repair allowed |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for robot in report.robots:
        verdicts = {check.check: check.verdict for check in robot.checks}
        lines.append(
            f"| {robot.robot_id} | {robot.overall} | {verdicts['replay']} | {verdicts['graph']} | "
            f"{verdicts['qos']} | {verdicts['scenario']} | {', '.join(robot.deciding_checks)} | "
            f"{robot.attempt} | {'yes' if robot.repair_allowed else 'no'} |"
        )
    failures = report.failures
    lines.extend(["", "## Failures", ""])
    if not failures:
        lines.append("None.")
    else:
        lines.extend([
            "| Robot | Check | Criterion | Severity | Expected | Observed | Evidence |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ])
        for failure in failures:
            lines.append(
                f"| {failure.robot_id} | {failure.check} | {_cell(failure.criterion)} | {failure.severity} | "
                f"{_cell(failure.expected)} | {_cell(failure.observed)} | `{failure.evidence_path}` |"
            )
    lines.append("")
    return "\n".join(lines)


__all__ = ["load_report", "render_json", "render_markdown"]
