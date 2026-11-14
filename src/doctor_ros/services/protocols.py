"""Shared service protocols; implementations arrive in later feature tasks."""

from __future__ import annotations

from typing import Protocol

from doctor_ros.domain.models import (
    AnalysisRequest, AnalysisResult, BuildRequest, BuildResult,
    MigrationRequest, MigrationResult, SetupRequest, SetupResult,
)


class SetupService(Protocol):
    def prepare(self, request: SetupRequest) -> SetupResult: ...


class AnalysisService(Protocol):
    def analyze(self, request: AnalysisRequest) -> AnalysisResult: ...


class MigrationService(Protocol):
    def migrate(self, request: MigrationRequest) -> MigrationResult: ...


class BuildService(Protocol):
    def build(self, request: BuildRequest) -> BuildResult: ...
