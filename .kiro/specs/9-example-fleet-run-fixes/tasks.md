# Implementation Plan

## Overview

This plan fixes the seven defects (A to G) found by running the Power on `example-fleets`. It follows the bug condition workflow: exploration tests first (they fail on unfixed code), preservation tests next (they pass on unfixed code), then the fix as sub-tasks 4.1 to 4.8 (plus 4.5a for include arguments), then re-runs of the same tests and a checkpoint. Each of A to G has a regression test written before its fix. There are 16 tasks in total, counting sub-tasks, each sized at 1-2 h.

## Tasks

- [x] 1. Write bug condition exploration test for A (fleet in a subfolder)
  - **Property 1: Bug Condition** - Fleet in a subfolder of a Git repo (A1, A2)
  - **CRITICAL**: This test MUST FAIL on unfixed code. Failure confirms the bug exists. Do NOT fix the test or the code when it fails.
  - **GOAL**: Surface counterexamples for A and write the regression tests that will validate the fix
  - **Scoped PBT Approach**: Scope the property to concrete failing layouts: a repo with a `fleet/` subfolder, and a repo whose `fleet/.git/` holds only `doctor-ros/`
  - Use real Git repos under `tmp_path` and the existing `_git` helpers. Add `tests/test_git_layout.py` and `tests/test_subfolder_fleet.py`, and the A cases in `tests/test_setup.py`
  - Encode expectedBehavior for isBugCondition A1/A2 from the design: unconfirmed call returns `subfolder_confirmation_required` with no change and no `<fleet>/.git`; confirmed call stages and commits only paths under the prefix; state lives under the real Git directory keyed by the fleet folder; `missing_repository` is identical in CLI and MCP; a leftover `.git` is never read or deleted and is named in the message; a branch owned by another fleet gives the conflict outcome, and setup refuses when the active branch is another fleet's migration branch
  - Run on UNFIXED code. **EXPECTED OUTCOME**: tests FAIL (stray `fleet/.git`, `stage_failed` pathspec error, leftover state read)
  - Document the counterexamples found
  - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.10, 2.11_

- [x] 2. Write bug condition exploration tests for B, C, D, E, F and G
  - **Property 1: Bug Condition** - Analysis, git 2.34 checkout, analysis.md and README defects (B to G)
  - **CRITICAL**: These tests MUST FAIL on unfixed code. Do NOT fix the tests or the code when they fail.
  - **GOAL**: One regression test per bug, written before the fix
  - B in `tests/test_analysis.py`: `rospy.Subscriber(topic, String, self.cb, (self.status, robot))` gives an unresolved diagnostic and no endpoint; the fourth argument is not QoS; no `<ast.` or ` object at 0x` in `analysis.json`, `fleet-interface.yaml` or `analysis.md`
  - C in new `tests/test_compose_robots.py`: a compose fixture shaped like `my_hospital_fleet` with `ROBOT_NAME=linen_bot|meal_bot|waste_bot` gives three robots, and no namespace contains `$(`
  - D in new `tests/test_map_images.py`: a P5 `.pgm` containing byte `0xfe` is analyzed without a UTF-8 error and records width, height and max value
  - E in `tests/test_review_regressions.py`: a fake `ProcessRunner` that rejects `--end-of-options` on checkout; argv must be `checkout --quiet <name> --`
  - F in `tests/test_analysis.py`: no two identical inventory rows in `analysis.md`; "No fleet configuration files were found." when the list is empty
  - G in `tests/test_packaging.py`: README has the local-checkout section and the subfolder, `--yes` and state-location text; `SKILL.md` mentions `confirm_subfolder`
  - Run on UNFIXED code. **EXPECTED OUTCOME**: tests FAIL (this proves the bugs exist)
  - Document the counterexamples found (`topic` endpoint, `robot_1` with `$(arg name)`, UTF-8 decode error, `only one reference expected`, repeated rows)
  - _Requirements: 1.7, 1.8, 1.9, 1.10, 1.11, 1.13, 1.14, 1.15, 1.16, 1.17, 2.9, 2.12, 2.13, 2.14, 2.15, 2.16, 2.18, 2.19, 2.20, 2.21, 2.22_

- [x] 3. Write preservation property tests (BEFORE implementing the fix)
  - **Property 2: Preservation** - Everything outside the bug condition
  - **IMPORTANT**: Follow observation-first methodology. Run the UNFIXED code on inputs where isBugCondition is false and record the real outputs first.
  - Observe and test with Hypothesis (already used in `tests/test_foundation_properties.py`): top-level fleet setup, analyze, commit and report give the same outcomes and payloads, with the state file at `.git/doctor-ros/state.yaml` and byte-identical content (3.1, 3.2)
  - A nested folder with its own real `git init` is its own top level and never asks (3.3); a user-created `ros2-jazzy` returns the same conflict outcome and is not modified (3.4)
  - Generated rospy calls with literal names and literal or keyword QoS give the same endpoints (3.5); `tests/fixtures/ros1_noetic` analysis output is unchanged apart from added keys, covering a single launch and a text map (3.6, 3.8)
  - Invalid branch names are still rejected by CLI, MCP and `SetupService` (3.9); one-item inventories and fleet configuration files are still listed, and `analysis.json` stays complete (3.10)
  - The six tools are listed and `mcp.json` pins `doctor-ros-mcp==0.1.0` (3.11)
  - Run the new tests and the existing suite on UNFIXED code. **EXPECTED OUTCOME**: all PASS (this confirms the baseline to preserve)
  - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.8, 3.9, 3.10, 3.11_

- [x] 4. Fix the example fleet run defects (A to G)

  - [x] 4.1 A: add the Git layout, resolver and state store
    - Add `domain/layout.py` (`GitLayout`, `fleet_key`, `state_path`, `is_leftover_git_dir`), `ports/git_layout.py` (`resolve_git_layout`, `RepositoryNotFound`) and `ports/state_store.py` (`GitStateStore`, `FilesystemStateStore`, `state_store_for`)
    - Add `services/repository.py` (`resolve_repository`, `missing_repository_diagnostic`, `subfolder_confirmation`)
    - In `domain/models.py` add the `subfolder_confirmation_required` outcome, `SetupState.fleet_prefix` and `subfolder_confirmed` (emitted only for a subfolder, so top-level state stays byte-identical), and `confirm_subfolder` on `SetupRequest` and `AnalysisRequest`
    - _Bug_Condition: isBugCondition(X) where A1 or A2 holds (design, Bug Condition)_
    - _Expected_Behavior: expectedBehavior(result) for A, design Property 1 (b), (f), (g)_
    - _Preservation: top-level state path and content unchanged (3.1, 3.2); nested real repo is its own top level (3.3)_
    - _Requirements: 2.3, 2.5, 2.7, 2.10, 2.11, 3.1, 3.2, 3.3_

  - [x] 4.2 A: scope the Git adapter and SetupService to the fleet folder
    - In `ports/git.py`: `layout` property and `layout_of` fallback, `_status` scoped to `-- .` with prefix stripping, `commit` and `restore` scoped to the fleet folder for subfolder fleets, `fleet_path_in(worktree)`; top-level argv unchanged
    - In `services/setup.py`: confirmation step before any mutation, state through `StateStore`, `OwnershipIndex`, the branch conflict outcome naming `owner_fleet_prefix`, and refusal when the active branch is another fleet's migration branch (approved by the user)
    - _Bug_Condition: isBugCondition(X) where A1 or A2 holds_
    - _Expected_Behavior: design Property 1 (a), (c), (e)_
    - _Preservation: existing user branch conflict (3.4); top-level flow unchanged (3.1)_
    - _Requirements: 2.1, 2.3, 2.4, 2.6, 3.1, 3.4_

  - [x] 4.3 A: update services, MCP server and CLI
    - `staging.py`, `migration.py`, `analysis.py`: read state through the store, pass `confirm_subfolder`, return the confirmation outcome without touching the tree; print `state_store.display_path`
    - `baseline.py`: workspace at `<worktree>/<prefix>`; `build.py`: read `.gitignore` from the mount up to the top level
    - `mcp_server.py`: use `resolve_repository`, add `confirm_subfolder` to the `analyze` schema, map the new outcome to a non-success payload and `missing_repository` to a normal failure payload
    - `cli.py`: use `resolve_repository`, add `-y` / `--yes`, y/N prompt on a TTY, same outcome and exit code 1 when non-interactive
    - _Bug_Condition: isBugCondition(X) where A1 or A2 holds_
    - _Expected_Behavior: design Property 1 (a), (d), (f)_
    - _Preservation: the six tools and shared services (3.11)_
    - _Requirements: 2.2, 2.7, 2.8, 3.11_

  - [x] 4.4 B: bind rospy arguments by signature
    - Add `services/rospy_calls.py` (signature table, `bind_call`, `literal_string`, `literal_scalar`)
    - In `_analyze_python`: no endpoint and an `unresolved_field` diagnostic for a non-literal name; QoS read only from that call type's keys; non-literals become `unresolved`; add the serialization guard against object reprs
    - _Bug_Condition: isBugCondition(X) where X.source has a rospy call with a non-literal name or QoS, or a positional argument beyond the signature (B)_
    - _Expected_Behavior: design Property 2_
    - _Preservation: literal names and QoS resolve as before (3.5)_
    - _Requirements: 2.12, 2.13, 2.14, 3.5_

  - [x] 4.5 C: report robots started once per compose service
    - Add `services/compose_robots.py` (`ComposeRobotReader`); add category `compose` in `_category`; stop writing unresolved `$(arg ...)` as a namespace; add the `_apply_compose_robots` post-pass and topology from `ROS_MASTER_URI`
    - _Bug_Condition: isBugCondition(X) where X.compose starts the same launch file in 2 or more services with a name:=$ENV substitution (C)_
    - _Expected_Behavior: design Property 3_
    - _Preservation: a single launch or a fully resolved namespace gives the same robots (3.6)_
    - _Requirements: 2.15, 2.16, 3.6_

  - [x] 4.5a C: resolve arguments passed through `<include>`
    - Write the regression test FIRST and run it on the current code to see it fail: in `tests/test_compose_robots.py`, add a fixture with `robot.launch` including `move_base_hospital.launch` with `<arg name="robot_name" value="$(arg name)"/>`, and compose services passing `name:=$ROBOT_NAME` for `linen_bot`, `meal_bot` and `waste_bot`. Assert `robot_name` resolves per robot, an argument nobody sets stays an unresolved diagnostic and never appears as `$(arg ...)` in any output, and a launch included by nobody and a single launch give the old output
    - Add a check on a copy of the real `my_hospital_fleet` (from `example-fleets`): the analysis no longer reports `launch argument robot_name is not set` and no longer ends `incomplete` for that reason
    - Then fix `services/analysis.py`: record `<include>` edges with their `<arg>` values in `_analyze_launch`, keep a missing included argument as a pending reference, add `_resolve_include_arguments` (recursive through the including launch, cycle-safe), and pass the compose arguments per robot from `_apply_compose_robots`
    - _Bug_Condition: isBugCondition(X) where X.launch includes a launch file with an argument set from the including launch (C)_
    - _Expected_Behavior: design Property 3 (include arguments)_
    - _Preservation: launch files included by nobody and single launches behave as before (3.7)_
    - _Requirements: 1.12, 2.17, 3.7_
  - [x] 4.6 D and E: read binary PGM maps and fix git 2.34 checkout
    - D: add `services/map_images.py` (`read_pgm_header`); read map images as bytes in `_read_and_parse`; take resolution and origin from the map YAML; unsupported or unreadable images give a diagnostic and do not abort analysis
    - E: in `GitRepositoryAdapter.checkout` call `validate_branch_name` and run `checkout --quiet <name> --`; `create_branch` keeps `--end-of-options`
    - Update the `checkout("-f")` expectation in `tests/test_review_regressions.py` from `GitOperationError` to `InvalidBranchName`
    - _Bug_Condition: isBugCondition(X) where X.maps contains a binary PGM (D), or X.git is older git such as 2.34 and setup runs checkout (E)_
    - _Expected_Behavior: design Property 4 and Property 5_
    - _Preservation: text maps and maps without images (3.8); branch names still validated (3.9)_
    - _Requirements: 2.18, 2.19, 3.8, 3.9_

  - [x] 4.7 F: make analysis.md rows distinguishable
    - Pass `name=` for launch `arg`, `param`, `rosparam` and `remap` items in `_inventory`; group the table by path and category with Count and Items (truncate after 8 with `+N more`); write "No fleet configuration files were found." when the list is empty; keep `analysis.json` complete and the schema version at 1
    - _Bug_Condition: isBugCondition(X) where the inventory has identical rows or there are zero fleet configuration files (F)_
    - _Expected_Behavior: design Property 6_
    - _Preservation: one-item rows and fleet configuration files still listed (3.10)_
    - _Requirements: 2.20, 2.21, 3.10_

  - [x] 4.8 G: update README and skills/migrate-fleet/SKILL.md
    - README: add "Test the Power against a local checkout" (`uvx --from <local doctor-ros path> doctor-ros-mcp` in the user's own workspace settings, and `uv run doctor-ros analyze ...`), and "Fleets in a subfolder" (confirmation, `--yes`, state under `<git dir>/doctor-ros/`, leftover `.git` note, one migration branch per fleet folder, one branch checked out per repo, `fleet_config --config` paths stay inside the fleet folder)
    - `skills/migrate-fleet/SKILL.md`: when a tool returns `subfolder_confirmation_required`, ask the user once and call again with `confirm_subfolder: true`; mention a leftover `.git` folder as user-deletable
    - Do not change `mcp.json` and do not bump the version
    - _Bug_Condition: isBugCondition(X) where the docs ask how to test against a local checkout (G), and A docs_
    - _Expected_Behavior: design Property 7_
    - _Preservation: `mcp.json` pin unchanged (3.11)_
    - _Requirements: 2.9, 2.22, 3.11_

  - [x] 4.9 Verify bug condition exploration tests now pass
    - **Property 1: Expected Behavior** - Example fleet run defects (A to G)
    - **IMPORTANT**: Re-run the SAME tests from tasks 1 and 2. Do NOT write new tests.
    - **EXPECTED OUTCOME**: all PASS (confirms the bugs are fixed)
    - _Requirements: 2.1 to 2.22_

  - [x] 4.10 Verify preservation tests still pass
    - **Property 2: Preservation** - Everything outside the bug condition
    - **IMPORTANT**: Re-run the SAME tests from task 3. Do NOT write new tests.
    - **EXPECTED OUTCOME**: all PASS (confirms no regressions)
    - _Requirements: 3.1 to 3.11_

- [x] 5. Checkpoint - Ensure all tests pass
  - Run the full non-container test suite and confirm it is green
  - Confirm `git diff` shows no change to `mcp.json` and no version bump (`pyproject.toml`, `__version__`, `plugin` manifests)
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Run no task until the user says "start". Then run one task at a time and stop after each (`.kiro/steering/requirement-spec-preparation.md`, rule 7).
- Do not bump the version, do not change the shipped `mcp.json` (it keeps pinning `doctor-ros-mcp==0.1.0`), and do not commit unless the user asks.
- The full non-container test suite stays green after every fix task; no test needs Docker.
- This spec changes documents only until the user says "start".

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1"] },
    { "id": 1, "tasks": ["2"] },
    { "id": 2, "tasks": ["3"] },
    { "id": 3, "tasks": ["4.1"] },
    { "id": 4, "tasks": ["4.2"] },
    { "id": 5, "tasks": ["4.3"] },
    { "id": 6, "tasks": ["4.4"] },
    { "id": 7, "tasks": ["4.5"] },
    { "id": 8, "tasks": ["4.5a"] },
    { "id": 9, "tasks": ["4.6"] },
    { "id": 10, "tasks": ["4.7"] },
    { "id": 11, "tasks": ["4.8"] },
    { "id": 12, "tasks": ["4.9"] },
    { "id": 13, "tasks": ["4.10"] },
    { "id": 14, "tasks": ["5"] }
  ]
}
```
