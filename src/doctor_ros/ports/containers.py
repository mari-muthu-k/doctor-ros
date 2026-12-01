"""Docker and Podman adapters built on the argv-only process port."""

from __future__ import annotations

import hashlib
import os
import shlex
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Callable, ContextManager, Iterator, Literal, Mapping, Protocol, Sequence

from .process import ProcessResult, ProcessRunner
from doctor_ros.data.vendored_sources import VendoredPackage, overlay_destination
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
        vendored: Sequence[VendoredPackage] = (),
        verify_script: str | None = None,
    ) -> tuple[ProcessResult, ProcessResult]: ...


VENDOR_DIR = "/ws/vendor"
VERIFY_SCRIPT_PATH = "/ws/verify_fleet.py"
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
    # Additive fields: the vendored-source steps (each ``{"package", "step",
    # "process"}``), the failed one if any, and the post-colcon verify_fleet run.
    vendor_steps: tuple[dict, ...]
    vendor_failure: dict | None
    verify: ProcessResult | None

    def __new__(
        cls,
        rosdep: ProcessResult,
        colcon: ProcessResult,
        resolve: ProcessResult | None = None,
        *,
        vendor_steps: Sequence[dict] = (),
        vendor_failure: dict | None = None,
        verify: ProcessResult | None = None,
    ):
        instance = super().__new__(cls, (rosdep, colcon))
        instance.resolve = resolve
        instance.vendor_steps = tuple(vendor_steps)
        instance.vendor_failure = vendor_failure
        instance.verify = verify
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
        vendored: Sequence[VendoredPackage] = (),
        verify_script: str | None = None,
    ) -> tuple[ProcessResult, ProcessResult]:
        """Run rosdep then colcon inside one container.

        ``vendored`` packages are cloned at their pinned commit into
        ``/ws/vendor`` (the source mount at ``/ws/src`` is read-only) and get
        their overlay files before rosdep and colcon run; both then also read
        ``vendor``, so the packages count as workspace packages. A failed
        step stops the run before colcon and is reported in
        ``BuildRun.vendor_failure``. When colcon exits 0 and ``verify_script``
        is given, it is copied in and run in the same container
        (``BuildRun.verify``).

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
            vendor_steps: list[dict] = []
            source_paths = "src"
            if vendored:
                failure = self._prepare_vendored(container, vendored, vendor_steps, timeout)
                if failure is not None:
                    skipped = f"skipped because vendored package {failure['package']} failed at {failure['step']}"
                    return BuildRun(
                        ProcessResult(executable=self.name, argv=(), stderr=f"rosdep install {skipped}", exit_code=None),
                        ProcessResult(executable=self.name, argv=(), stderr=f"colcon {skipped}", exit_code=None),
                        None,
                        vendor_steps=vendor_steps,
                        vendor_failure=failure,
                    )
                source_paths = "src " + VENDOR_DIR.rsplit("/", 1)[1]
            resolve_command = ROSDEP_RESOLVE_COMMAND
            if vendored:
                resolve_command = resolve_command.replace("--from-paths src ", f"--from-paths {source_paths} ", 1)
            resolve = self._exec(container, resolve_command, timeout=timeout)
            if resolve_gate is not None and not resolve_gate(resolve):
                skipped = "skipped because rosdep keys are missing"
                return BuildRun(
                    ProcessResult(executable=self.name, argv=(), stderr=f"rosdep install {skipped}", exit_code=None),
                    ProcessResult(executable=self.name, argv=(), stderr=f"colcon {skipped}", exit_code=None),
                    resolve,
                    vendor_steps=vendor_steps,
                )
            # The container only builds, so exec_depend packages are not installed.
            install = (
                f"source /opt/ros/jazzy/setup.bash && rosdep install --from-paths {source_paths} --ignore-src -y"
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
                ), resolve, vendor_steps=vendor_steps)
            colcon = self._exec(
                container,
                "source /opt/ros/jazzy/setup.bash && colcon build",
                timeout=timeout,
            )
            verify = None
            if colcon.succeeded and verify_script is not None:
                verify = self._verify_fleet(container, verify_script, vendored, timeout)
            return BuildRun(rosdep, colcon, resolve, vendor_steps=vendor_steps, verify=verify)
        finally:
            self._run(("rm", "--force", container), timeout=60)

    def _copy_in(self, container: str, directory: Path, destination: str, *, timeout: float | None) -> ProcessResult:
        """Copy the contents of a host directory into ``destination`` in the container."""
        return self._run(("cp", f"{directory}{os.sep}.", f"{container}:{destination}"), timeout=timeout)

    def _prepare_vendored(
        self,
        container: str,
        vendored: Sequence[VendoredPackage],
        steps: list[dict],
        timeout: float | None,
    ) -> dict | None:
        """Clone, check out and overlay each package; return the first failure."""
        data = files("doctor_ros").joinpath("data")
        for package in vendored:
            target = f"{VENDOR_DIR}/{package.name}"
            quoted = shlex.quote(target)
            actions = (
                ("clone", lambda: self._exec(
                    container,
                    f"mkdir -p {shlex.quote(VENDOR_DIR)} && git clone --quiet --no-checkout "
                    f"--branch {shlex.quote(package.branch)} {shlex.quote(package.git_url)} {quoted}",
                    timeout=timeout,
                )),
                ("checkout", lambda: self._exec(
                    container,
                    f"git -C {quoted} checkout --quiet --detach {shlex.quote(package.commit)}",
                    timeout=timeout,
                )),
                ("overlay", lambda: self._apply_overlay(container, package, data, target, timeout)),
            )
            for step, action in actions:
                try:
                    result = action()
                except Exception as exc:  # overlay resource unreadable or host copy failed
                    result = ProcessResult(
                        executable=self.name, argv=(), stderr=f"{type(exc).__name__}: {exc}", exit_code=1
                    )
                record = {"package": package.name, "step": step, "process": result}
                steps.append(record)
                if not result.succeeded:
                    return record
        return None

    def _apply_overlay(self, container: str, package: VendoredPackage, data, target: str, timeout) -> ProcessResult:
        with tempfile.TemporaryDirectory() as scratch:
            for relative in package.overlay_files:
                destination = Path(scratch, *overlay_destination(package, relative).split("/"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data.joinpath(*relative.split("/")).read_bytes())
            return self._copy_in(container, Path(scratch), target, timeout=timeout)

    def _verify_fleet(
        self,
        container: str,
        script: str,
        vendored: Sequence[VendoredPackage],
        timeout: float | None,
    ) -> ProcessResult:
        with tempfile.TemporaryDirectory() as scratch:
            Path(scratch, "verify_fleet.py").write_text(script, encoding="utf-8", newline="\n")
            copied = self._copy_in(container, Path(scratch), "/ws", timeout=timeout)
        if not copied.succeeded:
            return copied
        exclude = "".join(f" --exclude {shlex.quote(item.name)}" for item in vendored)
        return self._exec(
            container,
            "source /opt/ros/jazzy/setup.bash && "
            "{ [ ! -f /ws/install/setup.bash ] || source /ws/install/setup.bash; } && "
            f"python3 {VERIFY_SCRIPT_PATH} --src /ws/src --install /ws/install{exclude}",
            timeout=timeout,
        )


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
