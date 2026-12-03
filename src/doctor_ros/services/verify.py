"""Verify each robot's migrated ROS 2 behavior against its recorded ROS 1 baseline.

The service orchestrates ports and pure checks; it never builds a container
command itself and never calls a Language Model Service. A single robot is
a fleet of one and produces the same report schema as a multi-robot run.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping

from doctor_ros.domain.baseline import (
    BaselineManifest,
    GoalOutcome,
    InputsSpec,
    RosGraph,
    TopicsSpec,
    goals_from_json,
    load_yaml,
)
from doctor_ros.domain.models import Diagnostic, FleetInterface, RobotInterface, StageContext
from doctor_ros.domain.verification import (
    CHECKS,
    VERIFICATION_JSON,
    VERIFICATION_MD,
    CheckResult,
    RobotVerification,
    Unavailable,
    VerificationReport,
    VerifyRequest,
    VerifyResult,
)
from doctor_ros.ports.containers import ContainerRuntime
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository
from doctor_ros.ports.ros import BagConverter, BagReader, MigratedObservation, MigratedRunner, VerificationPlan
from doctor_ros.verification.graph_diff import diff_graph
from doctor_ros.verification.qos import check_qos
from doctor_ros.verification.render import load_report, render_json, render_markdown
from doctor_ros.verification.replay_compare import compare_replay
from doctor_ros.verification.scenario_compare import compare_scenario
from doctor_ros.verification.verdicts import (
    BUILD_LOG_PATH,
    build_gate,
    overall,
    plan_attempt,
    settle_attempt,
    unresolved_check,
)

from .baseline import BaselineService, baseline_dir, default_runtime, fleet_interface_from_dict
from .build import BuildService, WorkspaceLayoutDetector
from .images import DEFAULT_JAZZY_SIM_IMAGE, ImagePreparer, jazzy_sim_preparer
from .staging import StageCommitter

FLEET_INTERFACE = "migration/fleet/fleet-interface.yaml"
CHANGES = "migration/changes.json"
ANALYSIS = "migration/analysis.json"
EVIDENCE_ROOT = "migration/verification"
_COMMIT_OUTCOME = {"FAIL": "failure", "UNRESOLVED": "incomplete", "PARTIAL": "success", "PASS": "success"}


def evidence_dir(robot_id: str) -> str:
    baseline_dir(robot_id)  # validates the identifier
    return f"{EVIDENCE_ROOT}/{robot_id}"


class VerifyService:
    def __init__(
        self,
        git: GitRepository,
        filesystem: FileSystem | None = None,
        *,
        baseline_service: BaselineService | None = None,
        runner: MigratedRunner | None = None,
        converter: BagConverter | None = None,
        reader: BagReader | None = None,
        container_runtime: ContainerRuntime | None = None,
        runtime_factory: Callable[[str], ContainerRuntime] | None = None,
        image_preparer: ImagePreparer | None = None,
        image: str = DEFAULT_JAZZY_SIM_IMAGE,
        stage_committer: StageCommitter | None = None,
        temp_root: Path | None = None,
    ) -> None:
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)
        self.container_runtime = container_runtime
        self.runtime_factory = runtime_factory or default_runtime
        self.baseline_service = baseline_service or BaselineService(
            git, self.filesystem, container_runtime=container_runtime, runtime_factory=self.runtime_factory,
            temp_root=temp_root,
        )
        self.runner = runner
        self.converter = converter
        self.reader = reader
        self.image_preparer = image_preparer or jazzy_sim_preparer()
        self.image = image
        self.stage_committer = stage_committer or StageCommitter(git)
        self.temp_root = temp_root

    # -- helpers -----------------------------------------------------------------

    @staticmethod
    def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
        return Diagnostic(code=code, message=message, stage="verify", **kwargs)

    def _read(self, path: str) -> str | None:
        try:
            return self.filesystem.read_text(path) if self.filesystem.exists(path) else None
        except (OSError, UnicodeDecodeError):
            return None

    def _json(self, path: str) -> Any | None:
        text = self._read(path)
        if text is None:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None

    def _write(self, path: str, text: str, artifacts: list[str]) -> None:
        self.filesystem.write_text_atomic(path, text)
        artifacts.append(path)

    def _ports(self, runtime_name: str) -> tuple[ContainerRuntime, MigratedRunner, BagConverter, BagReader]:
        runtime = self.container_runtime or self.runtime_factory(runtime_name)
        runner = self.runner
        if runner is None:
            from doctor_ros.ports.ros_containers import JazzySimRunner

            runner = JazzySimRunner(runtime)
        converter, reader = self.converter, self.reader
        if converter is None or reader is None:
            from doctor_ros.ports.bags import RosbagsConverter, RosbagsReader

            converter = converter or RosbagsConverter()
            reader = reader or RosbagsReader()
        return runtime, runner, converter, reader

    def _failure(self, context: StageContext, diagnostics: list[Diagnostic]) -> VerifyResult:
        return VerifyResult("failure", tuple(diagnostics), context.migration_branch, False)

    # -- entry point ---------------------------------------------------------------

    def verify(self, request: VerifyRequest) -> VerifyResult:
        context = request.context
        diagnostics: list[Diagnostic] = []
        branch_failure = self.stage_committer._ensure_migration_branch(context, "verify")
        if branch_failure is not None:
            return VerifyResult("failure", branch_failure.diagnostics, context.migration_branch, False)

        fleet = self._fleet_interface(diagnostics)
        if fleet is None:
            return self._failure(context, diagnostics)
        known = {robot.robot_id: robot for robot in fleet.robots}
        unknown = sorted(set(request.robot_ids) - set(known))
        if unknown:
            diagnostics.extend(self._diagnostic(
                "unknown_robot", "the robot is not in the Fleet Interface.", configured_value=robot_id,
                path=FLEET_INTERFACE,
            ) for robot_id in unknown)
            return self._failure(context, diagnostics)
        selected = [known[robot_id] for robot_id in (request.robot_ids or sorted(known))]
        if not selected:
            diagnostics.append(self._diagnostic(
                "no_robots", "the Fleet Interface lists no robots to verify.", path=FLEET_INTERFACE))
            return self._failure(context, diagnostics)
        if request.import_bag is not None and len(selected) != 1:
            diagnostics.append(self._diagnostic(
                "import_bag_needs_one_robot", "an imported bag needs exactly one selected robot; pass --robot.",
                configured_value=str(request.import_bag),
            ))
            return self._failure(context, diagnostics)

        changes = self._json(CHANGES)
        analysis = self._json(ANALYSIS)
        previous = load_report(self._read(VERIFICATION_JSON))
        artifacts: list[str] = []

        if request.record_baseline:
            for robot in selected:
                recorded = self.baseline_service.record(
                    context, robot, import_bag=request.import_bag, runtime_name=request.runtime,
                    changes=changes if isinstance(changes, Mapping) else None,
                    analysis=analysis if isinstance(analysis, Mapping) else None,
                )
                artifacts.extend(recorded.artifacts)
                diagnostics.extend(recorded.diagnostics)

        build_text = self._read(BUILD_LOG_PATH)
        gate = build_gate(build_text)
        if gate is not None:
            diagnostics.append(self._diagnostic(
                "build_not_successful", "the latest build is not successful; every check is UNRESOLVED.",
                path=BUILD_LOG_PATH, cause=gate.detail,
            ))
        build_outcome = "missing"
        if build_text is not None:
            try:
                build_outcome = str(json.loads(build_text).get("outcome"))
            except (ValueError, AttributeError):
                build_outcome = "unreadable"

        results: list[RobotVerification] = []
        for robot in selected:
            stored = previous.robot(robot.robot_id) if previous is not None else None
            run, attempt = plan_attempt(stored.attempt if stored else 0, request.repair_cycle)
            if not run and stored is not None:
                diagnostics.append(self._diagnostic(
                    "repair_attempts_exhausted",
                    "three repair attempts were used without PASS; the final evidence is preserved.",
                    configured_value=robot.robot_id,
                ))
                results.append(RobotVerification(
                    stored.robot_id, stored.checks, stored.overall, stored.deciding_checks, stored.attempt, False,
                ))
                continue
            if gate is not None:
                checks = tuple(
                    unresolved_check(name, robot.robot_id, gate, BUILD_LOG_PATH) for name in CHECKS
                )
            else:
                try:
                    checks = self._verify_robot(context, robot, request, artifacts)
                except Exception as exc:
                    failure = Unavailable("migrated_app", f"verification of {robot.robot_id} failed: {exc}")
                    evidence = f"{evidence_dir(robot.robot_id)}/session-log.txt"
                    checks = tuple(unresolved_check(name, robot.robot_id, failure, evidence) for name in CHECKS)
            verdict, deciding = overall(checks)
            attempt, allowed = settle_attempt(attempt, verdict)
            results.append(RobotVerification(robot.robot_id, checks, verdict, deciding, attempt, allowed))

        # Keep stored results for robots that were not selected in this run.
        if previous is not None:
            selected_ids = {robot.robot_id for robot in selected}
            results.extend(item for item in previous.robots if item.robot_id not in selected_ids and item.robot_id in known)

        run_verdict, deciding_robots = overall({item.robot_id: item.overall for item in results})
        report = VerificationReport(
            baseline_commit=context.baseline_commit,
            migration_branch=context.migration_branch,
            build_log={"path": BUILD_LOG_PATH, "outcome": build_outcome},
            overall=run_verdict,
            robots=tuple(results),
            deciding_robots=deciding_robots,
        )
        try:
            self._write(VERIFICATION_JSON, render_json(report), artifacts)
            self._write(VERIFICATION_MD, render_markdown(report), artifacts)
        except Exception as exc:
            diagnostics.append(self._diagnostic(
                "artifact_write_failed", "verification artifacts could not be written.", cause=str(exc)))
            return VerifyResult("failure", tuple(diagnostics), context.migration_branch, False,
                                data=report.to_dict(), report=report)
        outcome = _COMMIT_OUTCOME[run_verdict]
        committed = self.stage_committer.commit(context, "verify", outcome, tuple(dict.fromkeys(artifacts)))
        diagnostics.extend(committed.diagnostics)
        if not committed.committed:
            outcome = "failure"
        return VerifyResult(
            outcome, tuple(diagnostics), context.migration_branch, committed.committed,
            data=report.to_dict(), report=report,
        )

    def _fleet_interface(self, diagnostics: list[Diagnostic]) -> FleetInterface | None:
        text = self._read(FLEET_INTERFACE)
        if text is None:
            diagnostics.append(self._diagnostic(
                "fleet_interface_missing", "run analyze first; the Fleet Interface is missing.", path=FLEET_INTERFACE))
            return None
        try:
            return fleet_interface_from_dict(load_yaml(text) or {})
        except Exception as exc:
            diagnostics.append(self._diagnostic(
                "fleet_interface_invalid", "the Fleet Interface could not be read.", path=FLEET_INTERFACE,
                cause=str(exc)))
            return None

    # -- one robot -----------------------------------------------------------------

    def _verify_robot(
        self,
        context: StageContext,
        robot: RobotInterface,
        request: VerifyRequest,
        artifacts: list[str],
    ) -> tuple[CheckResult, ...]:
        robot_id = robot.robot_id
        directory = baseline_dir(robot_id)
        evidence = evidence_dir(robot_id)
        paths = {name: f"{evidence}/{name}.json" for name in CHECKS}
        # Not ``*.log``: common .gitignore files exclude it and the file must be committed.
        session_log = f"{evidence}/session-log.txt"
        topics_path = f"{directory}/topics.yaml"

        spec: TopicsSpec | None = None
        topics_text = self._read(topics_path)
        spec_problem = "no topics.yaml; run verify with the baseline-recording option first"
        if topics_text is not None:
            try:
                spec = TopicsSpec.from_yaml(topics_text)
            except Exception as exc:
                spec_problem = f"topics.yaml is invalid: {exc}"
        if spec is None:
            missing = Unavailable("baseline", spec_problem, topics_path)
            checks = tuple(unresolved_check(name, robot_id, missing, topics_path) for name in CHECKS)
            self._write_evidence(checks, paths, None, session_log, artifacts)
            return checks

        manifest: BaselineManifest | None = None
        manifest_text = self._read(f"{directory}/baseline.yaml")
        if manifest_text is not None:
            try:
                manifest = BaselineManifest.from_yaml(manifest_text)
            except Exception:
                manifest = None
        baseline_graph: RosGraph | Unavailable
        graph_data = self._json(f"{directory}/graph.json")
        baseline_graph = RosGraph.from_dict(graph_data) if isinstance(graph_data, Mapping) else Unavailable(
            "baseline", "no recorded ROS 1 graph", f"{directory}/graph.json")
        baseline_goals: tuple[GoalOutcome, ...] | Unavailable
        navigation_text = self._read(f"{directory}/navigation.json")
        try:
            baseline_goals = goals_from_json(navigation_text) if navigation_text else Unavailable(
                "baseline", "no recorded baseline navigation outcomes", f"{directory}/navigation.json")
        except Exception:
            baseline_goals = Unavailable("baseline", "navigation.json is invalid", f"{directory}/navigation.json")
        if isinstance(baseline_goals, tuple) and not baseline_goals:
            baseline_goals = Unavailable("baseline", "the baseline has no navigation goals", f"{directory}/navigation.json")
        inputs: InputsSpec | None = None
        inputs_text = self._read(f"{directory}/inputs.yaml")
        if inputs_text is not None:
            try:
                inputs = InputsSpec.from_yaml(inputs_text)
            except Exception:
                inputs = None
        bag: Path | Unavailable
        if manifest is not None and manifest.bag and self.filesystem.is_file(manifest.bag):
            bag = Path(self.git.root) / manifest.bag
        else:
            bag = Unavailable("baseline", "no baseline bag (source none); add inputs.yaml or import a ROS 1 bag",
                              f"{directory}/baseline.yaml")

        runtime, runner, converter, reader = self._ports(request.runtime)
        temp = Path(tempfile.mkdtemp(prefix="doctor-ros-verify-", dir=self.temp_root))
        log_text = ""
        try:
            converted: Path | Unavailable | None = None
            if isinstance(bag, Path):
                converted = converter.to_ros2(bag, temp / "converted")
            image_diagnostics: list[Diagnostic] = []
            if not self.image_preparer.prepare(runtime, self.image, request.runtime, image_diagnostics, []):
                dependency = "runtime" if any(d.code == "runtime_unavailable" for d in image_diagnostics) else "image"
                cause = image_diagnostics[0].cause if image_diagnostics else ""
                missing = Unavailable(dependency, f"the jazzy-sim image {self.image} is unavailable: {cause}".strip(), session_log)
                observation = MigratedObservation(missing, missing, missing, log_text=f"{missing.detail}\n")
            else:
                try:
                    layout = WorkspaceLayoutDetector(self.git.root).detect(self.git.root)
                except Exception:
                    layout = None
                scenario = inputs.scenario if inputs is not None and isinstance(baseline_goals, tuple) else None
                plan = VerificationPlan(
                    robot_id=robot_id,
                    workspace=Path(self.git.root),
                    output_dir=temp / "out",
                    image=self.image,
                    input_bag=converted if isinstance(converted, Path) else None,
                    namespace=robot.namespace,
                    launch=spec.launch_ros2,
                    input_topics=tuple(item.ros2_name for item in spec.topic_mappings("input")),
                    output_topics=tuple(item.ros2_name for item in spec.topic_mappings("output")),
                    scenario=scenario,
                    odometry_topic=spec.odometry_topic,
                    layout=layout,
                    launch_args=spec.launch_args_ros2,
                    vendored=BuildService._vendored_dependencies(Path(self.git.root)),
                    expected_nodes=tuple(sorted(set(spec.node_map.values()))),
                )
                observation = runner.run(plan)
            log_text = observation.log_text
            baseline_samples: Any = None
            observed_samples: Any = None
            if isinstance(bag, Path) and isinstance(converted, Path) and isinstance(observation.output_bag, Path):
                baseline_samples = reader.read(bag, [item.ros1_name for item in spec.topic_mappings()])
                observed_samples = reader.read(observation.output_bag, [item.ros2_name for item in spec.topic_mappings()])
        finally:
            shutil.rmtree(temp, ignore_errors=True)

        checks = {
            "replay": self._replay(robot_id, spec, bag, converted, observation, baseline_samples, observed_samples,
                                   paths["replay"], session_log),
            "graph": self._graph(robot_id, spec, baseline_graph, observation, paths["graph"], session_log),
            "qos": (
                unresolved_check("qos", robot_id, observation.graph, session_log)
                if isinstance(observation.graph, Unavailable)
                else check_qos(observation.graph, spec, evidence_path=paths["qos"])
            ),
            "scenario": self._scenario(robot_id, spec, baseline_goals, observation, paths["scenario"], session_log),
        }
        ordered = tuple(checks[name] for name in CHECKS)
        self._write_evidence(ordered, paths, log_text, session_log, artifacts)
        return ordered

    @staticmethod
    def _replay(robot_id, spec, bag, converted, observation, baseline_samples, observed_samples, path, log) -> CheckResult:
        for value in (bag, converted, observation.output_bag, baseline_samples, observed_samples):
            if isinstance(value, Unavailable):
                return unresolved_check("replay", robot_id, value, log)
        if baseline_samples is None or observed_samples is None:
            return unresolved_check("replay", robot_id, Unavailable("bag", "replay outputs were not read"), log)
        return compare_replay(spec, baseline_samples, observed_samples, evidence_path=path)

    @staticmethod
    def _graph(robot_id, spec, baseline_graph, observation, path, log) -> CheckResult:
        if isinstance(baseline_graph, Unavailable):
            return unresolved_check("graph", robot_id, baseline_graph, log)
        if isinstance(observation.graph, Unavailable):
            return unresolved_check("graph", robot_id, observation.graph, log)
        return diff_graph(baseline_graph, observation.graph, spec, evidence_path=path)

    @staticmethod
    def _scenario(robot_id, spec, baseline_goals, observation, path, log) -> CheckResult:
        if isinstance(baseline_goals, Unavailable):
            return unresolved_check("scenario", robot_id, baseline_goals, log)
        if isinstance(observation.navigation, Unavailable):
            return unresolved_check("scenario", robot_id, observation.navigation, log)
        return compare_scenario(baseline_goals, observation.navigation, spec.tolerances, robot_id=robot_id,
                                evidence_path=path, assets=observation.loaded_assets)

    def _write_evidence(self, checks, paths, log_text, session_log, artifacts) -> None:
        for check in checks:
            self._write(paths[check.check], json.dumps(check.to_dict(), indent=2, sort_keys=True) + "\n", artifacts)
        self._write(session_log, (log_text or "no session output\n"), artifacts)


__all__ = ["VerifyService", "evidence_dir"]
