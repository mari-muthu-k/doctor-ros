"""Shared container image preparation from bundled package-data Dockerfiles."""

from __future__ import annotations

from contextlib import contextmanager
from importlib.resources import as_file
from pathlib import Path
from typing import Any, Callable, Iterator

from doctor_ros.domain.models import Diagnostic
from doctor_ros.ports.containers import ContainerRuntime
from doctor_ros.ports.process import ProcessResult
from doctor_ros.resources import bundled_resource

DEFAULT_NOETIC_IMAGE = "doctor-ros-noetic:latest"
DEFAULT_JAZZY_SIM_IMAGE = "doctor-ros-jazzy-sim:latest"
NOETIC_DOCKERFILE = "noetic.Dockerfile"
JAZZY_SIM_DOCKERFILE = "jazzy-sim.Dockerfile"


def process_data(result: ProcessResult) -> dict[str, Any]:
    return {
        "executable": result.executable,
        "argv": list(result.argv),
        "display_command": result.display_command,
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "duration_seconds": result.duration_seconds,
        "timed_out": result.timed_out,
        "canceled": result.canceled,
        "missing_executable": result.missing_executable,
        "succeeded": result.succeeded,
    }


class ImagePreparer:
    """Verify an image, or build a default image from its bundled Dockerfile on first use.

    Default images are inspected locally and built with the selected runtime
    when missing; any other image is pulled or verified. Each operation is
    appended to ``operations`` and each failure becomes one diagnostic.
    """

    def __init__(
        self,
        dockerfile_resource: str,
        default_images: frozenset[str] | set[str] | tuple[str, ...],
        *,
        stage: str,
        label: str,
    ) -> None:
        self.dockerfile_resource = dockerfile_resource
        self.default_images = frozenset(default_images)
        self.stage = stage
        self.label = label

    def is_default(self, image: str) -> bool:
        return image in self.default_images

    @contextmanager
    def dockerfile_path(self) -> Iterator[Path]:
        # as_file handles wheels, zip imports, and uvx's extracted resources.
        with as_file(bundled_resource(self.dockerfile_resource)) as path:
            yield Path(path)

    def _diagnostic(self, code: str, message: str, **kwargs: Any) -> Diagnostic:
        return Diagnostic(code=code, message=message, stage=self.stage, **kwargs)

    def prepare(
        self,
        runtime: ContainerRuntime,
        image: str,
        runtime_name: str,
        diagnostics: list[Diagnostic],
        operations: list[dict[str, Any]],
        *,
        dockerfile_path: Callable[[], Any] | None = None,
    ) -> bool:
        if self.is_default(image):
            present = getattr(runtime, "image_present", None)
            inspected = present(image) if callable(present) else runtime.pull_or_verify(image)
            operations.append({"operation": "image_inspect", "result": process_data(inspected)})
            if inspected.succeeded:
                return True
            if inspected.missing_executable:
                diagnostics.append(self._diagnostic(
                    "runtime_unavailable",
                    "the selected container runtime executable is unavailable.",
                    configured_value=runtime_name,
                    cause=inspected.stderr,
                ))
                return False
            if inspected.timed_out:
                diagnostics.append(self._diagnostic(
                    "process_timeout",
                    "container image inspection timed out before completion.",
                    configured_value=image,
                    cause=inspected.stderr,
                ))
                return False
            if inspected.canceled:
                diagnostics.append(self._diagnostic(
                    "process_canceled",
                    "container image inspection was canceled before completion.",
                    configured_value=image,
                    cause=inspected.stderr,
                ))
                return False
            with (dockerfile_path or self.dockerfile_path)() as dockerfile:
                built = runtime.build_image(dockerfile, image)
            operations.append({
                "operation": "image_build",
                "dockerfile": f"doctor_ros/data/{self.dockerfile_resource}",
                "result": process_data(built),
            })
            if built.succeeded:
                return True
            if built.missing_executable:
                diagnostics.append(self._diagnostic(
                    "runtime_unavailable",
                    "the selected container runtime executable is unavailable while building the image.",
                    configured_value=runtime_name,
                    cause=built.stderr,
                ))
            elif built.timed_out:
                diagnostics.append(self._diagnostic(
                    "process_timeout",
                    f"default {self.label} image build timed out before completion.",
                    configured_value=image,
                    cause=built.stderr,
                ))
            elif built.canceled:
                diagnostics.append(self._diagnostic(
                    "process_canceled",
                    f"default {self.label} image build was canceled before completion.",
                    configured_value=image,
                    cause=built.stderr,
                ))
            else:
                diagnostics.append(self._diagnostic(
                    "image_unavailable",
                    f"the configured default {self.label} image could not be built.",
                    configured_value=image,
                    cause=built.stderr or built.stdout,
                ))
            return False
        verified = runtime.pull_or_verify(image)
        operations.append({"operation": "image_pull_or_verify", "result": process_data(verified)})
        if verified.succeeded:
            return True
        if verified.missing_executable:
            code = "runtime_unavailable"
            message = "the selected container runtime executable is unavailable."
        elif verified.timed_out:
            code = "process_timeout"
            message = "container image acquisition timed out before completion."
        elif verified.canceled:
            code = "process_canceled"
            message = "container image acquisition was canceled before completion."
        else:
            code = "image_unavailable"
            message = "the configured container image could not be obtained or verified."
        diagnostics.append(self._diagnostic(
            code, message, configured_value=image, cause=verified.stderr or verified.stdout
        ))
        return False


DEFAULT_RMF_DEMO_IMAGE = "doctor-ros-rmf-demo:latest"
DEFAULT_ROS1_BRIDGE_IMAGE = "doctor-ros-ros1-bridge:latest"
RMF_DEMO_DOCKERFILE = "rmf-demo.Dockerfile"
ROS1_BRIDGE_DOCKERFILE = "ros1-bridge.Dockerfile"


def rmf_demo_preparer(stage: str = "deploy") -> ImagePreparer:
    return ImagePreparer(RMF_DEMO_DOCKERFILE, {DEFAULT_RMF_DEMO_IMAGE, "doctor-ros-rmf-demo"},
                         stage=stage, label="Open-RMF demo")


def ros1_bridge_preparer(stage: str = "deploy") -> ImagePreparer:
    return ImagePreparer(ROS1_BRIDGE_DOCKERFILE, {DEFAULT_ROS1_BRIDGE_IMAGE, "doctor-ros-ros1-bridge"},
                         stage=stage, label="ros1_bridge")


def noetic_preparer(stage: str = "verify") -> ImagePreparer:
    return ImagePreparer(NOETIC_DOCKERFILE, {DEFAULT_NOETIC_IMAGE, "doctor-ros-noetic"}, stage=stage, label="Noetic")


def jazzy_sim_preparer(stage: str = "verify") -> ImagePreparer:
    return ImagePreparer(JAZZY_SIM_DOCKERFILE, {DEFAULT_JAZZY_SIM_IMAGE, "doctor-ros-jazzy-sim"},
                         stage=stage, label="Jazzy simulation")


__all__ = [
    "DEFAULT_JAZZY_SIM_IMAGE",
    "DEFAULT_NOETIC_IMAGE",
    "DEFAULT_RMF_DEMO_IMAGE",
    "DEFAULT_ROS1_BRIDGE_IMAGE",
    "ImagePreparer",
    "jazzy_sim_preparer",
    "noetic_preparer",
    "process_data",
    "rmf_demo_preparer",
    "ros1_bridge_preparer",
]
