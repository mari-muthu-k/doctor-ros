"""The production service graph shared by the CLI and the MCP server."""

from __future__ import annotations

from typing import Any

from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.ports.git import GitRepository

from .analysis import AnalysisService
from .build import BuildService
from .deploy import DeployService
from .chart import ChartRefresher
from .fleet_config import FleetConfigService
from .migration import MigrationService
from .report import ReportRefresher
from .staging import StageCommitter
from .verify import VerifyService


def create_service_bundle(git: GitRepository) -> dict[str, Any]:
    """Create fresh services for one CLI invocation or MCP request.

    Every service shares one :class:`StageCommitter` whose report refresher
    regenerates ``migration/report.html`` into each stage commit.
    """

    from doctor_ros.deploy.demo import demo_files

    filesystem = FileSystemAdapter(git.root)
    committer = StageCommitter(
        git,
        report_refresher=ReportRefresher(filesystem),
        chart_refresher=ChartRefresher(filesystem),
    )
    return {
        "analysis": AnalysisService(git, filesystem, stage_committer=committer),
        "migration": MigrationService(git, filesystem, stage_committer=committer),
        "build": BuildService(git, filesystem, stage_committer=committer),
        "verify": VerifyService(git, filesystem, stage_committer=committer),
        "fleet_config": FleetConfigService(git, filesystem, stage_committer=committer),
        "deploy": DeployService(git, filesystem, stage_committer=committer, demo_generator=demo_files),
    }


__all__ = ["create_service_bundle"]
