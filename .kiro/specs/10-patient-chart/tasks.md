# Implementation Plan: Patient Chart

## Overview

Adds `migration/patient-chart.html` as a second report next to `migration/report.html`, in a new `doctor_ros/chart/` package, refreshed by `ChartRefresher` from `StageCommitter.commit()`. Each task is 1-2 hours, builds on the previous one, and carries the tests for the unit it builds. Run tasks one at a time, only after the user says "start". Python is the implementation language (the design names Python modules).

## Tasks

- [x] 1. Foundation: model, shared reader and logo
  - [x] 1.1 Create the chart model and extract the shared artifact reader
    - Create `src/doctor_ros/chart/__init__.py` and `src/doctor_ros/chart/model.py` with the frozen dataclasses and closed state vocabularies from the design (`HeaderField`, `StageRow`, `OverallCondition`, `Header`, `ConditionRow`, `TodoRow`, `PackageBuild`, `PackageChart`, `BuildSection`, `RobotRow`, `ChartInputs`)
    - In `src/doctor_ros/services/report.py`, extract the body of `ReportRefresher._text` into the module function `read_artifact_text(filesystem, path)`; `_text` calls it, with no change in behaviour
    - Add `tests/test_chart_collect.py` with model construction tests, and run the existing `tests/test_report_refresh.py` and `tests/test_report_render.py` unchanged to show `report.html` bytes do not change
    - _Requirements: 1.3, 7.1, 7.2_

  - [x] 1.2 Add the packaged logo and its reader, with packaging pin
    - Copy `assets/doctor-ros-mark.svg` byte for byte to `src/doctor_ros/data/doctor-ros-mark.svg`
    - Add `read_logo_svg()` to `src/doctor_ros/resources.py`, using `read_bundled_resource("doctor-ros-mark.svg")`
    - Add the `force-include` line for the logo in `pyproject.toml` and add `doctor-ros-mark.svg` to the expected set in `tests/test_packaging.py`; leave every version string at `0.1.1`
    - Test that `read_logo_svg()` returns the logo text
    - _Requirements: 2.2, 8.3, 8.6_

- [x] 2. Collectors
  - [x] 2.1 Collect the header and Overall condition
    - Create `src/doctor_ros/chart/overall.py` with `derive_overall(stage_rows)` and the six stage rows (analyze, migrate, build, verify, fleet_config, deploy), using the verify verdict-to-outcome table
    - Create `src/doctor_ros/chart/collect.py` with `clean(text, redactions)`, the header builder (per-field state from `migration/migration-state.yaml`, `(repository root)` when `fleet_prefix` is empty) and the stage-row builder using `read_artifact_text` and the report's parsing helpers
    - Tests in `tests/test_chart_collect.py`: `derive_overall` examples, parity with `services.verify._COMMIT_OUTCOME`, missing and corrupted header field examples
    - Property tests: **Property 7** (Overall condition derived from stage rows) and **Property 8** (header values verbatim and independent)
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 7.1, 7.2_

  - [x] 2.2 Collect packages, conditions, changes and TODO markers
    - Create `src/doctor_ros/chart/packages.py` and add `manifest_paths(texts)` to `collect.py`: package assignment by deepest `package.xml` root with directory-name fallback, one package per name with its robots, conditions by rule family (`python.*`, `cpp.*`, `metadata.*`, `launch.ros2_xml`, `interfaces.rosidl`), `catkin -> ament` evidence from `package.xml` or `CMakeLists.txt`, `not_diagnosed` and `unreadable` states, changed files with per-rule counts and totals, `other_rules`, TODO rows with line numbers
    - Use the label `XML launch (ROS 1) -> ROS 2 launch (XML)`; never infer conditions from file kinds
    - Tests: parity with `MigrationService._package_names`, `changes.json` missing and unreadable examples, shared package listed once
    - Property tests: **Property 9** (packages unique, sorted, robots listed), **Property 10** (condition state and reconciling counts), **Property 11** (every TODO marker listed)
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6_

  - [x] 2.3 Parse the build log
    - Create `src/doctor_ros/chart/buildlog.py`: colcon `Finished <<<`, `Failed <<<` and `Aborted <<<` parsing, per-package or overall mode, missing and unreadable `build.json`, failure text from the stderr block, last 20 lines or first diagnostic cause, bounded by `MAX_ERROR_LINES = 40` and `MAX_TEXT = 2000`
    - Add a stored golden sample of real colcon output with one failing package under `tests/` and use it in the parser test
    - Property test: **Property 12** (build results match colcon status lines)
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6_

  - [x] 2.4 Collect robot verdicts and assemble `collect_chart`
    - In `collect.py`, add the verification validators, the robot row builder (union of analysis and verification robot IDs, `not run`, `unreadable`, `not known` package lists from `fleet_interface.robots[].source_locations`) and `unit_tests` fixed to `not_run`
    - Complete `collect_chart(texts, *, stage, outcome, redactions)` with each section in its own try/except so one broken artifact leaves the others intact
    - Tests: malformed single robot row stays isolated, verification missing and unreadable examples, no change to build stage code
    - Property test: **Property 13** (verdict rows complete, unit tests not run)
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 7.2_

- [x] 3. Rendering and refresh
  - [x] 3.1 Implement the style and the renderer
    - Create `src/doctor_ros/chart/style.py` (`PALETTE`, `STYLE`, state-to-CSS-class map, panel colour `#1B4A33`) and `src/doctor_ros/chart/render.py` with `render_chart(inputs, logo_svg)`: sections in design order, `#pkg-n` anchors, state labels, `_e` escaping, `MAX_ROWS` cap, logo validation and `Doctor ROS` text fallback, LF line endings and one final newline; export `render_chart` and `collect_chart` from `chart/__init__.py`
    - Create `tests/test_chart_render.py`: contrast test recomputing every `PALETTE` pair at least 4.5:1, colours present in `STYLE`, logo fallback, fleet of one versus three robots through the same code path, launch label literal
    - Property test: **Property 5** (every state has a text label)
    - _Requirements: 1.5, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 3.6_

  - [x] 3.2 Implement `ChartRefresher`
    - Create `src/doctor_ros/services/chart.py` with `CHART_PATH`, `CHART_INPUT_PATHS`, `ChartRefresher.refresh()` and `restore()` modelled on `ReportRefresher`: read the seven artifacts and each `package.xml`, logo read with every exception caught, redaction roots (repository root in POSIX and native form, `workspace_mount`, home directory), injectable renderer, byte comparison for `changed=False`, restore on render or write failure
    - Tests in `tests/test_chart_refresh.py`: render error and write error return `chart_refresh_failed` with previous bytes restored, unchanged artifacts give `changed=False`
    - _Requirements: 1.4, 1.6, 7.5, 7.6_

- [x] 4. Integration
  - [x] 4.1 Add the artifact policy and the StageCommitter hook with failure isolation
    - In `src/doctor_ros/domain/paths.py`, add `CHART_PATH`, `_EXACT["chart"]` and the `is_allowed` branch
    - In `src/doctor_ros/services/staging.py`, add the `chart_refresher` keyword and the isolated chart block in `commit()`: refresh after the report block, stage the chart path only when changed, record `data["chart"]`, restore bytes and unstage when the stage commit fails, swallow restore errors
    - Tests in `tests/test_chart_refresh.py` parametrized over the six stages and the three outcomes: chart staged beside the report, policy table (allowed for reported stages, rejected with `source_path` and other paths), `commit(..., "chart", ...)` raises `ValueError`, second commit on unchanged artifacts adds no change
    - Property tests: **Property 1** (report independent of the chart) and **Property 2** (chart failure never changes the stage result), using the failure injection from the design
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 7.6_

  - [x] 4.2 Wire the refresher into the service bundle
    - In `src/doctor_ros/services/wiring.py`, pass `ChartRefresher(filesystem)` to the shared `StageCommitter` in `create_service_bundle()`
    - Test that the bundle's committer has a `ChartRefresher`; update existing tests that list committed files to include `migration/patient-chart.html`
    - _Requirements: 1.1, 1.5_

  - [x] 4.3 Document the chart without a version bump
    - Add one sentence to `skills/migrate-fleet/SKILL.md` naming `migration/patient-chart.html` and saying it is regenerated with every stage commit
    - Add one sentence to `README.md` naming the chart and stating that `migration/report.html` is unchanged
    - Add phrase assertions to `tests/test_power_package.py` or `tests/test_packaging.py`; confirm the existing version assertions still pass
    - _Requirements: 8.1, 8.2, 8.3_

- [x] 5. Property and end-to-end verification
  - [x] 5.1 Write property tests for escaping, determinism and ordering
    - In `tests/test_chart_render.py` and `tests/test_chart_collect.py`, with `@settings(max_examples=100, deadline=None)` and the docstring tag style `Feature: 10-patient-chart, Property N`
    - **Property 3**: determinism and independence from input order (list permutations and JSON key order, no `\r`)
    - **Property 4**: hostile values are escaped; no `<script>`, no non-anchor `src` or `href`, no `url(`, no `@import`, parsed with `html.parser`
    - **Property 6**: no timestamp and no host path (repository root, `workspace_mount`, home directory), and the chart modules import no clock
    - **Property 14**: a missing or garbled artifact changes only its dependent sections
    - _Requirements: 1.6, 2.3, 4.5, 5.6, 6.5, 7.1, 7.2, 7.3, 7.4, 7.5, 7.6_

  - [x] 5.2 Write the end-to-end test on a `my_hospital_fleet`-shaped fixture
    - Create `tests/test_chart_e2e.py` building a temporary Git repository from `HOSPITAL_COMPOSE`, `HOSPITAL_LAUNCH`, `MISSION_SCRIPT` and `MONITOR_SCRIPT` in `tests/test_compose_robots.py`, plus a second package with a C++ node, a `.msg` and a parameter file
    - Run real `analyze` and `migrate` through `create_service_bundle`; check per-package Conditions, changed files, Rule IDs, counts and open TODO markers against `migration/changes.json`, and the diagnosis of each package
    - Check the chart is in the stage commit next to `report.html`, has no `<script>` and no external reference, two runs on two fixture copies are byte-identical, and `report.html` equals a run without the chart refresher
    - _Requirements: 1.1, 1.3, 1.6, 2.3, 4.2, 4.3, 4.4, 4.6, 8.4, 8.5_

  - [x] 5.3 Write the packaging tests for the logo
    - In `tests/test_packaging.py`: packaged logo byte-identical to `assets/doctor-ros-mark.svg`; a subprocess with an empty working directory proves `importlib.resources.files("doctor_ros")` and `read_logo_svg()` find the logo; wheel build with `hatchling.build.build_wheel` (or an existing `dist/*.whl`) asserts `doctor_ros/data/doctor-ros-mark.svg` is in the archive and readable from the extracted wheel, with `pytest.skip` when no wheel can be built or found
    - _Requirements: 2.2, 8.6_

- [x] 6. Final checkpoint - Ensure all tests pass
  - Run the full test suite and ensure all tests pass, ask the user if questions arise.

## Notes

- Run one task at a time, only after the user says "start".
- Unit and property tests live with the task that builds the unit; tasks 5.1 to 5.3 add the cross-cutting property, end-to-end and packaging tests.
- Version numbers stay `0.1.1` in every file.
- `report/render.py` and `report/collect.py` are imported but not edited.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2"] },
    { "id": 2, "tasks": ["2.1"] },
    { "id": 3, "tasks": ["2.2"] },
    { "id": 4, "tasks": ["2.3"] },
    { "id": 5, "tasks": ["2.4"] },
    { "id": 6, "tasks": ["3.1"] },
    { "id": 7, "tasks": ["3.2"] },
    { "id": 8, "tasks": ["4.1"] },
    { "id": 9, "tasks": ["4.2"] },
    { "id": 10, "tasks": ["4.3"] },
    { "id": 11, "tasks": ["5.1"] },
    { "id": 12, "tasks": ["5.2"] },
    { "id": 13, "tasks": ["5.3"] }
  ]
}
```
