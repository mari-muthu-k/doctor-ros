"""Task 3.2: ChartRefresher regenerates migration/patient-chart.html."""

from __future__ import annotations

from pathlib import Path

import pytest

import doctor_ros.services.chart as chart_module
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.services.chart import CHART_PATH, ChartRefresher

OLD = b"<!DOCTYPE html>\nold chart\n"
REPORT = b"<!DOCTYPE html>\nreport\n"


def _seed(root: Path, *, leak: str = "") -> None:
    (root / "migration").mkdir(parents=True, exist_ok=True)
    (root / "migration/report.html").write_bytes(REPORT)
    (root / "migration/migration-state.yaml").write_text(
        f"source_branch: main\nmigration_branch: ros2-jazzy\nbaseline_commit: abc{leak}\n", encoding="utf-8")
    (root / "migration/logs").mkdir(exist_ok=True)
    (root / "migration/logs/build.json").write_text(
        '{"outcome": "success", "colcon": {"stdout": "", "stderr": ""}}', encoding="utf-8")


def _old_chart(root: Path) -> None:
    (root / "migration").mkdir(parents=True, exist_ok=True)
    (root / CHART_PATH).write_bytes(OLD)


class _BrokenWrites(FileSystemAdapter):
    def write_bytes_atomic(self, path, content):
        if str(path).endswith("patient-chart.html") and content != OLD:
            raise OSError("disk full")
        super().write_bytes_atomic(path, content)


def test_chart_path_is_the_policy_path():
    assert CHART_PATH == "migration/patient-chart.html"


def test_refresh_writes_the_chart_and_leaves_the_report_alone(tmp_path):
    _seed(tmp_path)
    result = ChartRefresher(FileSystemAdapter(tmp_path)).refresh("build", "success")
    assert (result.path, result.changed, result.code) == (CHART_PATH, True, None)
    assert "<html" in (tmp_path / CHART_PATH).read_text(encoding="utf-8")
    assert (tmp_path / "migration/report.html").read_bytes() == REPORT


def test_unchanged_artifacts_give_changed_false(tmp_path):
    _seed(tmp_path)
    refresher = ChartRefresher(FileSystemAdapter(tmp_path))
    refresher.refresh("build", "success")
    again = refresher.refresh("build", "success")
    assert again.changed is False and again.code is None


def test_render_error_returns_failure_and_restores_previous_bytes(tmp_path):
    _seed(tmp_path)
    _old_chart(tmp_path)

    def broken(*_):
        raise RuntimeError("template broke")

    result = ChartRefresher(FileSystemAdapter(tmp_path), renderer=broken).refresh("build", "success")
    assert result.code == "chart_refresh_failed" and result.changed is False
    assert (tmp_path / CHART_PATH).read_bytes() == OLD
    assert (tmp_path / "migration/report.html").read_bytes() == REPORT


def test_write_error_returns_failure_and_restores_previous_bytes(tmp_path):
    _seed(tmp_path)
    _old_chart(tmp_path)
    result = ChartRefresher(_BrokenWrites(tmp_path)).refresh("build", "success")
    assert result.code == "chart_refresh_failed" and "disk full" in result.cause
    assert (tmp_path / CHART_PATH).read_bytes() == OLD


def test_write_error_removes_a_chart_that_did_not_exist(tmp_path):
    _seed(tmp_path)
    result = ChartRefresher(_BrokenWrites(tmp_path)).refresh("build", "success")
    assert result.code == "chart_refresh_failed"
    assert not (tmp_path / CHART_PATH).exists()


def test_logo_failure_falls_back_to_text(tmp_path, monkeypatch):
    _seed(tmp_path)

    def boom():
        raise OSError("no logo")

    monkeypatch.setattr(chart_module, "read_logo_svg", boom)
    result = ChartRefresher(FileSystemAdapter(tmp_path)).refresh("build", "success")
    assert result.code is None and result.changed
    html = (tmp_path / CHART_PATH).read_text(encoding="utf-8")
    assert "Doctor ROS" in html and "<svg" not in html


def test_output_has_no_repository_root_or_home_path(tmp_path):
    root = FileSystemAdapter(tmp_path).root
    _seed(tmp_path, leak=f"-{root.as_posix()}-{root}-{Path.home().as_posix()}")
    ChartRefresher(FileSystemAdapter(tmp_path)).refresh("build", "success")
    html = (tmp_path / CHART_PATH).read_text(encoding="utf-8")
    assert "abc" in html
    for forbidden in (root.as_posix(), str(root), Path.home().as_posix(), str(Path.home())):
        assert forbidden not in html


# --- Task 4.1: artifact policy and the StageCommitter hook -------------------------------------

import tempfile  # noqa: E402

from hypothesis import given, settings, strategies as st  # noqa: E402

from doctor_ros.domain.models import StageContext  # noqa: E402
from doctor_ros.domain.paths import ArtifactPolicy  # noqa: E402
from doctor_ros.services.report import REPORT_PATH, ReportRefresher  # noqa: E402
from doctor_ros.services.staging import StageCommitter  # noqa: E402
from fakes.verify import FakeGit  # noqa: E402

STAGES = tuple(sorted(ArtifactPolicy.REPORTED_STAGES))
OUTCOMES = ("success", "failure", "incomplete")


def _context(root: Path) -> StageContext:
    return StageContext(root, "main", "ros2-jazzy", "baseline")


def _committer(root: Path, git=None, *, chart=True, **chart_kwargs):
    git = git or FakeGit(root)
    return StageCommitter(
        git,
        report_refresher=ReportRefresher(FileSystemAdapter(root)),
        chart_refresher=ChartRefresher(FileSystemAdapter(root), **chart_kwargs) if chart else None,
    ), git


def test_the_six_reported_stages_are_the_expected_ones():
    assert set(STAGES) == {"analyze", "migrate", "build", "verify", "fleet_config", "deploy"}


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("outcome", OUTCOMES)
def test_the_chart_is_staged_beside_the_report(tmp_path, stage, outcome):
    committer, git = _committer(tmp_path)
    result = committer.commit(_context(tmp_path), stage, outcome)
    assert result.committed and git.messages == [f"{stage}: {outcome}"]
    assert REPORT_PATH in git.staged[0] and CHART_PATH in git.staged[0]
    assert result.data["chart"] == {"path": CHART_PATH, "changed": True, "code": None, "cause": None}
    assert (tmp_path / CHART_PATH).is_file()


def test_the_chart_policy_table():
    policy = ArtifactPolicy()
    assert policy.CHART_PATH == CHART_PATH
    assert policy.allowed_paths("chart") == frozenset({CHART_PATH})
    assert policy.is_allowed("chart", CHART_PATH)
    for stage in STAGES:
        assert policy.is_allowed(stage, CHART_PATH)
        assert not policy.is_allowed(stage, CHART_PATH, source_path=True)
    for path in ("migration/patient-chart.md", "migration/report.html", "patient-chart.html",
                 "migration/deploy/patient-chart.html"):
        assert not policy.is_allowed("chart", path)
    assert not policy.is_allowed("setup", CHART_PATH)


def test_chart_is_not_a_committable_stage(tmp_path):
    committer, _ = _committer(tmp_path)
    with pytest.raises(ValueError):
        committer.commit(_context(tmp_path), "chart", "success", [CHART_PATH])


def test_a_second_commit_on_unchanged_artifacts_adds_no_change(tmp_path):
    committer, git = _committer(tmp_path)
    committer.commit(_context(tmp_path), "verify", "failure")
    again = committer.commit(_context(tmp_path), "verify", "failure")
    assert again.committed and again.data["chart"]["changed"] is False
    assert git.messages == ["verify: failure"] and len(git.staged) == 1


def test_a_committer_without_a_chart_refresher_has_no_chart_data(tmp_path):
    committer, git = _committer(tmp_path, chart=False)
    result = committer.commit(_context(tmp_path), "verify", "success")
    assert "chart" not in result.data and CHART_PATH not in git.staged[0]
    assert not (tmp_path / CHART_PATH).exists()


def test_a_chart_only_committer_leaves_the_report_alone(tmp_path):
    git = FakeGit(tmp_path)
    result = StageCommitter(git, chart_refresher=ChartRefresher(FileSystemAdapter(tmp_path))).commit(
        _context(tmp_path), "build", "success")
    assert "report" not in result.data and git.staged == [(CHART_PATH,)]
    assert not (tmp_path / REPORT_PATH).exists()


class _IndexTrackingGit(FakeGit):
    def __init__(self, root: Path, **kwargs):
        super().__init__(root, **kwargs)
        self.staged_content: dict[str, bytes | None] = {}
        self.fail_unstage = False

    def stage(self, paths):
        super().stage(paths)
        for path in paths:
            target = self.root / path
            self.staged_content[path] = target.read_bytes() if target.is_file() else None

    def unstage(self, paths):
        if self.fail_unstage:
            raise RuntimeError("unstage failed")
        super().unstage(paths)
        for path in paths:
            target = self.root / path
            self.staged_content[path] = target.read_bytes() if target.is_file() else None


def test_commit_failure_restores_the_chart_and_its_index_entry(tmp_path):
    _old_chart(tmp_path)
    git = _IndexTrackingGit(tmp_path, fail="commit")
    committer, _ = _committer(tmp_path, git)
    result = committer.commit(_context(tmp_path), "deploy", "failure", ["migration/deploy/deploy.json"])
    assert not result.committed
    assert result.data["chart"]["code"] == "chart_refresh_failed" and result.data["chart"]["changed"] is False
    assert (tmp_path / CHART_PATH).read_bytes() == OLD
    assert git.staged_content[CHART_PATH] == OLD


def test_commit_failure_removes_a_new_chart_and_swallows_unstage_errors(tmp_path):
    git = _IndexTrackingGit(tmp_path, fail="commit")
    git.fail_unstage = True
    committer, _ = _committer(tmp_path, git)
    result = committer.commit(_context(tmp_path), "deploy", "failure", ["migration/deploy/deploy.json"])
    assert not result.committed and result.data["chart"]["code"] == "chart_refresh_failed"
    assert not (tmp_path / CHART_PATH).exists()


# --- Properties --------------------------------------------------------------------------------

_BUILD_TEXTS = st.sampled_from((
    None,
    '{"outcome": "success", "colcon": {"stdout": "Finished <<< pkg [1s]", "stderr": ""}}',
    '{"outcome": "failure", "colcon": {"stdout": "", "stderr": "boom"}}',
    "not json",
))


class _RaisingRefresher:
    def __init__(self, message: str):
        self.message = message

    def refresh(self, stage, outcome):
        raise RuntimeError(self.message)

    def restore(self, outcome):  # pragma: no cover - never reached
        raise AssertionError("nothing to restore")


def _run(stage, outcome, build_text, *, chart, fail_commit=False, mode="none", message="x"):
    """Run one stage commit in a fresh repository and return (result, git, report bytes)."""

    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw).resolve()
        (root / "migration/logs").mkdir(parents=True)
        if build_text is not None:
            (root / "migration/logs/build.json").write_text(build_text, encoding="utf-8")
        git = FakeGit(root, fail="commit" if fail_commit else None)
        refresher = None
        if chart:
            def broken(*_):
                raise RuntimeError(message)

            refresher = (
                _RaisingRefresher(message) if mode == "refresher"
                else ChartRefresher(FileSystemAdapter(root), renderer=broken if mode == "renderer" else None)
            )
        committer = StageCommitter(git, report_refresher=ReportRefresher(FileSystemAdapter(root)),
                                   chart_refresher=refresher)
        result = committer.commit(_context(root), stage, outcome)
        report = (root / REPORT_PATH).read_bytes() if (root / REPORT_PATH).is_file() else None
        return result, git, report


@settings(max_examples=100, deadline=None)
@given(stage=st.sampled_from(STAGES), outcome=st.sampled_from(OUTCOMES), build_text=_BUILD_TEXTS,
       mode=st.sampled_from(("none", "renderer", "refresher")))
def test_property_1_the_report_does_not_depend_on_the_chart(stage, outcome, build_text, mode):
    """Feature: 10-patient-chart, Property 1: report.html bytes are identical with and without a chart."""

    with_chart = _run(stage, outcome, build_text, chart=True, mode=mode)
    without = _run(stage, outcome, build_text, chart=False)
    assert with_chart[2] is not None and with_chart[2] == without[2]


@settings(max_examples=100, deadline=None)
@given(stage=st.sampled_from(STAGES), outcome=st.sampled_from(OUTCOMES), build_text=_BUILD_TEXTS,
       mode=st.sampled_from(("renderer", "refresher")), fail_commit=st.booleans(),
       message=st.text(alphabet="abcdefghij klm", min_size=1, max_size=20))
def test_property_2_a_chart_failure_never_changes_the_stage_result(
        stage, outcome, build_text, mode, fail_commit, message):
    """Feature: 10-patient-chart, Property 2: chart failures leave the stage result unchanged."""

    result, git, _ = _run(stage, outcome, build_text, chart=True, fail_commit=fail_commit, mode=mode,
                          message=message)
    baseline, base_git, _ = _run(stage, outcome, build_text, chart=False, fail_commit=fail_commit)
    assert (result.outcome, result.committed) == (baseline.outcome, baseline.committed)
    assert result.diagnostics == baseline.diagnostics
    assert git.staged == base_git.staged and git.messages == base_git.messages
    assert result.data["chart"]["code"] == "chart_refresh_failed"
    assert result.data["chart"]["changed"] is False
    assert message in result.data["chart"]["cause"]
