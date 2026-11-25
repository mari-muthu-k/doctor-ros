"""Parse the committed migration artifacts into report sections.

Each section is ``not_run`` (its file is missing), ``unreadable`` (the file
cannot be parsed) or ``ok``. Broken artifacts never stop the report.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

import yaml

from doctor_ros.domain.fleet_profile import iter_tagged

STATE_PATH = "migration/migration-state.yaml"
ANALYSIS_PATH = "migration/analysis.json"
CHANGES_PATH = "migration/changes.json"
BUILD_PATH = "migration/logs/build.json"
VERIFICATION_PATH = "migration/verification.json"
FLEET_STATUS_PATH = "migration/fleet/fleet-config.json"
PROFILE_PATH = "migration/fleet/fleet-profile.yaml"
DEPLOY_PATH = "migration/deploy/deploy.json"
INPUT_PATHS = (STATE_PATH, ANALYSIS_PATH, CHANGES_PATH, BUILD_PATH, VERIFICATION_PATH, FLEET_STATUS_PATH,
               PROFILE_PATH, DEPLOY_PATH)
SECTION_STATES = ("not_run", "unreadable", "ok")


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    state: str
    path: str
    data: Mapping[str, Any] = field(default_factory=dict)
    detail: str = ""


@dataclass(frozen=True)
class ReportInputs:
    overview: Section
    sections: tuple[Section, ...]
    current_stage: str | None = None
    current_outcome: str | None = None

    def section(self, key: str) -> Section:
        return next(item for item in self.sections if item.key == key)


def _mapping(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("the artifact must contain a mapping")
    return value


def _json(text: str) -> Mapping[str, Any]:
    return _mapping(json.loads(text))


def _yaml(text: str) -> Mapping[str, Any]:
    return _mapping(yaml.safe_load(text))


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _robots(value: Any) -> list[Mapping[str, Any]]:
    items = value.values() if isinstance(value, Mapping) else _list(value)
    return [item for item in items if isinstance(item, Mapping)]


def _state(data: Mapping[str, Any]) -> dict[str, Any]:
    return {key: _text(data.get(key)) for key in ("source_branch", "migration_branch", "baseline_commit")}


def _analysis(data: Mapping[str, Any]) -> dict[str, Any]:
    inventory = [item for item in _list(data.get("inventory")) if isinstance(item, Mapping)]
    categories = Counter(_text(item.get("category")) or "other" for item in inventory)
    fleet = data.get("fleet_interface") if isinstance(data.get("fleet_interface"), Mapping) else {}
    robots = sorted(_text(item.get("robot_id")) for item in _robots(fleet.get("robots")))
    return {
        "outcome": _text(data.get("outcome")),
        "files": len(inventory),
        "categories": sorted(categories.items()),
        "robots": robots,
        "topology": _text(fleet.get("topology")),
        "unresolved": len(_list(data.get("unresolved"))),
    }


def _changes(data: Mapping[str, Any]) -> dict[str, Any]:
    changes = [item for item in _list(data.get("changes")) if isinstance(item, Mapping)]
    rules = Counter(_text(item.get("rule_id")) for item in changes)
    statuses = Counter(_text(item.get("status")) for item in changes)
    todos = sorted(
        (_text(item.get("source_path")), _text(item.get("rule_id")), _text(item.get("reason")))
        for item in _list(data.get("todos")) if isinstance(item, Mapping)
    )
    return {"outcome": _text(data.get("outcome")), "rules": sorted(rules.items()),
            "statuses": sorted(statuses.items()), "todos": todos}


def _build(data: Mapping[str, Any]) -> dict[str, Any]:
    attempts = data.get("automatic_fix_attempts")
    return {"outcome": _text(data.get("outcome")),
            "attempts": attempts if isinstance(attempts, int) and not isinstance(attempts, bool) else 0}


def _verification(data: Mapping[str, Any]) -> dict[str, Any]:
    robots = []
    for robot in sorted(_robots(data.get("robots")), key=lambda item: _text(item.get("robot_id"))):
        checks = robot.get("checks") if isinstance(robot.get("checks"), Mapping) else {}
        verdicts = {name: _text(check.get("verdict")) for name, check in sorted(checks.items())
                    if isinstance(check, Mapping)}
        robots.append({"robot_id": _text(robot.get("robot_id")), "overall": _text(robot.get("overall")),
                       "attempt": _text(robot.get("attempt")), "checks": verdicts})
    failures = sorted(
        (_text(item.get("robot_id")), _text(item.get("check")), _text(item.get("criterion")),
         _text(item.get("expected")), _text(item.get("observed")), _text(item.get("evidence_path")))
        for item in _list(data.get("failures")) if isinstance(item, Mapping)
    )
    return {"overall": _text(data.get("overall")), "robots": robots, "failures": failures}


def _fleet(status: Mapping[str, Any], profile_text: str | None) -> dict[str, Any]:
    counts = status.get("counts") if isinstance(status.get("counts"), Mapping) else {}
    unsupported = sorted(
        (_text(item.get("area")), _text(item.get("description")), _text(item.get("reason")))
        for item in _list(status.get("unsupported")) if isinstance(item, Mapping)
    )
    inferred: list[tuple[str, str, str]] = []
    defaults: list[tuple[str, str, str]] = []
    profile_state = "not_run"
    if profile_text is not None:
        try:
            profile = _yaml(profile_text)
            profile_state = "ok"
            for path, node in iter_tagged(profile):
                if path.startswith("unsupported_rules"):
                    continue
                if node.get("provenance") == "inferred":
                    inferred.append((path, _text(node.get("value")), _text(node.get("source"))))
                elif node.get("provenance") == "default":
                    defaults.append((path, _text(node.get("value")), _text(node.get("basis"))))
        except Exception:
            profile_state = "unreadable"
    return {
        "outcome": _text(status.get("outcome")),
        "counts": sorted((str(key), _text(value)) for key, value in counts.items()),
        "unsupported": unsupported,
        "inferred": inferred,
        "defaults": defaults,
        "profile_state": profile_state,
    }


def _deploy(data: Mapping[str, Any]) -> dict[str, Any]:
    gates = sorted(
        (_text(item.get("robot_id")), _text(item.get("stack")), _text(item.get("verdict")),
         "yes" if item.get("eligible") else "no", _text(item.get("reason")))
        for item in _list(data.get("gates")) if isinstance(item, Mapping)
    )
    steps = sorted(
        ((item.get("index") if isinstance(item.get("index"), int) else 0), _text(item.get("robot_id")),
         _text(item.get("verdict")), _text(item.get("rollback_trigger")))
        for item in _list(data.get("rollout")) if isinstance(item, Mapping)
    )
    bridges = data.get("bridges") if isinstance(data.get("bridges"), Mapping) else {}
    coverage = sorted((str(robot), len(_list(entries))) for robot, entries in bridges.items())
    unsupported = sorted(
        (_text(item.get("robot_id")), _text(item.get("name")), _text(item.get("reason")))
        for item in _list(data.get("unsupported")) if isinstance(item, Mapping)
    )
    return {"outcome": _text(data.get("outcome")), "target": _text(data.get("target")), "gates": gates,
            "steps": steps, "bridges": coverage, "unsupported": unsupported}


def _section(key: str, title: str, path: str, text: str | None, parse: Callable[[str], Any],
             summarize: Callable[[Any], Mapping[str, Any]]) -> Section:
    if text is None:
        return Section(key, title, "not_run", path)
    try:
        return Section(key, title, "ok", path, summarize(parse(text)))
    except Exception as exc:
        return Section(key, title, "unreadable", path, detail=type(exc).__name__)


def collect(texts: Mapping[str, str | None], *, stage: str | None = None, outcome: str | None = None) -> ReportInputs:
    """Build the report inputs from artifact texts keyed by repository-relative path."""

    get = lambda path: texts.get(path)  # noqa: E731 - small local accessor
    overview = _section("overview", "Overview", STATE_PATH, get(STATE_PATH), _yaml, _state)
    sections = (
        _section("analysis", "Analysis", ANALYSIS_PATH, get(ANALYSIS_PATH), _json, _analysis),
        _section("changes", "Changes", CHANGES_PATH, get(CHANGES_PATH), _json, _changes),
        _section("build", "Build", BUILD_PATH, get(BUILD_PATH), _json, _build),
        _section("verification", "Verification", VERIFICATION_PATH, get(VERIFICATION_PATH), _json, _verification),
        _section("fleet", "Fleet assumptions", FLEET_STATUS_PATH, get(FLEET_STATUS_PATH), _json,
                 lambda data: _fleet(data, get(PROFILE_PATH))),
        _section("rollout", "Rollout plan", DEPLOY_PATH, get(DEPLOY_PATH), _json, _deploy),
    )
    return ReportInputs(overview, sections, stage, outcome)


__all__ = ["INPUT_PATHS", "ReportInputs", "SECTION_STATES", "Section", "collect"]
