# Bugfix: PR #3 review findings (high and medium)

Source: `.kiro/specs/4-pr3-review-fixes/pr3-review.md` (findings H1, M2–M6). The low findings L7 and L8 are out of scope for this spec.

## Current Behavior

1. **Setup rollback leaves a dirty index (H1).** If `git commit` fails during setup (missing identity, failing hook), `GitRepositoryAdapter.restore` moves refs and checks out the source branch but does not reset the index. The staged `migration/migration-state.yaml` is carried onto the source branch, the filesystem restore deletes it from disk, and the repo is left in state `AD`. Every later setup is then rejected with `dirty_working_tree`.
2. **The MCP branch argument reaches git unvalidated (M2).** `analyze` passes `branch` to `SetupService`, which runs `git branch <name> <sha>` and `git checkout --quiet <name>`. A value such as `-f` is parsed as a git option. The result is a SHA-named branch, a forced checkout, and a `setup: success` commit on the source branch before rollback.
3. **An explicit state file overrides the authoritative state (M3).** When `state`/`--state` is given, MCP and CLI build the stage context from that file without the `clean_working_tree`/`setup_outcome` checks and without comparing it to `.git/doctor-ros/state.yaml`. A file naming `main` as the migration branch causes `migrate`/`build` to commit on `main`.
4. **Subprocess output is decoded with the locale code page (M4).** `ProcessRunner` uses `text=True` with no encoding. On Windows, UTF-8 paths from git are garbled (staging fails with "pathspec did not match"). Some byte sequences raise an uncaught `UnicodeDecodeError`.
5. **MCP stdio is not UTF-8 and framing counts characters (M5).** The server reads and writes `sys.stdin`/`sys.stdout` in the locale encoding, so non-ASCII arguments are garbled on Windows. For Content-Length framed input it reads `length` characters instead of `length` bytes, which breaks framing on non-ASCII bodies.
6. **The setup snapshot copies the whole working tree (M6).** `FileSystemAdapter.snapshot()` reads every file under the repo root into memory, gitignored build outputs and large data files included, and `restore()` rewrites every file. This causes memory exhaustion on large workspaces, resets mtimes on every file, and leaves rollback half-finished on Windows when a file is locked or read-only.

## Expected Behavior

1. **Setup rollback restores a clean repository.**
   - AC1.1: When the setup commit fails after staging, the rollback leaves the original branch checked out, `git status --porcelain` empty, HEAD at the baseline commit, and no Doctor ROS-created branch.
   - AC1.2: When a commit landed on the checked-out branch and its ref is rewound, the index and working tree match the restored HEAD afterwards.
   - AC1.3: A second `setup` after a failed one is not rejected with `dirty_working_tree`.
2. **Branch names are validated before any git call, and git argv cannot be read as options.**
   - AC2.1: MCP `analyze` and CLI `analyze` reject the same names: names starting with `-` and names that fail `git check-ref-format --branch`. They return a structured `invalid_branch` failure and run no git command.
   - AC2.2: `create_branch` and `checkout` pass names after `--end-of-options` (or with `--` as the path separator) so a name is never parsed as an option.
   - AC2.3: For an invalid name, no branch, commit or checkout happens on any branch.
3. **Only the authoritative state defines the stage context.**
   - AC3.1: A supplied `state` file is accepted only if it passes the same checks as `StageContextLoader` and its `source_branch`, `migration_branch` and `baseline_commit` equal `.git/doctor-ros/state.yaml`.
   - AC3.2: A state file that names a different migration branch (for example `main`) fails with `invalid_stage_context` before any checkout, file write or commit.
   - AC3.3: MCP and CLI behave identically for the cases above.
4. **Process output is decoded as UTF-8 without crashing.**
   - AC4.1: `ProcessRunner` decodes stdout and stderr as UTF-8 with a non-raising error handler, including on timeout.
   - AC4.2: In a repo containing a tracked file with a non-ASCII name (for example `Ü.py`, `Á.py`), `snapshot()`, `dirty_paths()` and `stage()` report and stage the correct path on Windows and Linux.
   - AC4.3: Undecodable bytes in container logs never raise out of `ProcessRunner.run`.
5. **MCP stdio is UTF-8 and framing is byte-accurate.**
   - AC5.1: `main()` runs the server on UTF-8 stdin and stdout regardless of the platform locale.
   - AC5.2: A `tools/call` with a non-ASCII `repository` path resolves the correct directory.
   - AC5.3: For Content-Length framed input with a non-ASCII body, the server reads exactly `length` bytes and the next message parses correctly. Dropping Content-Length support and documenting newline-delimited JSON as the only transport also satisfies this criterion.
6. **The setup snapshot covers only what setup writes.**
   - AC6.1: The setup rollback snapshot records only `.git/doctor-ros/state.yaml` and `migration/migration-state.yaml` (existence and bytes). Memory use does not depend on the size of other files in the repo.
   - AC6.2: A failed setup leaves the bytes and mtimes of all other files unchanged, gitignored files included.
   - AC6.3: Rollback restores those two paths exactly: it recreates them if they existed and deletes them if they did not.

## Unchanged Behavior

- Successful setup still creates `ros2-jazzy` (or the validated alternative), writes both state files and commits `setup: success`. Repeating setup stays idempotent.
- Setup still rejects a dirty tree with `dirty_working_tree` diagnostics, one per path.
- CLI branch validation for valid names keeps working. Existing valid branch names, including ones containing `/`, are accepted.
- Omitting `state` keeps the current `StageContextLoader` behavior.
- `StageCommitter` keeps its no-rollback contract for analyze, migrate and build. Only setup rolls back.
- Newline-delimited MCP requests and responses, tool names, schemas and result payload shapes stay the same.
- `ProcessRunner` stays argv-only (no shell), and `ProcessResult` fields and `to_dict()` keep the same shape.
- Packaging (`pyproject.toml`) and `release.yml` are not changed.
