# Implementation Plan: Local Dashboard

## Overview

`doctor-ros start` serves a local, read-mostly dashboard from a new `doctor_ros.dashboard` package, using only the standard library plus the existing Git/process ports. Phase 1 (tasks 1 to 10) is built now and covers Requirements 1 to 10. Phase 2 (tasks 11 to 15) covers Requirements 11 to 14, is listed for later and is not built now.

Conventions for every Phase 1 task:

- The branch `local-dashboard` already exists. Do not create it again. Work on it.
- Commit once per logical step (each top-level task, or each sub-task that is a separate step). Use short lowercase messages with no trailers, for example `add start command and server skeleton`.
- Do not bump the version, do not add an MCP tool, do not add a runtime dependency. If one seems needed, stop and ask the user first.
- Put scratch files (temporary compose fixtures, logs, build output checks) in `%TEMP%`, never in the repository.
- Tests use test doubles for Docker Compose and the browser. No Docker, internet or browser is needed.
- Sub-tasks marked `*` are optional property-based tests. They are not run in Phase 1.

## Tasks

- [x] 1. Start command and server skeleton
  - [x] 1.1 Add the `start` subcommand and `run_dashboard`
    - Add `start` to the parser in `cli.py` as a sibling of the six commands. Leave `COMMANDS` unchanged and add `DASHBOARD_COMMAND = "start"`. Branch to `run_dashboard` in `main()` before `dispatch()`.
    - Create `dashboard/__init__.py` and `dashboard/cli_entry.py`: `--port` validation (1 to 65535, default 8765), Start_Folder check, bind 127.0.0.1, print the address, injectable `browser_opener`, browser-failure message, Ctrl+C shutdown with exit 0, port-in-use error.
    - Commit: `add start command`
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 1.10, 3.9_

  - [x] 1.2 Add the server, router and package-data asset reader
    - Create `dashboard/server.py` (`ThreadingHTTPServer` bound to 127.0.0.1, `allow_reuse_address = False`, 500 without detail, fixed `Server` header), `dashboard/router.py` (Host check, Origin check on state-changing methods, route table, 404, 405, Phase 1 405 for every state-changing method) and `dashboard/web_assets.py` (`importlib.resources` read, 404 for a missing asset).
    - Commit: `add dashboard server and router`
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 6.4, 6.8_

  - [x] 1.3 Write unit tests for the command and router
    - New test files for: `start` is listed and `COMMANDS`, the MCP tool list and `__version__` are unchanged; default and custom port; invalid port; port in use; browser failure; Ctrl+C release; Host and Origin rejection; 404 and 405 with no external command run.
    - Commit: `test start command and router`
    - _Requirements: 1.1, 1.2, 1.5, 1.6, 1.7, 1.8, 1.9, 1.10, 2.2, 2.3, 2.5, 2.7, 2.8_

  - [ ]* 1.4 Write property tests for port validation and request gating
    - **Property 1: Invalid `--port` values are always rejected before any socket opens**
    - **Property 2: Host/Origin gating is a pure function of the request**
    - **Property 3: Only known routes and methods can act, and never on an unknown fleet**
    - **Validates: Requirements 1.7, 2.2, 2.3, 2.4, 2.5, 2.7**

- [x] 2. Fleet scanner
  - [x] 2.1 Implement `FleetScanner`
    - Create `dashboard/scanner.py`: depth-2 walk with `os.scandir`, skip list, Compose_File plus ROS_Package rule, Migration_State rule (`RepositoryNotFound` means no state), no nested duplicates, `fleet_id` as a 12-character SHA-256 prefix of the resolved path, unreadable folders skipped, `FleetScanError` for an unreadable Start_Folder.
    - Commit: `add fleet scanner`
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.8, 3.9, 3.10_

  - [x] 2.2 Write unit tests for the scanner
    - Use `tmp_path` trees: depth limit, skip list, state-only fleet, unreadable folder, nested fleets, stable ids, rescan sees an added or removed folder.
    - Commit: `test fleet scanner`
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.8, 3.10_

  - [ ]* 2.3 Write property tests for discovery and ids
    - **Property 4: Fleet discovery depends only on compose+package presence or recorded state, respecting the skip list**
    - **Property 5: Fleet ids are unique and stable**
    - **Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.10**

- [x] 3. ROS label
  - [x] 3.1 Implement `derive_ros_label` and `commit_subjects`
    - Add read-only `commit_subjects(branch)` to `GitRepositoryAdapter` (uses `git log <branch> --format=%s`). Create `dashboard/ros_label.py` returning `ROS 2` only for a Migrated_Fleet, with the `state unreadable` and `history unreadable` notes.
    - Commit: `add ros label derivation`
    - _Requirements: 4.5, 4.6, 4.7_

  - [x] 3.2 Write unit tests for the ROS label
    - Real temp Git repo: no state, readable state without success commit, with `migrate: success`, missing branch, corrupt state, unreadable history. Assert the checked-out branch, `git status --porcelain` and index do not change.
    - Commit: `test ros label`
    - _Requirements: 4.5, 4.6, 4.7_

  - [ ]* 3.3 Write property test for the ROS label
    - **Property 8: ROS_Label reflects Migrated_Fleet status without mutating the repository**
    - **Validates: Requirements 4.5, 8.2, 10.7**

- [x] 4. Live status
  - [x] 4.1 Implement `LiveStatusGateway`
    - Create `dashboard/live_status.py`: fixed `docker compose -f <file> ps --format json` template through `ProcessRunner` with a 10 second timeout, Robot_Services from `ComposeRobotReader`, pure classifier, `query_many` with `ThreadPoolExecutor`, injectable `ComposePsRunner`, no process for a fleet without a Compose_File.
    - Commit: `add live status gateway`
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9_

  - [x] 4.2 Write unit tests for live status
    - Fakes for canned JSON, `FileNotFoundError`, a slow runner, no Robot_Service, no Compose_File. Assert one query per fleet with a Compose_File and none otherwise. Assert parallel completion within 12 seconds using a controllable delay.
    - Commit: `test live status`
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9_

  - [ ]* 4.3 Write property test for the classifier
    - **Property 9: Live status and running count are a pure function of service totals**
    - **Validates: Requirements 5.2, 5.3, 5.4, 5.5**

- [x] 5. Read-only Git file reader
  - [x] 5.1 Implement `GitReadOnlyReader`
    - Create `dashboard/git_read.py`: `git cat-file -s` size check (5 MiB), `git show <branch>:<path>`, `git rev-parse --short=7`, 10 second timeout, statuses `ok`, `not_found`, `too_large`, `timed_out`, `branch_unreadable`. Validate the branch name with `validate_branch_name`.
    - Commit: `add read-only git file reader`
    - _Requirements: 8.1, 8.2, 8.4, 8.5, 8.6, 8.7, 8.9, 8.10_

  - [x] 5.2 Write unit tests for the Git reader
    - Real temp Git repo: content read from the tip of another branch, short hash, missing file, missing branch, a size just over and just under 5 MiB, a timeout double. Assert the branch, status output and index are identical before and after. Assert no Git call when there is no Migration_State.
    - Commit: `test git file reader`
    - _Requirements: 8.1, 8.2, 8.4, 8.5, 8.6, 8.7, 8.9, 8.10, 10.7_

  - [ ]* 5.3 Write property tests for the Git reader
    - **Property 12: Reading the report/chart from a branch tip is a content round trip that never mutates the repository**
    - **Property 14: The 5 MiB size gate on report/chart files is exact**
    - **Validates: Requirements 8.1, 8.2, 8.4, 8.9, 10.7**

- [x] 6. Credits store
  - [x] 6.1 Implement `CreditsStore`
    - Create `dashboard/credits.py`: file under `<git common dir>/doctor-ros/<fleet key>/credits.yaml` (same scheme as `GitLayout.state_path`), PyYAML already in the project, commented empty template, per-entry validation, 1-based invalid positions, unknown keys dropped, total formatted as `N.NN credits`, newest-first ordering with stable ties, atomic write, whole-file parse error, unwritable-location error. No token counts or model names anywhere.
    - Commit: `add credits store`
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 9.8, 9.9, 9.10, 9.11_

  - [x] 6.2 Write unit tests for credits
    - Template creation, boundary values (0, 999999.99, 3 decimals, bad dates such as 2024-02-30, 100 and 101 character stage), invalid entry positions, unknown key ignored, unparsable file left unchanged, unwritable location, write then read round trip on a fixed example, `git status --porcelain` unchanged.
    - Commit: `test credits store`
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 9.8, 9.9, 9.10, 9.11_

  - [ ]* 6.3 Write property tests for credits
    - **Property 15: Credit entry validity is exactly the four-field rule, and unknown fields never surface**
    - **Property 16: Totals and ordering are correct under mixed valid/invalid entries**
    - **Property 17: Credits round trip, and the credits file never dirties the fleet's working tree**
    - **Validates: Requirements 9.1, 9.2, 9.3, 9.4, 9.6, 9.9, 9.10, 9.11**

- [x] 7. Pages, static assets and packaging
  - [x] 7.1 Build the view model, page renderers and web assets
    - Create `dashboard/pages/` (`dashboard_page.py`, `fleet_page.py`, `not_found.py`) and a single `build_fleet_view_model` used by both pages. Create `doctor_ros/web/` (`app.css`, `dashboard.html`, `fleet.html`, `icons.js`) with `{{slot}}` placeholders and `html.escape` on every dynamic value.
    - Use the Palette from `doctor_ros.chart.style`, the packaged logo from `read_logo_svg` with the `Doctor ROS` text fallback, no external `href`, `src`, `action` or `url()`, and text contrast of at least 4.5:1.
    - Fleet page: report and chart each in `<iframe sandbox="" srcdoc="...">` with branch name and short hash, and the status texts `Not generated yet`, `No migration yet`, `File too large to show`, `Git read timed out`. Credits section with the total and entries. Reserved Open-RMF section with `Live Open-RMF map, goals and robot edits are coming next.` and, for ROS 1 fleets, `Migrate this fleet to ROS 2 Jazzy first.`. Empty list text `No fleets found in <Start_Folder>`.
    - Commit: `add dashboard pages and web assets`
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.8, 6.1, 6.2, 6.3, 6.5, 6.6, 7.1, 7.2, 7.3, 7.4, 7.6, 7.7, 8.3, 8.4, 8.5, 8.6, 8.7, 8.9, 8.10, 9.3, 9.4_

  - [x] 7.2 Wire pages, scanner, live status, Git reader and credits into the router
    - Update `router.py` and `cli_entry.py` to rescan per request, run `query_many` for the dashboard page, serve `/`, `/fleet/<id>` and `/web/<asset>`, send `Content-Security-Policy: sandbox` and `text/html; charset=utf-8`, and create a missing Credits_File on the fleet page request. Link back to `/`.
    - Commit: `wire dashboard routes`
    - _Requirements: 2.8, 3.6, 4.1, 4.9, 5.9, 7.5, 7.8, 8.8, 9.5_

  - [x] 7.3 Add package-data and force-include entries in `pyproject.toml`
    - Add the `doctor_ros/web/*` files and the logo to the wheel and sdist configuration, matching the existing force-include style. Do not change the version or the dependency list.
    - Commit: `package dashboard assets`
    - _Requirements: 1.10, 6.7_

  - [x] 7.4 Write packaging and static asset tests
    - Extend the style of `test_packaging.py`: build the wheel and sdist into `%TEMP%` and assert every web asset and the logo are present. Add a scan test that no shipped HTML, CSS or JS value starts with `http:`, `https:` or `//` and no web font or CDN is loaded. Assert `pyproject.toml` has no new runtime dependency and the version is unchanged.
    - Commit: `test dashboard packaging`
    - _Requirements: 1.10, 6.5, 6.7_

  - [x] 7.5 Write unit tests for the pages
    - Dashboard rows (name then path ordering, text labels, links, empty message, `state unreadable` and `history unreadable` notes), fleet page fields and sections, 404 page with the back link, logo fallback with status 200, sandboxed iframe for a hostile `<script>` payload, size and timeout texts, credits display, the Phase 1 Open-RMF texts, dashboard and fleet page agreement, contrast ratio of the palette pairs, a slow-runner double keeping the dashboard response under 15 seconds.
    - Commit: `test dashboard pages`
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.6, 4.7, 4.8, 4.9, 6.2, 6.3, 6.6, 7.1, 7.3, 7.4, 7.5, 7.6, 7.7, 8.3, 8.5, 8.6, 8.7, 8.8, 8.9, 8.10, 9.3, 9.4, 9.6, 9.7, 9.8_

  - [ ]* 7.6 Write property tests for the pages
    - **Property 6: Dashboard rows are name-then-path sorted**
    - **Property 7: Dashboard and fleet page agree, and both show every required field as text**
    - **Property 10: Logo-or-fallback and in-palette contrast hold for every page**
    - **Property 11: The Open-RMF placeholder text matches migration status exactly**
    - **Property 13: Report/chart content is always shown sandboxed, regardless of content**
    - **Validates: Requirements 4.1, 4.2, 4.3, 4.4, 6.2, 6.3, 6.6, 7.1, 7.3, 7.4, 7.6, 8.3, 8.8**

- [x] 8. Example-fleets tests
  - [x] 8.1 Write the example-fleets integration tests
    - Read the Example_Fleets_Location from the environment variable `DOCTOR_ROS_EXAMPLE_FLEETS`, defaulting to the `examples/` submodule of this repository when unset. Do not hard-code any machine-specific path. Run with a fake `ComposePsRunner` and a no-op `browser_opener`. The submodule is pinned to a commit from before `hospital_fleets` existed, so expect `my_hospital_fleet` always and `hospital_fleets` only when the folder `hospital_fleets` exists at the location. Check: the expected fleets are discovered with distinct ids; `/` returns 200 with one row each; `/fleet/<id>` returns 200 for each and 404 for an unknown id; the server accepts a connection on 127.0.0.1 and every listening socket of the process is bound to 127.0.0.1; report and chart reads leave the branch, `git status --porcelain` and index identical.
    - Skip with a reason naming the location and `DOCTOR_ROS_EXAMPLE_FLEETS` when the location does not exist or is empty, as in CI without submodules (never report as passed). Make the tests compatible with the existing `-m 'not ros_containers and not rmf_containers and not fleet_demo'` filter.
    - Commit: `test dashboard on example fleets`
    - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 10.8, 3.7_

  - [x] 8.2 Smoke check with curl against C:\Users\marim\Documents\example-fleets before the PR
    - Manual check, not an automated test. Run `doctor-ros start -r C:\Users\marim\Documents\example-fleets` in a terminal, then use `curl http://127.0.0.1:8765/` and confirm that rows for both `my_hospital_fleet` and `hospital_fleets` are returned. Stop the server with Ctrl+C. Record the result in the PR description.
    - _Requirements: 3.7, 10.2_

- [x] 9. Checkpoint - Ensure all tests pass
  - Run the required (non-optional) tests with the default marker filter. Do not run the `*` property tests. Ensure all tests pass, ask the user if questions arise.

- [x] 10. Push the branch and open a pull request
  - [x] 10.1 Push `local-dashboard` and open a PR
    - Check `git status` is clean and the version, MCP tool list and dependencies are unchanged. Push `local-dashboard` to the remote and open a pull request against the default branch with a short description of Phase 1. Do not merge.
    - _Requirements: 1.9, 1.10_

## Phase 2 - not built now

Everything below is specified for later (Requirements 11 to 14). Do not start these tasks in Phase 1. Phase 2 begins by getting a generated ROS 2 fleet to come up. If Phase 2 seems to need a new runtime dependency, ask the user first.

- [ ] 11. Phase 2 - not built now: get a generated ROS 2 fleet to come up
  - [ ] 11.1 Run the generated fleet demo and record the fixes in `design.md`
    - Run the generated `migration/deploy/demo` compose tree of a Migrated_Fleet with Docker Compose until every Robot_Service is running for 30 consecutive seconds. Fix what fails in the generator (`doctor_ros/deploy/demo.py`) and fill the "Recorded fixes" table in `design.md` with the failing service, cause and fix for each. Keep logs in `%TEMP%`.
    - _Requirements: 11.1_

- [ ] 12. Phase 2 - not built now: run a migrated fleet from a worktree
  - [ ] 12.1 Start and stop a Migrated_Fleet from a Migration_Worktree
    - Create or reuse one worktree outside the fleet folder, run from the main working tree when the branch is already checked out there, use a fixed `compose up` and `compose down` template, show the last 50 output lines on failure and `start timed out` after 120 seconds.
    - _Requirements: 11.2, 11.3, 11.4, 11.5, 11.6, 11.7, 2.6_

  - [ ]* 12.2 Write tests for worktree start and stop
    - Test doubles for Git and Compose. Cover reuse, no second worktree, unchanged source branch, failure tail, timeout.
    - _Requirements: 11.2, 11.3, 11.4, 11.5, 11.6, 11.7_

- [ ] 13. Phase 2 - not built now: Open-RMF view and start button
  - [ ] 13.1 Add the Open-RMF view, start and stop buttons and progress state
    - Add rmf-web containers published on 127.0.0.1 only, the embedded frame, start and stop POST routes (with the Host and Origin checks), per-service state refreshed every 2 seconds, one start at a time per fleet, 120 second start and 60 second stop limits. Replace the Phase 1 placeholder text.
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.5, 12.6, 12.7, 12.8, 12.9, 12.10, 2.2, 2.3, 2.4, 2.5, 2.6_

  - [ ]* 13.2 Write tests for the Open-RMF view
    - Test doubles for Compose and HTTP. Cover start, duplicate press, timeout, hard failure, stop failure.
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.6, 12.7, 12.8, 12.9, 12.10_

- [ ] 14. Phase 2 - not built now: send a goal to a robot
  - [ ] 14.1 Add the goal form and api-server client
    - Robot and place selectors from the Fleet_Profile, one task per submit, 10 second timeout, no retry, 400 for unknown or missing selections, disabled states with their texts.
    - _Requirements: 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 13.8_

  - [ ]* 14.2 Write tests for goals
    - Fake api-server: accepted, rejected, unreachable, unknown robot or place, missing selection, disabled states.
    - _Requirements: 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 13.8_

- [ ] 15. Phase 2 - not built now: edit robot details
  - [ ] 15.1 Add the robot edit forms and save path
    - Validate against the Fleet_Profile schema (name 1 to 64 characters and unique, colour `#RRGGBB`), write with provenance `user`, run fleet-config generation, restart services only if they were running, restore the previous profile when generation fails, show errors next to values.
    - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5, 14.6, 14.7, 14.8, 14.9_

  - [ ]* 15.2 Write tests and round-trip property for robot edits
    - Validation cases, failed generation restore, unreadable profile, and the save-then-read round trip (Requirement 14.10).
    - _Requirements: 14.2, 14.4, 14.5, 14.6, 14.7, 14.8, 14.9, 14.10_

## Notes

- Phase 1 runs only the non-optional tasks 1 to 10. Every `*` sub-task is skipped in Phase 1.
- The dependency graph lists Phase 2 tasks in the last waves, after the pull request task (10.1), so Phase 1 scheduling ends at wave 7. The manual smoke check (8.2) runs in wave 6, before the PR task.
- Property tests use Hypothesis (already a dev dependency) with `max_examples=100` and a `# Feature: local-dashboard, Property N: <title>` tag, when they are run later.
- Required unit and integration tests are not marked optional, by the user's preference.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "2.1", "3.1", "4.1", "5.1", "6.1"] },
    { "id": 2, "tasks": ["1.3", "2.2", "3.2", "4.2", "5.2", "6.2", "7.1"] },
    { "id": 3, "tasks": ["7.2", "7.3", "1.4", "2.3", "3.3", "4.3", "5.3", "6.3"] },
    { "id": 4, "tasks": ["7.4", "7.5"] },
    { "id": 5, "tasks": ["8.1", "7.6"] },
    { "id": 6, "tasks": ["8.2"] },
    { "id": 7, "tasks": ["10.1"] },
    { "id": 8, "tasks": ["11.1"] },
    { "id": 9, "tasks": ["12.1"] },
    { "id": 10, "tasks": ["12.2", "13.1"] },
    { "id": 11, "tasks": ["13.2", "14.1", "15.1"] },
    { "id": 12, "tasks": ["14.2", "15.2"] }
  ]
}
```
