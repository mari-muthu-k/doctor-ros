"""Record a ROS 1 baseline from a temporary Git worktree of the baseline commit.

The worktree lives in a fresh temporary directory outside the repository,
so the working tree, index and active branch are never touched; only Git's
``.git/worktrees`` metadata changes until the worktree is removed.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from doctor_ros.domain.baseline import (
    BaselineManifest,
    InputsSpec,
    RosGraph,
    TopicsSpec,
    goals_to_json,
    load_yaml,
)
from doctor_ros.domain.models import (
    Diagnostic,
    FleetConfigRecord,
    FleetInterface,
    InterfaceEndpoint,
    RobotInterface,
    SourceLocation,
    StageContext,
)
from doctor_ros.domain.verification import Unavailable
from doctor_ros.ports.containers import ContainerRuntime, DockerRuntime, PodmanRuntime
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository
from doctor_ros.ports.process import ProcessRunner
from doctor_ros.ports.ros import BaselineObservation, BaselinePlan, BaselineRecorder
from doctor_ros.verification import topics_draft

from doctor_ros.data.vendored_sources import ros1_vendored

from .build import BuildService, WorkspaceLayoutDetector
from .compose_robots import ComposeLaunch, ComposeRobotReader
from .images import DEFAULT_NOETIC_IMAGE, ImagePreparer, noetic_preparer

BASELINE_ROOT = "migration/baseline"
_ROBOT_ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


def baseline_dir(robot_id: str) -> str:
    if not _ROBOT_ID.match(robot_id) or robot_id in (".", ".."):
        raise ValueError(f"robot_id cannot be used as a directory name: {robot_id!r}")
    return f"{BASELINE_ROOT}/{robot_id}"


def default_runtime(name: str, runner: ProcessRunner | None = None) -> ContainerRuntime:
    if name == "docker":
        return DockerRuntime(runner)
    if name == "podman":
        return PodmanRuntime(runner)
    raise ValueError(f"unsupported container runtime: {name}")


def fleet_interface_from_dict(data: Mapping[str, Any]) -> FleetInterface:
    """Rebuild the Fleet Interface written by analysis to fleet-interface.yaml."""

    return FleetInterface(
        topology=data.get("topology", "unresolved"),
        robots=tuple(RobotInterface.from_dict(item) for item in data.get("robots") or ()),
        fleet_endpoints=tuple(InterfaceEndpoint.from_dict(item) for item in data.get("fleet_endpoints") or ()),
        fleet_configuration=tuple(
            FleetConfigRecord(
                str(item["path"]), item.get("detected_format"), item.get("unresolved_reason"),
                SourceLocation.from_dict(item["source_location"]) if item.get("source_location") else None,
            )
            for item in data.get("fleet_configuration") or ()
        ),
    )


@dataclass(frozen=True)
class BaselineRecordResult:
    robot_id: str
    manifest: BaselineManifest
    topics: TopicsSpec
    artifacts: tuple[str, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    unavailable: tuple[Unavailable, ...] = field(default_factory=tuple)


class BaselineService:
    def __init__(
        self,
        git: GitRepository,
        filesystem: FileSystem | None = None,
        *,
        recorder: BaselineRecorder | None = None,
        container_runtime: ContainerRuntime | None = None,
        runtime_factory: Callable[[str], ContainerRuntime] | None = None,
        image_preparer: ImagePreparer | None = None,
        image: str = DEFAULT_NOETIC_IMAGE,
        temp_root: Path | None = None,
    ) -> None:
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)
        self.recorder = recorder
        self.container_runtime = container_runtime
        self.runtime_factory = runtime_factory or default_runtime
        self.image_preparer = image_preparer or noetic_preparer()
        self.image = image
        self.temp_root = temp_root

    @staticmethod
    def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
        return Diagnostic(code=code, message=message, stage="verify", **kwargs)

    def _read_optional(self, path: str) -> str | None:
        return self.filesystem.read_text(path) if self.filesystem.exists(path) else None

    def _recorder(self, runtime: ContainerRuntime) -> BaselineRecorder:
        if self.recorder is not None:
            return self.recorder
        from doctor_ros.ports.ros_containers import NoeticBaselineRecorder

        return NoeticBaselineRecorder(runtime)

    def record(
        self,
        context: StageContext,
        robot: RobotInterface,
        *,
        import_bag: Path | None = None,
        runtime_name: str = "docker",
        changes: Mapping[str, Any] | None = None,
        analysis: Mapping[str, Any] | None = None,
    ) -> BaselineRecordResult:
        directory = baseline_dir(robot.robot_id)
        diagnostics: list[Diagnostic] = []
        unavailable: list[Unavailable] = []

        inputs: InputsSpec | None = None
        inputs_text = self._read_optional(f"{directory}/inputs.yaml")
        if inputs_text is not None:
            try:
                inputs = InputsSpec.from_yaml(inputs_text)
            except Exception as exc:
                diagnostics.append(self._diagnostic(
                    "inputs_invalid", "inputs.yaml could not be parsed; scripted inputs were not used.",
                    path=f"{directory}/inputs.yaml", cause=str(exc),
                ))
        if import_bag is not None and not Path(import_bag).is_file():
            diagnostics.append(self._diagnostic(
                "baseline_missing", "the imported ROS 1 bag does not exist.", configured_value=str(import_bag),
            ))
            import_bag = None

        existing: dict[str, Any] | None = None
        existing_text = self._read_optional(f"{directory}/topics.yaml")
        if existing_text is not None:
            try:
                loaded = load_yaml(existing_text)
                existing = dict(loaded) if isinstance(loaded, Mapping) else None
            except Exception as exc:
                diagnostics.append(self._diagnostic(
                    "topics_invalid", "the existing topics.yaml could not be parsed; it was left unchanged.",
                    path=f"{directory}/topics.yaml", cause=str(exc),
                ))
        compose = self._compose_launches(analysis)
        preliminary = topics_draft.draft(robot, changes=changes, analysis=analysis, compose_launches=compose)
        if existing is not None:
            try:
                preliminary = TopicsSpec.from_dict(topics_draft.merge(existing, preliminary.to_dict()))
            except Exception:
                pass

        observation = self._observe(context, robot, preliminary, inputs, import_bag, runtime_name, diagnostics)
        artifacts = self._write(directory, context, robot, observation, import_bag, existing, changes, analysis,
                                diagnostics, unavailable, inputs_text is not None, compose)
        topics_text = self.filesystem.read_text(f"{directory}/topics.yaml")
        manifest = BaselineManifest.from_yaml(self.filesystem.read_text(f"{directory}/baseline.yaml"))
        try:
            topics = TopicsSpec.from_yaml(topics_text)
        except Exception:
            topics = preliminary
        return BaselineRecordResult(robot.robot_id, manifest, topics, tuple(artifacts), tuple(diagnostics), tuple(unavailable))

    def _compose_launches(self, analysis: Mapping[str, Any] | None) -> tuple[ComposeLaunch, ...]:
        """Launch commands of the compose files in the analysis inventory (ROS 1 or already migrated)."""
        launches: list[ComposeLaunch] = []
        inventory = analysis.get("inventory", ()) if isinstance(analysis, Mapping) else ()
        for item in inventory:
            if not isinstance(item, Mapping) or item.get("category") != "compose" or not item.get("path"):
                continue
            try:
                data = load_yaml(self.filesystem.read_text(str(item["path"])))
                launches.extend(ComposeRobotReader(accept_ros2=True).read(data, str(item["path"])))
            except Exception:
                continue  # an unreadable compose file only loses the shortcut; the fallback still applies
        return tuple(launches)

    def _observe(
        self,
        context: StageContext,
        robot: RobotInterface,
        spec: TopicsSpec,
        inputs: InputsSpec | None,
        import_bag: Path | None,
        runtime_name: str,
        diagnostics: list[Diagnostic],
    ) -> tuple[BaselineObservation, dict[str, bytes]]:
        runtime = self.container_runtime or self.runtime_factory(runtime_name)
        operations: list[dict[str, Any]] = []
        if not self.image_preparer.prepare(runtime, self.image, runtime_name, diagnostics, operations):
            dependency = "runtime" if any(d.code == "runtime_unavailable" for d in diagnostics) else "image"
            missing = Unavailable(dependency, f"the Noetic image {self.image} is unavailable")
            return BaselineObservation(missing, missing if import_bag is None else None, missing), {}
        temp = Path(tempfile.mkdtemp(prefix="doctor-ros-baseline-", dir=self.temp_root))
        worktree, output = temp / "worktree", temp / "out"
        outputs: dict[str, bytes] = {}
        try:
            try:
                self.git.add_worktree(worktree, context.baseline_commit)
            except Exception as exc:
                diagnostics.append(self._diagnostic(
                    "worktree_failed", "a temporary worktree for the baseline commit could not be created.",
                    configured_value=context.baseline_commit, cause=str(exc),
                ))
                missing = Unavailable("baseline", f"baseline worktree could not be created: {exc}")
                return BaselineObservation(missing, missing if import_bag is None else None, missing), {}
            try:
                locate = getattr(self.git, "fleet_path_in", None)
                fleet_dir = Path(locate(worktree)) if locate is not None else worktree
                try:
                    layout = WorkspaceLayoutDetector(fleet_dir).detect(fleet_dir)
                except Exception:
                    layout = None
                plan = BaselinePlan(
                    robot_id=robot.robot_id,
                    worktree=fleet_dir,
                    output_dir=output,
                    image=self.image,
                    namespace=robot.namespace,
                    launch=spec.launch_ros1,
                    inputs=inputs,
                    imported_bag=import_bag,
                    record_topics=tuple(item.ros1_name for item in spec.topic_mappings()),
                    odometry_topic=spec.odometry_topic,
                    layout=layout,
                    launch_args=spec.launch_args_ros1,
                    vendored=ros1_vendored(BuildService._vendored_dependencies(fleet_dir)),
                    expected_nodes=tuple(sorted(spec.node_map)),
                )
                try:
                    observation = self._recorder(runtime).record(plan)
                except Exception as exc:
                    missing = Unavailable("baseline", f"baseline recording failed: {exc}")
                    observation = BaselineObservation(missing, missing if import_bag is None else None, missing,
                                                      log_text=f"recorder error: {exc}\n")
            finally:
                try:
                    self.git.remove_worktree(worktree)
                except Exception as exc:
                    diagnostics.append(self._diagnostic(
                        "worktree_remove_failed", "the temporary baseline worktree could not be removed.",
                        cause=str(exc),
                    ))
            if isinstance(observation.bag, Path) and observation.bag.is_file():
                outputs["baseline.bag"] = observation.bag.read_bytes()
            return observation, outputs
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    def _write(
        self,
        directory: str,
        context: StageContext,
        robot: RobotInterface,
        observed: tuple[BaselineObservation, dict[str, bytes]],
        import_bag: Path | None,
        existing: dict[str, Any] | None,
        changes: Mapping[str, Any] | None,
        analysis: Mapping[str, Any] | None,
        diagnostics: list[Diagnostic],
        unavailable: list[Unavailable],
        has_inputs: bool,
        compose_launches: tuple[ComposeLaunch, ...] = (),
    ) -> list[str]:
        observation, outputs = observed
        artifacts: list[str] = []
        bag_path = f"{directory}/baseline.bag"
        graph_path = f"{directory}/graph.json"
        navigation_path = f"{directory}/navigation.json"
        # Not ``*.log``: common .gitignore files exclude it and the file must be committed.
        log_path = f"{directory}/record-log.txt"

        source = "none"
        bag_bytes: bytes | None = None
        if import_bag is not None:
            bag_bytes, source = Path(import_bag).read_bytes(), "imported"
        elif "baseline.bag" in outputs:
            bag_bytes, source = outputs["baseline.bag"], "scripted"
        elif isinstance(observation.bag, Unavailable):
            unavailable.append(observation.bag)
        if bag_bytes is not None:
            self.filesystem.write_bytes_atomic(bag_path, bag_bytes)
            artifacts.append(bag_path)
        elif not has_inputs:
            diagnostics.append(self._diagnostic(
                "inputs_missing",
                "neither inputs.yaml nor an imported ROS 1 bag is available; replay and scenario stay UNRESOLVED.",
                path=f"{directory}/inputs.yaml",
            ))

        graph = observation.graph if isinstance(observation.graph, RosGraph) else None
        if graph is not None:
            self.filesystem.write_text_atomic(graph_path, json.dumps(graph.to_dict(), indent=2, sort_keys=True) + "\n")
            artifacts.append(graph_path)
        else:
            unavailable.append(observation.graph)  # type: ignore[arg-type]
        navigation = observation.navigation
        if isinstance(navigation, tuple):
            self.filesystem.write_text_atomic(navigation_path, goals_to_json(navigation))
            artifacts.append(navigation_path)
        elif isinstance(navigation, Unavailable):
            unavailable.append(navigation)
        self.filesystem.write_text_atomic(log_path, observation.log_text or "no recorder output\n")
        artifacts.append(log_path)

        generated = topics_draft.draft(
            robot, changes=changes, ros1_graph=graph, analysis=analysis, compose_launches=compose_launches,
        ).to_dict()
        merged = topics_draft.merge(existing, generated) if existing is not None else generated
        try:
            topics_text = TopicsSpec.from_dict(merged).to_yaml()
        except Exception as exc:
            diagnostics.append(self._diagnostic(
                "topics_invalid", "the edited topics.yaml is invalid; a fresh draft was written beside it.",
                path=f"{directory}/topics.yaml", cause=str(exc),
            ))
            topics_text = TopicsSpec.from_dict(generated).to_yaml()
            self.filesystem.write_text_atomic(f"{directory}/topics.draft.yaml", topics_text)
            artifacts.append(f"{directory}/topics.draft.yaml")
            topics_text = self._read_optional(f"{directory}/topics.yaml") or topics_text
        self.filesystem.write_text_atomic(f"{directory}/topics.yaml", topics_text)
        artifacts.append(f"{directory}/topics.yaml")

        manifest = BaselineManifest(
            robot_id=robot.robot_id,
            baseline_commit=context.baseline_commit,
            source=source,  # type: ignore[arg-type]
            bag=bag_path if bag_bytes is not None else None,
            bag_sha256=hashlib.sha256(bag_bytes).hexdigest() if bag_bytes is not None else None,
            graph=graph_path if graph is not None else None,
            navigation=navigation_path if isinstance(navigation, tuple) else None,
            log_path=log_path,
        )
        self.filesystem.write_text_atomic(f"{directory}/baseline.yaml", manifest.to_yaml())
        artifacts.append(f"{directory}/baseline.yaml")
        return artifacts


__all__ = [
    "BASELINE_ROOT",
    "BaselineRecordResult",
    "BaselineService",
    "baseline_dir",
    "default_runtime",
    "fleet_interface_from_dict",
]
