# Design: PR #3 review fixes (H1, M2–M6)

Each section below gives the root cause and the minimal fix for one finding in `bugfix.md`. Public CLI/MCP tool names, schemas and result shapes do not change.

## H1. Setup rollback leaves a dirty index

**Root cause:** `GitRepositoryAdapter.restore` moves refs and checks out the original branch, but it never resets the index or working tree. A file that `git add` staged before the commit failed is carried onto the source branch by `git checkout`.

**Fix:** After refs are restored, the original branch is checked out and created branches are deleted, `restore` runs `git reset --quiet --hard HEAD`. It does this only when the snapshot was clean (`snapshot.is_clean`). Setup only rolls back from a proven-clean state, so this discards only Doctor ROS's own changes. For a dirty snapshot, `restore` leaves the index and working tree alone. `StageCommitter` keeps its no-reset contract.

## M2. Unvalidated branch names reach git

**Root cause:** Branch-name validation lives only in `cli.py`. The MCP `analyze` path passes `branch` straight to `SetupService`, and the git adapter places the name where git parses options.

**Fix:**
- Add `doctor_ros/domain/branches.py` with `validate_branch_name()` and `InvalidBranchName`. It is a pure, lexical implementation of the existing CLI rules plus the `git check-ref-format --branch` rules: no leading `-`, no whitespace or control characters, none of `~ ^ : ? * [ \`, no `..`, no `@{`, not `@`, no empty component, no component that starts with `.` or ends with `.lock`, and no trailing `/` or `.`.
- The CLI `_validate_branch` and MCP `dispatch_tool` both call it. The CLI keeps raising `CliError(code="invalid_branch")`. MCP raises the existing invalid-params error (`-32602`) with `data.code = "invalid_branch"`. `SetupService.prepare` also validates the name before touching git, as defense in depth.
- The git adapter uses `git branch --end-of-options <name> <commit>` and `git checkout --quiet --end-of-options <name> --`.

## M3. An explicit state file overrides the authoritative state

**Root cause:** When `state` is given, the CLI and MCP build the context directly from that file. This skips `StageContextLoader`'s checks and the comparison with `.git/doctor-ros/state.yaml`.

**Fix:** Add `StageContextLoader.load_with_override(root, override_text)`. It loads the authoritative context with `load()`, parses the override, applies the same `clean_working_tree` and `setup_outcome` checks, and requires `source_branch`, `migration_branch` and `baseline_commit` to equal the authoritative record. Any mismatch raises `StageContextError`. The CLI and MCP `_load_context` both use it. The CLI maps the error to `invalid_stage_context` through its existing handler. MCP returns `-32602` with `data.code = "invalid_stage_context"`. Omitting `state` keeps the current behavior.

## M4. Subprocess output is decoded with the locale code page

**Root cause:** `subprocess.run(..., text=True)` with no encoding decodes with the locale code page (cp1252 on Windows). Git emits raw UTF-8 paths.

**Fix:** `ProcessRunner.run` passes `encoding="utf-8", errors="replace"`. The timeout path decodes captured bytes the same way. `ProcessResult` is unchanged.

## M5. MCP stdio is not UTF-8, and framing counts characters

**Root cause:** The server reads and writes text-mode stdio in the locale encoding, and `stream.read(length)` counts characters while `Content-Length` counts bytes.

**Fix:** The server's transport works on bytes. `run()` takes the binary buffer of a text stream when one exists (real stdio). For in-memory text streams it reads the UTF-8 encoding of their content. `_read_messages` reads lines and exactly `length` body bytes from the binary stream. `json.loads` receives bytes, and decode errors become JSON-RPC parse errors. `_write_message` writes UTF-8 bytes to the binary buffer when one is available, and text otherwise. Newline-delimited and Content-Length framing both stay supported.

## M6. The setup snapshot copies the whole working tree

**Root cause:** `FileSystemAdapter.snapshot()` reads every file, and `restore()` rewrites every file.

**Fix:** `snapshot(paths=None)` accepts an optional path scope. `FileSystemSnapshot` gains an optional `paths` tuple. A scoped snapshot records the bytes of only those paths that exist. A scoped restore rewrites the paths that existed and deletes the ones that did not, and it touches nothing else. Setup snapshots only `.git/doctor-ros/state.yaml` and `migration/migration-state.yaml`. An unscoped snapshot keeps today's behavior.
