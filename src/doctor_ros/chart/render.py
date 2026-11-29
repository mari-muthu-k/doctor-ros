"""Render the patient chart as one self-contained HTML document.

One inline ``<style>``, no ``<script>``, no ``<link>``, no external URL (only
``#pkg-n`` anchors). Every artifact value goes through ``_e`` from the report
renderer; the logo is the only unescaped text and is validated first. Output
has LF line endings, one final newline, no timestamps and no host paths.
"""

from __future__ import annotations

from typing import Any, Sequence

from doctor_ros.chart.model import ChartInputs, ConditionRow, PackageChart, RobotRow
from doctor_ros.chart.style import STATE_LABELS, STYLE
from doctor_ros.report.render import MAX_ROWS, _e, _table

FALLBACK_LOGO = '<span class="logo-text">Doctor ROS</span>'
MODE_SENTENCES = {
    "per_package": "Results are per package",
    "overall": "The result is overall and not per package",
}


def _state(key: str) -> str:
    label, css = STATE_LABELS.get(key, (key, "s-idle"))
    return f'<span class="state {css}">{_e(label)}</span>'


def _logo(logo_svg: str | None) -> str:
    if isinstance(logo_svg, str):
        text = logo_svg.replace("\r\n", "\n").replace("\r", "\n").strip()
        if text.startswith("<svg") and "<script" not in text.lower():
            return f'<span class="logo">{text}</span>'
    return FALLBACK_LOGO


def _grid(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    """Table whose cells are already-escaped HTML (built with ``_e``/``_state``)."""
    if not rows:
        return ["<p>None.</p>"]
    lines = ["<table>", "<tr>" + "".join(f"<th>{_e(item)}</th>" for item in headers) + "</tr>"]
    lines += ["<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows[:MAX_ROWS]]
    lines.append("</table>")
    if len(rows) > MAX_ROWS:
        lines.append(f"<p>{len(rows) - MAX_ROWS} more rows are not shown.</p>")
    return lines


def _field(field: Any) -> str:
    return _e(field.value) if field.state == "ok" else _state(field.state)


def _header(inputs: ChartInputs) -> list[str]:
    header = inputs.header
    stage = "-"
    if header.current_stage:
        stage = f"{_e(header.current_stage)} ({_e(header.current_outcome or '-')})"
    rows = [
        ("Repository or fleet folder", _field(header.fleet_folder)),
        ("Migration branch", _field(header.migration_branch)),
        ("Source branch", _field(header.source_branch)),
        ("Baseline commit", _field(header.baseline_commit)),
        ("Current stage", stage),
        ("Overall condition", _state(header.overall.label)),
    ]
    lines = ['<h2 id="header">Patient</h2>']
    lines += _grid(("Field", "Value"), rows)
    return lines


def _overall(inputs: ChartInputs) -> list[str]:
    overall = inputs.header.overall
    lines = ['<h2 id="overall">Overall condition</h2>',
             f"<p>Overall condition: {_state(overall.label)}</p>"]
    rows = [(_e(row.stage), _state(row.state), _e(row.outcome or "-")) for row in overall.rows]
    lines += _grid(("Stage", "State", "Outcome"), rows)
    return lines


def _condition_rows(conditions: Sequence[ConditionRow]) -> list[tuple[str, ...]]:
    rows = []
    for item in conditions:
        rules = "; ".join(f"{rule}: {count}" for rule, count in item.rule_counts)
        rows.append((_e(item.label), _state(item.state), _e(item.evidence),
                     _e(", ".join(item.changed_files) or "-"), _e(rules or "-"), _e(item.total)))
    return rows


def _package(index: int, package: PackageChart, changes_state: str) -> list[str]:
    lines = [f'<h3 id="pkg-{index}">{_e(package.name)}</h3>']
    lines.append(f"<p>Manifest: {_e(package.manifest_path or '-')}. "
                 f"Robots: {_e(', '.join(package.robots) or '-')}.</p>")
    lines += _grid(("Condition", "State", "Evidence", "Changed files", "Rules applied", "Changes"),
                   _condition_rows(package.conditions))
    if package.other_rules:
        lines.append("<p>Other rules applied:</p>")
        lines += _table(("Rule ID", "Changes"), package.other_rules)
    if changes_state == "ok":
        lines.append(f"<p>Open TODO markers: {len(package.todos)}</p>")
        if package.todos:
            lines += _table(("File", "Line", "Rule ID", "Marker text"),
                            [(t.path, "-" if t.line is None else t.line, t.rule_id, t.text)
                             for t in package.todos])
    else:
        lines.append(f"<p>Change details and TODO markers: {_state(changes_state)}</p>")
    build = package.build
    result = _state(build.state) + (" (overall)" if build.scope == "overall" else "")
    lines.append(f"<p>Build: {result}</p>")
    if build.state == "failed" and build.error_text:
        lines.append(f"<pre>{_e(build.error_text)}</pre>")
    lines.append(f"<p>Unit tests: {_state(package.unit_tests)}</p>")
    return lines


def _diagnoses(inputs: ChartInputs) -> list[str]:
    lines = ['<h2 id="diagnoses">Diagnosis</h2>']
    if inputs.packages_state != "ok":
        lines.append(f"<p>Packages: {_state(inputs.packages_state)}</p>")
    if not inputs.packages:
        lines.append("<p>No packages are known yet.</p>")
        return lines
    for index, package in enumerate(inputs.packages[:MAX_ROWS], start=1):
        lines += _package(index, package, inputs.changes_state)
    if len(inputs.packages) > MAX_ROWS:
        lines.append(f"<p>{len(inputs.packages) - MAX_ROWS} more packages are not shown.</p>")
    return lines


def _build(inputs: ChartInputs) -> list[str]:
    build = inputs.build
    lines = ['<h2 id="build">Build</h2>', f"<p>Build: {_state(build.state)}</p>"]
    sentence = MODE_SENTENCES.get(build.mode)
    if sentence:
        lines.append(f"<p>{_e(sentence)}</p>")
    if build.mode == "overall":
        lines.append(f"<p>Overall result: {_state(build.overall)}</p>")
        if build.overall == "failed" and build.overall_error:
            lines.append(f"<pre>{_e(build.overall_error)}</pre>")
    rows = [(_e(p.name), _state(p.build.state) + (" (overall)" if p.build.scope == "overall" else ""))
            for p in inputs.packages]
    if rows:
        lines += _grid(("Package", "Result"), rows)
    return lines


def _robot_row(robot: RobotRow) -> tuple[str, ...]:
    packages = "not known" if robot.packages is None else (", ".join(robot.packages) or "-")
    return (_e(robot.robot_id), _state(robot.verdict), _e(packages))


def _tests(inputs: ChartInputs) -> list[str]:
    lines = ['<h2 id="tests">Tests</h2>', f"<p>Verification: {_state(inputs.verification_state)}</p>"]
    lines += _grid(("Robot", "Verdict", "Packages"), [_robot_row(r) for r in inputs.robots])
    lines.append(f"<p>Package unit tests: {_state('not_run')}</p>")
    return lines


def render_chart(inputs: ChartInputs, logo_svg: str | None) -> str:
    lines = ["<!DOCTYPE html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
             "<title>Doctor ROS patient chart</title>", f"<style>{STYLE}</style>", "</head>", "<body>",
             f'<h1>{_logo(logo_svg)} Patient chart</h1>']
    links = "".join(f'<a href="#pkg-{i}">{_e(p.name)}</a>'
                    for i, p in enumerate(inputs.packages[:MAX_ROWS], start=1))
    if links:
        lines.append(f"<nav>{links}</nav>")
    for body in (_header, _overall, _diagnoses, _build, _tests):
        lines += body(inputs)
    lines += ["</body>", "</html>"]
    return "\n".join(lines) + "\n"


__all__ = ["render_chart"]
