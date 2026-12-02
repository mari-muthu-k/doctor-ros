"""Collect the patient chart sections from artifact texts.

Each section is built on its own, so one broken artifact leaves the others intact.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from doctor_ros.chart.model import (
    BuildSection,
    ChartInputs,
    Header,
    HeaderField,
    OverallCondition,
    RobotRow,
    SectionState,
    StageRow,
)
from doctor_ros.chart.overall import STAGE_OUTCOMES, STAGES, VERDICT_OUTCOME, derive_overall
from doctor_ros.domain.deploy import STATUS_PATH as DEPLOY_STATUS_PATH
from doctor_ros.domain.fleet_profile import STATUS_PATH as FLEET_CONFIG_STATUS_PATH
from doctor_ros.report.collect import (
    ANALYSIS_PATH,
    BUILD_PATH,
    CHANGES_PATH,
    STATE_PATH,
    VERIFICATION_PATH,
    _json,
    _yaml,
)
from doctor_ros.services.report import read_artifact_text

MAX_TEXT = 2000
REPOSITORY_ROOT_LABEL = "(repository root)"
REDACTED = "<repo>"

# Artifact of each stage row, in the order of ``STAGES``.
STAGE_PATHS = {
    "analyze": ANALYSIS_PATH,
    "migrate": CHANGES_PATH,
    "build": BUILD_PATH,
    "verify": VERIFICATION_PATH,
    "fleet_config": FLEET_CONFIG_STATUS_PATH,
    "deploy": DEPLOY_STATUS_PATH,
}
HEADER_INPUT_PATHS = (STATE_PATH, *STAGE_PATHS.values())


def read_header_texts(filesystem: Any) -> dict[str, str | None]:
    """Read the artifacts the header and stage rows depend on (missing is ``None``)."""

    return {path: read_artifact_text(filesystem, path) for path in HEADER_INPUT_PATHS}


def clean(text: str, redactions: Sequence[str] = (), limit: int = MAX_TEXT) -> str:
    """Normalize newlines, replace control characters and host paths, and bound the length."""

    value = text.replace("\r\n", "\n").replace("\r", "\n")
    for root in sorted({item for item in redactions if item}, key=lambda item: (-len(item), item)):
        value = value.replace(root, REDACTED)
    value = "".join(
        "\ufffd" if (ord(ch) < 32 and ch not in "\n\t") or 127 <= ord(ch) < 160 else ch for ch in value
    )
    return value[:limit]


def manifest_paths(texts: Mapping[str, str | None]) -> tuple[str, ...]:
    """Sorted, unique ``package.xml`` paths named by ``analysis.json`` and ``changes.json``. Never raises."""

    from doctor_ros.chart.packages import manifest_paths_from_texts

    return manifest_paths_from_texts(texts)


def _header_field(data: Mapping[str, Any], key: str, redactions: Sequence[str]) -> HeaderField:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        return HeaderField("unreadable")
    return HeaderField("ok", clean(value, redactions))


def build_header_fields(text: str | None, redactions: Sequence[str] = ()) -> tuple[HeaderField, ...]:
    """Return fleet folder, migration branch, source branch and baseline commit, each on its own state."""

    if text is None:
        return (HeaderField("not_run"),) * 4
    try:
        data = _yaml(text)
    except Exception:
        return (HeaderField("unreadable"),) * 4
    prefix = data.get("fleet_prefix")
    if prefix is None or prefix == "":
        folder = HeaderField("ok", REPOSITORY_ROOT_LABEL)
    else:
        folder = _header_field(data, "fleet_prefix", redactions)
    return (
        folder,
        _header_field(data, "migration_branch", redactions),
        _header_field(data, "source_branch", redactions),
        _header_field(data, "baseline_commit", redactions),
    )


def _outcome_row(stage: str, text: str | None) -> StageRow:
    if text is None:
        return StageRow(stage, "not_run")
    try:
        outcome = _json(text).get("outcome")
    except Exception:
        return StageRow(stage, "unreadable")
    if outcome not in STAGE_OUTCOMES:
        return StageRow(stage, "unreadable")
    return StageRow(stage, "ok", outcome)


def _verify_row(text: str | None) -> StageRow:
    if text is None:
        return StageRow("verify", "not_run")
    try:
        data = _json(text)
        overall = data.get("overall")
        robots = data.get("robots")
        if overall not in VERDICT_OUTCOME or not isinstance(robots, (Mapping, list, tuple)):
            return StageRow("verify", "unreadable")
    except Exception:
        return StageRow("verify", "unreadable")
    return StageRow("verify", "ok", VERDICT_OUTCOME[overall])


def build_stage_rows(texts: Mapping[str, str | None]) -> tuple[StageRow, ...]:
    """The six stage rows in fixed order, each from its own artifact."""

    rows = []
    for stage in STAGES:
        text = texts.get(STAGE_PATHS[stage])
        rows.append(_verify_row(text) if stage == "verify" else _outcome_row(stage, text))
    return tuple(rows)


def build_header(
    texts: Mapping[str, str | None],
    *,
    stage: str | None = None,
    outcome: str | None = None,
    redactions: Sequence[str] = (),
) -> Header:
    folder, migration_branch, source_branch, baseline = build_header_fields(texts.get(STATE_PATH), redactions)
    rows = build_stage_rows(texts)
    return Header(
        fleet_folder=folder,
        migration_branch=migration_branch,
        source_branch=source_branch,
        baseline_commit=baseline,
        overall=OverallCondition(derive_overall(rows), rows),
        current_stage=stage,
        current_outcome=outcome,
    )


ROBOT_VERDICTS = ("PASS", "PARTIAL", "FAIL", "UNRESOLVED")
# Duplicate robot IDs keep the worst verdict, so the result does not depend on input order.
_VERDICT_RANK = {"PASS": 0, "PARTIAL": 1, "UNRESOLVED": 2, "FAIL": 3, "unreadable": 4}


def _robot_row_from(key: Any, item: Any, packages: tuple[str, ...] | None, redactions: Sequence[str]) -> RobotRow | None:
    """One verification row; a malformed row becomes ``unreadable``. ``None`` when no id is known."""

    robot_id = item.get("robot_id") if isinstance(item, Mapping) else None
    if not isinstance(robot_id, str) or not robot_id:
        robot_id = key if isinstance(key, str) and key else None
    if robot_id is None:
        return None
    verdict = item.get("overall") if isinstance(item, Mapping) else None
    if verdict not in ROBOT_VERDICTS or not isinstance(item.get("robot_id"), str) or not item["robot_id"]:
        return RobotRow(clean(robot_id, redactions), "unreadable", packages)
    return RobotRow(clean(robot_id, redactions), verdict, packages)


def build_robots(
    texts: Mapping[str, str | None],
    robot_packages: Mapping[str, tuple[str, ...] | None],
    redactions: Sequence[str] = (),
) -> tuple[tuple[RobotRow, ...], SectionState]:
    """Robot rows (sorted by ID) and the state of ``verification.json``.

    Robot IDs are the union of the analysis robots and the verification robots. A robot absent
    from ``verification.json`` is ``not_run``; a missing file makes every robot ``not_run`` and an
    unreadable file makes every robot ``unreadable``. ``packages`` is ``None`` when not known.
    """

    text = texts.get(VERIFICATION_PATH)
    state: SectionState = "ok"
    verified: dict[str, RobotRow] = {}
    if text is None:
        state = "not_run"
    else:
        try:
            data = _json(text)
            robots = data.get("robots")
            if data.get("overall") not in ROBOT_VERDICTS or not isinstance(robots, (Mapping, list, tuple)):
                raise ValueError("verification.json lacks overall or robots")
            entries = list(robots.items()) if isinstance(robots, Mapping) else [(None, item) for item in robots]
        except Exception:
            state = "unreadable"
            entries = []
        for key, item in entries:
            try:
                row = _robot_row_from(key, item, None, redactions)
            except Exception:
                row = RobotRow(clean(key, redactions), "unreadable") if isinstance(key, str) and key else None
            if row is not None:
                held = verified.get(row.robot_id)
                if held is None or _VERDICT_RANK.get(row.verdict, -1) > _VERDICT_RANK.get(held.verdict, -1):
                    verified[row.robot_id] = row
    rows = []
    known: dict[str, tuple[str, ...] | None] = {}
    for robot_id, names in robot_packages.items():
        key = clean(robot_id, redactions)
        if key in known and (known[key] is not None or names is not None):
            names = tuple(sorted(set(known[key] or ()) | set(names or ())))
        known[key] = names
    for robot_id in sorted(set(known) | set(verified)):
        names = known.get(robot_id)
        if state == "not_run":
            verdict = "not_run"
        elif state == "unreadable":
            verdict = "unreadable"
        elif robot_id in verified:
            verdict = verified[robot_id].verdict
        else:
            verdict = "not_run"
        rows.append(RobotRow(robot_id, verdict, names))  # type: ignore[arg-type]
    return tuple(rows), state


def collect_chart(
    texts: Mapping[str, str | None],
    *,
    stage: str | None = None,
    outcome: str | None = None,
    redactions: Sequence[str] = (),
) -> ChartInputs:
    """Assemble the chart from artifact texts. Pure: it reads only ``texts`` and writes nothing.

    Header, packages, build and robots are each built in their own ``try``/``except`` so a
    broken artifact makes only its dependent sections ``unreadable``.
    """

    from doctor_ros.chart.buildlog import BuildResults, parse_build
    from doctor_ros.chart.packages import PackageCollection, collect_packages

    try:
        header = build_header(texts, stage=stage, outcome=outcome, redactions=redactions)
    except Exception:
        bad = HeaderField("unreadable")
        rows = tuple(StageRow(name, "unreadable") for name in STAGES)
        header = Header(bad, bad, bad, bad, OverallCondition(derive_overall(rows), rows), stage, outcome)

    try:
        collection = collect_packages(texts, redactions=redactions)
    except Exception:
        collection = PackageCollection((), "unreadable", "unreadable", {})

    try:
        results = parse_build(texts.get(BUILD_PATH), redactions)
    except Exception:
        results = BuildResults(BuildSection("unreadable", "none", "unreadable"))
    try:
        packages = results.apply(collection.packages)
    except Exception:
        packages = collection.packages

    try:
        robots, verification_state = build_robots(texts, collection.robot_packages, redactions)
    except Exception:
        robots, verification_state = (), "unreadable"

    return ChartInputs(
        header=header,
        packages=packages,
        build=results.section,
        robots=robots,
        packages_state=collection.packages_state,
        changes_state=collection.changes_state,
        verification_state=verification_state,
    )


__all__ = [
    "ROBOT_VERDICTS",
    "build_robots",
    "collect_chart",
    "DEPLOY_STATUS_PATH",
    "FLEET_CONFIG_STATUS_PATH",
    "HEADER_INPUT_PATHS",
    "REPOSITORY_ROOT_LABEL",
    "STAGE_PATHS",
    "build_header",
    "build_header_fields",
    "build_stage_rows",
    "clean",
    "manifest_paths",
    "read_header_texts",
]
