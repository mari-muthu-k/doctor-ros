"""Repository-relative path normalization and artifact boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Mapping


class PathContainmentError(ValueError):
    """Raised when a path is absolute or escapes a repository root."""


def _posix(value: Path | str) -> str:
    return str(value).replace("\\", "/")


def _is_absolute_posix(value: str) -> bool:
    return value.startswith("/") or (len(value) >= 2 and value[1] == ":")


def normalize_repository_relative_path(
    repository_root: Path | str,
    path: Path | str,
) -> str:
    """Return *path* as a normalized POSIX repository-relative path.

    Absolute paths are accepted only when they resolve lexically inside
    ``repository_root``. The operation is lexical and does not touch the
    filesystem, so it also works for paths that have not been created yet.
    """
    root = PurePosixPath(_posix(Path(repository_root).expanduser()))
    raw = _posix(Path(path).expanduser())
    candidate = PurePosixPath(raw)
    if _is_absolute_posix(raw):
        try:
            relative = candidate.relative_to(root)
        except ValueError as exc:
            raise PathContainmentError(f"path escapes repository root: {path}") from exc
    else:
        relative = candidate
    return _normalize_parts(relative, path)


def _normalize_parts(relative: PurePosixPath, original: Path | str) -> str:
    parts: list[str] = []
    for part in relative.parts:
        if part in ("", ".", "/"):
            continue
        if part == "..":
            if not parts:
                raise PathContainmentError(f"path escapes repository root: {original}")
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        raise PathContainmentError("repository-relative path cannot be empty")
    return "/".join(parts)


@dataclass(frozen=True, order=True)
class RepositoryRelativePath:
    """A validated, portable path relative to a repository root."""

    value: str

    def __post_init__(self) -> None:
        normalized = _normalize_relative_value(self.value)
        object.__setattr__(self, "value", normalized)

    def __str__(self) -> str:
        return self.value

    def __fspath__(self) -> str:
        return self.value

    @classmethod
    def from_path(cls, repository_root: Path | str, path: Path | str) -> "RepositoryRelativePath":
        return cls(normalize_repository_relative_path(repository_root, path))


def _normalize_relative_value(value: str | Path) -> str:
    raw = _posix(value)
    if _is_absolute_posix(raw):
        raise PathContainmentError(f"path must be repository-relative: {value}")
    return _normalize_parts(PurePosixPath(raw), value)


class ArtifactPolicyViolation(ValueError):
    """Raised when a generated artifact is outside its stage boundary."""


class ArtifactPolicy:
    """The single allow-list for generated migration artifacts."""

    _EXACT: Mapping[str, frozenset[str]] = {
        "setup": frozenset({"migration/migration-state.yaml"}),
        "analyze": frozenset(
            {
                "migration/analysis.md",
                "migration/analysis.json",
                "migration/fleet/fleet-interface.yaml",
            }
        ),
        "migrate": frozenset({"migration/changes.md", "migration/changes.json"}),
        "verify": frozenset({"migration/verification.md", "migration/verification.json"}),
        "fleet_config": frozenset(
            {
                "migration/fleet/fleet-profile.yaml",
                "migration/fleet/assumptions.md",
                "migration/fleet/fleet-config.json",
            }
        ),
        "report": frozenset({"migration/report.html"}),
        "chart": frozenset({"migration/patient-chart.html"}),
    }
    # Verify also writes baseline and per-robot evidence below these directories.
    _VERIFY_PREFIXES: tuple[str, ...] = ("migration/baseline/", "migration/verification/")
    # Fleet config writes the generated Open-RMF tree below this directory.
    _FLEET_CONFIG_PREFIXES: tuple[str, ...] = ("migration/fleet/rmf/",)
    # Deploy writes nothing outside this directory.
    _DEPLOY_PREFIXES: tuple[str, ...] = ("migration/deploy/",)
    # The report step writes only this file; it travels in the commit of the
    # stage whose outcome it reports.
    REPORT_PATH = "migration/report.html"
    CHART_PATH = "migration/patient-chart.html"
    REPORTED_STAGES = frozenset(("analyze", "migrate", "build", "verify", "fleet_config", "deploy"))

    def normalize(self, path: Path | str) -> str:
        return _normalize_relative_value(path)

    def is_allowed(
        self,
        stage: str,
        path: Path | str,
        *,
        source_path: bool = False,
    ) -> bool:
        try:
            normalized = self.normalize(path)
        except PathContainmentError:
            return False
        if normalized in self._EXACT.get(stage, frozenset()):
            return True
        if normalized == self.REPORT_PATH:
            return not source_path and (stage == "report" or stage in self.REPORTED_STAGES)
        if normalized == self.CHART_PATH:
            return not source_path and (stage == "chart" or stage in self.REPORTED_STAGES)
        if stage == "deploy":
            return not source_path and any(
                normalized.startswith(prefix) and normalized != prefix.rstrip("/")
                for prefix in self._DEPLOY_PREFIXES
            )
        if stage == "build" and source_path:
            return (
                not normalized.startswith("migration/")
                and PurePosixPath(normalized).name in {"package.xml", "CMakeLists.txt"}
            )
        if stage == "build" and normalized.startswith("migration/logs/"):
            return normalized != "migration/logs/"
        if stage == "verify":
            return not source_path and any(
                normalized.startswith(prefix) and normalized != prefix.rstrip("/")
                for prefix in self._VERIFY_PREFIXES
            )
        if stage == "fleet_config":
            return not source_path and any(
                normalized.startswith(prefix) and normalized != prefix.rstrip("/")
                for prefix in self._FLEET_CONFIG_PREFIXES
            )
        return stage == "migrate" and source_path and not normalized.startswith("migration/")

    def validate(
        self,
        stage: str,
        path: Path | str,
        *,
        source_path: bool = False,
    ) -> str:
        normalized = self.normalize(path)
        if not self.is_allowed(stage, normalized, source_path=source_path):
            raise ArtifactPolicyViolation(
                f"artifact path is not allowed for {stage}: {normalized}"
            )
        return normalized

    def allowed_paths(self, stage: str) -> frozenset[str]:
        return self._EXACT.get(stage, frozenset())
