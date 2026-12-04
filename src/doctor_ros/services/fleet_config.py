"""Turn the recorded Fleet Interface and the fleet profile into Open-RMF configuration.

The service does all I/O and commits once per outcome; every decision is
made by the pure functions in :mod:`doctor_ros.fleet`. It never reads the
user documents behind ``provided`` values and never calls a Language Model
Service. A single robot is a fleet of one and uses the same flow.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from doctor_ros.domain.fleet_profile import (
    FLEET_INTERFACE_PATH,
    PROFILE_PATH,
    RMF_ROOT,
    STATUS_PATH,
    ASSUMPTIONS_PATH,
    FleetConfigRequest,
    FleetConfigResult,
    FleetProfile,
    ProfileIssue,
    ValidationFailure,
    dump_profile,
    load_profile,
)
from doctor_ros.domain.models import Diagnostic, FleetInterface, StageContext
from doctor_ros.domain.paths import PathContainmentError, normalize_repository_relative_path
from doctor_ros.fleet.defaults import apply_defaults
from doctor_ros.fleet.generate import generate
from doctor_ros.fleet.graph import build_graph
from doctor_ros.fleet.maps import MapError, MapGrid, image_path, load_map, parse_map_yaml
from doctor_ros.fleet.merge import merge, unknown_robots
from doctor_ros.fleet.provenance import check_provenance
from doctor_ros.fleet.render import counts, render_assumptions, render_status
from doctor_ros.fleet.schema import validate_schema
from doctor_ros.fleet.skeleton import mission_yaml_files, skeleton
from doctor_ros.fleet.validate import validate, validate_warnings
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository

from .analysis import SafeYamlParser
from .baseline import fleet_interface_from_dict
from .rmf_runners import find_runners
from .staging import StageCommitter

STAGE = "fleet_config"
ANALYSIS_PATH = "migration/analysis.json"


@dataclass
class _Run:
    blocking: list[Any] = field(default_factory=list)       # Diagnostic or ProfileIssue
    warnings: list[Diagnostic] = field(default_factory=list)
    profile: dict[str, Any] | None = None
    profile_text: str | None = None
    profile_written: bool = False
    validation: tuple[ValidationFailure, ...] = ()
    generated: dict[str, bytes] = field(default_factory=dict)
    map_inputs: dict[str, bytes] = field(default_factory=dict)
    config_inputs: frozenset[str] = frozenset()


def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, stage=STAGE, **kwargs)


def _issue_diagnostic(issue: ProfileIssue) -> Diagnostic:
    return _diagnostic(issue.code, issue.message, path=PROFILE_PATH, configured_value=issue.path)


class FleetConfigService:
    def __init__(
        self,
        git: GitRepository,
        filesystem: FileSystem | None = None,
        *,
        yaml_parser: Any = None,
        stage_committer: StageCommitter | None = None,
    ) -> None:
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)
        self.yaml_parser = yaml_parser or SafeYamlParser()
        self.stage_committer = stage_committer or StageCommitter(git)

    # -- reading ---------------------------------------------------------------------

    def _read(self, path: str) -> str | None:
        try:
            return self.filesystem.read_text(path) if self.filesystem.is_file(path) else None
        except (OSError, UnicodeDecodeError, ValueError):
            return None

    def _json(self, path: str) -> Any:
        text = self._read(path)
        try:
            return json.loads(text) if text is not None else None
        except ValueError:
            return None

    def _fleet_interface(self, run: _Run) -> FleetInterface | None:
        text = self._read(FLEET_INTERFACE_PATH)
        if text is None:
            run.blocking.append(_diagnostic(
                "fleet_interface_missing", "run analyze first; the Fleet Interface is missing.",
                path=FLEET_INTERFACE_PATH))
            return None
        try:
            return fleet_interface_from_dict(self.yaml_parser.parse(text, path=FLEET_INTERFACE_PATH) or {})
        except Exception as exc:
            run.blocking.append(_diagnostic(
                "fleet_interface_invalid", "run analyze again; the Fleet Interface could not be read.",
                path=FLEET_INTERFACE_PATH, cause=str(exc)))
            return None

    def _completed_analysis(self, run: _Run) -> Mapping[str, Any] | None:
        analysis = self._json(ANALYSIS_PATH)
        if not isinstance(analysis, Mapping) or analysis.get("outcome") not in ("success", "incomplete"):
            run.blocking.append(_diagnostic(
                "fleet_analysis_incomplete",
                "run analyze first; fleet configuration requires a completed analysis.",
                path=ANALYSIS_PATH,
            ))
            return None
        return analysis

    def _is_file(self, path: str) -> bool:
        try:
            return self.filesystem.is_file(path)
        except (OSError, ValueError):
            return False

    def _config_inputs(self, request: FleetConfigRequest, fleet: FleetInterface, run: _Run) -> frozenset[str]:
        inputs: set[str] = set()
        for raw in request.config_paths:
            try:
                relative = normalize_repository_relative_path(self.git.root, raw)
            except PathContainmentError:
                run.blocking.append(_diagnostic(
                    "config_path_outside_repository",
                    "configuration inputs must be inside the repository so provenance stays portable.",
                    configured_value=raw))
                continue
            if not self._is_file(relative):
                run.blocking.append(_diagnostic(
                    "config_path_missing", "the configuration input does not exist.", path=relative))
                continue
            inputs.add(relative)
        for record in fleet.fleet_configuration:
            if record.detected_format and self._is_file(record.path):
                inputs.add(record.path)
        previous = self._json(STATUS_PATH)
        if isinstance(previous, Mapping):
            for path in previous.get("config_inputs") or ():
                if isinstance(path, str) and self._is_file(path):
                    inputs.add(path)
        return frozenset(inputs)

    def _missions(self, inventory: list[Mapping[str, Any]]) -> dict[str, Any]:
        missions: dict[str, Any] = {}
        for path in mission_yaml_files(inventory):
            text = self._read(path)
            if text is None:
                continue
            try:
                missions[path] = self.yaml_parser.parse(text, path=path)
            except Exception:
                continue  # an unparsable mission simply contributes no waypoints
        return missions

    def _repo_paths(self) -> frozenset[str]:
        return frozenset(
            path.as_posix() for path in self.filesystem.walk(".")
            if path.parts and path.parts[0] != ".git"
        )

    def _maps(self, profile: Mapping[str, Any], run: _Run) -> tuple[dict[str, MapGrid], dict[str, bytes],
                                                                     dict[str, tuple[str, str]]]:
        grids: dict[str, MapGrid] = {}
        images: dict[str, bytes] = {}
        errors: dict[str, tuple[str, str]] = {}
        for level in sorted(FleetProfile(profile).levels(), key=lambda item: str(item["name"])):
            name, map_file = str(level["name"]), str(level["map_file"])
            try:
                if not self._is_file(map_file):
                    raise MapError("map_file_missing", f"the map file {map_file} does not exist", map_file)
                text = self.filesystem.read_text(map_file)
                image = image_path(map_file, parse_map_yaml(text, map_file))
                if not self._is_file(image):
                    raise MapError("map_file_missing", f"the map image {image} does not exist", image)
                content = self.filesystem.read_bytes(image)
                grids[name] = load_map(text, content, map_file=map_file, image=image)
                images[name] = content
                run.map_inputs[map_file] = text.encode("utf-8")
                run.map_inputs[image] = content
            except MapError as exc:
                errors[name] = (exc.code, f"{exc.path or map_file}: {exc}")
            except (OSError, ValueError, UnicodeDecodeError) as exc:
                errors[name] = ("map_file_missing", f"{map_file}: {exc}")
        return grids, images, errors

    # -- entry point -----------------------------------------------------------------

    def fleet_config(self, request: FleetConfigRequest) -> FleetConfigResult:
        context = request.context
        branch_failure = self.stage_committer._ensure_migration_branch(context, STAGE)
        if branch_failure is not None:
            return FleetConfigResult("failure", branch_failure.diagnostics, context.migration_branch, False)
        run = _Run()
        try:
            outcome = self._run(request, run)
        except Exception as exc:  # keep the commit-every-outcome contract on unexpected errors
            run.blocking.append(_diagnostic("fleet_config_failed", "fleet configuration failed.", cause=str(exc)))
            outcome = "failure"
        return self._finish(context, run, outcome)

    def _run(self, request: FleetConfigRequest, run: _Run) -> str:
        fleet = self._fleet_interface(run)
        if fleet is None:
            return "failure"
        analysis = self._completed_analysis(run)
        if analysis is None:
            return "failure"
        run.config_inputs = self._config_inputs(request, fleet, run)
        if run.blocking:
            return "failure"
        inventory = [item for item in analysis.get("inventory", ()) if isinstance(item, Mapping)]
        fresh = skeleton(fleet, inventory, self._missions(inventory))

        existing_text = self._read(PROFILE_PATH)
        if existing_text is None:
            run.profile = fresh
            run.profile_text = dump_profile(fresh)
            self.filesystem.write_text_atomic(PROFILE_PATH, run.profile_text)
            run.profile_written = True
            run.blocking.append(_diagnostic(
                "fleet_profile_missing",
                "wrote a skeleton fleet profile from the Fleet Interface; review and complete it, then run "
                "fleet-config again. No Open-RMF files were generated.", path=PROFILE_PATH))
            return "failure"
        try:
            existing = load_profile(existing_text, self.yaml_parser)
        except Exception as exc:
            run.blocking.append(_diagnostic(
                "fleet_profile_invalid_yaml", "the fleet profile is not a YAML mapping.", path=PROFILE_PATH,
                cause=str(exc)))
            return "failure"

        merged = merge(existing, fresh)
        run.warnings.extend(_diagnostic(
            "robot_not_in_fleet_interface", "the profile keeps a robot the Fleet Interface no longer lists.",
            path=PROFILE_PATH, configured_value=robot_id) for robot_id in unknown_robots(merged, fleet))
        run.profile = merged
        issues = check_provenance(merged, self._repo_paths(), run.config_inputs)
        if issues:
            run.blocking.append(_diagnostic(
                "profile_provenance_invalid", "profile values have invalid provenance; the profile was not changed.",
                path=PROFILE_PATH))
            run.blocking.extend(issues)
            return "failure"

        filled, default_issues = apply_defaults(merged, fleet)
        run.profile = filled
        run.profile_text = dump_profile(filled)
        if run.profile_text != existing_text:
            self.filesystem.write_text_atomic(PROFILE_PATH, run.profile_text)
            run.profile_written = True
        if default_issues:
            run.blocking.append(_diagnostic(
                "defaults_unresolved", "required values have no documented default; add them to the profile.",
                path=PROFILE_PATH))
            run.blocking.extend(default_issues)
            return "failure"
        schema_issues = validate_schema(filled)
        if schema_issues:
            run.blocking.append(_diagnostic(
                "profile_schema_invalid", "the fleet profile does not match schema v1.", path=PROFILE_PATH))
            run.blocking.extend(schema_issues)
            return "failure"

        grids, images, map_errors = self._maps(filled, run)
        run.validation = validate(filled, build_graph(filled), grids, map_errors)
        if run.validation:
            run.blocking.append(_diagnostic(
                "fleet_validation_failed", "fleet validation failed; no Open-RMF files were generated.",
                path=ASSUMPTIONS_PATH))
            return "failure"
        # Non-blocking advisories (narrow passages, etc.) — reported as warnings.
        passage_warnings = validate_warnings(filled, build_graph(filled), grids)
        for pw in passage_warnings:
            run.warnings.append(_diagnostic(
                pw.check, pw.detail, path=ASSUMPTIONS_PATH, configured_value=pw.element))
        runners = find_runners(self.filesystem, inventory, self.yaml_parser)
        run.generated = {f"{RMF_ROOT}/{name}": content
                         for name, content in generate(filled, grids, images, runners).items()}
        return "success"

    # -- writing and committing --------------------------------------------------------

    def _write(self, path: str, content: bytes, artifacts: list[str]) -> None:
        """Write only changed files, so an identical rerun is a clean no-op commit."""

        if self._is_file(path) and self.filesystem.read_bytes(path) == content:
            return
        self.filesystem.write_bytes_atomic(path, content)
        artifacts.append(path)

    def _finish(self, context: StageContext, run: _Run, outcome: str) -> FleetConfigResult:
        artifacts: list[str] = []
        try:
            # Removed files are staged by StageCommitter as pending deletions.
            for path in self.filesystem.walk(RMF_ROOT):
                relative = Path(path).as_posix()
                if relative not in run.generated:
                    self.filesystem.remove(relative)
            for path, content in run.generated.items():
                self._write(path, content, artifacts)
            if run.profile_written:
                artifacts.append(PROFILE_PATH)
            assumptions = render_assumptions(run.profile, outcome, run.blocking, run.validation)
            status = render_status(
                outcome=outcome, profile_text=run.profile_text, maps=run.map_inputs, generated=run.generated,
                validation=run.validation, profile=run.profile, diagnostics=run.blocking + run.warnings,
                config_inputs=run.config_inputs,
            )
            self._write(ASSUMPTIONS_PATH, assumptions.encode("utf-8"), artifacts)
            self._write(STATUS_PATH, status.encode("utf-8"), artifacts)
        except Exception as exc:
            diagnostics = self._diagnostics(run) + (_diagnostic(
                "artifact_write_failed", "fleet configuration artifacts could not be written.", cause=str(exc)),)
            return self._result("failure", diagnostics, context, False, run)
        committed = self.stage_committer.commit(context, STAGE, outcome, tuple(dict.fromkeys(artifacts)))
        diagnostics = self._diagnostics(run) + tuple(committed.diagnostics)
        return self._result(outcome if committed.committed else "failure", diagnostics, context,
                            committed.committed, run)

    @staticmethod
    def _diagnostics(run: _Run) -> tuple[Diagnostic, ...]:
        items = [item if isinstance(item, Diagnostic) else _issue_diagnostic(item) for item in run.blocking]
        return tuple(items + run.warnings)

    @staticmethod
    def _result(outcome: str, diagnostics, context: StageContext, committed: bool, run: _Run) -> FleetConfigResult:
        unsupported = FleetProfile(run.profile or {}).unsupported()
        totals = counts(run.profile)
        generated = tuple(sorted(run.generated))
        data = {
            "profile_path": PROFILE_PATH,
            "generated": list(generated),
            "validation": [failure.to_dict() for failure in run.validation],
            "counts": totals,
            "unsupported": [rule.to_dict() for rule in unsupported],
        }
        return FleetConfigResult(
            outcome, tuple(diagnostics), context.migration_branch, committed, data,
            generated=generated, validation=run.validation, counts=totals, unsupported=unsupported,
        )


__all__ = ["FleetConfigService"]
