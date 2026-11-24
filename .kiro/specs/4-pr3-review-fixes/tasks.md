# Implementation Plan: PR #3 review fixes (H1, M2–M6)
## Overview
Fix the high and medium findings from `pr3-review.md` as described in `design.md`. For each finding, add a regression test that encodes the bugfix.md acceptance criteria before applying the minimal fix. Public CLI/MCP tool names, schemas and result shapes stay the same, and every item under Unchanged Behavior in `bugfix.md` holds.
## Tasks
- [x] 1. H1: Restore a clean index and working tree after a failed setup.
  - [x] 1.1 Add real-Git regression tests: a failing pre-commit hook leaves `main` checked out, `git status --porcelain` empty, HEAD at baseline and no created branch; a second setup without the hook succeeds; adapter `restore` after a commit on the checked-out branch leaves the index and working tree matching HEAD.
  - [x] 1.2 In `GitRepositoryAdapter.restore`, run `git reset --quiet --hard HEAD` after ref restore, checkout and branch deletion when the snapshot was clean. Correct the docstring.
  - _Requirements: bugfix.md 1 (AC1.1–AC1.3)_
- [x] 2. M2: Validate branch names in one shared validator and harden git argv.
  - [x] 2.1 Add regression tests: validator parity with `git check-ref-format --branch`; MCP and CLI `analyze` reject `-f` with `invalid_branch` before any service call; real-repo MCP `analyze` with `-f` leaves branches and HEAD unchanged; `SetupService` rejects invalid names without git calls; the adapter treats `-f` as a name, not an option; valid names with `/` are accepted.
  - [x] 2.2 Add `domain/branches.py` (`validate_branch_name`, `InvalidBranchName`). Use it in the CLI, MCP and `SetupService`. Pass `--end-of-options` in `create_branch` and `checkout`.
  - _Requirements: bugfix.md 2 (AC2.1–AC2.3)_
- [x] 3. M3: Accept an explicit state file only when it matches the authoritative state.
  - [x] 3.1 Add regression tests: a state file naming `main` fails with `invalid_stage_context` in both CLI and MCP and leaves the branch and HEAD unchanged; a state file equal to the authoritative record is accepted; the loader rejects unclean or failed overrides.
  - [x] 3.2 Add `StageContextLoader.load_with_override` and use it from both `_load_context` functions.
  - _Requirements: bugfix.md 3 (AC3.1–AC3.3)_
- [x] 4. M4: Decode subprocess output as UTF-8 without raising.
  - [x] 4.1 Add regression tests: undecodable bytes on stdout and on the timeout path do not raise; tracked non-ASCII files (`Ü.py`, `Á.py`) are reported by `snapshot`/`dirty_paths` and staged by `stage`.
  - [x] 4.2 Pass `encoding="utf-8", errors="replace"` in `ProcessRunner.run` and decode timeout bytes the same way.
  - _Requirements: bugfix.md 4 (AC4.1–AC4.3)_
- [x] 5. M5: Make MCP stdio UTF-8 and Content-Length framing byte-accurate.
  - [x] 5.1 Add regression tests: a framed non-ASCII body followed by a second framed message both parse; a subprocess server under a non-UTF-8 `PYTHONIOENCODING` returns the correct non-ASCII repository path; in-memory text streams still work.
  - [x] 5.2 Read and write the transport as bytes (binary buffer when available) and read exactly `Content-Length` bytes.
  - _Requirements: bugfix.md 5 (AC5.1–AC5.3)_
- [x] 6. M6: Snapshot and restore only the files setup writes.
  - [x] 6.1 Add regression tests: a scoped snapshot contains only the requested paths; a scoped restore recreates existing paths and deletes absent ones without touching other files' bytes or mtimes; a failed real setup leaves a gitignored file untouched and snapshots only the two state paths.
  - [x] 6.2 Add the optional `paths` scope to `FileSystemAdapter.snapshot`/`FileSystemSnapshot`/`restore`, and use it from `SetupService`.
  - _Requirements: bugfix.md 6 (AC6.1–AC6.3)_
- [x] 7. Run the full suite with `uv run pytest -q` and fix any regressions.
