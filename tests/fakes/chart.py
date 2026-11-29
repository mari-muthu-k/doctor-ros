"""Artifact texts for the patient chart collectors (Feature 10-patient-chart)."""

from __future__ import annotations

import json

from doctor_ros.report.collect import ANALYSIS_PATH, CHANGES_PATH


def manifest_xml(name):
    return f"<package><name>{name}</name></package>"


def artifact_texts(manifests, *, changes=None, analysis=None, robots=None, extra_inventory=()):
    """Artifact texts: ``manifests`` maps a directory to a package name (``None`` = no <name>)."""

    texts = {}
    inventory = [{"path": f"{d}/package.xml", "category": "source"} for d in manifests]
    inventory += [{"path": p, "category": "source"} for p in extra_inventory]
    for directory, name in manifests.items():
        texts[f"{directory}/package.xml"] = manifest_xml(name) if name else "<package/>"
    if analysis is None:
        analysis = {
            "inventory": inventory,
            "fleet_interface": {"robots": [
                {"robot_id": rid, "source_locations": [{"path": p} for p in paths]}
                for rid, paths in (robots or {}).items()
            ]},
        }
    texts[ANALYSIS_PATH] = analysis if isinstance(analysis, str) else json.dumps(analysis)
    if changes is not None:
        texts[CHANGES_PATH] = changes if isinstance(changes, str) else json.dumps(changes)
    return texts


def changes_payload(changes=(), todos=(), applications=()):
    return {"outcome": "success", "changes": list(changes), "todos": list(todos), "applications": list(applications)}
