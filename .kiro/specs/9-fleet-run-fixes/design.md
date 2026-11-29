# Example Fleet Run Fixes Bugfix Design

## Overview

A run of the Power on `example-fleets` (fleet in the `my_hospital_fleet` subfolder) exposed seven defects, A to G in `bugfix.md`. The largest is A: the code assumes the fleet folder is the Git top level. `mcp_server._repository_root` never checks for Git, state is written to `<fleet>/.git/doctor-ros/state.yaml` (creating a stray `.git` folder), and `GitRepositoryAdapter` mixes top-level-relative paths from `git status` with fleet-relative paths for `git add`. B to F are analysis defects (rospy argument binding, compose-started robots, binary PGM maps, `analysis.md` rows). E is a one-argument change in `GitRepositoryAdapter.checkout`. G is README text.

Fix approach, following the repo rules (one Python core; the MCP server and the CLI are thin wrappers over the same services; a single robot is a fleet of one):

- A new core piece, `GitLayout` plus a resolver, answers "where is the Git top level, what is the prefix, where is the real Git directory" once. The CLI and the MCP server both call it and map its result to their own output. No separate subfolder code path exists: a fleet at the top level is the same flow with an empty prefix.
- State moves behind a `StateStore` that lives under the real Git directory and is keyed by fleet folder. A top-level fleet keeps its current path and file content.
- `GitRepositoryAdapter` scopes status, add, commit and restore to the fleet folder and returns fleet-relative paths, so `StageCommitter`, `ArtifactPolicy` and every service keep working on fleet-relative paths unchanged.
- The confirmation is a new service outcome, `subfolder_confirmation_required`, produced by `SetupService.prepare` before any mutation. MCP accepts `confirm_subfolder: true`; the CLI accepts `--yes` or an interactive y/N.
- Analysis fixes are local to `services/analysis.py` plus three small new modules (rospy signatures, compose reader, map image reader).

This spec changes documents only. No code, no commit, no version bump, and the shipped `mcp.json` is untouched.

## Glossary

- **Bug_Condition (C)**: A fleet run that hits any of A to G (see `isBugCondition` below).
- **Property (P)**: The expected behavior for those runs, stated in the Correctness Properties section.
- **Preservation**: Behavior for runs outside C: top-level fleets, literal topics, single launches, text maps, git versions that accept `--end-of-options`, and the six tool surfaces.
- **Fleet folder**: The folder passed as `repository`. It is `GitRepositoryAdapter.root` and `FileSystemAdapter.root`; every artifact path in the services is relative to it.
- **Git top level**: Output of `git rev-parse --show-toplevel`, run from the fleet folder.
- **Prefix**: The fleet folder path relative to the Git top level (`git rev-parse --show-prefix`, without the trailing slash). Empty for a top-level fleet.
- **GitLayout**: New frozen dataclass in `src/doctor_ros/domain/layout.py`: `fleet_root`, `top_level`, `prefix`, `git_dir`, `common_dir`, `leftover_git_dir`, plus `is_subfolder`.
- **Leftover `.git` folder**: `<fleet>/.git` that is a directory holding only `doctor-ros/` and none of `HEAD`, `objects`, `refs` (written by doctor-ros 0.1.0). It is not a repo.
- **StateStore**: New port, `src/doctor_ros/ports/state_store.py`, that reads and writes the authoritative `state.yaml` at a path chosen from the `GitLayout`.
- **`subfolder_confirmation_required`**: New service outcome. It means "nothing changed; call again with `confirm_subfolder: true`".
- **F / F'**: Code before / after the fix.

## Bug Details

### Bug Condition

The bug manifests in seven independent places.

- A: the fleet folder is inside a Git repo but is not its top level, or it has a leftover `.git` folder. `mcp_server._repository_root` returns the folder without asking Git; `SetupService.STATE_PATH`, `StageContextLoader.STATE_PATH` and `MigrationService` all use the literal `.git/doctor-ros/state.yaml` relative to the fleet folder; `GitRepositoryAdapter._status` returns top-level-relative paths that `stage` then passes to `git add` run in the fleet folder.
- B: `AnalysisService._analyze_python` takes the first call argument through `_expr_name`, which returns the identifier for an `ast.Name`, so `topic` becomes a topic name. For QoS it reads position 2 for every QoS key and then `getattr(value, "value", None)`, which on an `ast.Attribute` or `ast.Subscript` is the child AST node, and `_scalar` turns it into `<ast.Name object at 0x...>`.
- C: `_category` has no entry for compose files, `_analyze_launch` only resolves `$(arg x)` from launch defaults and adds the raw text to `state.namespaces` when it cannot, and `_build_fleet` falls back to `robot_1`.
- D: `_read_and_parse` calls `filesystem.read_text` for category `map`, which includes `.pgm`.
- E: `GitRepositoryAdapter.checkout` passes `--end-of-options` to `git checkout`, which git 2.34 reads as a reference.
- F: `AnalysisService._markdown` writes one `| path | category |` row per inventory item and nothing for an empty fleet configuration list.
- G: the README has no local-checkout section.

**Formal Specification:**
```
FUNCTION isBugCondition(X)
  INPUT: X of type FleetRun (folder, git layout, sources, git version)
  OUTPUT: boolean

  RETURN (X.folder IN GitRepo AND X.folder != GitTopLevel(X.folder))          // A1 subfolder
      OR (X.folder HAS leftover .git folder holding only doctor-ros/
          AND no HEAD, objects, refs inside it)                                // A2 leftover
      OR (X.source HAS rospy call WITH non-literal name
          OR non-literal qos value
          OR positional argument beyond the rospy signature)                   // B
      OR (X.compose STARTS the same launch file in 2 or more services
          WITH name:=$ENV substitution)                                        // C
      OR (X.maps CONTAINS binary PGM)                                          // D
      OR (X.git IS older git such as 2.34 AND setup runs checkout)             // E
      OR (X.analysis.inventory HAS rows identical in path and category
          OR X.analysis HAS zero fleet config files)                           // F
      OR (docs ask how to test against a local checkout)                       // G
END FUNCTION
```

The A line of the bug condition in `bugfix.md` now includes the leftover case; this design uses the same split (A1, A2).

### Examples

- A1: `analyze` with `repository = <example-fleets>/my_hospital_fleet`, a repo whose top level is `<example-fleets>`. F via MCP writes `my_hospital_fleet/.git/doctor-ros/state.yaml`, then fails with `fatal: pathspec 'my_hospital_fleet/migration/analysis.json' did not match any files`. F' returns `subfolder_confirmation_required` and changes nothing; the second call with `confirm_subfolder: true` creates `ros2-jazzy`, writes state under `<example-fleets>/.git/doctor-ros/fleets/...` and commits only files under `my_hospital_fleet/`.
- A2: `my_hospital_fleet/.git/doctor-ros/state.yaml` exists from 0.1.0 and has no `HEAD`. F treats the folder as a repo and reads that state. F' ignores it, resolves the enclosing repo, and the confirmation message says `Leftover folder: <path>; you can delete it, Doctor ROS will not`.
- A, no repo: `repository = C:\temp\empty`. F: CLI returns `missing_repository`, MCP fails later in a git call. F': both return `missing_repository`.
- B: `rospy.Subscriber(topic, String, self.cb, (self.status, robot))`. F: endpoint named `topic` with QoS values like `<ast.Attribute object at 0x...>`. F': an `unresolved_field` diagnostic, no endpoint.
- C: three compose services running `roslaunch my_hospital_fleet robot.launch name:=$$ROBOT_NAME ...` with `ROBOT_NAME` set to `linen_bot`, `meal_bot`, `waste_bot`. F: one robot `robot_1`, namespace `$(arg name)`. F': three robots.
- D: `maps/hospital.pgm` (P5). F: `'utf-8' codec can't decode byte 0xfe`. F': width, height and max value from the header; resolution and origin from `hospital.yaml`.
- E: git 2.34, `git checkout --quiet --end-of-options ros2-jazzy --` fails with `fatal: only one reference expected, 2 given`. F': `git checkout --quiet ros2-jazzy --` succeeds.
- F: 100+ rows of `move_base_hospital.launch | parameter`. F': one row with a count and the parameter names.
- Edge (3.1): fleet at the top level of its repo. F and F' behave identically, with no prompt.

## Expected Behavior

### Preservation Requirements

**Unchanged Behaviors:**
- A fleet at the Git top level: setup, analyze, commit and report run exactly as before, with no confirmation, and the state file stays at `<repo>/.git/doctor-ros/state.yaml` with the same content (3.1, 3.2).
- A nested folder with real Git data (`HEAD`, `objects`, `refs`) is still a repo; it is its own top level (3.3).
- An existing branch that Doctor ROS did not create is never modified and still returns the existing branch conflict outcome (3.4).
- Literal topic, service and action names, literal QoS values and valid keyword arguments resolve as before (3.5).
- A launch file started once, or with a namespace fully resolved from launch arguments, gives the same robots, namespaces and topology (3.6).
- Text-readable map files and fleets with no map image are processed as before (3.8).
- Git versions that accept `--end-of-options` for checkout still check out the branch, and branch names are validated before use (3.9).
- One item per path and category stays one row; fleet configuration files are still listed; `analysis.json` stays complete (3.10).
- The CLI and MCP tools keep using the same services, the six tools exist, and `mcp.json` still pins `doctor-ros-mcp==0.1.0` (3.11).

**Scope:**
All inputs outside C are unaffected. That includes top-level fleets, single launches, string-literal rospy calls, text maps and every git version that accepted the old checkout.

## Hypothesized Root Cause

1. **Top level assumed (A)**: `mcp_server._repository_root` only checks `is_dir()`. `cli._repository_root` checks `(root / ".git").exists()`, which is true for a leftover folder and false for a legitimate subfolder, so it is wrong in both directions. State paths are string constants joined to the fleet folder.
   - `GitRepositoryAdapter._status` output is top-level-relative; `stage`, `unstage` and `_tracked_hashes` run with `cwd=fleet` and use fleet-relative pathspecs. `ls-files` already prints cwd-relative paths, so the hashes are consistent; the mismatch is in `_status`.
   - `commit` has no pathspec, so staged changes outside the fleet folder would be committed.
   - `restore` runs `git reset --hard HEAD` for the whole repo.
   - `BaselineService._observe` uses the worktree root as the workspace; the fleet is at `<worktree>/<prefix>`.
   - `BuildService._verify_output_policy` reads only `mount/.gitignore` and `<fleet>/.gitignore`; the real ignore file may be at the top level or any directory between.
2. **State keyed by nothing (A, 1.5)**: one `state.yaml` per repo would let two fleets share a branch. In F the MCP path avoided this only by accident (state in each subfolder's own `.git`).
3. **Name taken from the wrong node type (B)**: `_expr_name` accepts `ast.Name` and `ast.Attribute` so it can render type names, and it is reused for the endpoint name. QoS lookup uses a fixed index (2) for all four keys instead of the rospy signature, and `getattr(value, "value", None)` is not a literal test. The fourth positional `Subscriber` argument (`callback_args`) is the symptom in 1.8; the code reads index 2 (`callback`) for every key, so the signature table fixes both.
4. **Compose files unknown (C)**: nothing reads `docker-compose.yaml`, so a per-container launch cannot create robots. The raw `$(arg name)` leaks because an unresolved match is added unchanged.
5. **Text decoding of binary data (D)**: category `map` shares the text path with YAML maps.
6. **Option placement (E)**: git 2.34 (Ubuntu 22.04) does not support `--end-of-options` in `git checkout` (`git branch` accepts it).
7. **Presentation (F)**: `_inventory` stores no item name for launch `arg`, `param` and `remap` elements, and `_markdown` does not group.

## Correctness Properties

Property 1: Bug Condition - Fleet in a subfolder of a Git repo (A)

_For any_ fleet folder where isBugCondition holds through A1 or A2, the fixed system SHALL (a) return `subfolder_confirmation_required` with no change to branches, state, files or `.git` when the call is not confirmed, naming the Git top level, the prefix, the proposed migration branch and any leftover `.git` folder path; (b) after confirmation, store state under the real Git directory keyed by fleet folder and never create or read `<fleet>/.git`; (c) stage and commit only paths inside the fleet folder; (d) resolve status, add, commit, `ls-files` hashes, the verify baseline worktree (`<worktree>/<prefix>`), the build mount and `.gitignore`, report paths, and `fleet_config` and `deploy` outputs with the same results as for a fleet at the Git top level; (e) return the existing branch conflict outcome when the requested branch belongs to a different fleet folder, and refuse setup (same outcome, no change) when the active branch is another fleet's migration branch; (f) return `missing_repository`, identically in CLI and MCP, when no enclosing repo exists; and (g) never delete a leftover `.git` folder.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 2.10, 2.11**

Property 2: Bug Condition - Non-literal rospy names and QoS (B)

_For any_ rospy call whose name argument is not a literal string, the fixed analysis SHALL record an `unresolved_field` diagnostic and create no endpoint; _for any_ call, positional and keyword arguments SHALL be bound by the rospy signature of that call type; and _for any_ QoS value that is not a literal, the fixed analysis SHALL write `unresolved`, and no Python object repr SHALL appear in `analysis.json`, `fleet-interface.yaml` or any report.

**Validates: Requirements 2.12, 2.13, 2.14**

Property 3: Bug Condition - Robots started once per container (C)

_For any_ compose file that starts the same launch file in two or more services with a namespace argument set from the service environment, the fixed analysis SHALL report one robot per service with the resolved name, namespace, per-robot endpoints and per-robot topology, citing the compose file as source; and _for any_ launch substitution that stays unresolved, the namespace SHALL be reported as unresolved and the raw substitution text SHALL NEVER be written as a namespace; and _for any_ argument passed through `<include>`, the argument SHALL resolve from the including launch (and from the compose arguments when compose starts the including launch) per robot, or stay an unresolved diagnostic and never be written as a raw substitution.

**Validates: Requirements 2.15, 2.16, 2.17**

Property 4: Bug Condition - Binary PGM map (D)

_For any_ PGM map image (P5 or P2), the fixed analysis SHALL read it as bytes, record its dimensions and max value, take resolution and origin from the map YAML, and, for an unreadable or unsupported image, record a diagnostic and continue the analysis.

**Validates: Requirements 2.18**

Property 5: Bug Condition - git 2.34 checkout (E)

_For any_ valid migration branch name, the fixed `GitRepositoryAdapter.checkout` SHALL run `git checkout --quiet <name> --` without `--end-of-options`, and SHALL reject an invalid or option-like name before running git; `create_branch` SHALL keep `--end-of-options`.

**Validates: Requirements 2.19**

Property 6: Bug Condition - analysis.md readability (F)

_For any_ analysis result, the fixed `analysis.md` SHALL contain no two inventory rows with the same path, category and item list, and SHALL state that no fleet configuration files were found when the list is empty.

**Validates: Requirements 2.20, 2.21**

Property 7: Bug Condition - README local checkout (G)

_For any_ reader of the README, the fixed README SHALL explain how to run the Power against a local checkout without changing the shipped `mcp.json`, and SHALL document fleets in a subfolder, the confirmation, `--yes` and where state is stored.

**Validates: Requirements 2.9, 2.22**

Property 8: Preservation - Everything outside the bug condition

_For any_ input where the bug condition does NOT hold (top-level fleets, literal rospy calls, single launches, text maps, git versions that accept `--end-of-options`, one-row-per-item inventories), the fixed system SHALL produce the same result as the original system, preserving outcomes, payloads, state location and content, branch handling, the six tool surfaces and the `mcp.json` pin.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.8, 3.9, 3.10, 3.11**

## Fix Implementation

### Changes Required

#### A. Subfolder fleets

**New: `src/doctor_ros/domain/layout.py`**

`GitLayout` (frozen dataclass, listed in the Glossary) with `is_subfolder` (`prefix != ""`), `state_path` and `fleet_key`. `fleet_key` is `<slug>-<sha256(prefix)[:8]>`, where the slug is the prefix with `/` replaced by `__` and characters outside `[A-Za-z0-9._-]` replaced by `_`. `state_path` is:

- top-level fleet: `<common_dir>/doctor-ros/state.yaml` (same file as today for a normal repo);
- subfolder fleet: `<common_dir>/doctor-ros/fleets/<fleet_key>/state.yaml`.

`common_dir` is `git rev-parse --git-common-dir`, so linked worktrees share one state area and `.git` being a file (worktree) no longer breaks it. `GitLayout` also holds the pure helper `is_leftover_git_dir(path)`: a directory with `doctor-ros` inside and none of `HEAD`, `objects`, `refs`.

**New: `src/doctor_ros/ports/git_layout.py`**

`resolve_git_layout(fleet_root, runner=ProcessRunner()) -> GitLayout`, raising `RepositoryNotFound(path)` when git reports no repo. It runs one `git rev-parse --show-toplevel --show-prefix --git-dir --git-common-dir` from the fleet folder and resolves the results to absolute paths. A leftover `.git` is not a valid git directory, so git skips it and finds the enclosing repo on its own; if there is none, git fails and the result is `RepositoryNotFound` (2.10). `leftover_git_dir` is set from `is_leftover_git_dir(fleet_root / ".git")`. Doctor ROS never opens, lists or deletes it.

**New: `src/doctor_ros/services/repository.py`**

Shared by both wrappers (this is the one place that replaces the two diverging `_repository_root` functions):

- `resolve_repository(value) -> GitLayout`: expands and resolves the path, checks `is_dir()`, calls `resolve_git_layout`. Raises `RepositoryNotFound`.
- `missing_repository_diagnostic(path, stage) -> Diagnostic`: code `missing_repository`, message `repository root is not a Git repository: <path>` (the message `cli._repository_root` uses today). Both wrappers use it, so CLI and MCP are identical (2.7).
- `subfolder_confirmation(layout, proposed_branch) -> tuple[Diagnostic, dict]`: builds the diagnostic (code `subfolder_confirmation_required`) and the payload `{git_top_level, fleet_prefix, proposed_migration_branch, leftover_git_dir, confirm_argument: "confirm_subfolder"}`. The message states the three facts and, when `leftover_git_dir` is set, adds the leftover folder path and that it can be deleted by the user (2.11).

**Modified: `src/doctor_ros/ports/git.py` (`GitRepositoryAdapter`)**

- New `layout` property, resolved lazily and cached (`resolve_git_layout(self._root)`); the `GitRepository` protocol gets the same optional property. Test fakes without it are treated as top-level fleets through a helper `layout_of(git)` that falls back to a prefix-less layout, so the existing fakes in `tests/` keep working unchanged.
- `_status`: runs `git status --porcelain=v1 -z --untracked-files=all -- .` from the fleet folder, then strips `<prefix>/` from every path (including rename sources) and drops paths that are not under the prefix. With an empty prefix nothing changes. `dirty_paths`, `is_clean` and `snapshot` therefore speak fleet-relative paths and ignore files outside the fleet folder (2.4).
- `stage` / `unstage`: unchanged (cwd is the fleet folder, so fleet-relative pathspecs are correct; this is the actual fix for 1.2 once `_status` is consistent).
- `commit(message)`: for a subfolder fleet runs `git commit --no-edit -m <message> -- .` so only changes under the fleet folder are committed, even if the user has other staged changes. For a top-level fleet the argv is unchanged.
- `restore(snapshot)`: for a subfolder fleet replaces `reset --hard HEAD` with `git reset --quiet HEAD -- .` followed by `git checkout HEAD -- .`, so changes outside the fleet folder survive a setup rollback. Top-level argv unchanged.
- `add_worktree` / `remove_worktree`: unchanged. New helper `fleet_path_in(worktree) -> Path` returns `worktree / prefix`.
- `_tracked_hashes`: unchanged (`ls-files -z` is cwd-relative); covered by a test.
- `checkout`: see E.

**New: `src/doctor_ros/ports/state_store.py`**

`StateStore` protocol: `exists()`, `read_text()`, `write_text_atomic(text)`, `snapshot()` / `restore(snapshot)` (so setup rollback removes a state file it created), and `display_path`. Two implementations:

- `GitStateStore(layout)`: reads and writes `layout.state_path`, creating parent directories. It never touches `<fleet>/.git`.
- `FilesystemStateStore(filesystem)`: today's behavior (`.git/doctor-ros/state.yaml` through the `FileSystem` port). It is the default when no layout is available, which keeps fake-based tests as they are.

`state_store_for(git, filesystem)` picks one from `layout_of(git)`.

**Modified: `src/doctor_ros/domain/models.py`**

- `Outcome` and `ServiceResult.__post_init__` accept `subfolder_confirmation_required`. `SetupState.setup_outcome` keeps its three values.
- `SetupState` gets `fleet_prefix: str = ""` and `subfolder_confirmed: bool = False`. `to_dict` / `to_yaml` emit these two lines only when `fleet_prefix` is not empty, so a top-level state file is byte-identical to today's (3.1, 3.2). `from_dict` reads them with defaults, so old files load. `StageContextLoader` rejects a state whose `fleet_prefix` differs from the layout's prefix (guards a copied state file or a key collision).
- `SetupRequest` and `AnalysisRequest` get `confirm_subfolder: bool = False`.

**Modified: `src/doctor_ros/services/setup.py` (`SetupService.prepare`)**

Order inside `prepare` (new steps in bold):

1. branch validation, repository-root match (unchanged);
2. **if `layout.is_subfolder` and no state exists for this fleet key and not `request.confirm_subfolder`: return `SetupResult(outcome="subfolder_confirmation_required", migration_branch=None, committed=False, diagnostics=(…), data=payload)` and stop. Nothing has been written: only `git rev-parse` ran;**
3. snapshot, dirty check, existing-state handling (state read through `StateStore`);
4. **branch ownership check** (below);
5. branch creation, checkout, state write, commit (unchanged flow; state now written through `StateStore`, with `fleet_prefix` and `subfolder_confirmed=True`).

A fleet that already has state never reaches step 2, which gives 2.3: later stages and re-runs do not ask again; another subfolder has its own key and no state, so it asks once.

**Branch ownership per fleet folder (2.6).** `SetupService` gets a read-only `OwnershipIndex`: it reads `<common_dir>/doctor-ros/state.yaml` (legacy, prefix `""`) and `<common_dir>/doctor-ros/fleets/*/state.yaml`, tolerating unreadable files, and answers `owner_of(branch) -> fleet_prefix | None` for branches with `doctor_ros_created_branch: true`. The rules:

- The same fleet folder re-running finds its own state first (step 3) and never conflicts.
- If the selected migration branch (default `ros2-jazzy` or the requested name) is owned by another prefix, return the existing conflict outcome (`migration_branch_selection_required` for the default name, `alternative_branch_exists` for a requested name) with the message naming the owner prefix and `data["owner_fleet_prefix"]`. The agent then asks for another branch name, as in F0.
- If the currently active branch is a migration branch owned by another fleet, setup refuses: it returns `migration_branch_selection_required` too, changes nothing, and asks the user to check out the source branch first. This refusal is approved by the user and stays in the design. Without this, a second fleet would take the first fleet's migrated commit as its baseline.
- A branch that exists and is not owned by any state is handled as today (3.4).

The migration branch is repo-wide: `git checkout` switches the whole repo, so two fleets with two branches cannot both be checked out at once. The README states this.

**Modified: `src/doctor_ros/services/staging.py`, `migration.py`, `analysis.py`**

- `StageContextLoader(filesystem, state_store=None)`: reads through the store; `STATE_PATH` stays as the legacy constant used by `FilesystemStateStore`. `MigrationService` line using `StageContextLoader.STATE_PATH` calls `state_store.exists()`. Diagnostics that print `.git/doctor-ros/state.yaml` (`analysis.py`, `cli.dispatch`) print `state_store.display_path`.
- `AnalysisService._context` passes `request.confirm_subfolder` to `SetupRequest`. When setup returns `subfolder_confirmation_required`, `analyze` returns `AnalysisResult("subfolder_confirmation_required", diagnostics, None, False, data=…)` without touching the working tree or walking files.
- `StageCommitter` needs no logic change. It already works on fleet-relative paths; the adapter now makes those paths correct.

**Modified: `src/doctor_ros/services/baseline.py`**

`_observe` computes `fleet_dir = self.git.fleet_path_in(worktree)` (via `layout_of`) and uses it for `WorkspaceLayoutDetector(...)` and `BaselinePlan.worktree`. For a top-level fleet `fleet_dir == worktree`.

**Modified: `src/doctor_ros/services/build.py`**

`_verify_output_policy` reads `.gitignore` in every directory from the mount up to `layout.top_level` (de-duplicated, nearest first), not just the mount and the fleet root. `mount.relative_to(git.root)` stays: the build mount must remain inside the fleet folder.

**Report, `fleet_config`, `deploy`**

`ReportRefresher`, `FleetConfigService` and `DeployService` write through the fleet-rooted `FileSystemAdapter` and stage fleet-relative paths, so they need no code change once the adapter is fixed. Tests prove it (2.8). `fleet_config --config` paths must stay inside the fleet folder (existing `PathContainmentError` behavior); the README says so.

**Modified: `src/doctor_ros/mcp_server.py`**

- `_repository_root(arguments)` keeps its `-32602` errors for a missing or non-directory path and then calls `resolve_repository`. On `RepositoryNotFound` `dispatch_tool` returns a normal failure payload with `missing_repository_diagnostic` (same shape as the CLI error result), not a JSON-RPC error. The deploy `aws` branch is still handled before any Git access.
- The `analyze` schema gets `confirm_subfolder` (boolean, default false). `_validate_arguments` already rejects unknown arguments, so other tools do not accept it. `_optional_bool(args, "confirm_subfolder")` feeds `AnalysisRequest`.
- `_service_payload` accepts `subfolder_confirmation_required` as a valid outcome (`completed: false`). `MCPServer` already sets `isError` for any outcome other than `success`, so the agent sees a non-success result with a precise `outcome` string and `data` payload.
- `create_services` is unchanged; `_load_context` builds `StageContextLoader(FileSystemAdapter(root), state_store_for(...))`.

**Modified: `src/doctor_ros/cli.py`**

- `_repository_root(value)` calls `resolve_repository` and converts `RepositoryNotFound` to `CliError(code="missing_repository")` using the shared diagnostic text. The `(root / ".git").exists()` check goes away.
- `_add_common_options` adds `-y` / `--yes` (store_true, same suppress-default handling as the other common options, so it works before or after the subcommand).
- `dispatch(..., confirm_prompt=None)`: for `analyze`, it passes `confirm_subfolder=arguments.yes`. If the result outcome is `subfolder_confirmation_required`, then, when stdin is a TTY and output is not `--json`, it prints the three facts (and the leftover folder, if any) to stderr with a `[y/N]` prompt and re-runs `analyze` with `confirm_subfolder=True` on `y`. Otherwise it returns the result as is. `_service_payload` maps the new outcome to `completed: false` and exit code 1.
- `_write_result` prints `analyze: subfolder_confirmation_required` and the facts in text mode.

**Skill and README (2.9)**

- `skills/migrate-fleet/SKILL.md`, step "1. Analyze": when a tool returns `subfolder_confirmation_required`, tell the user the Git top level, the prefix and the branch, ask once, and call the same tool again with `confirm_subfolder: true`. If the payload names a leftover `.git` folder, tell the user it can be deleted and that Doctor ROS will not delete it.
- `README.md`: new "Fleets in a subfolder" part (confirmation, `--yes`, state at `<git dir>/doctor-ros/`, leftover `.git` folder note, one migration branch per fleet folder, one branch checked out per repo).

#### B. rospy argument binding

**New: `src/doctor_ros/services/rospy_calls.py`**

A table of rospy signatures and a binder:

| Call | Parameters in order | Name | QoS keys |
| --- | --- | --- | --- |
| `Publisher` | `name, data_class, subscriber_listener, tcp_nodelay, latch, headers, queue_size` | `name` | `latch`, `queue_size` |
| `Subscriber` | `name, data_class, callback, callback_args, queue_size, buff_size, tcp_nodelay` | `name` | `queue_size` |
| `Service` | `name, service_class, handler, buff_size, error_handler` | `name` | none |
| `SimpleActionClient` | `ns, ActionSpec` | `ns` | none |

`bind_call(kind, call) -> dict[str, ast.AST]` maps positional and keyword arguments to parameter names and ignores extras. `literal_string(node)` returns the value only for `ast.Constant` with `str`. `literal_scalar(node)` returns `_scalar(value)` only for `ast.Constant`, else the string `unresolved`.

**Modified: `services/analysis.py` (`_analyze_python`)**

- Name: `literal_string(bound["name"])`. If `None`, call `_record_unresolved(..., f"{kind} name", "name is not a string literal", line)` and create no endpoint (2.12). The type name still uses `_expr_name`.
- QoS: only the keys of that call type, each through `literal_scalar`. The `getattr(value, "value", None)` path is removed, so no AST repr can be written (2.14). Inventory `qos` rows and `InterfaceEndpoint.qos` carry `unresolved` for non-literals.
- `_endpoint_from_config` already stringifies values through `_scalar`; a defensive guard in `InterfaceEndpoint` serialization rejects any value whose text starts with `<` and contains ` object at 0x`, replacing it with `unresolved` (belt and braces for the "never any repr" rule).

#### C. Compose-started robots

**New: `src/doctor_ros/services/compose_robots.py`**

`ComposeRobotReader.read(data, path) -> tuple[ComposeLaunch, ...]` over the already parsed YAML (the existing `SafeYamlParser`, which resolves the `<<: *service-robot` merge keys used by `docker-compose.yaml`). For each service it:

1. joins `command` (string or list; folded scalars become one line) and turns `$$` into `$`;
2. finds `roslaunch <package> <file>` and every `key:=value` token (`shlex.split`, POSIX rules);
3. resolves `$VAR`, `${VAR}` and `${VAR:-default}` in values from the service `environment` (list of `KEY=VALUE` or mapping). A variable with no value, or an `env_file` source, stays unresolved;
4. returns `ComposeLaunch(service, launch_file, arguments, ros_master_uri)`.

**Modified: `services/analysis.py`**

- `_category`: names `docker-compose.y(a)ml`, `compose.y(a)ml` and `docker-compose.*.y(a)ml` get category `compose`; `_read_and_parse` parses them with `yaml_parser` and stores the launches in `_AnalysisState.compose_launches`.
- `_analyze_launch`: records, per launch file, which argument sets a group namespace (`<group ns="$(arg name)">`) and which scripts its `<node>` elements run (`type=`). An unresolved `$(arg …)` is no longer added to `state.namespaces`; it becomes an `_record_unresolved(..., "robot namespace", "launch argument <name> is not set")` entry (2.16).
- New post-pass `_apply_compose_robots(state)` before `_build_fleet`. When two or more compose services start the same launch file, each service with a resolved namespace argument becomes a robot: `robot_id` is the argument value (`linen_bot`), `namespace` is `/<value>`, and the compose file path is the first `source_locations` entry (2.15). Robot-scope source endpoints from scripts launched by that launch file are copied per robot. Source endpoints not launched per robot become fleet-scope endpoints, so no phantom `robot_1` remains. A service whose namespace argument is unresolved gets an unresolved record and no robot.
- Topology: if no fleet configuration file declared it, all robot services sharing one `ROS_MASTER_URI` give `shared_ros_master`, different values give `multiple_ros_masters`, anything else stays `unresolved`.
- One compose service, or a launch started once: the post-pass does nothing, which keeps today's output (3.6).

**Arguments passed through `<include>` (1.12, 2.17, 3.7)**

Changes are in `services/analysis.py` only; no new module.

- `_analyze_launch` records each `<include file="...">` with its `<arg name value>` children as an `IncludeEdge(including_file, included_file, arguments)`, where values keep their `$(arg x)` substitutions. The included launch is analyzed once as today, but a `$(arg robot_name)` with no default in the included file is no longer reported straight away as `launch argument robot_name is not set`. It is kept as a pending reference to `(included_file, robot_name)`.
- A new resolver pass, `_resolve_include_arguments(state)`, runs before `_apply_compose_robots`. For each pending reference it looks for an include edge that sets the argument and evaluates the edge value in the including launch (its own defaults, or the edge that includes it, recursively; a visited set stops include cycles).
- Per-robot resolution: when the including launch is started by compose, `_apply_compose_robots` passes each `ComposeLaunch.arguments` (`name:=linen_bot`, `meal_bot`, `waste_bot`) to the resolver, so `robot_name` in `move_base_hospital.launch` resolves to each robot's own name and the included file's endpoints and parameters are attached to that robot. Without a compose start, the value comes from the including launch's defaults.
- A reference that no edge, default or compose argument resolves keeps the `_record_unresolved(..., "launch argument", "launch argument <name> is not set")` entry and is never written into a namespace, name or topic as a raw `$(arg ...)` (2.16 still applies).
- A launch file that no other launch includes, and a single launch, skip the resolver and give today's output (3.7). The `incomplete` status of `analysis.json` stays tied to the remaining unresolved entries, so the real `my_hospital_fleet` copy no longer ends `incomplete` because of `robot_name`.

#### D. Binary maps

**New: `src/doctor_ros/services/map_images.py`**

`read_pgm_header(data: bytes) -> PgmInfo(width, height, max_value, magic)` for P5 and P2 (comments, whitespace-separated header tokens, no pixel decode). It raises `MapImageError` for anything else.

**Modified: `services/analysis.py` (`_read_and_parse`)**

For category `map`: image suffixes use `filesystem.read_bytes`. A `.pgm` goes through `read_pgm_header`; `.png`, `.jpg`, `.jpeg` and `.pbm` get a `map_image_unsupported` diagnostic with no decoding. A parse failure adds `map_image_unreadable` (diagnostic only, no unresolved record, no exception). A map `.yaml` is parsed as today; its `image`, `resolution` and `origin` are matched to the image by relative path and added to the inventory item as extra keys (`width`, `height`, `max_value`, `resolution`, `origin`). Fields are additive; the `analysis.json` schema version stays 1.

#### E. git 2.34

**Modified: `ports/git.py`**

`checkout(name)` first calls `validate_branch_name(name)` (rejects a leading `-` and other unsafe names), then runs `("checkout", "--quiet", name, "--")`. `create_branch` keeps `--end-of-options`. The existing test that expected `GitOperationError` for `adapter.checkout("-f")` in `tests/test_review_regressions.py` is updated to expect `InvalidBranchName` (a `ValueError`); `StageCommitter` and `SetupService` already catch broad exceptions around checkout.

#### F. analysis.md

**Modified: `services/analysis.py`**

- `_inventory(state, path, category, *, parser, line, name=None)`: `_analyze_launch` passes `name=element.attrib.get("name")` for `arg`, `param`, `rosparam` and `remap` items; the field is added to `analysis.json` items.
- `_markdown`: inventory table becomes `| Path | Category | Count | Items |`, grouped by `(path, category)`, `Count` the number of items, `Items` the sorted distinct names, truncated after 8 with `+N more`; items without a name give an empty cell. Rows are unique by construction (2.20).
- "Fleet configuration files": when the list is empty write `No fleet configuration files were found.` (2.21).

#### G. README

**Modified: `README.md`**

New section "Test the Power against a local checkout": `uvx --from <path to this repo> doctor-ros-mcp` as the MCP command in the user's own workspace `.kiro/settings/mcp.json`, and `uv run doctor-ros analyze ...` for the CLI. It says explicitly that the shipped `mcp.json` still pins `doctor-ros-mcp==0.1.0` and is not edited. The subfolder part is listed under A.

## Testing Strategy

### Validation Approach

Surface counterexamples on the unfixed code first, then check the fix and preservation. A and E use real Git repositories under `tmp_path` (existing `_git` helpers in `tests/`); E additionally uses a fake `ProcessRunner` that fails when `checkout` receives `--end-of-options`, which simulates 2.34 on any CI git. B, C, D and F need no Git beyond the normal analysis fixture. No test needs Docker.

### Exploratory Bug Condition Checking

**Goal**: Show the bug on F before the fix and confirm or refute the root causes above.

**Test Plan**: Add the regression tests below, run them on the current code, and record the failures. If a test passes on F, re-hypothesize before writing the fix.

**Test Cases**:
1. **A1 subfolder via MCP** (will fail on unfixed code): repo with `fleet/` holding a rospy script; `dispatch_tool("analyze", {"repository": ".../fleet"})`; expect `.git` created inside `fleet/` and `stage_failed` with the pathspec error.
2. **A1 subfolder via CLI** (will fail): CLI accepts neither the subfolder (no `.git` marker) nor `--yes`.
3. **A2 leftover** (will fail): `fleet/.git/doctor-ros/state.yaml` only; expect F to read it.
4. **B** (will fail): source with `rospy.Subscriber(topic, String, self.cb, (self.status, robot))`; expect an endpoint named `topic` and an `<ast.` string in `analysis.json`.
5. **C** (will fail): compose fixture with three services; expect one robot `robot_1` with `$(arg name)`.
6. **D** (will fail): a P5 `.pgm` containing byte `0xfe`; expect `unreadable_input` naming the UTF-8 error.
7. **E** (will fail): fake runner that rejects `--end-of-options` on checkout; expect setup failure.
8. **F** (will fail): launch with 3 `param` elements; expect 3 identical rows and an empty fleet configuration section.
9. **G** (will fail): README text check.

**Expected Counterexamples**:
- Stray `<fleet>/.git`, `stage_failed` pathspec error, `robot_1` with raw `$(arg name)`, UTF-8 decode error, `only one reference expected`, identical rows.
- Possible causes if a test does not fail as expected: git version differences in `status` output, the compose merge key not applied by the YAML loader, `ls-files` behavior inside a subfolder.

### Fix Checking

**Goal**: For all inputs where the bug condition holds, the fixed code gives the expected behavior.

**Pseudocode:**
```
FOR ALL X WHERE isBugCondition(X) DO
  result := run'(X)
  ASSERT no_crash(result)
     AND no_stray_git_dir(X.folder)
     AND no_ast_repr(result) AND no_raw_substitution_namespace(result)
     AND matches_expected(2.1 .. 2.22)
END FOR
```

### Preservation Checking

**Goal**: For all inputs where the bug condition does not hold, the fixed code gives the same result.

**Pseudocode:**
```
FOR ALL X WHERE NOT isBugCondition(X) DO
  ASSERT run(X) = run'(X)
END FOR
```

**Testing Approach**: Property-based testing (Hypothesis, already used in `tests/test_foundation_properties.py`) fits preservation because it covers many call shapes and layouts and catches edge cases a few examples miss.

**Test Plan**: Run the existing suite on F first (it must be green) and keep it green on F'. Then add the property tests below, written against F's observed behavior.

**Test Cases**:
1. **Top-level fleet** (3.1, 3.2): existing `test_setup.py`, `test_analysis.py`, `test_cli.py`, `test_mcp_server.py` and the e2e tests stay unchanged and green; add a check that the state file is at `.git/doctor-ros/state.yaml` and byte-identical.
2. **Real nested repo** (3.3): a folder with its own `git init` inside another repo resolves as its own top level and never asks.
3. **Existing branch** (3.4): `ros2-jazzy` created by the user returns the same conflict outcome and is not modified.
4. **Literal rospy calls** (3.5): generated calls with literal names and literal or keyword QoS give the same endpoints as F.
5. **Single launch** (3.6), **launch included by nobody** (3.7) and **text map** (3.8): `tests/fixtures/ros1_noetic` analysis output is unchanged apart from added keys.
6. **Branch validation** (3.9): invalid names are still rejected by CLI, MCP and `SetupService`.
7. **One-row inventories and config files** (3.10), and **surfaces** (3.11): six tools listed, `mcp.json` pin asserted.

### Unit Tests

Regression plan per bug:

- **A**: `tests/test_git_layout.py` (new): `resolve_git_layout` for a top-level repo, a subfolder, a linked worktree, a leftover `.git`, a leftover with no enclosing repo (`RepositoryNotFound`), and a nested real repo; `fleet_key` is stable and distinct for `a/b` and `a__b`. `tests/test_setup.py`: no confirmation for a top-level fleet; `subfolder_confirmation_required` changes nothing (branches, files, `git status`, no `.git` in the fleet); confirmed setup writes state under `<common_dir>/doctor-ros/fleets/<key>/`; a second subfolder asks once and a re-run does not ask; branch conflict naming the owner prefix; active branch owned by another fleet. `tests/test_state_store.py` (new): both stores, rollback of a created state file, `fleet_prefix` mismatch rejected, old state files load.
- **B**: `tests/test_python_rules.py` is for migration; analysis cases go in `tests/test_analysis.py`: variable name gives a diagnostic and no endpoint; `Subscriber(..., callback_args)` does not become QoS; `Publisher(..., latch=True, queue_size=10)` still records both; no `<ast.` or ` object at 0x` in `analysis.json`, `fleet-interface.yaml` or `analysis.md`.
- **C**: `tests/test_compose_robots.py` (new) with a compose fixture shaped like `my_hospital_fleet` (merge keys, `$$ROBOT_NAME`, list-form `environment`, a folded `command`): three robots, resolved namespaces, compose path cited, topology from `ROS_MASTER_URI`; a service with a missing variable gives an unresolved record and no robot; a single service keeps the old output; no namespace ever contains `$(`. Include arguments (fixture `robot.launch` including `move_base_hospital.launch` with `<arg name="robot_name" value="$(arg name)"/>`): `robot_name` resolves to `linen_bot`, `meal_bot` and `waste_bot` per robot; an argument set by no one stays an unresolved diagnostic and never appears as `$(arg ...)` in output; a launch included by nobody and a single launch give the old output; a copy of the real `my_hospital_fleet` does not end `incomplete` for `launch argument robot_name is not set`.
- **D**: `tests/test_map_images.py` (new): P5 and P2 headers with comments, truncated file, wrong magic, PNG; an analysis run with `hospital.pgm` and `hospital.yaml` records width, height, resolution and origin and does not become `incomplete` because of the image.
- **E**: `tests/test_review_regressions.py`: fake runner rejecting `--end-of-options` on checkout (argv asserted to be `checkout --quiet <name> --`), `create_branch` still uses it, `checkout("-f")` raises `InvalidBranchName`.
- **F**: `tests/test_analysis.py`: no two identical inventory rows in `analysis.md`; counts equal the number of items; "No fleet configuration files were found." when empty; a fleet with a config file still lists it.
- **G**: `tests/test_packaging.py` / `tests/test_power_package.py`: README contains the local-checkout section and the subfolder, `--yes` and state-location text; `mcp.json` still pins `doctor-ros-mcp==0.1.0`; `SKILL.md` mentions `confirm_subfolder`.

### Property-Based Tests

- Any prefix depth and name (generated path segments): `GitStateStore` paths are unique per prefix and never inside the fleet folder.
- Any set of dirty and staged files inside and outside the fleet folder: after a stage commit, the commit contains only paths under the prefix, and the outside changes are still dirty or staged exactly as before (2.4).
- Any rospy call generated from the signature table with random literal and non-literal arguments: endpoint iff the name is a string literal; no QoS value contains `<` ... `object at`.
- Any compose file generated from a set of services and environments: robot count equals the number of services with a resolvable namespace argument when at least two start the same launch file.
- Any PGM header (P2 or P5, random dimensions, optional comments): parse round trip.
- Any inventory list: markdown rows are unique and counts sum to the list length.

### Integration Tests

- **Subfolder end to end** (`tests/test_subfolder_fleet.py`, new, real git): `analyze` (confirmation) then `analyze` with `confirm_subfolder` / CLI `--yes`, then `migrate`, `build` (fake runtime), `verify` (including the baseline worktree at `<worktree>/<prefix>`), `fleet-config` and `deploy`. Assert: no `<fleet>/.git`; every commit touches only paths under the prefix; a dirty file outside the fleet is untouched; `migration/report.html` is inside the fleet folder; `.gitignore` at the top level satisfies `gitignored_paths`; CLI and MCP produce the same outcome and diagnostics for `missing_repository` and `subfolder_confirmation_required`.
- **Two fleets, one repo**: fleet 1 on `ros2-jazzy`; fleet 2 gets the conflict outcome naming fleet 1, then succeeds with another branch name and its own state.
- **Leftover `.git`**: the confirmation text names the folder; the folder and its content are byte-identical after the whole run (never deleted, never read as state).
- **CLI prompt**: a fake TTY answering `y` and `n`; non-interactive without `--yes` returns the outcome with exit code 1 and no changes.
- **Example fleet fixture** (`tests/fixtures/example_fleet/`, a minimal copy of the `my_hospital_fleet` shape: `docker-compose.yaml`, `robot.launch`, `fleet_monitor.py`, `maps/hospital.pgm` and `.yaml`): the analysis of the whole folder gives three robots, no unresolved `topic` endpoint, a parsed map and a readable `analysis.md`.
