"""Palette, stylesheet and state vocabulary of the patient chart.

Every text colour is used on the page colour and on the panel colour; the
contrast test recomputes each pair from :data:`PALETTE` (WCAG 2.1, at least
4.5:1). The stylesheet has no ``url()``, ``@import`` or web font.
"""

from __future__ import annotations

PALETTE = {
    "page": "#123524",
    "panel": "#1B4A33",
    "text": "#EDF2EF",
    "secondary": "#B9CCC1",
    "accent": "#4CC38A",
    "link": "#8FE3B8",
    "ok": "#4CC38A",
    "bad": "#FF9C94",
    "idle": "#C4CEC8",
    "warn": "#FFD27A",
    "unres": "#C9B8FF",
}

BACKGROUNDS = ("page", "panel")
TEXT_COLOURS = ("text", "secondary", "accent", "link", "ok", "bad", "idle", "warn", "unres")

# State key -> (label shown, CSS class). The label is always shown as text.
STATE_LABELS = {
    "ok": ("ok", "s-ok"),
    "passed": ("passed", "s-ok"),
    "failed": ("failed", "s-bad"),
    "not_run": ("not run", "s-idle"),
    "unreadable": ("unreadable", "s-warn"),
    "PASS": ("PASS", "s-ok"),
    "PARTIAL": ("PARTIAL", "s-warn"),
    "FAIL": ("FAIL", "s-bad"),
    "UNRESOLVED": ("UNRESOLVED", "s-unres"),
    "healthy": ("healthy", "s-ok"),
    "critical": ("critical", "s-bad"),
    "in_progress": ("in progress", "s-warn"),
    "found": ("found", "s-ok"),
    "not_found": ("not found", "s-idle"),
    "not_diagnosed": ("not diagnosed yet", "s-undiag"),
}
STATE_CLASS = {key: css for key, (_, css) in STATE_LABELS.items()}

STYLE = (
    f"body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:72rem;padding:0 1rem;"
    f"background:{PALETTE['page']};color:{PALETTE['text']}}}\n"
    f"h1,h2{{color:{PALETTE['accent']}}}h1{{font-size:1.6rem}}"
    f"h2{{font-size:1.25rem;border-bottom:1px solid {PALETTE['accent']};padding-bottom:.25rem;margin-top:2rem}}\n"
    f"h3{{font-size:1.05rem;color:{PALETTE['text']}}}\n"
    f"a{{color:{PALETTE['link']}}}nav a{{margin-right:.75rem}}\n"
    f"table{{border-collapse:collapse;margin:.5rem 0 1rem;width:100%;background:{PALETTE['panel']}}}\n"
    f"th,td{{border:1px solid {PALETTE['page']};padding:.3rem .5rem;text-align:left;vertical-align:top;"
    f"font-size:.9rem}}\n"
    f"th{{color:{PALETTE['secondary']}}}\n"
    f".card{{background:{PALETTE['panel']};padding:.5rem 1rem;margin:.5rem 0}}\n"
    f".muted{{color:{PALETTE['secondary']}}}\n"
    f"pre{{background:{PALETTE['panel']};padding:.5rem;overflow:auto;white-space:pre-wrap}}\n"
    f".logo svg{{height:3rem;width:auto;vertical-align:middle}}"
    f".logo-text{{font-weight:bold;color:{PALETTE['accent']}}}\n"
    f".state{{font-weight:bold}}\n"
    f".s-ok{{color:{PALETTE['ok']}}}.s-bad{{color:{PALETTE['bad']}}}.s-idle{{color:{PALETTE['idle']}}}"
    f".s-warn{{color:{PALETTE['warn']}}}.s-unres{{color:{PALETTE['unres']}}}.s-undiag{{color:{PALETTE['idle']}}}"
)

__all__ = [
    "BACKGROUNDS",
    "PALETTE",
    "STATE_CLASS",
    "STATE_LABELS",
    "STYLE",
    "TEXT_COLOURS",
]
