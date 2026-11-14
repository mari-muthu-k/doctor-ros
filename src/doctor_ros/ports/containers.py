"""Container runtime protocol for Docker and Podman adapters."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Mapping, Protocol

from .process import ProcessResult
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
    ) -> tuple[ProcessResult, ProcessResult]: ...
