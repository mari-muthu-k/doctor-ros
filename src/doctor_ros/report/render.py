"""Render the migration report as one self-contained HTML document.

The document has one inline ``<style>``, no ``<script>``, no external URLs
(only ``#`` anchors) and every artifact value goes through ``html.escape``.
Rows are sorted and each table shows at most :data:`MAX_ROWS` rows. The output
has LF line endings, no timestamps or host paths, and the only commit ID it
shows is the recorded baseline commit.
"""

from __future__ import annotations

from html import escape
from typing import Any, Iterable, Sequence

from .collect import ReportInputs, Section

MAX_ROWS = 200
STYLE = """body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:72rem;padding:0 1rem;color:#1d232a}
h1{font-size:1.6rem}h2{font-size:1.25rem;border-bottom:1px solid #ccd3da;padding-bottom:.25rem;margin-top:2rem}
table{border-collapse:collapse;margin:.5rem 0 1rem;width:100%}th,td{border:1px solid #ccd3da;padding:.3rem .5rem;
text-align:left;vertical-align:top;font-size:.9rem}th{background:#eef2f5}code{font-size:.85rem}
.state{display:inline-block;padding:0 .4rem;border-radius:.25rem;background:#eef2f5}
.ok{background:#d9f2e3}.not_run{background:#eef2f5}.unreadable{background:#fde2cf}nav a{margin-right:.75rem}"""
STATE_TEXT = {"ok": "ok", "not_run": "not run", "unreadable": "unreadable"}


def _e(value: Any) -> str:
    return escape("" if value is None else str(value), quote=True)


def _table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> list[str]:
    rows = list(rows)
    if not rows:
        return ["<p>None.</p>"]
    lines = ["<table>", "<tr>" + "".join(f"<th>{_e(item)}</th>" for item in headers) + "</tr>"]
    lines += ["<tr>" + "".join(f"<td>{_e(cell)}</td>" for cell in row) + "</tr>" for row in rows[:MAX_ROWS]]
    lines.append("</table>")
    if len(rows) > MAX_ROWS:
        lines.append(f"<p>{len(rows) - MAX_ROWS} more rows are not shown.</p>")
    return lines


def _badge(state: str) -> str:
    return f'<span class="state {_e(state)}">{_e(STATE_TEXT.get(state, state))}</span>'


def _header(section: Section) -> list[str]:
    lines = [f'<h2 id="{_e(section.key)}">{_e(section.title)} {_badge(section.state)}</h2>']
    if section.state == "not_run":
        lines.append(f"<p>Not run yet: <code>{_e(section.path)}</code> does not exist.</p>")
    elif section.state == "unreadable":
        lines.append(f"<p>Unreadable: <code>{_e(section.path)}</code> could not be parsed ({_e(section.detail)}).</p>")
    return lines


def _analysis(data: Any) -> list[str]:
    lines = [f"<p>Outcome: <strong>{_e(data['outcome'])}</strong>. Files: {_e(data['files'])}. "
             f"Topology: {_e(data['topology'])}. Unresolved items: {_e(data['unresolved'])}.</p>"]
    lines += ["<h3>Files by kind</h3>"] + _table(("Kind", "Files"), data["categories"])
    lines += ["<h3>Fleet Interface robots</h3>"] + _table(("Robot",), [(robot,) for robot in data["robots"]])
    return lines


def _changes(data: Any) -> list[str]:
    lines = [f"<p>Outcome: <strong>{_e(data['outcome'])}</strong>.</p>"]
    lines += ["<h3>Rules</h3>"] + _table(("Rule ID", "Changes"), data["rules"])
    lines += ["<h3>Status</h3>"] + _table(("Status", "Changes"), data["statuses"])
    lines += ["<h3>Open TODO markers</h3>"] + _table(("File", "Rule ID", "Reason"), data["todos"])
    return lines


def _build(data: Any) -> list[str]:
    return [f"<p>Latest outcome: <strong>{_e(data['outcome'])}</strong>. "
            f"Automatic fix attempts: {_e(data['attempts'])}.</p>"]


def _verification(data: Any) -> list[str]:
    checks = sorted({name for robot in data["robots"] for name in robot["checks"]})
    rows = [(robot["robot_id"], *[robot["checks"].get(name, "") for name in checks], robot["overall"],
             robot["attempt"]) for robot in data["robots"]]
    lines = [f"<p>Overall: <strong>{_e(data['overall'])}</strong>.</p>"]
    lines += _table(("Robot", *checks, "Overall", "Attempt"), rows)
    lines += ["<h3>Failures</h3>"] + _table(
        ("Robot", "Check", "Criterion", "Expected", "Observed", "Evidence"), data["failures"])
    return lines


def _fleet(data: Any) -> list[str]:
    lines = [f"<p>Outcome: <strong>{_e(data['outcome'])}</strong>.</p>"]
    lines += ["<h3>Value counts</h3>"] + _table(("Provenance", "Values"), data["counts"])
    if data["profile_state"] != "ok":
        lines.append(f"<p>Fleet profile: {_badge(data['profile_state'])}</p>")
    lines += ["<h3>Inferred values</h3>"] + _table(("Field", "Value", "Source"), data["inferred"])
    lines += ["<h3>Default values</h3>"] + _table(("Field", "Value", "Basis"), data["defaults"])
    lines += ["<h3>Unsupported rules</h3>"] + _table(("Area", "Rule", "Reason"), data["unsupported"])
    return lines


def _rollout(data: Any) -> list[str]:
    lines = [f"<p>Outcome: <strong>{_e(data['outcome'])}</strong>. Target: {_e(data['target'])}.</p>"]
    lines += ["<h3>Gates</h3>"] + _table(("Robot", "Stack", "Verdict", "Eligible", "Reason"), data["gates"])
    lines += ["<h3>Steps</h3>"] + _table(("Step", "Robot", "Verdict", "Rollback trigger"), data["steps"])
    lines += ["<h3>Bridge coverage</h3>"] + _table(("Robot", "Bridged topics"), data["bridges"])
    lines += ["<h3>Unsupported</h3>"] + _table(("Robot", "Name", "Reason"), data["unsupported"])
    return lines


BODIES = {"analysis": _analysis, "changes": _changes, "build": _build, "verification": _verification,
          "fleet": _fleet, "rollout": _rollout}


def render(inputs: ReportInputs) -> str:
    lines = ["<!DOCTYPE html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
             "<title>Doctor ROS migration report</title>", f"<style>{STYLE}</style>", "</head>", "<body>",
             "<h1>Doctor ROS migration report</h1>"]
    lines.append("<nav>" + "".join(f'<a href="#{_e(item.key)}">{_e(item.title)}</a>' for item in inputs.sections)
                 + "</nav>")
    overview = inputs.overview
    lines.append('<h2 id="overview">Overview</h2>')
    if overview.state == "ok":
        lines += _table(("Source branch", "Migration branch", "Baseline commit"), [(
            overview.data["source_branch"], overview.data["migration_branch"], overview.data["baseline_commit"])])
    else:
        lines += _header(overview)[1:]
    if inputs.current_stage:
        lines.append(f"<p>Latest stage: <strong>{_e(inputs.current_stage)}</strong> "
                     f"({_e(inputs.current_outcome)}).</p>")
    stage_rows = []
    for section in inputs.sections:
        outcome = section.data.get("overall" if section.key == "verification" else "outcome", "") \
            if section.state == "ok" else ""
        stage_rows.append((section.title, STATE_TEXT.get(section.state, section.state), outcome))
    lines += _table(("Section", "State", "Outcome"), stage_rows)
    for section in inputs.sections:
        lines += _header(section)
        if section.state == "ok":
            lines += BODIES[section.key](section.data)
    lines += ["<p>The CLI runs the mechanical steps and checks anywhere. The full migration needs Kiro.</p>",
              "</body>", "</html>"]
    return "\n".join(lines) + "\n"


__all__ = ["MAX_ROWS", "render"]
