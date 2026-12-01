"""Repository resolution shared by the CLI and the MCP server."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from doctor_ros.domain.layout import GitLayout
from doctor_ros.domain.models import Diagnostic
from doctor_ros.ports.git_layout import RepositoryNotFound, resolve_git_layout


def manifest_package_name(source: str, fallback: str) -> str:
    """Return the ``<name>`` of a ``package.xml`` text, or ``fallback`` when absent.

    Raises ``xml.etree.ElementTree.ParseError`` when the text is not well-formed XML.
    """
    root = ET.fromstring(source)
    return next((
        (child.text or "").strip()
        for child in root
        if child.tag.rsplit("}", 1)[-1] == "name" and (child.text or "").strip()
    ), fallback)


def resolve_repository(value: str | Path) -> GitLayout:
    """Resolve a fleet folder to its Git layout.

    Raises ``RepositoryNotFound`` when the folder is missing or not in a repo.
    """
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise RepositoryNotFound(root)
    return resolve_git_layout(root)


def missing_repository_diagnostic(path: Path | str, stage: str | None = None) -> Diagnostic:
    return Diagnostic(
        code="missing_repository",
        message=f"repository root is not a Git repository: {path}",
        path=str(path),
        stage=stage,
    )


def subfolder_confirmation(layout: GitLayout, proposed_branch: str) -> tuple[Diagnostic, dict[str, Any]]:
    message = (
        f"The fleet folder is a subfolder of a Git repository. "
        f"Git top level: {layout.top_level}. Fleet prefix: {layout.prefix}. "
        f"Proposed migration branch: {proposed_branch}. "
        "Nothing was changed; call again with confirm_subfolder: true to use this folder as the fleet root."
    )
    leftover = str(layout.leftover_git_dir) if layout.leftover_git_dir else None
    if leftover:
        message += f" Leftover folder: {leftover}; you can delete it, Doctor ROS will not."
    diagnostic = Diagnostic(
        code="subfolder_confirmation_required",
        message=message,
        path=layout.prefix,
        configured_value=proposed_branch,
        stage="setup",
    )
    payload = {
        "git_top_level": str(layout.top_level),
        "fleet_prefix": layout.prefix,
        "proposed_migration_branch": proposed_branch,
        "leftover_git_dir": leftover,
        "confirm_argument": "confirm_subfolder",
    }
    return diagnostic, payload


__all__ = [
    "RepositoryNotFound",
    "manifest_package_name",
    "missing_repository_diagnostic",
    "resolve_repository",
    "subfolder_confirmation",
]
