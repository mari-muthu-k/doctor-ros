"""Turn the verified robots and the generated fleet configuration into on-site rollout files.

The service does all I/O and commits once per outcome; every decision is made
by the pure functions in :mod:`doctor_ros.deploy`. It only writes files under
``migration/deploy/``: it never starts containers, opens network connections,
touches robots or calls a Language Model Service. ``target: aws`` is rejected
before any read or write. A single robot is a fleet of one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from doctor_ros.deploy import settings as deploy_settings
from doctor_ros.deploy.bridge import bridge_document, fleet_topics, resolve
from doctor_ros.deploy.dds import bridge_env, fleet_env
from doctor_ros.deploy.gate import GateResult, gate, parse_report
from doctor_ros.deploy.qos import overrides_document
from doctor_ros.deploy.render import DeployView, render_deploy_json, render_rollout_md, sha256
from doctor_ros.deploy.rollout import plan
from doctor_ros.domain.baseline import TopicsSpec
from doctor_ros.domain.deploy import (
    BRIDGE_DIR,
    DEPLOY_ARTIFACTS,
    DEPLOY_ROOT,
    FLEET_ENV_PATH,
    KEPT_ON_FAILURE,
    QOS_DIR,
    ROLLOUT_PATH,
    SETTINGS_PATH,
    STATUS_PATH,
    BridgeEntry,
    DeployRequest,
    DeployResult,
    RobotGate,
    UnsupportedEntry,
)
from doctor_ros.domain.fleet_profile import (
    FLEET_INTERFACE_PATH,
    PROFILE_PATH,
    STATUS_PATH as FLEET_STATUS_PATH,
    FleetProfile,
    ProfileIssue,
    load_profile,
)
from doctor_ros.domain.models import Diagnostic, StageContext
from doctor_ros.domain.verification import VERIFICATION_JSON, VerificationReport
from doctor_ros.fleet.emit import dump_yaml
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository

from .analysis import SafeYamlParser
from .baseline import fleet_interface_from_dict
from .staging import StageCommitter

STAGE = "deploy"


def topics_path(robot_id: str) -> str:
    return f"migration/baseline/{robot_id}/topics.yaml"


@dataclass
class _Run:
    blocking: list[Any] = field(default_factory=list)
    warnings: list[Diagnostic] = field(default_factory=list)
    gates: tuple[RobotGate, ...] = ()
    view: DeployView | None = None
    settings: dict[str, Any] | None = None
    settings_text: str | None = None
    generated: dict[str, bytes] = field(default_factory=dict)
    inputs: dict[str, str] = field(default_factory=dict)
    unsupported: tuple[UnsupportedEntry, ...] = ()


def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, stage=STAGE, **kwargs)


def _issue_diagnostic(issue: ProfileIssue) -> Diagnostic:
    return _diagnostic(issue.code, issue.message, path=SETTINGS_PATH, configured_value=issue.path)


class DeployService:
    def __init__(
        self,
        git: GitRepository,
        filesystem: FileSystem | None = None,
        *,
        yaml_parser: Any = None,
        stage_committer: StageCommitter | None = None,
        demo_generator: Any = None,
    ) -> None:
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)
        self.yaml_parser = yaml_parser or SafeYamlParser()
        self.stage_committer = stage_committer or StageCommitter(git)
        self.demo_generator = demo_generator

    # -- reading ---------------------------------------------------------------------

    def _is_file(self, path: str) -> bool:
        try:
            return self.filesystem.is_file(path)
        except (OSError, ValueError):
            return False

    def _bytes(self, path: str) -> bytes | None:
        try:
            return self.filesystem.read_bytes(path) if self._is_file(path) else None
        except (OSError, ValueError):
            return None

    def _json(self, path: str) -> Any:
        content = self._bytes(path)
        try:
            return json.loads(content.decode("utf-8")) if content is not None else None
        except (UnicodeDecodeError, ValueError):
            return None

    def _yaml(self, text: str, path: str) -> Any:
        return self.yaml_parser.parse(text, path=path)

    def _known_types(self) -> dict[str, str]:
        content = self._bytes(FLEET_INTERFACE_PATH)
        if content is None:
            return {}
        try:
            fleet = fleet_interface_from_dict(self._yaml(content.decode("utf-8"), FLEET_INTERFACE_PATH) or {})
        except Exception:
            return {}
        types: dict[str, str] = {}
        for robot in fleet.robots:
            for endpoint in robot.endpoints:
                if endpoint.kind == "topic" and endpoint.message_type:
                    types.setdefault(resolve(endpoint.name, robot.namespace), endpoint.message_type)
        for endpoint in fleet.fleet_endpoints:
            if endpoint.kind == "topic" and endpoint.message_type:
                types.setdefault(resolve(endpoint.name, None), endpoint.message_type)
        return types

    def _topics(self, robot_id: str, run: _Run) -> TopicsSpec | None:
        path = topics_path(robot_id)
        content = self._bytes(path)
        if content is None:
            return None
        run.inputs[path] = sha256(content)
        try:
            return TopicsSpec.from_yaml(content.decode("utf-8"))
        except Exception:
            return None

    # -- entry point -----------------------------------------------------------------

    def deploy(self, request: DeployRequest) -> DeployResult:
        context = request.context
        if request.target == "aws" or context is None:
            return DeployResult("failure", (_diagnostic(
                "deploy_target_unsupported",
                "target aws is not supported yet: AWS deployment is F9 and arrives with Spec 5. "
                "Use target site; no file was written and nothing was committed.",
                configured_value="aws"),), context.migration_branch if context else None, False, target="aws")
        branch_failure = self.stage_committer._ensure_migration_branch(context, STAGE)
        if branch_failure is not None:
            return DeployResult("failure", branch_failure.diagnostics, context.migration_branch, False,
                                target=request.target)
        run = _Run()
        try:
            outcome = self._run(request, run)
        except Exception as exc:  # keep the commit-every-outcome contract on unexpected errors
            run.blocking.append(_diagnostic("deploy_failed", "deploy failed.", cause=str(exc)))
            run.generated = {}
            outcome = "failure"
        return self._finish(request, run, outcome)

    def _settings(self, profile: FleetProfile, run: _Run) -> dict[str, Any] | None:
        fresh = deploy_settings.skeleton(profile.robot_ids())
        existing_bytes = self._bytes(SETTINGS_PATH)
        existing_text = existing_bytes.decode("utf-8", errors="replace") if existing_bytes is not None else None
        if existing_text is None:
            merged, unknown = fresh, ()
        else:
            try:
                existing = self._yaml(existing_text, SETTINGS_PATH)
                if not isinstance(existing, Mapping):
                    raise ValueError("the deploy settings must be a YAML mapping")
            except Exception as exc:
                run.blocking.append(_diagnostic(
                    "deploy_settings_invalid", "the deploy settings are not a YAML mapping.", path=SETTINGS_PATH,
                    cause=str(exc)))
                return None
            merged, unknown = deploy_settings.merge(existing, fresh)
        run.warnings.extend(_diagnostic(
            "robot_not_in_profile", "the deploy settings keep a robot the fleet profile no longer lists.",
            path=SETTINGS_PATH, configured_value=robot_id) for robot_id in unknown)
        text = dump_yaml(merged)
        run.settings, run.settings_text = merged, text
        run.inputs[SETTINGS_PATH] = sha256(text)
        return merged

    def _run(self, request: DeployRequest, run: _Run) -> str:
        context = request.context
        fleet_status_bytes = self._bytes(FLEET_STATUS_PATH)
        profile_bytes = self._bytes(PROFILE_PATH)
        verification_bytes = self._bytes(VERIFICATION_JSON)
        for path, content in ((FLEET_STATUS_PATH, fleet_status_bytes), (PROFILE_PATH, profile_bytes),
                              (VERIFICATION_JSON, verification_bytes)):
            if content is not None:
                run.inputs[path] = sha256(content)
        fleet_status = self._json(FLEET_STATUS_PATH)
        profile = FleetProfile({})
        if profile_bytes is not None:
            try:
                profile = FleetProfile(load_profile(profile_bytes.decode("utf-8"), self.yaml_parser))
            except Exception:
                profile_bytes = None
        report = parse_report(self._json(VERIFICATION_JSON))
        result: GateResult = gate(fleet_status, profile_bytes, report, profile)
        run.blocking.extend(result.blocking)
        if not result.gates:
            if profile.robot_ids():
                self._settings(profile, run)
            return "failure"

        settings = self._settings(profile, run)
        if settings is None:
            run.gates = result.gates
            return "failure"
        specs = {item.robot_id: self._topics(item.robot_id, run) for item in result.gates}
        gates = tuple(
            RobotGate(item.robot_id, item.verdict, item.stack, False, "topics_missing", item.watch)
            if item.eligible and specs[item.robot_id] is None else item
            for item in result.gates
        )
        missing = [item.robot_id for item in gates if item.reason == "topics_missing"]
        run.blocking.extend(_diagnostic(
            "topics_missing", "the robot has no readable topics.yaml; run verify with its baseline first.",
            path=topics_path(robot_id), configured_value=robot_id) for robot_id in missing)
        run.gates = gates
        eligible_pending = [item.robot_id for item in gates if item.eligible and item.pending]
        issues = deploy_settings.validate(settings, eligible_pending)
        if issues:
            run.blocking.append(_diagnostic(
                "deploy_settings_invalid", "the deploy settings are invalid; fix the listed fields.",
                path=SETTINGS_PATH))
            run.blocking.extend(issues)
            return "failure"
        eligible = sum(item.eligible for item in gates)
        if eligible == 0:
            if not any(getattr(item, "code", None) == "no_robot_eligible" for item in run.blocking):
                run.blocking.append(_diagnostic(
                    "no_robot_eligible", "no robot has a PASS or PARTIAL verdict; nothing can be rolled out.",
                    path=VERIFICATION_JSON))
            return "failure"
        outcome = "success" if eligible == len(gates) else "incomplete"

        known_types = self._known_types()
        bridges: dict[str, tuple[BridgeEntry, ...]] = {}
        qos: dict[str, tuple[BridgeEntry, ...]] = {}
        unsupported: list[UnsupportedEntry] = []
        for item in gates:
            robot = report.robot(item.robot_id) if report is not None else None
            pairs = list(robot.check("qos").details.get("pairs", ())) if robot is not None else []
            entries, skipped = fleet_topics(item.robot_id, specs[item.robot_id], profile,
                                            known_types=known_types, pairs=pairs)
            if item.pending:
                bridges[item.robot_id] = entries
                unsupported.extend(skipped)
            if item.eligible:
                qos[item.robot_id] = tuple(entry for entry in entries if not entry.origin.startswith("default:"))
        run.unsupported = tuple(unsupported)
        steps = plan(gates, settings, context, verification_sha256=run.inputs.get(VERIFICATION_JSON))

        generated: dict[str, bytes] = {FLEET_ENV_PATH: fleet_env(settings).encode("utf-8")}
        for robot_id, entries in bridges.items():
            generated[f"{BRIDGE_DIR}/{robot_id}.yaml"] = dump_yaml(bridge_document(entries)).encode("utf-8")
            generated[f"{BRIDGE_DIR}/{robot_id}.env"] = bridge_env(settings, robot_id).encode("utf-8")
        for robot_id, entries in qos.items():
            generated[f"{QOS_DIR}/{robot_id}.yaml"] = dump_yaml(overrides_document(entries)).encode("utf-8")
        view = DeployView(outcome, request.target, gates, steps, bridges, qos, run.unsupported, settings,
                          dict(run.inputs), {}, ())
        if self.demo_generator is not None:
            generated.update(self.demo_generator(profile=profile, gates=gates, steps=steps, settings=settings,
                                                 bridges=bridges))
        run.generated = generated
        run.view = view
        return outcome

    # -- writing and committing --------------------------------------------------------

    def _write(self, path: str, content: bytes, artifacts: list[str]) -> None:
        """Write only changed files, so an identical rerun is a clean no-op commit."""

        if self._is_file(path) and self.filesystem.read_bytes(path) == content:
            return
        self.filesystem.write_bytes_atomic(path, content)
        artifacts.append(path)

    def _diagnostics(self, run: _Run) -> tuple[Diagnostic, ...]:
        items = [item if isinstance(item, Diagnostic) else _issue_diagnostic(item) for item in run.blocking]
        return tuple(items + run.warnings)

    def _finish(self, request: DeployRequest, run: _Run, outcome: str) -> DeployResult:
        context = request.context
        if outcome == "failure":
            run.generated = {}
        base = run.view or DeployView(outcome, request.target, run.gates, (), {}, {}, run.unsupported,
                                      run.settings, dict(run.inputs))
        diagnostics = self._diagnostics(run)
        tree = dict(run.generated)
        if outcome != "failure":
            rollout_view = DeployView(outcome, base.target, base.gates, base.steps, base.bridges, base.qos,
                                      base.unsupported, base.settings, base.inputs, {}, diagnostics)
            tree[ROLLOUT_PATH] = render_rollout_md(rollout_view).encode("utf-8")
        status_view = DeployView(outcome, base.target, base.gates, base.steps if outcome != "failure" else (),
                                 base.bridges if outcome != "failure" else {},
                                 base.qos if outcome != "failure" else {},
                                 base.unsupported if outcome != "failure" else (), base.settings, base.inputs,
                                 tree, diagnostics)
        artifacts: list[str] = []
        try:
            # Removed files are staged by StageCommitter as pending deletions.
            for path in self.filesystem.walk(DEPLOY_ROOT):
                relative = Path(path).as_posix()
                if relative not in tree and relative not in KEPT_ON_FAILURE:
                    self.filesystem.remove(relative)
            for path, content in sorted(tree.items()):
                self._write(path, content, artifacts)
            if run.settings_text is not None:
                self._write(SETTINGS_PATH, run.settings_text.encode("utf-8"), artifacts)
            self._write(STATUS_PATH, render_deploy_json(status_view).encode("utf-8"), artifacts)
        except Exception as exc:
            diagnostics = diagnostics + (_diagnostic(
                "artifact_write_failed", "deploy artifacts could not be written.", cause=str(exc)),)
            return self._result("failure", diagnostics, context, False, run, request)
        committed = self.stage_committer.commit(context, STAGE, outcome, tuple(dict.fromkeys(artifacts)))
        report = committed.data.get("report") if isinstance(committed.data, Mapping) else None
        return self._result(outcome if committed.committed else "failure",
                            diagnostics + tuple(committed.diagnostics), context, committed.committed, run, request,
                            report=report)

    @staticmethod
    def _result(outcome: str, diagnostics, context: StageContext, committed: bool, run: _Run,
                request: DeployRequest, *, report: Any = None) -> DeployResult:
        view = run.view
        steps = view.steps if view is not None and outcome != "failure" else ()
        generated = tuple(sorted(run.generated)) if outcome != "failure" else ()
        report_path = report.get("path") if isinstance(report, Mapping) else None
        data = {
            "target": request.target,
            "gates": [item.to_dict() for item in run.gates],
            "rollout": [step.to_dict() for step in steps],
            "generated": list(generated),
            "unsupported": [item.to_dict() for item in run.unsupported] if outcome != "failure" else [],
        }
        if report is not None:
            data["report"] = dict(report)
        return DeployResult(
            outcome, tuple(diagnostics), context.migration_branch, committed, data,
            target=request.target, gates=run.gates, rollout=steps, generated=generated,
            unsupported=run.unsupported if outcome != "failure" else (), artifact_paths=DEPLOY_ARTIFACTS,
            report_path=report_path,
        )


__all__ = ["DeployService", "topics_path"]
