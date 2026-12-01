# Implementation Plan: Jazzy Dependencies

## Overview

Adds Context7 as a second MCP server for the Agent, and a Jazzy-aware dependency check for the deterministic tools: a generated snapshot, a Rename_Table used by `migrate`, a "jazzy dependencies" table in `analyze`, and a Missing_Keys_List in `build`. Each top-level task is one coherent, commit-sized unit that carries the tests for what it builds. Run tasks one at a time, only after the user says "start". Python is the implementation language (the design names Python modules). There is no version bump and no new runtime dependency.

## Tasks

- [x] 1. Context7 in `mcp.json`, existing test updates and README section
  - [x] 1.1 Add the `context7` server entry and update the single-server tests
    - In `mcp.json`, add the `context7` entry (`type` `streamable-http`, `url` `https://mcp.context7.com/mcp`, no `headers` key); leave the `doctor-ros` entry byte for byte unchanged
    - Rewrite `test_mcp_json_runs_the_pinned_server_with_uvx` in `tests/test_power_package.py` and `test_shipped_mcp_json_pins_the_published_server` in `tests/test_example_fleet_preservation.py` to look up `config["mcpServers"]["doctor-ros"]` by key
    - Add tests in `tests/test_power_package.py`: `mcpServers` has exactly the keys `doctor-ros` and `context7`, type and URL of `context7`, no `headers` and no secret, `mcp.json` validates against `tests/fixtures/power/mcp.schema.json`
    - _Requirements: 1.1, 1.2, 1.3, 1.6, 1.7_

  - [x] 1.2 Add the README "Context7 documentation lookups" section
    - Add the section after "Dashboard" as drafted in the design: what Context7 is used for, that it works without a key, the steps to add an API key in the user's own MCP settings, the rate-limit pointer to those steps, and that the key is never stored in this repository
    - Add phrase assertions in `tests/test_power_package.py` for the section heading, the rate-limit pointer and the "never stored in this repository" statement
    - _Requirements: 1.4, 1.5, 8.2_

- [x] 2. Rename table, `package.xml`/`CMakeLists.txt` hook and TODO markers
  - [x] 2.1 Create the Rename_Table module
    - Create `src/doctor_ros/rules/jazzy_rename.py` with the frozen `RenameEntry` dataclass, `RENAME_TABLE` with the nine entries from the design (`config_rename` False only for `tf`) and `GAZEBO_PLUGINS_DOC_URL`
    - Add a table well-formedness check helper that reports the ROS 1 name and the missing field when a Config_Rename has no ROS 2 target or no documentation URL
    - Tests in `tests/test_jazzy_rename.py`: the nine required entries exist, every URL starts with `https://`, the eight Config_Renames are flagged and `tf` is not, no entry names a parameter, launch or plugin file, a table entry with a missing field is reported with its name and field
    - _Requirements: 5.1, 5.2, 5.4, 6.2, 6.8_

  - [x] 2.2 Hook the Rename_Table into the `package.xml` and `CMakeLists.txt` rewrites
    - In `src/doctor_ros/rules/metadata_rules.py`, make `_ros2_dependency` consult `RENAME_TABLE` before `_ROS2_DEPENDENCIES`, so `_package_transform` and `_cmake_transform` rewrite renamed names once per dependency tag type and once per `find_package` list
    - Emit one change per replacement with the new Rule IDs `metadata.dependency_rename.package_xml` and `metadata.dependency_rename.cmake_find_package`
    - Leave names outside the table byte-identical, in the same position and order; leave an unreadable or unparsable file unchanged with the existing parser-failure diagnostic and no replacement
    - Tests in `tests/test_jazzy_rename_migrate.py`: each of the nine renames in `package.xml` and in `CMakeLists.txt`, a target written once per tag type or `find_package` list, other names untouched and in place, unreadable file left unchanged, no Nav2, launch or Gazebo file created or modified
    - _Requirements: 5.3, 5.6, 5.7, 6.7_

  - [x] 2.3 Add Config_Rename and `gazebo_plugins` TODO markers
    - In the same transforms, add one TODO_Marker per distinct Rule ID, file path and ROS 1 name for each Config_Rename, with Rule ID, file path, ROS 1 name, ROS 2 target and documentation URL; use a per-call set guard
    - Add the `gazebo_plugins` check (exact name, not in `RENAME_TABLE`): leave the file unchanged for that name and add one TODO_Marker with `GAZEBO_PLUGINS_DOC_URL` and the Rule ID `metadata.gazebo_plugins`; no other unmapped name gets a TODO
    - Write the TODO text as exactly one sentence, at most 200 characters including the documentation URL, phrased as a manual port and never as an automatic port; the design draft concatenates a ~140 character URL, so choose wording that fits or shorten it, and keep exactly one sentence
    - Tests in `tests/test_jazzy_rename_migrate.py`: one TODO per distinct Rule ID, file and name with all five fields, each TODO text is one sentence and at most 200 characters for every table entry (including the longest URL), no instruction to port automatically, `gazebo_plugins` case, names without an entry get no TODO, any TODO gives outcome `incomplete` and a listing in the TODO Markers section of `migration/changes.md`
    - _Requirements: 6.1, 6.3, 6.4, 6.5, 6.6, 6.8_

  - [x] 2.4 Write the second-run idempotence test for `migrate`
    - Run `migrate` twice on a fixture with a mix of Rename_Table names and other names and check the second run changes no file and records zero rename changes
    - Add the property-based test with `hypothesis`, written as a regular test in the same file, `@settings(max_examples=100, deadline=None)`, docstring tag `Feature: 11-jazzy-deps, Property 3: A second migrate run changes nothing`, generating `package.xml` and `CMakeLists.txt` with an arbitrary mix of Rename_Table names and other names
    - _Requirements: 5.5, 8.6, 8.11_

- [x] 3. Jazzy snapshot: script, generated data, packaging and reader
  - [x] 3.1 Write the Snapshot_Script
    - Create `dev/generate_jazzy_snapshot.py` with `fetch_source`, `parse_distribution`, `parse_rosdep_keys`, `build_snapshot` and `main(argv)` as in the design, using only the standard library and `PyYAML` (already a dependency); options `--date` and `--rosdistro-ref`
    - Output `indent=2, sort_keys=True`, packages and system keys in ascending byte order without duplicates, `system_keys` minus `packages`; the date comes from `--date` or the UTC date of the resolved commit, never the wall clock; write only after every source has parsed, through a temp file and rename
    - Each fetch has a 60 second timeout; on a timeout, unsuccessful response or parse error print `jazzy snapshot: could not fetch <url>: <reason>` to stderr, exit 1 and leave the existing snapshot byte-identical with no temp file left
    - Exclude `dev/` from the wheel and sdist in `pyproject.toml`; do not touch `dependencies`
    - Tests in `tests/test_jazzy_snapshot_script.py` using a local fixture of the four sources and a blocked network (any socket connection fails the test): output has `schema_version`, ISO `snapshot_date`, four sources with 40-hex commits and full URLs, sorted entries, entries without release version or url excluded; failing source (timeout, bad status, bad YAML) exits non-zero, names the source and leaves the existing file and directory unchanged; `pyproject.toml` `dependencies` unchanged
    - Add the property-based test with `hypothesis`, written as a regular test in the same file, `@settings(max_examples=100, deadline=None)`, docstring tag `Feature: 11-jazzy-deps, Property 1: Snapshot generation is deterministic`: generated fixture sources and a fixed `--date`, two runs give byte-identical output with sorted, deduplicated `packages` and `system_keys`
    - _Requirements: 3.1, 3.2, 3.4, 3.5, 3.6, 3.7, 8.5, 8.11_

  - [x] 3.2 Generate the real snapshot with the script
    - Run `uv run python dev/generate_jazzy_snapshot.py` (network needed) to create `src/doctor_ros/data/jazzy-snapshot.json`; the file is generated by the script and is never written or edited by hand
    - Check the generated file against the design figures (about 2.5k packages, about 1.9k system keys, four sources with equal commits) and run the script a second time with the same `--date` to confirm the bytes do not change
    - _Requirements: 3.1, 3.2, 3.4_

  - [x] 3.3 Ship the snapshot as package data and add the reader
    - Add the `force-include` line for `jazzy-snapshot.json` in `pyproject.toml`; leave every version string unchanged
    - Add `read_jazzy_snapshot()` to `src/doctor_ros/resources.py` (same pattern as `read_logo_svg()`), returning the parsed dict, and add the `JazzySnapshot` and `SnapshotSource` frozen dataclasses with a loader that builds frozensets and raises a clear error naming the snapshot when it is missing or unreadable
    - Tests in `tests/test_packaging.py` and `tests/test_jazzy_snapshot.py`: `jazzy-snapshot.json` added to the force-include and data-manifest assertions; found and parsed through `importlib.resources` in a subprocess with an empty working directory and no network; contained in the wheel built with `hatchling.build.build_wheel` (or an existing `dist/*.whl`), with `pytest.skip` when no wheel can be built or found; `dev/` absent from the wheel; the snapshot date is ISO 8601 and each source commit is 40 hex
    - Add the test that every Rename_Table target is present in `snapshot.packages`; it fails and names each absent target
    - _Requirements: 3.3, 3.7, 5.2, 8.3, 8.4_

- [x] 4. Jazzy dependencies table in `analyze`
  - [x] 4.1 Implement the classifier and table builder
    - Create `src/doctor_ros/services/jazzy_dependencies.py` with `DependencyClass`, `DependencyRow`, `DependencyTable`, `classify` and `build_dependency_table` (first match wins: `workspace`, `renamed`, `on jazzy`, `system key`, `not on jazzy`)
    - Factor the manifest-name reader into `services/repository.py` so `AnalysisService` does not import `MigrationService`; keep the dependency tag set as a small literal in the service rather than importing a rules module
    - Rows are one per distinct `(package, dependency)` pair, sorted by package then dependency in Unicode code point order, with every package and robot of a shared dependency listed once, robots from `chart.packages.robot_packages`; counts per class (0 for empty classes) and the snapshot date, no wall-clock time
    - Tests in `tests/test_jazzy_dependencies.py`: one test per Dependency_Class, a name that is both workspace and in the table is `workspace`, the `renamed` row has its ROS 2 target, counts sum to the number of rows with 0 for empty classes, a dependency shared by several packages and robots lists each once, order and repeatability
    - Add the property-based test with `hypothesis`, written as a regular test in the same file, `@settings(max_examples=100, deadline=None)`, docstring tag `Feature: 11-jazzy-deps, Property 2: Every dependency gets exactly one class`: for generated `package.xml` fixtures, table and snapshot, one row per distinct pair and exactly one class, the first that matches in order
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 8.6, 8.11_

  - [x] 4.2 Write the table into `analysis.md` and `analysis.json`
    - In `AnalysisService.analyze()`, after the inventory step, parse the dependency tags of every `package.xml` found, classify, and add the `jazzy_dependencies` field (`snapshot_date`, `counts`, `rows`) to the payload and a "## Jazzy dependencies" section (counts line and one table with columns Package, Dependency, Class, ROS 2 target, Robots) to `_markdown()`
    - If the snapshot is missing or a `package.xml` cannot be read or parsed, report an error naming the snapshot or the file, set outcome `failure`, and skip the artifact writers so any existing `analysis.md` and `analysis.json` stay unchanged
    - Tests in `tests/test_analyze_jazzy_dependencies.py`: table in both artifacts with the date and five counts, two runs on an unchanged repository give byte-identical content, a missing snapshot and an unparsable `package.xml` each give a non-zero outcome with the old files unchanged, existing analyze tests still pass
    - _Requirements: 4.1, 4.4, 4.5, 4.6, 4.7, 8.6_

- [x] 5. Build: all missing rosdep keys at once
  - [x] 5.1 Add the rosdep resolve step to the container runtime
    - In `ContainerRuntime.run_build()` (`ports/containers.py`), add the `rosdep keys --from-paths src --ignore-src` plus `rosdep resolve` step before `rosdep install`, in the same container, ending with the `rosdep_resolve_exit=$?` marker
    - Update the scripted runtimes in `tests/test_build.py` to answer the new step before the existing `rosdep install` and colcon steps, and confirm the existing build tests pass
    - _Requirements: 7.1, 7.7_

  - [x] 5.2 Implement `parse_missing_keys` and the `MissingRosdepKey` model
    - Add `MissingRosdepKey` and the pure function `parse_missing_keys(resolve_output, manifests)` (module chosen next to the build service): keys from `ERROR: no rosdep rule for '<key>'` lines, one pair per declaring package across all eight dependency tags, `ros2_target` and `documentation_url` added only for `RENAME_TABLE` keys (absent, not null, otherwise), sorted by package then key and deduplicated
    - Return `None` for an `ERROR:` line that is not `no rosdep rule for`, a non-zero exit marker with no such line, or a reported key declared by no package; an empty `keys` output or exit 0 gives an empty list
    - Add a helper that reads `manifests` from the workspace `package.xml` files with the same `rglob("package.xml")` approach as `_dependency_source_path`
    - Tests in `tests/test_missing_keys.py` on real-format samples (quoted keys, `#ROSDEP[...]` headers, `WARNING:` lines): at least 3 missing keys across at least 2 packages, each listed once, a key declared by more than one package listed for each package, Rename_Table enrichment, the three `None` cases including the `ResolutionError` abort
    - Add the property-based test with `hypothesis`, written as a regular test in the same file, `@settings(max_examples=100, deadline=None)`, docstring tag `Feature: 11-jazzy-deps, Property 4: The Missing_Keys_List is complete, sorted and deduplicated`: for any unknown keys and package-to-keys map, every pair appears exactly once, sorted by package then key
    - _Requirements: 7.3, 7.4, 7.5, 8.7, 8.11_

  - [x] 5.3 Wire the Missing_Keys_List into `BuildService`, `build.json` and the result
    - In `BuildService.build()`, call the resolve step and `parse_missing_keys` before the rosdep-install and colcon loop; a non-empty list skips colcon, sets outcome `failure`, writes `missing_keys` to `migration/logs/build.json` and includes the whole list in the build result
    - When `parse_missing_keys` returns `None`, run the existing `rosdep install`/colcon path and `_classify_colcon_failure` unchanged, and record `{"missing_keys_unavailable": true, "reason": "<cause>"}` in `build.json` and in the result; an empty list runs colcon and the existing automatic fixes unchanged
    - Wire the new step through the container wiring in `services/wiring.py` if the runtime construction needs it
    - Tests in `tests/test_build_missing_keys.py` with a scripted runtime: non-empty list skips colcon and the same list is in `build.json` and the result, fallback records the reason and still runs the existing path, empty list runs colcon and the existing fixes unchanged, no network is needed for the resolve step
    - _Requirements: 7.1, 7.2, 7.3, 7.6, 7.7_

- [x] 6. Skills and steering: Context7 lookup rule
  - [x] 6.1 Add the lookup rule to the three skills and the steering file
    - Add the "Documentation lookups (Context7)" section from the design to `skills/migrate-fleet/SKILL.md`, `skills/fill-fleet-profile/SKILL.md`, `skills/roll-out-fleet/SKILL.md` and `dev.kiro/steering/doctor-ros-rules.md`: all three Lookup_Triggers, the four library IDs, the word `jazzy` in the question, no edit and an unchanged TODO marker with a one-line message when Context7 has no result or is unreachable, and the "Talking to the user" reporting limits
    - In `skills/migrate-fleet/SKILL.md`, state that Context7 is used only by the Agent and never by `analyze`, `migrate` or `build`, in the CLI or in the MCP server
    - In `skills/fill-fleet-profile/SKILL.md` and `skills/roll-out-fleet/SKILL.md`, state that documentation for Open-RMF and `ros1_bridge` is not on Context7 and list no library ID for either; leave `skills/open-dashboard/SKILL.md` and every skill version unchanged
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.8, 2.9, 2.10, 2.11_

  - [x] 6.2 Add the skill and steering tests
    - In `tests/test_power_package.py`: the four files each contain the rule, all four library IDs, the word `jazzy` and the two unavailable-case lines; `open-dashboard` contains no Context7 text; the "Agent only" sentence is in `migrate-fleet`; the Open-RMF and `ros1_bridge` sentence is in `fill-fleet-profile` and `roll-out-fleet`; no library ID for Open-RMF or `ros1_bridge` appears anywhere; each added section follows the reporting limits (at most 5 bullets, no raw tool JSON)
    - _Requirements: 2.2, 2.3, 2.8, 2.9, 2.10, 2.11_

- [ ] 7. README, end-to-end and guard tests
  - [ ] 7.1 Document the snapshot and the offline guarantee in the README
    - Add to `README.md` the Jazzy_Snapshot with its Snapshot_Date, the refresh command `uv run python dev/generate_jazzy_snapshot.py`, and a statement that `analyze`, `migrate` and `build` stay deterministic and offline; together with the Context7 section from task 1.2 the README then has all four required items
    - Add phrase assertions in `tests/test_power_package.py` (or `tests/test_packaging.py`) for the four items, including the snapshot date matching the packaged snapshot
    - _Requirements: 3.3, 8.2_

  - [ ] 7.2 Write the `hospital_fleets`-shaped end-to-end test
    - Create `tests/test_jazzy_deps_e2e.py` (or extend `tests/test_fixture_migration_e2e.py`) with a fixture shaped like `example-fleets/hospital_fleets`: a package depending on `move_base`, `dwa_local_planner`, `amcl`, `gazebo_ros`, `gazebo_plugins`, `gazebo_msgs` and at least one name outside every table, shared by several robots
    - Run real `analyze` and `migrate` through `create_service_bundle` and check the Dependency_Table (every class present, robots listed), the renames, the TODO markers and the `incomplete` outcome; run `build` with a scripted runtime and check that the Missing_Keys_List in the result and in `build.json` contains every missing key of the fixture
    - _Requirements: 8.6, 8.10_

  - [ ] 7.3 Write the guard tests for Context7, tool count and version
    - Test that no module imported directly or transitively by `analyze`, `migrate` or `build` (import graph from the service entry points, CLI and MCP server wiring) contains a reference to Context7, and that the deterministic stages make no network call for what the snapshot or Rename_Table can answer
    - Test that the MCP server lists exactly 6 tools (fails for 5 or fewer and for 7 or more)
    - Test that the version is unchanged in `src/doctor_ros/__about__.py`, `plugin.json`, `mcp.json`, `skills/open-dashboard/SKILL.md` and the front matter of every skill, compared with the last committed value (for example through `git show HEAD:<path>`); do not modify `plugin.json`
    - _Requirements: 2.6, 2.7, 8.1, 8.8, 8.9_

- [ ] 8. Final checkpoint - Ensure all tests pass
  - Run the full suite as a background process that writes its output to a file in `%TEMP%` (for example `uv run pytest` redirected to `%TEMP%\doctor-ros-11-pytest.txt`), then read that file
  - Known expected failure: the `plugin.json` name/schema test fails because of the user's uncommitted `plugin.json` name change; ignore only that failure, and never modify `plugin.json` or that test
  - Ensure all other tests pass, ask the user if questions arise.

## Notes

- Run one task at a time, only after the user says "start".
- No task is optional. The four property-based tests (Properties 1 to 4 of the design) are ordinary sub-tasks written with `hypothesis` as regular tests in the same task as their feature; every other test is an example test.
- The snapshot in task 3.2 is generated by the script, never written by hand. It needs network access.
- No version bump anywhere and no new runtime dependency; versions stay as they are in every file.
- Do not modify `plugin.json`, and do not make commits as part of a task unless the user asks.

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
    { "id": 8, "tasks": ["3.3"] },
    { "id": 9, "tasks": ["4.1"] },
    { "id": 10, "tasks": ["4.2"] },
    { "id": 11, "tasks": ["5.1"] },
    { "id": 12, "tasks": ["5.2"] },
    { "id": 13, "tasks": ["5.3"] },
    { "id": 14, "tasks": ["6.1"] },
    { "id": 15, "tasks": ["6.2"] },
    { "id": 16, "tasks": ["7.1"] },
    { "id": 17, "tasks": ["7.2"] },
    { "id": 18, "tasks": ["7.3"] }
  ]
}
```
