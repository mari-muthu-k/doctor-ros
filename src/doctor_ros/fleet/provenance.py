"""Check every tagged profile value's provenance before schema validation.

The check needs only path sets, never file contents: the tool does not read
the user documents behind ``provided`` values.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from doctor_ros.domain.fleet_profile import PROFILE_PATH, PROVENANCES, ProfileIssue, iter_tagged
from doctor_ros.domain.paths import PathContainmentError, RepositoryRelativePath

from .defaults import BASES, constant_default

_LOCATOR = re.compile(r"(:\d+){1,2}$")


def source_path(source: str) -> str | None:
    """The repository path of a source like ``path``, ``path#fragment`` or ``path:line[:col]``."""

    path = _LOCATOR.sub("", str(source).split("#", 1)[0].strip())
    if not path:
        return None
    try:
        return RepositoryRelativePath(path).value
    except (PathContainmentError, ValueError):
        return None


def check_provenance(
    profile: Mapping[str, Any],
    repo_paths: frozenset[str],
    config_inputs: frozenset[str],
    *,
    profile_path: str = PROFILE_PATH,
) -> tuple[ProfileIssue, ...]:
    issues: list[ProfileIssue] = []
    for path, node in iter_tagged(profile):
        provenance = node.get("provenance")
        source = node.get("source")
        if provenance not in PROVENANCES:
            issues.append(ProfileIssue(
                "provenance_invalid", path, f"provenance must be one of {', '.join(PROVENANCES)}."))
        elif provenance == "provided":
            location = source_path(source) if source else None
            if location is None or location not in config_inputs:
                issues.append(ProfileIssue(
                    "provided_source_invalid", path,
                    "a provided value must name a user configuration file passed with --config/config_paths "
                    "or detected by analyze.",
                ))
        elif provenance == "inferred":
            if not source:
                issues.append(ProfileIssue(
                    "inferred_source_missing", path, "an inferred value must name its repository source."))
                continue
            location = source_path(source)
            if location is None or location == profile_path or location not in repo_paths:
                issues.append(ProfileIssue(
                    "inferred_source_not_found", path,
                    f"the inferred source {source!r} is not an existing repository file.",
                ))
        else:
            basis = node.get("basis")
            if basis not in BASES:
                issues.append(ProfileIssue(
                    "default_basis_unknown", path, "a default value must name a documented default basis."))
                continue
            documented = constant_default(path)
            if documented is not None and (documented[0] != basis or documented[1] != node.get("value")):
                issues.append(ProfileIssue(
                    "default_value_modified", path,
                    "this value differs from its documented default; retag it as provided with its source.",
                ))
    return tuple(issues)


__all__ = ["check_provenance", "source_path"]
