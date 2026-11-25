"""``assumptions.md`` and ``fleet-config.json`` for every fleet_config outcome.

Both are deterministic: no timestamps, host paths or tool versions.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Mapping, Sequence

from doctor_ros.domain.fleet_profile import (
    PROVENANCES,
    FleetProfile,
    ValidationFailure,
    iter_tagged,
)

from .defaults import BASES
from .emit import dump_json, normalize

STATUS_SCHEMA_VERSION = 1


def sha256(content: bytes | str) -> str:
    data = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()


def counts(profile: Mapping[str, Any] | None) -> dict[str, int]:
    totals = {name: 0 for name in PROVENANCES}
    for _, node in iter_tagged(profile or {}):
        if node.get("provenance") in totals:
            totals[node["provenance"]] += 1
    return totals


def _cell(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(normalize(value), sort_keys=True, ensure_ascii=False)
    return text.replace("|", "\\|").replace("`", "'").replace("\n", " ")


def _code(value: Any) -> str:
    return f"`{_cell(value)}`"


def _diagnostic_fields(item: Any) -> tuple[str, str | None, str]:
    if isinstance(item, Mapping):
        return str(item.get("code")), item.get("path"), str(item.get("message"))
    return str(item.code), item.path, str(item.message)


def render_assumptions(
    profile: Mapping[str, Any] | None,
    outcome: str,
    diagnostics: Sequence[Any] = (),
    validation: Sequence[ValidationFailure] = (),
) -> str:
    lines = ["# Fleet assumptions", "", f"Outcome: **{outcome}**", ""]
    if profile is None:
        lines += ["No fleet profile is available yet, so there are no values to list.", ""]
    totals = counts(profile)
    lines += ["## Counts", "", "| Provenance | Values |", "| --- | --- |"]
    lines += [f"| {name} | {totals[name]} |" for name in PROVENANCES]

    tagged = [(path, node) for path, node in iter_tagged(profile or {}) if not path.startswith("unsupported_rules")]
    lines += ["", "## Inferred values", ""]
    inferred = [(path, node) for path, node in tagged if node.get("provenance") == "inferred"]
    if inferred:
        lines += ["| Field | Value | Source |", "| --- | --- | --- |"]
        lines += [f"| {_code(path)} | {_code(node.get('value'))} | {_code(node.get('source'))} |"
                  for path, node in inferred]
    else:
        lines.append("None.")
    lines += ["", "## Default values", ""]
    defaults = [(path, node) for path, node in tagged if node.get("provenance") == "default"]
    if defaults:
        lines += ["| Field | Value | Basis |", "| --- | --- | --- |"]
        for path, node in defaults:
            basis = str(node.get("basis"))
            lines.append(f"| {_code(path)} | {_code(node.get('value'))} | {_cell(BASES.get(basis, basis))} "
                         f"({_code(basis)}) |")
    else:
        lines.append("None.")

    lines += ["", "## Unsupported rules", ""]
    rules = FleetProfile(profile or {}).unsupported()
    if rules:
        lines += [
            "These rules are listed as `unsupported`. Doctor ROS did not generate, work around or "
            "approximate them; handle them manually during the rollout.", "",
            "| Area | Rule | Reason | Provenance | Source |", "| --- | --- | --- | --- | --- |",
        ]
        lines += [f"| {rule.area} | {_cell(rule.description)} | `unsupported`: {_code(rule.reason)} | "
                  f"{rule.provenance} | {_code(rule.source)} |" for rule in rules]
    else:
        lines.append("None.")

    lines += ["", "## Blocking problems", ""]
    problems = []
    for item in diagnostics:
        code, path, message = _diagnostic_fields(item)
        problems.append(f"- {_code(code)}" + (f" at {_code(path)}" if path else "") + f": {_cell(message)}")
    for failure in validation:
        cells = f" Cells (row, col): {_cell([list(cell) for cell in failure.cells])}." if failure.cells else ""
        problems.append(f"- {_code(failure.check)} {_code(failure.element)}: {_cell(failure.detail)}.{cells}")
    lines += problems or ["None."]
    return "\n".join(lines) + "\n"


def render_status(
    *,
    outcome: str,
    profile_text: str | None,
    maps: Mapping[str, bytes],
    generated: Mapping[str, bytes],
    validation: Sequence[ValidationFailure],
    profile: Mapping[str, Any] | None,
    diagnostics: Iterable[Any],
    config_inputs: Iterable[str],
) -> str:
    codes = sorted({_diagnostic_fields(item)[0] for item in diagnostics})
    return dump_json({
        "schema_version": STATUS_SCHEMA_VERSION,
        "outcome": outcome,
        "profile_sha256": sha256(profile_text) if profile_text is not None else None,
        "maps": {path: sha256(content) for path, content in sorted(maps.items())},
        "generated": {path: sha256(content) for path, content in sorted(generated.items())},
        "validation": [failure.to_dict() for failure in validation],
        "counts": counts(profile),
        "unsupported": [rule.to_dict() for rule in FleetProfile(profile or {}).unsupported()],
        "diagnostics": codes,
        "config_inputs": sorted(set(config_inputs)),
    })


__all__ = ["STATUS_SCHEMA_VERSION", "counts", "render_assumptions", "render_status", "sha256"]
