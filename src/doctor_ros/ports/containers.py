"""Docker and Podman adapters built on the argv-only process port."""

from __future__ import annotations

import hashlib
import shlex
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, ContextManager, Iterator, Literal, Mapping, Protocol, Sequence

from .process import ProcessResult, ProcessRunner
from doctor_ros.domain.models import WorkspaceLayout


@dataclass(frozen=True)
class Mount:
    """One container mount; ``source`` is a host path or a volume name."""

    source: str
    target: str
    kind: Literal["bind", "volume"] = "bind"
    readonly: bool = False

    def __post_init__(self) -> None:
        if self.kind not in ("bind", "volume"):
            raise ValueError(f"unsupported mount kind: {self.kind}")
        if not self.target.startswith("/"):
            raise ValueError("mount target must be an absolute container path")
        if not self.source:
            raise ValueError("mount source must be non-empty")
        if "," in self.source or "," in self.target:
            raise ValueError("mount paths must not contain commas")

    def argument(self) -> str:
        value = f"type={self.kind},src={self.source},dst={self.target}"
        return value + ",readonly" if self.readonly else value


class ContainerStartError(RuntimeError):
    """A session container did not start; ``missing_executable`` means no runtime."""

    def __init__(self, message: str, *, missing_executable: bool = False) -> None:
        super().__init__(message)
        self.missing_executable = missing_executable


class ContainerSession(Protocol):
    def exec(self, command: str, *, detach: bool = False, timeout: float | None = None) -> ProcessResult: ...


class ContainerRuntime(Protocol):
    name: Literal["docker", "podman"]

    def pull_or_verify(self, image: str) -> ProcessResult: ...
    def build_image(self, dockerfile: Path, image: str) -> ProcessResult: ...
    def start_session(
        self, image: str, mounts: Sequence[Mount], env: Mapping[str, str]
    ) -> ContextManager[ContainerSession]: ...
    def run_build(
        self,
        image: str,
        layout: WorkspaceLayout,
        env: Mapping[str, str],
        *,
        workspace_mount: Path | None = None,
        output_mode: Literal["external_volume", "gitignored_paths"] = "external_volume",
        timeout: float | None = None,
        resolve_gate: Callable[[ProcessResult], bool] | None = None,
        skip_keys: Callable[[ProcessResult], Sequence[str]] | None = None,
    ) -> tuple[ProcessResult, ProcessResult]: ...


ROSDEP_RESOLVE_BODY = (
    'keys_file=$(mktemp); '
    'rosdep keys --from-paths src --ignore-src > "$keys_file"; resolve_rc=$?; '
    'if [ "$resolve_rc" -ne 0 ]; then :; '
    'elif [ -s "$keys_file" ]; then '
    # Keys are untrusted workspace data: they are read from a file, one per
    # line, and handed to rosdep as argv by xargs, never parsed by the shell.
    # -r skips the call for an empty list, "--" stops a key such as "-h" from
    # being read as an option.
    "xargs -r -d '\\n' rosdep resolve -- < \"$keys_file\"; resolve_rc=$?; "
    'fi; '
    'rm -f "$keys_file"; '
    'echo "rosdep_resolve_exit=$resolve_rc"'
)
ROSDEP_RESOLVE_COMMAND = "source /opt/ros/jazzy/setup.bash; " + ROSDEP_RESOLVE_BODY
BUILD_DEPENDENCY_TYPES = ("build", "buildtool", "build_export", "buildtool_export", "test")


class BuildRun(tuple):
    """``(rosdep, colcon)`` pair that also carries the upfront resolve step.

    ``resolve`` is the ProcessResult of the ``rosdep keys`` + ``rosdep
    resolve`` step (stdout and stderr kept apart; the last stdout line is
    ``rosdep_resolve_exit=<n>``), or ``None`` when the runtime has no such step.
    """

    resolve: ProcessResult | None

    def __new__(cls, rosdep: ProcessResult, colcon: ProcessResult, resolve: ProcessResult | None = None):
        instance = super().__new__(cls, (rosdep, colcon))
        instance.resolve = resolve
        return instance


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

    @contextmanager
    def start_session(
        self,
        image: str,
        mounts: Sequence[Mount],
        env: Mapping[str, str],
        *,
        timeout: float | None = 300.0,
    ) -> Iterator["_CliContainerSession"]:
        """Start a detached container for several ``exec`` steps; always remove it.

        Host paths appear only as ``--mount`` argv values, never inside the
        command strings run in the container.
        """

        arguments: list[str] = ["run", "--detach", "--rm", "--workdir", "/ws"]
        for mount in mounts:
            arguments.extend(("--mount", mount.argument()))
        for key, value in sorted(env.items()):
            arguments.extend(("--env", f"{key}={value}"))
        arguments.extend((image, "sleep", "infinity"))
        started = self._run(arguments, timeout=timeout)
        container = started.stdout.strip().splitlines()[-1].strip() if started.stdout.strip() else ""
        if not started.succeeded or not container:
            raise ContainerStartError(
                "container session could not be started: "
                f"{started.stderr.strip() or started.stdout.strip() or 'no container id returned'}",
                missing_executable=started.missing_executable,
            )
        try:
            yield _CliContainerSession(self, container)
        finally:
            self._run(("rm", "--force", container), timeout=60)

    def run_build(
        self,
        image: str,
        layout: WorkspaceLayout,
        env: Mapping[str, str],
        *,
        workspace_mount: Path | None = None,
        output_mode: Literal["external_volume", "gitignored_paths"] = "external_volume",
        timeout: float | None = None,
        resolve_gate: Callable[[ProcessResult], bool] | None = None,
        skip_keys: Callable[[ProcessResult], Sequence[str]] | None = None,
    ) -> tuple[ProcessResult, ProcessResult]:
        """Run rosdep then colcon inside one container.

        ``resolve_gate`` receives the resolve step result; when it returns
        False, ``rosdep install`` and ``colcon build`` are not executed.
        ``skip_keys`` receives the same result and returns the rosdep keys
        that ``rosdep install`` skips (``--skip-keys``).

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
            resolve = self._exec(container, ROSDEP_RESOLVE_COMMAND, timeout=timeout)
            if resolve_gate is not None and not resolve_gate(resolve):
                skipped = "skipped because rosdep keys are missing"
                return BuildRun(
                    ProcessResult(executable=self.name, argv=(), stderr=f"rosdep install {skipped}", exit_code=None),
                    ProcessResult(executable=self.name, argv=(), stderr=f"colcon {skipped}", exit_code=None),
                    resolve,
                )
            # The container only builds, so exec_depend packages are not installed.
            install = (
                "source /opt/ros/jazzy/setup.bash && rosdep install --from-paths src --ignore-src -y"
                + "".join(f" --dependency-types {kind}" for kind in BUILD_DEPENDENCY_TYPES)
            )
            skipped_keys = tuple(skip_keys(resolve)) if skip_keys is not None else ()
            if skipped_keys:
                # Keys are untrusted workspace data; one quoted shell word.
                install += " --skip-keys " + shlex.quote(" ".join(skipped_keys))
            rosdep = self._exec(container, install, timeout=timeout)
            if not rosdep.succeeded:
                return BuildRun(rosdep, ProcessResult(
                    executable=self.name,
                    argv=(),
                    stderr="colcon skipped because rosdep failed",
                    exit_code=None,
                ), resolve)
            colcon = self._exec(
                container,
                "source /opt/ros/jazzy/setup.bash && colcon build",
                timeout=timeout,
            )
            return BuildRun(rosdep, colcon, resolve)
        finally:
            self._run(("rm", "--force", container), timeout=60)


class _CliContainerSession:
    """A running container started by :meth:`_CliContainerRuntime.start_session`."""

    def __init__(self, runtime: _CliContainerRuntime, container: str) -> None:
        self.runtime = runtime
        self.container = container

    def exec(self, command: str, *, detach: bool = False, timeout: float | None = None) -> ProcessResult:
        arguments = ["exec"]
        if detach:
            arguments.append("--detach")
        arguments.extend((self.container, "bash", "-lc", command))
        return self.runtime._run(arguments, timeout=timeout)


class DockerRuntime(_CliContainerRuntime):
    name: Literal["docker"] = "docker"


class PodmanRuntime(_CliContainerRuntime):
    name: Literal["podman"] = "podman"


# Descriptive aliases used by callers that prefer the longer adapter name.
DockerContainerRuntime = DockerRuntime
PodmanContainerRuntime = PodmanRuntime


__all__ = [
    "BuildRun",
    "ROSDEP_RESOLVE_COMMAND",
    "ContainerRuntime",
    "ContainerSession",
    "ContainerStartError",
    "Mount",
    "DockerRuntime",
    "PodmanRuntime",
    "DockerContainerRuntime",
    "PodmanContainerRuntime",
]
