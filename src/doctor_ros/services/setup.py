"""Transactional repository setup and migration-branch selection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from doctor_ros.domain.branches import InvalidBranchName, validate_branch_name
from doctor_ros.domain.models import Diagnostic, SetupRequest, SetupResult, SetupState, StageContext
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository


class SetupService:
    """Prepare a clean repository without losing work on a failed branch operation."""

    STATE_PATH = ".git/doctor-ros/state.yaml"
    COMMITTED_STATE_PATH = "migration/migration-state.yaml"
    DEFAULT_BRANCH = "ros2-jazzy"

    def __init__(self, git: GitRepository, filesystem: FileSystem | None = None):
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)

    def load_state(self) -> SetupState | None:
        if not self.filesystem.exists(self.STATE_PATH):
            return None
        return SetupState.from_yaml(self.filesystem.read_text(self.STATE_PATH))

    def _context(self, state: SetupState) -> StageContext:
        return StageContext(
            repository_root=self.git.root,
            source_branch=state.source_branch,
            migration_branch=state.migration_branch,
            baseline_commit=state.baseline_commit,
        )

    @staticmethod
    def _diagnostic(code: str, message: str, **kwargs: Any) -> Diagnostic:
        return Diagnostic(code=code, message=message, stage="setup", **kwargs)

    def _dirty_result(self, snapshot) -> SetupResult:
        diagnostics = tuple(
            self._diagnostic(
                "dirty_working_tree",
                f"setup rejected because path is affected: {path}",
                path=path,
            )
            for path in snapshot.dirty_paths
        )
        return SetupResult(
            outcome="failure",
            diagnostics=diagnostics,
            migration_branch=None,
            committed=False,
            data={"affected_paths": list(snapshot.dirty_paths)},
        )

    def _rollback(self, repository_snapshot, filesystem_snapshot) -> tuple[Diagnostic, ...]:
        diagnostics: list[Diagnostic] = []
        try:
            self.git.restore(repository_snapshot)
        except Exception as exc:  # rollback errors must not hide the primary failure
            diagnostics.append(
                self._diagnostic(
                    "rollback_failed",
                    "Git rollback failed while restoring branch references and checkout.",
                    cause=str(exc),
                )
            )
        try:
            self.filesystem.restore(filesystem_snapshot)
        except Exception as exc:
            diagnostics.append(
                self._diagnostic(
                    "rollback_failed",
                    "Filesystem rollback failed while restoring workspace files.",
                    cause=str(exc),
                )
            )
        return tuple(diagnostics)

    def prepare(self, request: SetupRequest) -> SetupResult:
        if request.branch is not None:
            try:
                validate_branch_name(request.branch)
            except InvalidBranchName as exc:
                return SetupResult(
                    outcome="failure",
                    diagnostics=(
                        self._diagnostic(
                            "invalid_branch",
                            str(exc),
                            configured_value=request.branch,
                        ),
                    ),
                )
        if Path(request.repository_root).resolve() != self.git.root.resolve():
            return SetupResult(
                outcome="failure",
                diagnostics=(
                    self._diagnostic(
                        "repository_mismatch",
                        "setup request does not identify the injected repository root.",
                        configured_value=str(request.repository_root),
                    ),
                ),
            )

        try:
            snapshot = self.git.snapshot()
            # Setup writes only these two files; tracked content is restored by Git.
            filesystem_snapshot = self.filesystem.snapshot(
                paths=(self.STATE_PATH, self.COMMITTED_STATE_PATH)
            )
        except Exception as exc:
            return SetupResult(
                outcome="failure",
                diagnostics=(
                    self._diagnostic(
                        "repository_inspection_failed",
                        "the repository could not be inspected before setup.",
                        cause=str(exc),
                    ),
                ),
            )

        if not snapshot.is_clean:
            return self._dirty_result(snapshot)

        try:
            existing_state = self.load_state()
        except Exception as exc:
            return SetupResult(
                outcome="failure",
                diagnostics=(
                    self._diagnostic(
                        "invalid_state_file",
                        "the authoritative Doctor ROS state file could not be read.",
                        path=self.STATE_PATH,
                        cause=str(exc),
                    ),
                ),
            )

        # A completed setup is idempotent. The local state is authoritative even
        # when the operator invokes setup while checked out on the source branch.
        # The default branch is special: an existing record may authorize reuse
        # only when Doctor ROS explicitly created it.
        if existing_state is not None and not (
            existing_state.migration_branch == self.DEFAULT_BRANCH
            and not existing_state.doctor_ros_created_branch
        ):
            if existing_state.migration_branch not in snapshot.local_branches:
                return SetupResult(
                    outcome="failure",
                    diagnostics=(
                        self._diagnostic(
                            "migration_branch_missing",
                            "the recorded migration branch does not exist locally.",
                            configured_value=existing_state.migration_branch,
                        ),
                    ),
                    migration_branch=existing_state.migration_branch,
                    data={"state": existing_state.to_dict()},
                )
            return SetupResult(
                outcome="success",
                diagnostics=(),
                migration_branch=existing_state.migration_branch,
                committed=True,
                data={"state": existing_state.to_dict()},
                context=self._context(existing_state),
            )

        requested = request.branch or self.DEFAULT_BRANCH
        default_exists = self.DEFAULT_BRANCH in snapshot.local_branches
        if default_exists:
            # An absent state file means an existing default branch is not proven
            # to be Doctor ROS-owned. It may never be silently reused.
            if requested == self.DEFAULT_BRANCH:
                return SetupResult(
                    outcome="failure",
                    diagnostics=(
                        self._diagnostic(
                            "migration_branch_selection_required",
                            "ros2-jazzy already exists and is not recorded as Doctor ROS-owned; provide an unused alternative branch name.",
                            configured_value=self.DEFAULT_BRANCH,
                        ),
                    ),
                    data={"available_branch": self.DEFAULT_BRANCH},
                )
            selected_branch = requested
        else:
            selected_branch = self.DEFAULT_BRANCH
            # ``branch`` is an alternative only when the requested default is
            # occupied; otherwise the default is deterministic.

        if selected_branch in snapshot.local_branches:
            return SetupResult(
                outcome="failure",
                diagnostics=(
                    self._diagnostic(
                        "alternative_branch_exists",
                        "the requested migration branch already exists locally.",
                        configured_value=selected_branch,
                    ),
                ),
            )

        created_branch = False
        try:
            self.git.create_branch(selected_branch, snapshot.head_commit)
            created_branch = True
            self.git.checkout(selected_branch)

            state = SetupState(
                schema_version=1,
                source_branch=snapshot.active_branch,
                migration_branch=selected_branch,
                baseline_commit=snapshot.head_commit,
                clean_working_tree=True,
                doctor_ros_created_branch=created_branch,
                setup_outcome="success",
            )
            self.filesystem.write_text_atomic(self.STATE_PATH, state.to_yaml())
            self.filesystem.write_text_atomic(self.COMMITTED_STATE_PATH, state.to_yaml())
            self.git.stage((self.COMMITTED_STATE_PATH,))
            self.git.commit("setup: success")
            if self.git.active_branch() != selected_branch or not self.git.is_clean():
                raise RuntimeError("setup commit did not leave the selected branch clean")
        except Exception as exc:
            rollback_diagnostics = self._rollback(snapshot, filesystem_snapshot)
            diagnostics = (
                self._diagnostic(
                    "migration_branch_selection_failed",
                    "the Migration Branch could not be selected and setup was rolled back.",
                    configured_value=selected_branch,
                    cause=str(exc),
                ),
                *rollback_diagnostics,
            )
            return SetupResult(
                outcome="failure",
                diagnostics=diagnostics,
                migration_branch=None,
                committed=False,
            )

        return SetupResult(
            outcome="success",
            diagnostics=(),
            migration_branch=selected_branch,
            committed=True,
            data={"state": state.to_dict(), "commit": self.git.head_commit()},
            context=self._context(state),
        )


__all__ = ["SetupService"]
