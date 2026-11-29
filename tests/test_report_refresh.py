"""Task 10.1: the report is regenerated into every stage commit."""

from __future__ import annotations

from pathlib import Path

import pytest

from doctor_ros.domain.models import StageContext
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.services.chart import ChartRefresher
from doctor_ros.services.report import REPORT_PATH, ReportRefresher
from doctor_ros.services.staging import StageCommitter
from doctor_ros.services.wiring import create_service_bundle
from fakes.verify import FakeGit

STAGES = ("analyze", "migrate", "build", "verify", "fleet_config", "deploy")
OLD = b"<!DOCTYPE html>\nold report\n"


def _context(root: Path) -> StageContext:
    return StageContext(root, "main", "ros2-jazzy", "baseline")


def _committer(root: Path, git=None, **kwargs):
    git = git or FakeGit(root)
    return StageCommitter(git, report_refresher=ReportRefresher(FileSystemAdapter(root), **kwargs)), git


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("outcome", ("success", "failure"))
def test_a_refresh_follows_every_stage_commit_including_failures(tmp_path, stage, outcome):
    committer, git = _committer(tmp_path)
    result = committer.commit(_context(tmp_path), stage, outcome)
    assert result.committed and git.messages == [f"{stage}: {outcome}"]
    assert REPORT_PATH in git.staged[0]
    assert result.data["report"] == {"path": REPORT_PATH, "changed": True, "code": None, "cause": None}
    html = (tmp_path / REPORT_PATH).read_text(encoding="utf-8")
    assert f"Latest stage: <strong>{stage}</strong> ({outcome})" in html


def test_an_unchanged_report_makes_no_extra_commit(tmp_path):
    committer, git = _committer(tmp_path)
    committer.commit(_context(tmp_path), "verify", "failure")
    again = committer.commit(_context(tmp_path), "verify", "failure")
    assert again.committed and again.data["report"]["changed"] is False
    assert git.messages == ["verify: failure"] and len(git.staged) == 1


def test_an_injected_committer_without_a_refresher_behaves_as_before(tmp_path):
    git = FakeGit(tmp_path)
    result = StageCommitter(git).commit(_context(tmp_path), "verify", "success", ["migration/verification.json"])
    assert "report" not in result.data and git.staged == [("migration/verification.json",)]
    assert not (tmp_path / REPORT_PATH).exists()


class _BrokenWrites(FileSystemAdapter):
    def write_bytes_atomic(self, path, content):
        if str(path).endswith("report.html") and content != OLD:
            raise OSError("disk full")
        super().write_bytes_atomic(path, content)


def _old_report(root: Path) -> None:
    (root / "migration").mkdir(parents=True, exist_ok=True)
    (root / REPORT_PATH).write_bytes(OLD)


class _IndexTrackingGit(FakeGit):
    """Fake the report entry in Git's index for failed-commit recovery."""

    def __init__(self, root: Path, **kwargs):
        super().__init__(root, **kwargs)
        self.staged_content: dict[str, bytes | None] = {}

    def stage(self, paths):
        super().stage(paths)
        for path in paths:
            target = self.root / path
            self.staged_content[path] = target.read_bytes() if target.is_file() else None

    def unstage(self, paths):
        super().unstage(paths)
        for path in paths:
            target = self.root / path
            self.staged_content[path] = target.read_bytes() if target.is_file() else None


@pytest.mark.parametrize("failure", ("render", "write", "commit"))
def test_property_10_report_failures_never_change_the_stage_outcome(tmp_path, failure):
    """Feature: deploy-demo-report, Property 10"""

    _old_report(tmp_path)
    git = FakeGit(tmp_path, fail="commit" if failure == "commit" else None)
    if failure == "render":
        def broken(*_):
            raise RuntimeError("template broke")

        refresher = ReportRefresher(FileSystemAdapter(tmp_path), renderer=broken)
    elif failure == "write":
        refresher = ReportRefresher(_BrokenWrites(tmp_path))
    else:
        refresher = ReportRefresher(FileSystemAdapter(tmp_path))
    committer = StageCommitter(git, report_refresher=refresher)
    baseline = StageCommitter(FakeGit(tmp_path, fail="commit" if failure == "commit" else None)).commit(
        _context(tmp_path), "fleet_config", "success", ["migration/fleet/fleet-config.json"])

    result = committer.commit(_context(tmp_path), "fleet_config", "success", ["migration/fleet/fleet-config.json"])

    assert (result.outcome, result.committed) == (baseline.outcome, baseline.committed)
    assert [item.code for item in result.diagnostics] == [item.code for item in baseline.diagnostics]
    assert result.data["report"]["code"] == "report_refresh_failed"
    assert (tmp_path / REPORT_PATH).read_bytes() == OLD
    if failure != "commit":
        assert git.staged == [("migration/fleet/fleet-config.json",)]


def test_commit_failure_restores_the_report_index_entry(tmp_path):
    _old_report(tmp_path)
    git = _IndexTrackingGit(tmp_path, fail="commit")
    committer = StageCommitter(git, report_refresher=ReportRefresher(FileSystemAdapter(tmp_path)))

    result = committer.commit(_context(tmp_path), "deploy", "failure", ["migration/deploy/deploy.json"])

    assert not result.committed
    assert result.data["report"]["code"] == "report_refresh_failed"
    assert (tmp_path / REPORT_PATH).read_bytes() == OLD
    assert git.staged_content[REPORT_PATH] == OLD


def test_a_new_report_is_removed_again_when_the_commit_fails(tmp_path):
    committer, _ = _committer(tmp_path, FakeGit(tmp_path, fail="commit"))
    result = committer.commit(_context(tmp_path), "deploy", "failure", ["migration/deploy/deploy.json"])
    assert not result.committed and result.data["report"]["code"] == "report_refresh_failed"
    assert not (tmp_path / REPORT_PATH).exists()


def test_report_reflects_the_artifacts_on_disk(tmp_path):
    (tmp_path / "migration/logs").mkdir(parents=True)
    (tmp_path / "migration/logs/build.json").write_text('{"outcome": "success", "automatic_fix_attempts": 2}',
                                                        encoding="utf-8")
    committer, _ = _committer(tmp_path)
    committer.commit(_context(tmp_path), "build", "success", ["migration/logs/build.json"])
    html = (tmp_path / REPORT_PATH).read_text(encoding="utf-8")
    assert "Automatic fix attempts: 2" in html and "Not run yet: <code>migration/analysis.json</code>" in html


def test_production_services_share_one_committer_with_a_refresher(tmp_path):
    bundle = create_service_bundle(FakeGit(tmp_path))
    committers = {id(service.stage_committer) for service in bundle.values()}
    assert len(committers) == 1
    assert isinstance(bundle["deploy"].stage_committer.report_refresher, ReportRefresher)
    assert isinstance(bundle["deploy"].stage_committer.chart_refresher, ChartRefresher)
    assert bundle["build"].migration_service.stage_committer is bundle["build"].stage_committer
