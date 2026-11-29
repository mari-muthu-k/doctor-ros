"""Shared migration-stage branch validation and outcome commit orchestration."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Sequence

from doctor_ros.domain.models import Diagnostic, SetupState, StageCommitResult, StageContext
from doctor_ros.domain.paths import ArtifactPolicy, ArtifactPolicyViolation, normalize_repository_relative_path
from doctor_ros.ports.filesystem import FileSystem
from doctor_ros.ports.git import GitRepository
from doctor_ros.ports.state_store import LEGACY_STATE_PATH, FilesystemStateStore, StateStore

class StageContextError(ValueError):
    """Raised when the authoritative setup state cannot define a stage context."""


class StageContextLoader:
    """Load and validate the authoritative setup record for later stages."""

    STATE_PATH = LEGACY_STATE_PATH

    def __init__(self, filesystem: FileSystem, state_store: StateStore | None = None):
        self.filesystem = filesystem
        self.state_store = state_store or FilesystemStateStore(filesystem)

    def load(self, repository_root: Path | str | None = None) -> StageContext:
        root = Path(repository_root or self.filesystem.root).expanduser().resolve()
        if root != self.filesystem.root.resolve():
            raise StageContextError("stage context repository root does not match the filesystem root")
        if not self.state_store.exists():
            raise StageContextError(
                f"authoritative migration state is missing: {self.state_store.display_path}"
            )
        try:
            state = SetupState.from_yaml(self.state_store.read_text())
        except Exception as exc:
            raise StageContextError(
                "authoritative migration state is invalid"
            ) from exc
        layout = getattr(self.state_store, "layout", None)
        if layout is not None and state.fleet_prefix != layout.prefix:
            raise StageContextError(
                "authoritative migration state belongs to a different fleet folder"
            )
        return self._context(root, state)

    def load_with_override(
        self,
        repository_root: Path | str | None,
        override_text: str,
    ) -> StageContext:
        """Load the authoritative context and require a supplied state to match it."""

        authoritative = self.load(repository_root)
        try:
            override = SetupState.from_yaml(override_text)
        except Exception as exc:
            raise StageContextError("supplied migration state is invalid") from exc
        supplied = self._context(authoritative.repository_root, override)
        for field in ("source_branch", "migration_branch", "baseline_commit"):
            if getattr(supplied, field) != getattr(authoritative, field):
                raise StageContextError(
                    f"supplied migration state does not match the authoritative state: {field}"
                )
        return authoritative

    @staticmethod
    def _context(root: Path, state: SetupState) -> StageContext:
        if not state.clean_working_tree:
            raise StageContextError("authoritative setup state does not record a clean working tree")
        if state.setup_outcome != "success":
            raise StageContextError("authoritative setup state does not record successful setup")
        try:
            return StageContext.from_setup_state(root, state)
        except (TypeError, ValueError) as exc:
            raise StageContextError("authoritative migration state cannot define a stage context") from exc


def load_stage_context(
    filesystem: FileSystem,
    repository_root: Path | str | None = None,
    state_store: StateStore | None = None,
) -> StageContext:
    """Functional convenience wrapper around :class:`StageContextLoader`."""

    return StageContextLoader(filesystem, state_store).load(repository_root)


class StageCommitter:
    """Validate a recorded branch, stage permitted work, and commit one outcome.

    The committer deliberately has no cleanup or rollback operation. Existing
    migration-branch work is staged and committed as requested by the stage
    contract; on any later failure it remains in the workspace for diagnosis.
    """

    STAGES = frozenset(("analyze", "migrate", "build", "verify", "fleet_config", "deploy"))
    # These stages may only commit pending paths inside their own allow-list.
    _BOUNDED_PENDING_STAGES = frozenset(("verify", "fleet_config", "deploy"))

    def __init__(
        self,
        git: GitRepository,
        policy: ArtifactPolicy | None = None,
        *,
        report_refresher: Any = None,
        chart_refresher: Any = None,
    ):
        self.git = git
        self.policy = policy or ArtifactPolicy()
        # Optional: regenerates migration/report.html into each stage commit.
        self.report_refresher = report_refresher
        # Optional: regenerates migration/patient-chart.html, isolated from the report.
        self.chart_refresher = chart_refresher

    @staticmethod
    def _diagnostic(code: str, message: str, *, stage: str, **kwargs) -> Diagnostic:
        return Diagnostic(code=code, message=message, stage=stage, **kwargs)

    def _failure(self, stage: str, code: str, message: str, **kwargs) -> StageCommitResult:
        return StageCommitResult(
            outcome="failure",
            diagnostics=(self._diagnostic(code, message, stage=stage, **kwargs),),
            migration_branch=None,
            committed=False,
        )

    def _validate_stage(self, stage: str) -> None:
        if stage not in self.STAGES:
            raise ValueError(f"unsupported outcome stage: {stage}")

    def _context_failure(self, context: StageContext, stage: str) -> StageCommitResult | None:
        if context.repository_root.resolve() != self.git.root.resolve():
            return self._failure(
                stage,
                "repository_mismatch",
                "stage context does not identify the injected repository root.",
                configured_value=str(context.repository_root),
            )
        if context.source_branch == context.migration_branch:
            return self._failure(
                stage,
                "invalid_stage_context",
                "source and migration branches must differ.",
                configured_value=context.migration_branch,
            )
        branches = self.git.local_branches()
        if context.migration_branch not in branches:
            return self._failure(
                stage,
                "migration_branch_missing",
                "the recorded migration branch does not exist locally.",
                configured_value=context.migration_branch,
            )
        return None

    def _ensure_migration_branch(
        self,
        context: StageContext,
        stage: str,
    ) -> StageCommitResult | None:
        failure = self._context_failure(context, stage)
        if failure is not None:
            return failure
        if self.git.active_branch() == context.migration_branch:
            return None
        dirty_paths = tuple(self.git.dirty_paths())
        if dirty_paths:
            diagnostics = tuple(
                self._diagnostic(
                    "dirty_working_tree",
                    "cannot switch to the recorded migration branch with an affected path.",
                    stage=stage,
                    path=path,
                    configured_value=context.migration_branch,
                )
                for path in dirty_paths
            )
            return StageCommitResult(
                outcome="failure",
                diagnostics=diagnostics,
                migration_branch=context.migration_branch,
                committed=False,
                data={"affected_paths": list(dirty_paths)},
            )
        try:
            self.git.checkout(context.migration_branch)
        except Exception as exc:
            return self._failure(
                stage,
                "migration_branch_checkout_failed",
                "the recorded migration branch could not be checked out.",
                configured_value=context.migration_branch,
                cause=str(exc),
            )
        if self.git.active_branch() != context.migration_branch:
            return self._failure(
                stage,
                "migration_branch_checkout_failed",
                "checkout did not select the recorded migration branch.",
                configured_value=context.migration_branch,
            )
        return None

    def _validate_paths(
        self,
        stage: str,
        artifacts: Iterable[str | Path],
        source_paths: Iterable[str | Path],
    ) -> tuple[tuple[str, ...], StageCommitResult | None]:
        permitted: set[str] = set()
        try:
            for path in artifacts:
                normalized = normalize_repository_relative_path(self.git.root, path)
                permitted.add(self.policy.validate(stage, normalized))
            for path in source_paths:
                normalized = normalize_repository_relative_path(self.git.root, path)
                permitted.add(self.policy.validate(stage, normalized, source_path=True))
        except (ArtifactPolicyViolation, ValueError) as exc:
            return (), self._failure(
                stage,
                "artifact_policy_violation",
                "a stage output is outside the ArtifactPolicy boundary.",
                cause=str(exc),
            )
        return tuple(sorted(permitted)), None

    def commit(
        self,
        context: StageContext,
        stage: str,
        outcome: str,
        artifacts: Sequence[str | Path] = (),
        *,
        source_paths: Sequence[str | Path] = (),
    ) -> StageCommitResult:
        """Commit a stage outcome and return diagnostics without discarding work.

        With a report refresher, ``migration/report.html`` is regenerated for
        this outcome and committed with it. A report problem never changes the
        stage outcome; it is recorded in ``data["report"]``.
        """

        self._validate_stage(stage)
        if outcome not in ("success", "failure", "incomplete"):
            raise ValueError(f"unsupported stage outcome: {outcome}")
        if (
            self.report_refresher is None and self.chart_refresher is None
        ) or stage not in self.policy.REPORTED_STAGES:
            return self._commit(context, stage, outcome, artifacts, source_paths=source_paths)

        branch_result = self._ensure_migration_branch(context, stage)
        if branch_result is not None:
            return branch_result
        report = None
        report_data = None
        if self.report_refresher is not None:
            try:
                report = self.report_refresher.refresh(stage, outcome)
            except Exception as exc:  # the report must never break a stage commit
                report = None
                report_data = {"path": self.policy.REPORT_PATH, "changed": False,
                               "code": "report_refresh_failed", "cause": str(exc)}

        chart = None
        chart_data = None
        if self.chart_refresher is not None:
            try:
                chart = self.chart_refresher.refresh(stage, outcome)
                if chart.failed:
                    chart_data = chart.to_dict()
                    chart = None
            except Exception as exc:  # the chart must never break a stage commit
                chart = None
                chart_data = {"path": self.policy.CHART_PATH, "changed": False,
                              "code": "chart_refresh_failed", "cause": str(exc)}

        paths = (
            tuple(artifacts)
            + ((self.policy.REPORT_PATH,) if report is not None and report.changed else ())
            + ((self.policy.CHART_PATH,) if chart is not None and chart.changed else ())
        )
        result = self._commit(context, stage, outcome, paths, source_paths=source_paths)
        if chart is not None:
            if chart.changed and not result.committed:
                self._restore_chart(chart)
                chart_data = {**chart.to_dict(), "changed": False, "code": "chart_refresh_failed",
                              "cause": "the stage commit failed; the previous chart was restored"}
            else:
                chart_data = chart.to_dict()
        if report is not None:
            if report.changed and not result.committed:
                self.report_refresher.restore(report)
                try:
                    self.git.unstage((self.policy.REPORT_PATH,))
                except Exception as exc:
                    report_data = {**report.to_dict(), "changed": False, "code": "report_refresh_failed",
                                   "cause": f"the stage commit failed; the previous report was restored but "
                                            f"its staged entry could not be restored: {exc}"}
                else:
                    report_data = {**report.to_dict(), "changed": False, "code": "report_refresh_failed",
                                   "cause": "the stage commit failed; the previous report was restored"}
            else:
                report_data = report.to_dict()
        data = dict(result.data)
        if self.report_refresher is not None:
            data["report"] = report_data
        if self.chart_refresher is not None:
            data["chart"] = chart_data
        return StageCommitResult(
            outcome=result.outcome,
            diagnostics=result.diagnostics,
            migration_branch=result.migration_branch,
            committed=result.committed,
            data=data,
        )

    def _restore_chart(self, chart: Any) -> None:
        """Put the previous chart back and drop its staged entry; never raises."""

        try:
            self.chart_refresher.restore(chart)
        except Exception:
            pass
        try:
            self.git.unstage((self.policy.CHART_PATH,))
        except Exception:
            pass

    def _commit(
        self,
        context: StageContext,
        stage: str,
        outcome: str,
        artifacts: Sequence[str | Path] = (),
        *,
        source_paths: Sequence[str | Path] = (),
    ) -> StageCommitResult:
        branch_result = self._ensure_migration_branch(context, stage)
        if branch_result is not None:
            return branch_result

        paths, path_failure = self._validate_paths(stage, artifacts, source_paths)
        if path_failure is not None:
            path_failure = StageCommitResult(
                outcome=path_failure.outcome,
                diagnostics=path_failure.diagnostics,
                migration_branch=context.migration_branch,
                committed=False,
                data=path_failure.data,
            )
            return path_failure

        # Pending migration-branch work is included in analyze, migrate, and build
        # transactions. Verify and fleet_config are limited to their artifact
        # allow-lists; for fleet_config this includes removed generated files.
        try:
            pending = tuple(self.git.dirty_paths())
            normalized_pending = set()
            for path in pending:
                normalized = self.policy.normalize(path)
                if stage in self._BOUNDED_PENDING_STAGES:
                    self.policy.validate(stage, normalized)
                normalized_pending.add(normalized)
            all_paths = tuple(sorted(set(paths) | normalized_pending))
        except ArtifactPolicyViolation as exc:
            return self._failure(
                stage,
                "artifact_policy_violation",
                "a pending verification path is outside the ArtifactPolicy boundary.",
                cause=str(exc),
            )
        except ValueError as exc:
            return self._failure(
                stage,
                "pending_path_invalid",
                "a pending migration-branch path is not a valid repository path.",
                cause=str(exc),
            )

        if self.git.active_branch() != context.migration_branch:
            return self._failure(
                stage,
                "branch_target_mismatch",
                "refusing to commit because the active branch is not the recorded migration branch.",
                configured_value=context.migration_branch,
            )
        # A repeat of an already committed deterministic stage has no Git
        # changes to commit. Treat that clean no-op as a successful, idempotent
        # outcome instead of asking Git to create an impossible empty commit.
        if not all_paths:
            return StageCommitResult(
                outcome=outcome,
                diagnostics=(),
                migration_branch=context.migration_branch,
                committed=True,
                data={"commit_message": f"{stage}: {outcome}", "staged_paths": [], "noop": True},
            )
        try:
            self.git.stage(all_paths)
        except Exception as exc:
            return self._failure(
                stage,
                "stage_failed",
                "permitted stage files could not be staged; failure artifacts were preserved.",
                cause=str(exc),
            )

        message = f"{stage}: {outcome}"
        try:
            commit_id = self.git.commit(message)
        except Exception as exc:
            return StageCommitResult(
                outcome="failure",
                diagnostics=(
                    self._diagnostic(
                        "commit_failed",
                        "the stage outcome commit failed; failure artifacts were preserved.",
                        stage=stage,
                        cause=str(exc),
                    ),
                ),
                migration_branch=context.migration_branch,
                committed=False,
                data={"commit_message": message},
            )

        if self.git.active_branch() != context.migration_branch:
            return StageCommitResult(
                outcome="failure",
                diagnostics=(
                    self._diagnostic(
                        "branch_target_mismatch",
                        "the stage commit did not remain on the recorded migration branch.",
                        stage=stage,
                        configured_value=context.migration_branch,
                    ),
                ),
                migration_branch=context.migration_branch,
                committed=False,
                data={"commit": commit_id, "commit_message": message},
            )
        try:
            clean = self.git.is_clean()
        except Exception as exc:
            clean = False
            clean_error = str(exc)
        else:
            clean_error = None
        if not clean:
            dirty_paths = tuple(self.git.dirty_paths())
            return StageCommitResult(
                outcome="failure",
                diagnostics=(
                    self._diagnostic(
                        "post_commit_dirty",
                        "the migration branch is not clean after the stage commit; artifacts were preserved.",
                        stage=stage,
                        cause=clean_error,
                    ),
                    *tuple(
                        self._diagnostic(
                            "post_commit_dirty_path",
                            "post-commit verification found an affected path.",
                            stage=stage,
                            path=path,
                        )
                        for path in dirty_paths
                    ),
                ),
                migration_branch=context.migration_branch,
                committed=False,
                data={"commit": commit_id, "commit_message": message, "dirty_paths": list(dirty_paths)},
            )
        return StageCommitResult(
            outcome=outcome,
            diagnostics=(),
            migration_branch=context.migration_branch,
            committed=True,
            data={"commit": commit_id, "commit_message": message, "staged_paths": list(all_paths)},
        )

    def commit_analysis(
        self, context: StageContext, outcome: str, artifacts: Sequence[str | Path]
    ) -> StageCommitResult:
        return self.commit(context, "analyze", outcome, artifacts)

    def commit_migration(
        self,
        context: StageContext,
        outcome: str,
        artifacts: Sequence[str | Path],
        *,
        source_paths: Sequence[str | Path] = (),
    ) -> StageCommitResult:
        return self.commit(context, "migrate", outcome, artifacts, source_paths=source_paths)

    def commit_build(
        self,
        context: StageContext,
        outcome: str,
        artifacts: Sequence[str | Path],
        *,
        source_paths: Sequence[str | Path] = (),
    ) -> StageCommitResult:
        return self.commit(context, "build", outcome, artifacts, source_paths=source_paths)

    def commit_verify(
        self,
        context: StageContext,
        outcome: str,
        artifacts: Sequence[str | Path],
    ) -> StageCommitResult:
        return self.commit(context, "verify", outcome, artifacts)

    def commit_fleet_config(
        self,
        context: StageContext,
        outcome: str,
        artifacts: Sequence[str | Path],
    ) -> StageCommitResult:
        return self.commit(context, "fleet_config", outcome, artifacts)

    def commit_deploy(
        self,
        context: StageContext,
        outcome: str,
        artifacts: Sequence[str | Path],
    ) -> StageCommitResult:
        return self.commit(context, "deploy", outcome, artifacts)


# This alias makes the intent explicit to services that want a small callable seam.
def commit_stage_outcome(
    committer: StageCommitter,
    context: StageContext,
    stage: str,
    outcome: str,
    artifacts: Sequence[str | Path] = (),
    *,
    source_paths: Sequence[str | Path] = (),
) -> StageCommitResult:
    return committer.commit(context, stage, outcome, artifacts, source_paths=source_paths)


__all__ = [
    "StageCommitter",
    "StageContextError",
    "StageContextLoader",
    "commit_stage_outcome",
    "load_stage_context",
]
