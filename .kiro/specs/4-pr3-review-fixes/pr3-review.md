# PR #3 review: foundation-task-execution → main

Scope: `src/doctor_ros/**`, `pyproject.toml`, `.github/workflows/release.yml`. Tests, fixtures, examples, `uv.lock` and `.kiro` were not reviewed. The full test suite was not run.

Summary: 1 high, 5 medium, 2 low. I found no defects in `pyproject.toml` or `release.yml`. The wheel I checked contains `doctor_ros/data/jazzy.Dockerfile` exactly once, the publish job is the only job holding `id-token: write`, and the tag/version check is in place.

---

## H1. Setup rollback leaves a staged file on the source branch (high)

**Where:** `src/doctor_ros/ports/git.py:131-141` (`restore`), called from `src/doctor_ros/services/setup.py:215`

**Scenario (reproduced locally):** Make `git commit` fail at `setup.py:211`. A missing `user.name`/`user.email` (common in fresh containers and CI) or a failing pre-commit hook will do it. Before the failure, `git add migration/migration-state.yaml` has already staged the file. `GitRepositoryAdapter.restore` only moves refs and checks out the source branch. `git checkout` carries the staged addition over to the source branch. `FileSystemAdapter.restore` then deletes the file from disk, so the source branch is left with `AD migration/migration-state.yaml`. I reproduced this in a throwaway repo with a `pre-commit` hook that exits 1. After rollback, `git status --porcelain` printed `AD migration/migration-state.yaml` on `main`. Every later `setup`/`analyze` call fails with `dirty_working_tree` until the user repairs the index by hand.

The same gap affects the `update-ref` branch at line 136. If a commit lands on the currently checked-out branch and the ref is then rewound, the index and working tree keep the newer content, so they no longer match HEAD.

**Fix:** After the ref restore and checkout, reset the index to the restored HEAD (`git reset --quiet --mixed`, or `git read-tree HEAD`). Setup has already proven the tree was clean, so `git reset --quiet --hard` is also safe here, but only when `snapshot.is_clean`. Update the `restore` docstring, which currently says files are restored when they are not.

## M2. MCP `analyze` passes an unvalidated branch name to `git branch` / `git checkout` (medium)

**Where:** `src/doctor_ros/mcp_server.py:283` → `services/setup.py:158,195` → `ports/git.py:117,120`

**Scenario:** The CLI rejects branch names that start with `-` or contain whitespace or `..` (`cli.py:161`). The MCP path has no such check. When `ros2-jazzy` already exists, an MCP client can send `branch: "-f"`. Git then runs `git branch -f <sha>`, which creates a branch named after the SHA, and `git checkout --quiet -f`, which force-checks-out the current branch. Setup then writes state that records `-f` as the migration branch and commits `setup: success` onto the **source** branch. Only then does the active-branch check fail and trigger rollback, which leaves the H1 dirty index behind. Other option-shaped values reach git the same way.

**Fix:** Validate in one place, either the domain (`SetupRequest`/`AnalysisRequest`) or the git port, so CLI and MCP share it. Reject names that start with `-` and require `git check-ref-format --branch <name>` to succeed. Also harden the git argv: `("branch", "--end-of-options", name, at_commit)` and `("checkout", "--quiet", name, "--")`.

## M3. An explicit `state` file overrides the authoritative state and can target any branch (medium)

**Where:** `src/doctor_ros/mcp_server.py:181-186`, `src/doctor_ros/cli.py:218-224`

**Scenario:** When `state`/`--state` is given, the context comes straight from that file through `StageContext.from_setup_state`. This skips the `clean_working_tree` and `setup_outcome == "success"` checks that `StageContextLoader` enforces, and never compares the file against `.git/doctor-ros/state.yaml`. If a state file says `migration_branch: main` and `source_branch: anything-else`, `StageCommitter._ensure_migration_branch` checks out `main`. `migrate`/`build` then rewrite sources and commit `migrate: success` directly on `main`. An MCP client can supply this path, for example when steered by text in an untrusted repository.

**Fix:** Treat `.git/doctor-ros/state.yaml` as the only authority. If `state` is supplied, parse it with the same checks as `StageContextLoader` and require its `source_branch`, `migration_branch` and `baseline_commit` to equal the authoritative record. Otherwise fail with `invalid_stage_context`. Alternatively, drop the option from MCP.

## M4. Subprocess output is decoded with the locale code page (medium, Windows)

**Where:** `src/doctor_ros/ports/process.py:78` (`text=True` with no `encoding`)

**Scenario:** On a Windows host without UTF-8 mode, output from `git` and `docker` is decoded as cp1252. `git status -z` and `git ls-files -z` print raw UTF-8 paths. A file named `Ü.py` comes back as `Ãœ.py`. `_tracked_hashes` then records `<missing>`, and `git add -- Ãœ.py` fails with "pathspec did not match", which turns into `stage_failed`/`commit_failed`. Paths whose UTF-8 bytes include 0x81, 0x8D, 0x8F, 0x90 or 0x9D (for example `Á`) raise `UnicodeDecodeError` from `subprocess.run`, which is not caught. colcon/gcc logs with UTF-8 quote characters hit the same problem.

**Fix:** Pass `encoding="utf-8", errors="surrogateescape"` (or `"replace"` for container logs) to `subprocess.run`, and handle the `TimeoutExpired` bytes path the same way. For git specifically, also consider `-c core.quotepath=off` and decoding paths with `os.fsdecode`.

## M5. MCP stdio does not force UTF-8, and Content-Length framing counts characters (medium)

**Where:** `src/doctor_ros/mcp_server.py:417-418`, `:455`

**Scenario:** `sys.stdin` and `sys.stdout` use the locale encoding when piped. On Windows that is cp1252, while MCP clients send UTF-8 JSON. A `repository` argument such as `C:\Users\José\ws` is decoded as `JosÃ©`, so `_repository_root` reports that the directory does not exist. Separately, for Content-Length framed input, `stream.read(length)` reads `length` **characters** from a text stream, while the header counts **bytes**. A non-ASCII body makes the server over-read into the next message and lose framing.

**Fix:** In `main()`, wrap `sys.stdin.buffer` and `sys.stdout.buffer` in `io.TextIOWrapper(..., encoding="utf-8", newline="")`, or call `reconfigure(encoding="utf-8")`. For framed input, read `length` bytes from the binary buffer and decode them. Newline-delimited JSON is the MCP stdio transport, so dropping Content-Length support is also acceptable.

## M6. The setup rollback snapshot reads and rewrites the whole working tree, including ignored files (medium)

**Where:** `src/doctor_ros/ports/filesystem.py:92-121`, used at `src/doctor_ros/services/setup.py:97` and `:215`

**Scenario:** `FileSystemAdapter.snapshot()` loads the bytes of every file under the repo root into memory. That includes gitignored content such as `build/`, `devel/`, `.venv/`, rosbags and maps. The clean-tree check does not stop this, because ignored files are not "dirty". A catkin workspace with a 4 GB bag file makes setup allocate 4 GB or more, or fail with `MemoryError`, and `repository_inspection_failed` hides the cause. On rollback, `restore()` rewrites every file through `os.replace`. That changes the mtime of every source file, which forces full rebuilds. On Windows it also fails for read-only or locked files, so the rollback ends half-finished with `rollback_failed`. `GitRepositoryAdapter._tracked_hashes` (git.py:79) hashes every tracked file on each snapshot, which is slow but bounded.

**Fix:** Setup only writes `.git/doctor-ros/state.yaml` and `migration/migration-state.yaml`. Snapshot just those paths (existence plus bytes) and restore only them. Rely on the git reset from H1 for tracked content.

## L7. Stage commits include every dirty path, which bypasses ArtifactPolicy (low)

**Where:** `src/doctor_ros/services/staging.py:221-226`

**Scenario:** After the explicit artifacts are validated against `ArtifactPolicy`, all `dirty_paths()` are added unchecked, untracked files included. An untracked `.env`, core dump or editor swap file on the migration branch gets committed as part of `build: failure`. The code comment says this is intended for pending editor fixes, but it means the "single allow-list" is not enforced.

**Fix:** Commit only tracked modifications plus policy-allowed artifacts, or at least exclude untracked files that the policy does not allow. Report the excluded paths as diagnostics.

## L8. `--mount` values break on host paths that contain a comma (low)

**Where:** `src/doctor_ros/ports/containers.py:86`, `:102`

**Scenario:** Docker and Podman parse `--mount` values as CSV. A repository at `/home/u/ros,ws` produces `src=/home/u/ros,ws/src,...`. The mount is rejected, or `ws/src` is read as an option, and the build fails with `mount_setup_failed`.

**Fix:** CSV-quote the field, for example `"src=/home/u/ros,ws/src"` with embedded quotes doubled, or reject paths containing `,` or `"` with a clear diagnostic.
