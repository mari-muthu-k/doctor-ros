"""Docker and Podman adapters built on the argv-only process port."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal, Mapping, Protocol

from .process import ProcessResult, ProcessRunner
from doctor_ros.domain.models import WorkspaceLayout


class ContainerRuntime(Protocol):
    name: Literal["docker", "podman"]

    def pull_or_verify(self, image: str) -> ProcessResult: ...
    def build_image(self, dockerfile: Path, image: str) -> ProcessResult: ...
    def run_build(
        self,
        image: str,
        layout: WorkspaceLayout,
        env: Mapping[str, str],
        *,
        workspace_mount: Path | None = None,
        output_mode: Literal["external_volume", "gitignored_paths"] = "external_volume",
        timeout: float | None = None,
    ) -> tuple[ProcessResult, ProcessResult]: ...


class _CliContainerRuntime:
    """Common Docker/Podman command construction.

    Every host value is a separate ProcessRunner argument. The only shell
    expression is the command passed to the container's bash, and it never
    contains a host path.
    """

    name: Literal["docker", "podman"]

    def __init__(self, process_runner: ProcessRunner | None = None) -> None:
        self.runner = process_runner or ProcessRunner()

    def _run(self, arguments: tuple[str, ...] | list[str], *, timeout: float | None = None, env=None) -> ProcessResult:
        return self.runner.run((self.name, *arguments), env=env, timeout=timeout)

    def pull_or_verify(self, image: str) -> ProcessResult:
        inspected = self._run(("image", "inspect", image))
        if inspected.succeeded:
            return inspected
        return self._run(("pull", image))

    def image_present(self, image: str) -> ProcessResult:
        return self._run(("image", "inspect", image))

    def build_image(self, dockerfile: Path, image: str) -> ProcessResult:
        dockerfile = Path(dockerfile)
        return self._run((
            "build", "--file", str(dockerfile), "--tag", image, str(dockerfile.parent)
        ))

    @staticmethod
    def _volume_name(layout: WorkspaceLayout, suffix: str) -> str:
        identity = str(layout.source_root.resolve()).encode("utf-8", errors="replace")
        digest = hashlib.sha256(identity).hexdigest()[:16]
        return f"doctor-ros-{digest}-{suffix}"

    def _mount_arguments(
        self,
        layout: WorkspaceLayout,
        workspace_mount: Path | None,
        output_mode: Literal["external_volume", "gitignored_paths"],
    ) -> list[str]:
        host_root = Path(workspace_mount or layout.source_root).resolve()
        # The source is mounted read-only at /ws/src (catkin workspace) or
        # /ws/src/<package> (single package).  The writable output mounts are
        # siblings under /ws, never nested inside the read-only mount, so the
        # runtime can create their mount points.
        if layout.kind == "catkin_workspace":
            source_host = host_root / "src"
            source_target = "/ws/src"
        else:
            source_host = host_root
            source_target = layout.container_source_path
        arguments = [
            "--mount",
            f"type=bind,src={source_host},dst={source_target},readonly",
        ]
        output_targets = ("build", "install", "log")
        for output in output_targets:
            if output_mode == "external_volume":
                arguments.extend((
                    "--mount",
                    f"type=volume,src={self._volume_name(layout, output)},dst=/ws/{output}",
                ))
            else:
                output_path = host_root / output
                # A bind mount source must exist; these paths are verified
                # gitignored build outputs, not migration artifacts.
                output_path.mkdir(parents=True, exist_ok=True)
                arguments.extend((
                    "--mount",
                    f"type=bind,src={output_path},dst=/ws/{output}",
                ))
        return arguments

    def _exec(self, container: str, command: str, *, timeout: float | None) -> ProcessResult:
        return self._run(("exec", container, "bash", "-lc", command), timeout=timeout)

    def run_build(
        self,
        image: str,
        layout: WorkspaceLayout,
        env: Mapping[str, str],
        *,
        workspace_mount: Path | None = None,
        output_mode: Literal["external_volume", "gitignored_paths"] = "external_volume",
        timeout: float | None = None,
    ) -> tuple[ProcessResult, ProcessResult]:
        """Run rosdep then colcon inside one container.

        The packages ``rosdep install`` adds must still exist when ``colcon
        build`` runs, so both steps execute in the same long-lived container,
        which is always removed afterwards.  A container that cannot start is
        an infrastructure failure and raises instead of looking like rosdep.
        """
        arguments: list[str] = ["run", "--detach", "--rm", "--workdir", "/ws"]
        arguments.extend(self._mount_arguments(layout, workspace_mount, output_mode))
        for key, value in sorted(env.items()):
            arguments.extend(("--env", f"{key}={value}"))
        arguments.extend((image, "sleep", "infinity"))
        started = self._run(arguments, timeout=timeout)
        container = started.stdout.strip().splitlines()[-1].strip() if started.stdout.strip() else ""
        if not started.succeeded or not container:
            raise RuntimeError(
                f"build container could not be started: {started.stderr.strip() or started.stdout.strip() or 'no container id returned'}"
            )
        try:
            rosdep = self._exec(
                container,
                "source /opt/ros/jazzy/setup.bash && rosdep install --from-paths src --ignore-src -y",
                timeout=timeout,
            )
            if not rosdep.succeeded:
                return rosdep, ProcessResult(
                    executable=self.name,
                    argv=(),
                    stderr="colcon skipped because rosdep failed",
                    exit_code=None,
                )
            colcon = self._exec(
                container,
                "source /opt/ros/jazzy/setup.bash && colcon build",
                timeout=timeout,
            )
            return rosdep, colcon
        finally:
            self._run(("rm", "--force", container), timeout=60)


class DockerRuntime(_CliContainerRuntime):
    name: Literal["docker"] = "docker"


class PodmanRuntime(_CliContainerRuntime):
    name: Literal["podman"] = "podman"


# Descriptive aliases used by callers that prefer the longer adapter name.
DockerContainerRuntime = DockerRuntime
PodmanContainerRuntime = PodmanRuntime


__all__ = [
    "ContainerRuntime",
    "DockerRuntime",
    "PodmanRuntime",
    "DockerContainerRuntime",
    "PodmanContainerRuntime",
]
