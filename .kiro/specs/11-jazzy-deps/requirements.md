# Requirements Document

## Introduction

This document defines Spec 11: Jazzy dependencies. It extends Analyze (F1), Migrate (F2), Build (F3) and Packaging (F7). The trigger was a test of v1.0.0 on `example-fleets/hospital_fleets`: `build` failed because rosdep could not resolve `dwa_local_planner` and colcon never ran. Migrate had left ROS 1 only packages in `package.xml` (`move_base`, `dwa_local_planner`, `amcl`, `gazebo_ros`, `gazebo_plugins`, `gazebo_msgs`), rosdep reports only one missing key per package so build found them one at a time, and Kiro fixed many `rospy` TODO markers by hand without a source to check.

This spec adds four things:

1. The Context7 documentation server as a second MCP server of the Power, used only by the agent (Kiro, through skills and steering) to look up documentation before it resolves a TODO marker or replaces a package.
2. A dated Jazzy package snapshot generated from the official rosdistro data, which Analyze uses to add a "jazzy dependencies" table to `migration/analysis.md` and `migration/analysis.json`.
3. A small rename table for the dependencies Migrate rewrites itself in `package.xml` and `CMakeLists.txt`, with a documentation link per entry. Renames that need configuration or launch work leave a TODO marker that points to the documentation.
4. A Build step that lists every missing rosdep key at once before colcon runs.

Context7 is used by the agent only. The deterministic tools (`analyze`, `migrate`, `build`) never call Context7 and stay offline.

The spec serves the fleet migration. Every package of every robot of the fleet is checked in the same way. A single robot is a fleet of one and uses the same flow; there is no separate single-robot path.

### Out of scope

- Porting Nav2 parameters or launch files from `move_base` to Nav2 (this is the next spec). This spec only leaves a TODO marker that points to the documentation.
- Porting Gazebo Classic worlds, models or plugins to Gazebo Harmonic (this is the next spec). This spec only leaves a TODO marker that points to the documentation.
- A new MCP tool. The Power keeps the six tools `analyze`, `migrate`, `build`, `verify`, `fleet_config` and `deploy`.
- A new runtime dependency of the `doctor-ros-mcp` Python package.
- A version bump of the Power.

## Glossary

- **Doctor_ROS_Core**: The Python core of Doctor ROS that the MCP server and the CLI both call.
- **Agent**: Kiro, following the skills in `skills/` and the steering in `dev.kiro/steering/`.
- **Context7**: The hosted documentation MCP server at `https://mcp.context7.com/mcp`, used through MCP transport type `streamable-http`.
- **Context7_Server_Entry**: The `context7` entry in `mcpServers` of `mcp.json`.
- **Lookup_Triggers**: The three situations in which the Agent consults Context7: a stage leaves a TODO marker that needs a ROS 2 replacement, a dependency is `not on jazzy`, or the Agent is unsure what replaced a ROS 1 name.
- **Documentation_Areas**: The four areas the Agent looks up: ROS 2 documentation, Nav2, Gazebo with `ros_gz`, and `ros2_control`.
- **Deterministic_Tools**: The Doctor ROS stages `analyze`, `migrate` and `build`, in the MCP server and in the CLI.
- **Jazzy_Snapshot**: A data file shipped as package data in the `doctor_ros` Python package. It lists the packages of the ROS 2 Jazzy distribution and the Ubuntu noble rosdep keys, and records the date and source of its generation.
- **Snapshot_Date**: The date recorded inside the Jazzy_Snapshot as the date it was generated.
- **Snapshot_Script**: The development script in the repository that regenerates the Jazzy_Snapshot. It is not part of the installed package and is not a Doctor ROS stage.
- **Rosdistro_Release_File**: The official `jazzy/distribution.yaml` file of the `ros/rosdistro` repository.
- **Rosdep_Key**: A dependency name as written in `package.xml` that rosdep resolves, either to a ROS package or to a system package.
- **Dependency_Class**: The classification of one dependency in the jazzy dependencies table, one of `on jazzy`, `renamed`, `workspace`, `system key` or `not on jazzy`.
- **Workspace_Package**: A package whose `package.xml` is in the analyzed repository.
- **System_Key**: A Rosdep_Key that the Ubuntu noble rosdep data in the Jazzy_Snapshot resolves to a system package and that is not a ROS package.
- **Dependency_Table**: The "jazzy dependencies" section of `migration/analysis.md` and the matching `jazzy_dependencies` field of `migration/analysis.json`.
- **Rename_Table**: The table in the Doctor_ROS_Core that maps a ROS 1 dependency name to its ROS 2 Jazzy replacement, with a documentation link per entry.
- **Rename_Entry**: One row of the Rename_Table: ROS 1 name, ROS 2 target and documentation URL.
- **Config_Rename**: A Rename_Entry whose replacement also needs parameter, launch or plugin work that Migrate does not do (for example `move_base` to `nav2_bringup`).
- **TODO_Marker**: A record in `migration/changes.json` from the last migrate run of a change that needs a person or the Agent to resolve.
- **Build_Service**: The part of the Doctor_ROS_Core that runs rosdep and colcon in the Jazzy container for the `build` stage.
- **Missing_Keys_List**: The list of every Rosdep_Key declared in the `package.xml` files of the build workspace that rosdep cannot resolve, written to `migration/logs/build.json` and shown in the build result.
- **Power_Tests**: The regression tests in `tests/`, including `tests/test_power_package.py` and `tests/test_example_fleet_preservation.py`.

## Requirements

### Requirement 1: Context7 as a second MCP server of the Power

**User Story:** As a migration operator, I want the Power to include Context7 without an account or key, so that the Agent can read current documentation while it migrates my fleet.

#### Acceptance Criteria

1. THE Power SHALL declare in `mcp.json` exactly 2 entries under `mcpServers`: the unchanged `doctor-ros` entry and the Context7_Server_Entry with type `streamable-http` and URL `https://mcp.context7.com/mcp`.
2. THE Context7_Server_Entry SHALL contain no `headers` property, no API key, and no other secret value, so that Context7 works without a key.
3. THE `mcp.json` file SHALL validate against the Agent Plugins `mcp.schema.json` that `tests/test_power_package.py` uses, with 0 schema validation errors.
4. THE README SHALL contain a section that describes the steps for a user to add a Context7 API key to the Context7_Server_Entry in the user's own MCP settings, and SHALL state that the key is never stored in this repository.
5. IF the Context7 service rejects a request because of a rate limit, THEN THE README SHALL direct the user to the API key steps described in criterion 4.
6. THE `doctor-ros` entry in `mcp.json` SHALL keep its type, command and arguments byte-for-byte unchanged, and the Doctor ROS MCP server SHALL keep exactly 6 tools.
7. THE Power_Tests SHALL assert that `mcpServers` contains exactly the 2 keys `doctor-ros` and `context7`, SHALL assert the type and URL of the Context7_Server_Entry, and SHALL replace every assertion that assumes a single server in `tests/test_power_package.py` and `tests/test_example_fleet_preservation.py`.

### Requirement 2: The Agent looks up documentation; the deterministic tools never do

**User Story:** As a migration operator, I want Kiro to read the documentation before it replaces a ROS 1 name or resolves a TODO marker, so that the migrated code does not rest on guesses.

#### Acceptance Criteria

1. WHEN a Lookup_Trigger occurs for an item, THE Agent SHALL query Context7 for the Documentation_Area that matches the item and receive a result before it makes the first edit to any file for that item.
2. WHEN the Agent queries Context7 for an item, THE Agent SHALL use the Context7 library ID that the design lists for the matching Documentation_Area.
3. THE skills `skills/migrate-fleet/SKILL.md`, `skills/fill-fleet-profile/SKILL.md` and `skills/roll-out-fleet/SKILL.md`, and `dev.kiro/steering/doctor-ros-rules.md`, SHALL each state the lookup rule (all three Lookup_Triggers) and name the Context7 library ID of each of the four Documentation_Areas, as listed in the design. THE skill `skills/open-dashboard/SKILL.md` SHALL contain no Context7 lookup rule, because it edits no file and reads no documentation.
4. IF Context7 returns no matching documentation for an item, THEN THE Agent SHALL make no edit to any file for that item, SHALL leave the TODO marker for that item unchanged, and SHALL tell the user in one line that names the unresolved item and states that no documentation was found.
5. IF Context7 cannot be reached or returns an error for an item, THEN THE Agent SHALL make no edit to any file for that item, SHALL leave the TODO marker for that item unchanged, and SHALL tell the user in one line that names the unresolved item and states that Context7 was unavailable.
6. THE Deterministic_Tools SHALL make zero calls to Context7.
7. THE Deterministic_Tools SHALL make zero network calls for any lookup that the Jazzy_Snapshot or the Rename_Table can answer.
8. THE skill `skills/migrate-fleet/SKILL.md` SHALL state that Context7 is used only by the Agent and never by `analyze`, `migrate` or `build`, in the CLI or in the MCP server.
9. WHEN the Agent queries Context7, THE Agent SHALL put the word `jazzy` in the question text, because the Nav2 and ROS 2 documentation libraries on Context7 track the `rolling` branch and have no Jazzy version to select.
10. THE skills `skills/fill-fleet-profile/SKILL.md` and `skills/roll-out-fleet/SKILL.md` SHALL state that documentation for Open-RMF and `ros1_bridge` is not on Context7, and SHALL list no Context7 library ID for either.
11. THE skill and steering text added for Context7 SHALL follow the "Talking to the user" rule: each result reported in one line, at most 5 bullets per message, no recap of the lookups performed, and no raw tool JSON.

### Requirement 3: Generated Jazzy package snapshot

**User Story:** As a maintainer, I want the list of Jazzy packages generated from official data and shipped with the Power, so that Analyze can classify dependencies offline without hand-maintained lists.

#### Acceptance Criteria

1. WHEN the Snapshot_Script completes successfully, THE Snapshot_Script SHALL write a Jazzy_Snapshot generated only from the Rosdistro_Release_File and the rosdep data for Ubuntu noble, and every entry in the Jazzy_Snapshot SHALL originate from one of those two sources, with zero entries written by hand.
2. THE Jazzy_Snapshot SHALL record its Snapshot_Date in ISO 8601 format (YYYY-MM-DD), the full URL of each source, and the full commit hash (40 hexadecimal characters) of each source repository it was generated from.
3. THE Jazzy_Snapshot SHALL ship as package data in the `doctor_ros` wheel, and WHEN the installed `doctor_ros` package is queried through `importlib.resources` with no network access and no repository checkout present, THE Jazzy_Snapshot SHALL be readable and parse without error.
4. WHEN the Snapshot_Script runs twice on the same source revisions with the same arguments, THE Snapshot_Script SHALL produce byte-identical output files, with entries in ascending order by package name (byte-wise comparison of UTF-8 names) and the Snapshot_Date taken from the explicit date argument if given, otherwise from the commit date (UTC) of the Rosdistro_Release_File source revision.
5. IF a source of the Snapshot_Script cannot be fetched within 60 seconds, returns an unsuccessful response, or cannot be parsed, THEN THE Snapshot_Script SHALL exit with a non-zero status, print an error message identifying the failing source, and leave the existing Jazzy_Snapshot files byte-identical to their state before the run, with no partial or temporary file left in the snapshot location.
6. THE Snapshot_Script SHALL add no entry to the `dependencies` of `pyproject.toml`, and `doctor-ros-mcp` SHALL gain no new runtime dependency.
7. THE Snapshot_Script SHALL be a development script in the repository that is excluded from the `doctor_ros` wheel and is not registered as a stage.

### Requirement 4: Jazzy dependencies table in the analysis

**User Story:** As a migration operator, I want Analyze to show for every dependency whether it exists on Jazzy, so that I see all problems before migrate and build.

#### Acceptance Criteria

1. WHEN `analyze` runs, THE Doctor_ROS_Core SHALL write the Dependency_Table to `migration/analysis.md` and to `migration/analysis.json` with one row per unique combination of package and dependency name, taken from the dependency tags of every `package.xml` of the fleet.
2. WHEN `analyze` runs, THE Doctor_ROS_Core SHALL assign each dependency exactly one Dependency_Class, applying the first matching class in this order: `workspace`, `renamed`, `on jazzy`, `system key`, `not on jazzy`.
3. WHERE a dependency is classified `renamed`, THE Dependency_Table SHALL show the ROS 2 target name of its Rename_Entry in the row of that dependency.
4. WHEN `analyze` runs, THE Dependency_Table SHALL show the Snapshot_Date in ISO 8601 date format (YYYY-MM-DD) and, for each of the five Dependency_Classes, the number of dependency rows in that class, showing 0 for a class with no rows. The sum of the five counts SHALL equal the number of rows in the Dependency_Table.
5. WHEN the same dependency name appears in more than one package or robot, THE Dependency_Table SHALL list every package and every robot in which it appears, with no package or robot omitted or repeated.
6. WHEN `analyze` runs twice on an unchanged repository, THE Doctor_ROS_Core SHALL write byte-identical Dependency_Table content in `migration/analysis.md` and in `migration/analysis.json`, ordered by package name then dependency name in ascending Unicode code point order, and containing no wall-clock time.
7. IF the Snapshot_Date is unavailable or a `package.xml` of the fleet cannot be read or parsed, THEN THE Doctor_ROS_Core SHALL report an error that names the missing snapshot or the affected `package.xml`, SHALL exit with a non-zero status, and SHALL leave any existing `migration/analysis.md` and `migration/analysis.json` unchanged.

### Requirement 5: Rename table for dependencies that Migrate rewrites

**User Story:** As a migration operator, I want Migrate to replace known ROS 1 only dependencies with their ROS 2 equivalents, so that `package.xml` and `CMakeLists.txt` do not keep names that Jazzy does not have.

#### Acceptance Criteria

1. THE Rename_Table SHALL contain at least these entries: `amcl` to `nav2_amcl`, `move_base` to `nav2_bringup`, `dwa_local_planner` to `dwb_core`, `base_local_planner` to `dwb_core`, `navfn` to `nav2_navfn_planner`, `global_planner` to `nav2_navfn_planner`, `gazebo_ros` to `ros_gz_sim`, `gazebo_msgs` to `ros_gz_interfaces` and `tf` to `tf2_ros`.
2. THE Rename_Table SHALL contain, for every Rename_Entry, exactly one documentation URL that starts with `https://` and one ROS 2 target that is a package listed in the Jazzy_Snapshot.
3. WHEN `migrate` converts a `package.xml` or a `CMakeLists.txt` that names a ROS 1 name of the Rename_Table, THE Doctor_ROS_Core SHALL replace each occurrence of that name with its ROS 2 target, record one change per replacement with its Rule ID in `migration/changes.json`, and write each target at most once per dependency tag type (`depend`, `build_depend`, `exec_depend`, `build_export_depend`) in `package.xml` and at most once per `find_package` list in `CMakeLists.txt`.
4. THE Rename_Table SHALL contain only dependencies that `migrate` rewrites itself in `package.xml` and `CMakeLists.txt`, and SHALL contain no entry for Nav2 parameters, launch files or Gazebo plugins.
5. WHEN `migrate` runs a second time on the output of a first run, THE Doctor_ROS_Core SHALL produce output that is byte-identical to the first run's output, and SHALL record zero rename changes in `migration/changes.json` for the second run.
6. WHEN `migrate` rewrites a dependency that appears in the Rename_Table, THE Doctor_ROS_Core SHALL leave every dependency name that is not in the Rename_Table byte-identical to the input, in the same position and order.
7. IF `migrate` cannot read or parse a `package.xml` or a `CMakeLists.txt`, THEN THE Doctor_ROS_Core SHALL leave that file unchanged, report an error that names the file and the failure reason, and apply no Rename_Table replacement to it.

### Requirement 6: TODO markers for renames that need more work

**User Story:** As a migration operator, I want a pointer to the documentation wherever a rename needs configuration or launch work, so that the Agent and I know what remains and where to read about it.

#### Acceptance Criteria

1. WHEN `migrate` applies a Config_Rename in a package, THE Doctor_ROS_Core SHALL add exactly one TODO_Marker to `migration/changes.json` for each distinct combination of Rule ID, file path and ROS 1 name in that package, and each TODO_Marker SHALL contain the Rule ID, the file path, the ROS 1 name, the ROS 2 target and the Rename_Entry documentation URL.
2. THE Doctor_ROS_Core SHALL treat each of `move_base`, `dwa_local_planner`, `base_local_planner`, `navfn`, `global_planner`, `amcl`, `gazebo_ros` and `gazebo_msgs` as a Config_Rename, and SHALL treat any other Rename_Entry flagged as needing configuration or launch work as a Config_Rename.
3. WHEN a `package.xml` or `CMakeLists.txt` names `gazebo_plugins` (no Rename_Entry), THE Doctor_ROS_Core SHALL leave it unchanged and add one TODO_Marker with the Rule ID, the file path, the name and the Gazebo migration documentation URL, stating that Gazebo plugins need a manual port. This is the only TODO_Marker for a name without a Rename_Entry.
4. THE Doctor_ROS_Core SHALL write TODO_Marker text of exactly one sentence and at most 200 characters that states what remains to be done, and the text SHALL NOT contain an instruction to port parameters, launch files or plugins automatically.
5. WHEN `migrate` finishes a run that has at least one TODO_Marker in `migration/changes.json`, THE `migrate` stage SHALL list each TODO_Marker in the TODO Markers section of `migration/changes.md` and SHALL report the outcome `incomplete`.
6. IF a ROS 1 name has no Rename_Entry (other than `gazebo_plugins`), THEN THE Doctor_ROS_Core SHALL leave the dependency unchanged, SHALL NOT add a replacement name, and SHALL NOT add a TODO_Marker for that name.
7. THE `migrate` stage SHALL NOT create or modify any Nav2 parameter file, launch file, or Gazebo world, model or plugin file.
8. IF a Config_Rename has no Rename_Entry documentation URL or no ROS 2 target in the Rename_Table, THEN THE Doctor_ROS_Core SHALL leave the dependency unchanged, SHALL NOT add a TODO_Marker with an empty field, and SHALL report an error identifying the ROS 1 name and the missing field.

### Requirement 7: Build lists all missing rosdep keys at once

**User Story:** As a migration operator, I want the build to report every unresolved dependency in one pass, so that I fix them together instead of rebuilding once per key.

#### Acceptance Criteria

1. WHEN the `build` stage starts, THE Build_Service SHALL determine the Missing_Keys_List for all packages of the build workspace before it runs colcon, without requiring network access.
2. IF the Missing_Keys_List contains at least 1 entry, THEN THE Build_Service SHALL not run colcon, SHALL set the build outcome to `failure`, SHALL write the complete Missing_Keys_List to `migration/logs/build.json`, and SHALL include the complete Missing_Keys_List in the build result shown to the user.
3. THE Missing_Keys_List SHALL contain, for each entry, the package name and the Rosdep_Key.
4. WHERE a Rosdep_Key in the Missing_Keys_List is a ROS 1 name in the Rename_Table, THE Build_Service SHALL add to that entry the ROS 2 target and the documentation URL of the matching Rename_Entry.
5. THE Missing_Keys_List SHALL be sorted in ascending order by package name, then by Rosdep_Key, and SHALL contain each package and Rosdep_Key pair exactly once.
6. IF the Build_Service cannot determine the Missing_Keys_List, THEN THE Build_Service SHALL fall back to the existing rosdep failure diagnostic, SHALL set the build outcome to `failure`, and SHALL record in the build result and in `migration/logs/build.json` a reason stating why the list is unavailable.
7. WHEN the Missing_Keys_List is empty, THE Build_Service SHALL run colcon and apply the existing automatic fixes unchanged.

### Requirement 8: Constraints, documentation and regression tests

**User Story:** As a maintainer, I want the new behavior documented and tested without changing the Power's size or version, so that later changes do not break it.

#### Acceptance Criteria

1. THE Power version SHALL remain unchanged, compared with the last committed value, in `src/doctor_ros/__about__.py`, `plugin.json`, `mcp.json`, `skills/open-dashboard/SKILL.md` and the front matter of every skill.
2. THE README SHALL contain four items: a description of the Context7 server, the Jazzy_Snapshot together with its Snapshot_Date, the Snapshot_Script command, and a statement that `analyze`, `migrate` and `build` stay deterministic and offline.
3. THE Power_Tests SHALL include a test that every Rename_Entry target is present in the Jazzy_Snapshot, and the test SHALL fail if one or more targets are absent.
4. THE Power_Tests SHALL include a test that the Jazzy_Snapshot is found through `importlib.resources` and is contained in the built wheel, and the wheel check SHALL be reported as skipped when no wheel can be built.
5. THE Power_Tests SHALL include a test that runs the Snapshot_Script twice on a local fixture of the sources with network access blocked, and the test SHALL fail if the two outputs differ in any byte or if the script attempts a network connection.
6. THE Power_Tests SHALL include at least one test for each Dependency_Class in the Dependency_Table, one test for the Config_Rename TODO_Marker, and one test that running `migrate` twice on the same input gives a second run with no file changes.
7. THE Power_Tests SHALL include a test for the Missing_Keys_List using an input with at least 3 missing keys spread across at least 2 packages, and the test SHALL check that every missing key is listed exactly once, including a key that is declared by more than one package.
8. THE Power_Tests SHALL include a test that fails if any module imported, directly or transitively, by `analyze`, `migrate` or `build` contains a reference to Context7.
9. THE Power_Tests SHALL include a test that the MCP server lists exactly 6 tools, and the test SHALL fail if the count is 5 or fewer, or 7 or more.
10. THE Power_Tests SHALL include an end-to-end test on a fixture shaped like `example-fleets/hospital_fleets` that checks the Dependency_Table, the renames and the TODO markers produced by `analyze` and `migrate`, and checks that the Missing_Keys_List of one `build` result contains every missing key of the fixture.
11. THE Power_Tests SHALL include exactly 4 property-based tests, for these 4 properties: the Jazzy_Snapshot generation is deterministic, every dependency gets exactly one Dependency_Class, a second `migrate` run changes nothing, and the Missing_Keys_List is complete, sorted and deduplicated. Every other criterion of this document SHALL be tested with example-based tests, and this document SHALL NOT require any other property-based test.

## Requirement to feature mapping

| Requirement | Feature ID |
| --- | --- |
| 1. Context7 as a second MCP server of the Power | F7 Packaging |
| 2. The Agent looks up documentation; the deterministic tools never do | F7 Packaging |
| 3. Generated Jazzy package snapshot | F1 Analyze |
| 4. Jazzy dependencies table in the analysis | F1 Analyze |
| 5. Rename table for dependencies that Migrate rewrites | F2 Migrate |
| 6. TODO markers for renames that need more work | F2 Migrate |
| 7. Build lists all missing rosdep keys at once | F3 Build |
| 8. Constraints, documentation and regression tests | F7 Packaging |
