"""``rollout.md`` and ``deploy.json`` for every deploy outcome.

Both are deterministic: no timestamps, host paths or tool version.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from doctor_ros.domain.deploy import (
    BridgeEntry,
    RobotGate,
    RolloutStep,
    UnsupportedEntry,
)
from doctor_ros.domain.fleet_profile import iter_tagged
from doctor_ros.fleet.emit import dump_json

from .bridge import UNSUPPORTED_REASONS, custom_packages, renamed
from .settings import SETTINGS_DEFAULTS

STATUS_SCHEMA_VERSION = 1


def sha256(content: bytes | str) -> str:
    data = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class DeployView:
    """Everything one deploy run decided, for rendering."""

    outcome: str
    target: str = "site"
    gates: tuple[RobotGate, ...] = ()
    steps: tuple[RolloutStep, ...] = ()
    bridges: Mapping[str, tuple[BridgeEntry, ...]] = field(default_factory=dict)
    qos: Mapping[str, tuple[BridgeEntry, ...]] = field(default_factory=dict)
    unsupported: tuple[UnsupportedEntry, ...] = ()
    settings: Mapping[str, Any] | None = None
    inputs: Mapping[str, str] = field(default_factory=dict)
    generated: Mapping[str, bytes] = field(default_factory=dict)
    diagnostics: tuple[Any, ...] = ()


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("`", "'").replace("\n", " ")


def _code(value: Any) -> str:
    return f"`{_cell(value)}`"


def _diagnostic_fields(item: Any) -> tuple[str, str | None, str]:
    if isinstance(item, Mapping):
        return str(item.get("code")), item.get("path"), str(item.get("message"))
    return str(item.code), getattr(item, "path", None), str(item.message)


def render_rollout_md(view: DeployView) -> str:
    lines = ["# Rollout plan", "", f"Outcome: **{view.outcome}**. Target: `{view.target}`.", "",
             "Each step switches exactly one robot from ROS 1 to ROS 2 while every other robot keeps its stack.", ""]
    lines += ["## Gates", ""]
    if view.gates:
        lines += ["| Robot | Stack | Verdict | Eligible | Reason |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {gate.robot_id} | {_code(gate.stack)} | {gate.verdict} | {'yes' if gate.eligible else 'no'} | "
                  f"{_cell(gate.reason or '')} |" for gate in view.gates]
    else:
        lines.append("No robot was gated.")

    lines += ["", "## Steps", ""]
    if not view.steps:
        lines.append("No robot can be switched in this plan.")
    for step in view.steps:
        lines += [f"### Step {step.index}: switch {step.robot_id} ({step.verdict})", "", "Preconditions:", ""]
        lines += [f"- {_cell(item)}" for item in step.preconditions]
        lines += ["", "Switch:", ""] + [f"{number}. {_cell(item)}" for number, item in enumerate(step.switch, 1)]
        lines += ["", "Health checks:", ""] + [f"- {_cell(item)}" for item in step.health_checks]
        lines += ["", f"Rollback trigger: {_cell(step.rollback_trigger)}.", "", "Rollback:", ""]
        lines += [f"{number}. {_cell(item)}" for number, item in enumerate(step.rollback, 1)]
        lines += ["", "Fleet during this step:", "", "| Robot | Stack |", "| --- | --- |"]
        lines += [f"| {robot} | {_code(stack)}{' (switching)' if robot == step.robot_id else ''} |"
                  for robot, stack in step.fleet.items()]
        lines += ["", "After success:", ""] + [f"- {_cell(item)}" for item in step.after_success] + [""]
    if view.steps:
        lines.pop()

    switched = [gate for gate in view.gates if not gate.pending]
    blocked = [gate for gate in view.gates if not gate.eligible]
    lines += ["", "## Switched robots", ""]
    lines += [f"- {gate.robot_id} ({gate.verdict})" for gate in switched] or ["None."]
    lines += ["", "## Blocked robots", ""]
    lines += [f"- {gate.robot_id} ({gate.verdict}): {_cell(gate.reason or '')}. It stays on its current stack"
              + (" behind its bridge." if gate.pending else ".") for gate in blocked] or ["None."]

    lines += ["", "## Bridges", ""]
    if view.bridges:
        for robot, entries in sorted(view.bridges.items()):
            lines.append(f"- {robot}: `migration/deploy/bridge/{robot}.yaml` with {len(entries)} topics")
        moved = [(robot, entry) for robot, entries in sorted(view.bridges.items()) for entry in renamed(entries)]
        if moved:
            lines += ["", "Renamed at the switch (bridged under the ROS 1 name):", ""]
            lines += [f"- {robot}: {_code(entry.topic)} becomes {_code(entry.renamed_to)}" for robot, entry in moved]
        packages = custom_packages([entry for entries in view.bridges.values() for entry in entries])
        if packages:
            lines += ["", "The bridge must be built from source with these message packages: "
                      + ", ".join(f"`{name}`" for name in packages) + "."]
        lines += ["", "ROS 2 Jazzy runs on Ubuntu 24.04, which has no ROS 1 and no released ros1_bridge, so the bridge "
                      "host needs a source-built bridge such as the bundled `ros1-bridge.Dockerfile`."]
    else:
        lines.append("None.")

    lines += ["", "## Unsupported", ""]
    if view.unsupported:
        lines += ["These entries are listed as `unsupported`. Doctor ROS did not bridge or approximate them.", "",
                  "| Robot | Name | Kind | Reason | Detail |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {item.robot_id} | {_code(item.name)} | {item.kind} | `unsupported`: {_code(item.reason)} "
                  f"({_cell(UNSUPPORTED_REASONS.get(item.reason, item.reason))}) | {_cell(item.detail)} |"
                  for item in view.unsupported]
    else:
        lines.append("None.")

    lines += ["", "## Default settings", ""]
    defaults = [(path, node) for path, node in iter_tagged(view.settings or {}) if node.get("provenance") == "default"]
    if defaults:
        lines += ["| Field | Value | Basis |", "| --- | --- | --- |"]
        for path, node in defaults:
            basis = str(node.get("basis"))
            explanation = SETTINGS_DEFAULTS.get(basis, (None, basis))[1]
            lines.append(f"| {_code(path)} | {_code(node.get('value'))} | {_cell(explanation)} ({_code(basis)}) |")
    else:
        lines.append("None.")

    lines += ["", "## Full-fleet rollback", ""]
    if view.steps:
        lines.append("Undo the completed steps in reverse order, each with its own rollback:")
        lines += [""] + [f"{number}. step {step.index} ({step.robot_id})"
                         for number, step in enumerate(reversed(view.steps), 1)]
    else:
        lines.append("Nothing to undo.")

    lines += ["", "## Notes", "",
              "- `qos/<robot_id>.yaml` sets `qos_overrides`; they apply only to nodes that enable QoS overriding.",
              "- Robot control stays on the robots; deploy only wrote files."]
    lines += ["", "## Blocking problems", ""]
    problems = []
    for item in view.diagnostics:
        code, path, message = _diagnostic_fields(item)
        problems.append(f"- {_code(code)}" + (f" at {_code(path)}" if path else "") + f": {_cell(message)}")
    lines += problems or ["None."]
    return "\n".join(lines) + "\n"


def render_deploy_json(view: DeployView) -> str:
    codes = sorted({_diagnostic_fields(item)[0] for item in view.diagnostics})
    return dump_json({
        "schema_version": STATUS_SCHEMA_VERSION,
        "outcome": view.outcome,
        "target": view.target,
        "inputs": dict(sorted(view.inputs.items())),
        "gates": [gate.to_dict() for gate in view.gates],
        "rollout": [step.to_dict() for step in view.steps],
        "bridges": {robot: [entry.to_dict() for entry in entries] for robot, entries in sorted(view.bridges.items())},
        "qos": {robot: {entry.renamed_to or entry.topic: entry.qos.to_dict() for entry in entries}
                for robot, entries in sorted(view.qos.items())},
        "unsupported": [item.to_dict() for item in view.unsupported],
        "generated": {path: sha256(content) for path, content in sorted(view.generated.items())},
        "diagnostics": codes,
    })


__all__ = ["DeployView", "STATUS_SCHEMA_VERSION", "render_deploy_json", "render_rollout_md", "sha256"]
