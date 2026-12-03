"""Transactional repository setup and migration-branch selection."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path
from typing import Any

from doctor_ros.domain.branches import InvalidBranchName, validate_branch_name
from doctor_ros.domain.models import Diagnostic, SetupRequest, SetupResult, SetupState, StageContext
from doctor_ros.ports.filesystem import FileSystem, FileSystemAdapter
from doctor_ros.ports.git import GitRepository, layout_of
from doctor_ros.ports.state_store import FilesystemStateStore, GitStateStore, StateStore, state_store_for
from doctor_ros.ports.git_layout import RepositoryNotFound
from doctor_ros.services.repository import missing_repository_diagnostic, subfolder_confirmation


class OwnershipIndex:
    """Read-only view of which fleet folder owns which migration branch."""

    def __init__(self, git: GitRepository):
        self._git = git

    def _state_files(self) -> list[Path]:
        layout = getattr(self._git, "layout", None)
        if layout is None:
            return []
        base = layout.common_dir / "doctor-ros"
        return [base / "state.yaml", *sorted((base / "fleets").glob("*/state.yaml"))]

    def owner_of(self, branch: str, exclude_prefix: str | None = None) -> str | None:
        """Fleet prefix of the fleet that created ``branch``, else None."""
        for path in self._state_files():
            try:
                state = SetupState.from_yaml(path.read_text(encoding="utf-8"))
            except Exception:  # unreadable files are ignored
                continue
            if (
                state.migration_branch == branch
                and state.doctor_ros_created_branch
                and state.fleet_prefix != exclude_prefix
            ):
                return state.fleet_prefix
        return None


class SetupService:
    """Prepare a clean repository without losing work on a failed branch operation."""

    STATE_PATH = ".git/doctor-ros/state.yaml"
    COMMITTED_STATE_PATH = "migration/migration-state.yaml"
    DEFAULT_BRANCH = "ros2-jazzy"

    def __init__(self, git: GitRepository, filesystem: FileSystem | None = None):
        self.git = git
        self.filesystem = filesystem or FileSystemAdapter(git.root)
        self._state_store: StateStore | None = None
        self.ownership = OwnershipIndex(git)

    @property
    def state_store(self) -> StateStore:
        # Resolved lazily: the Git layout needs a real repository.
        if self._state_store is None:
            self._state_store = state_store_for(self.git, self.filesystem)
        return self._state_store

    def load_state(self) -> SetupState | None:
        if not self.state_store.exists():
            return None
        return SetupState.from_yaml(self.state_store.read_text())

    def _conflict(self, branch: str, owner: str, default: bool) -> SetupResult:
        where = f"fleet folder '{owner}'" if owner else "the top-level fleet"
        return SetupResult(
            outcome="failure",
            diagnostics=(
                self._diagnostic(
                    "migration_branch_selection_required"
                    if default
                    else "alternative_branch_exists",
                    f"the migration branch {branch} already belongs to {where}; provide an unused alternative branch name.",
                    configured_value=branch,
                ),
            ),
            data={"owner_fleet_prefix": owner, "unavailable_branch": branch},
        )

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

    def _rollback(
        self, repository_snapshot, filesystem_snapshot, state_snapshot=None, restore_state=False
    ) -> tuple[Diagnostic, ...]:
        diagnostics: list[Diagnostic] = []
        if restore_state:
            try:
                self.state_store.restore(state_snapshot)
            except Exception as exc:
                diagnostics.append(
                    self._diagnostic(
                        "rollback_failed",
                        "State file rollback failed.",
                        cause=str(exc),
                    )
                )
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

    def _back_up_stale_record(self, state: SetupState) -> str | None:
        """Move ``.git/doctor-ros/fleets/<fleet>-<id>`` to ``.git/doctor-ros-backup/<fleet>-<id>-<date>``.

        Only a fleet-folder record is moved; it holds nothing but that fleet's
        state. Returns the one-line note for the result, or None when nothing
        was moved (the caller then reports the missing branch as before).
        """
        store = self.state_store
        if not isinstance(store, GitStateStore) or not store.layout.is_subfolder:
            return None
        record = store.path.parent
        if not record.is_dir():
            return None
        backups = store.layout.common_dir / "doctor-ros-backup"
        target = backups / f"{record.name}-{date.today().isoformat()}"
        suffix = 2
        while target.exists():
            target = backups / f"{record.name}-{date.today().isoformat()}-{suffix}"
            suffix += 1
        try:
            backups.mkdir(parents=True, exist_ok=True)
            shutil.move(str(record), str(target))
        except OSError:
            return None
        return (
            f"the recorded migration branch {state.migration_branch} no longer exists; "
            f"moved its record to {target} and started fresh"
        )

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
            layout = layout_of(self.git)
        except RepositoryNotFound:
            return SetupResult(
                outcome="failure",
                diagnostics=(
                    missing_repository_diagnostic(self.git.root, stage="setup"),
                ),
            )
        if layout.is_subfolder and not request.confirm_subfolder:
            try:
                has_state = self.state_store.exists()
            except Exception:
                has_state = False
            if not has_state:
                diagnostic, payload = subfolder_confirmation(
                    layout, request.branch or self.DEFAULT_BRANCH
                )
                return SetupResult(
                    outcome="subfolder_confirmation_required",
                    diagnostics=(diagnostic,),
                    migration_branch=None,
                    committed=False,
                    data=payload,
                )

        legacy_store = isinstance(self.state_store, FilesystemStateStore)
        try:
            snapshot = self.git.snapshot()
            # Setup writes only the state files; tracked content is restored by Git.
            filesystem_snapshot = self.filesystem.snapshot(
                paths=(
                    (self.STATE_PATH, self.COMMITTED_STATE_PATH)
                    if legacy_store or not layout.is_subfolder
                    else (self.COMMITTED_STATE_PATH,)
                )
            )
            state_snapshot = None if legacy_store else self.state_store.snapshot()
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
                        path=self.state_store.display_path,
                        cause=str(exc),
                    ),
                ),
            )

        # A completed setup is idempotent. The local state is authoritative even
        # when the operator invokes setup while checked out on the source branch.
        # The default branch is special: an existing record may authorize reuse
        # only when Doctor ROS explicitly created it.
        # A fleet record whose migration branch no longer exists is moved aside
        # and setup starts fresh.
        stale_note: str | None = None
        if existing_state is not None and existing_state.migration_branch not in snapshot.local_branches:
            stale_note = self._back_up_stale_record(existing_state)
            if stale_note is not None:
                existing_state = None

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
        # Branch ownership is per fleet folder. Another fleet's migration branch is
        # never reused, and setup never starts from it (it carries that fleet's commit).
        active_owner = self.ownership.owner_of(snapshot.active_branch, layout.prefix)
        if active_owner is not None:
            return SetupResult(
                outcome="failure",
                diagnostics=(
                    self._diagnostic(
                        "migration_branch_selection_required",
                        f"the active branch {snapshot.active_branch} is the migration branch of fleet folder '{active_owner}'; check out the source branch first.",
                        configured_value=snapshot.active_branch,
                    ),
                ),
                data={"owner_fleet_prefix": active_owner, "active_branch": snapshot.active_branch},
            )
        requested_owner = self.ownership.owner_of(requested, layout.prefix)
        if requested_owner is not None:
            return self._conflict(requested, requested_owner, requested == self.DEFAULT_BRANCH)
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
            # A requested alternative is used when it is free: not the default, not owned
            # by another fleet (checked above) and not an existing local branch.
            if requested != self.DEFAULT_BRANCH and requested not in snapshot.local_branches:
                selected_branch = requested
            else:
                selected_branch = self.DEFAULT_BRANCH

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
                fleet_prefix=layout.prefix,
                subfolder_confirmed=layout.is_subfolder,
            )
            self.state_store.write_text_atomic(state.to_yaml())
            self.filesystem.write_text_atomic(self.COMMITTED_STATE_PATH, state.to_yaml())
            self.git.stage((self.COMMITTED_STATE_PATH,))
            self.git.commit("setup: success")
            if self.git.active_branch() != selected_branch or not self.git.is_clean():
                raise RuntimeError("setup commit did not leave the selected branch clean")
        except Exception as exc:
            rollback_diagnostics = self._rollback(
                snapshot, filesystem_snapshot, state_snapshot, restore_state=not legacy_store
            )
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

        data: dict[str, Any] = {"state": state.to_dict(), "commit": self.git.head_commit()}
        if stale_note is not None:
            data["stale_record_moved"] = stale_note
        return SetupResult(
            outcome="success",
            diagnostics=(),
            migration_branch=selected_branch,
            committed=True,
            data=data,
            context=self._context(state),
        )


__all__ = ["SetupService"]
