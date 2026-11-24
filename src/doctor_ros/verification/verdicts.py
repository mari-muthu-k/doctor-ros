"""Check verdicts, overall precedence, the build gate, and repair attempts."""

from __future__ import annotations

import json
from typing import Iterable, Mapping, Sequence

from doctor_ros.domain.verification import (
    MAX_REPAIR_ATTEMPTS,
    CheckResult,
    Criterion,
    Failure,
    Unavailable,
    Verdict,
)

PRECEDENCE: tuple[str, ...] = ("FAIL", "UNRESOLVED", "PARTIAL", "PASS")
BUILD_LOG_PATH = "migration/logs/build.json"


def check_verdict(criteria: Sequence[Criterion]) -> Verdict:
    """Return the verdict for one check; an unevaluated check is never PASS."""

    if not criteria:
        return "UNRESOLVED"
    if any(item.hard and item.passed is False for item in criteria):
        return "FAIL"
    if any(item.passed is None for item in criteria):
        return "UNRESOLVED"
    if any(not item.hard and item.passed is False for item in criteria):
        return "PARTIAL"
    return "PASS"


def overall(verdicts: Mapping[str, str] | Sequence[CheckResult]) -> tuple[Verdict, tuple[str, ...]]:
    """Return the worst verdict (FAIL > UNRESOLVED > PARTIAL > PASS) and its checks."""

    if isinstance(verdicts, Mapping):
        pairs = list(verdicts.items())
    else:
        pairs = [(item.check, item.verdict) for item in verdicts]
    if not pairs:
        return "UNRESOLVED", ()
    for verdict in PRECEDENCE:
        deciding = tuple(name for name, value in pairs if value == verdict)
        if deciding:
            return verdict, deciding  # type: ignore[return-value]
    raise ValueError("unknown verdict in check results")


def failures_for(
    check: str,
    robot_id: str,
    criteria: Iterable[Criterion],
    default_evidence: str,
) -> tuple[Failure, ...]:
    failures: list[Failure] = []
    for item in criteria:
        if item.passed is True:
            continue
        severity = "unresolved" if item.passed is None else ("hard" if item.hard else "soft")
        failures.append(Failure(
            check=check,  # type: ignore[arg-type]
            robot_id=robot_id,
            expected=item.expected,
            observed=item.observed,
            severity=severity,  # type: ignore[arg-type]
            evidence_path=item.evidence_path or default_evidence,
            criterion=item.name,
        ))
    return tuple(failures)


def make_check(
    check: str,
    robot_id: str,
    criteria: Sequence[Criterion],
    *,
    default_evidence: str,
    evidence: Sequence[str] = (),
    details: Mapping | None = None,
) -> CheckResult:
    """Build a check result whose failures follow from its criteria."""

    criteria = tuple(criteria)
    verdict = check_verdict(criteria)
    failures = failures_for(check, robot_id, criteria, default_evidence)
    if verdict != "PASS" and not failures:
        # Only an empty criteria list reaches this branch; record why.
        failures = (Failure(
            check=check,  # type: ignore[arg-type]
            robot_id=robot_id,
            expected="at least one evaluable criterion",
            observed="nothing to evaluate",
            severity="unresolved",
            evidence_path=default_evidence,
            criterion="evaluable",
        ),)
    return CheckResult(
        check, robot_id, verdict, criteria, failures,  # type: ignore[arg-type]
        tuple(evidence) or (default_evidence,), dict(details or {}),
    )


def unavailable_criterion(unavailable: Unavailable, default_evidence: str | None = None) -> Criterion:
    return Criterion(
        name=f"dependency:{unavailable.dependency}",
        hard=True,
        passed=None,
        expected=f"{unavailable.dependency} available",
        observed=unavailable.detail,
        evidence_path=unavailable.evidence_path or default_evidence,
    )


def unresolved_check(check: str, robot_id: str, unavailable: Unavailable, default_evidence: str) -> CheckResult:
    evidence = unavailable.evidence_path or default_evidence
    return make_check(
        check,
        robot_id,
        (unavailable_criterion(unavailable, evidence),),
        default_evidence=evidence,
        evidence=(evidence,),
        details={"unavailable": unavailable.to_dict()},
    )


def build_gate(log_text: str | None) -> Unavailable | None:
    """Return Unavailable unless the latest build log records success."""

    if log_text is None:
        return Unavailable("build", "no build log was found; run build first", BUILD_LOG_PATH)
    try:
        data = json.loads(log_text)
    except (TypeError, ValueError) as exc:
        return Unavailable("build", f"build log is not valid JSON: {exc}", BUILD_LOG_PATH)
    outcome = data.get("outcome") if isinstance(data, Mapping) else None
    if outcome != "success":
        return Unavailable("build", f"latest build outcome is {outcome!r}, not 'success'", BUILD_LOG_PATH)
    return None


def plan_attempt(stored: int, repair_cycle: bool) -> tuple[bool, int]:
    """Return whether the robot runs and the attempt number it runs as."""

    stored = max(0, min(int(stored), MAX_REPAIR_ATTEMPTS))
    if repair_cycle:
        if stored >= MAX_REPAIR_ATTEMPTS:
            return False, stored
        return True, stored + 1
    return True, stored


def settle_attempt(attempt: int, verdict: str) -> tuple[int, bool]:
    """Reset on PASS; otherwise keep the counter and report if repair may continue."""

    if verdict == "PASS":
        return 0, False
    return attempt, attempt < MAX_REPAIR_ATTEMPTS


def next_attempt(stored: int, repair_cycle: bool, verdict: str) -> tuple[int, bool, bool]:
    """Return ``(attempt, repair_allowed, run)`` for one robot."""

    run, attempt = plan_attempt(stored, repair_cycle)
    if not run:
        return attempt, False, False
    attempt, allowed = settle_attempt(attempt, verdict)
    return attempt, allowed, True


__all__ = [
    "BUILD_LOG_PATH",
    "PRECEDENCE",
    "build_gate",
    "check_verdict",
    "failures_for",
    "make_check",
    "next_attempt",
    "overall",
    "plan_attempt",
    "settle_attempt",
    "unavailable_criterion",
    "unresolved_check",
]
