# Implementation Plan: 12-full-convert

## Overview

Extend the existing analyze, migrate and build stages in Python so `examples/hospital_fleets` converts to Jazzy, Gazebo Harmonic and Open-RMF and builds with a vendored `aws_robomaker_hospital_world`. Work proceeds in coarse steps. Each major task ends with a commit using a short message. All tasks are required, and each test sub-task includes its property tests (Hypothesis, `max_examples=100`, tagged `# Feature: 12-full-convert, Property N: <title>`).

## Tasks

- [x] 1. Create the working branch
  - [x] 1.1 Create branch `full-convert` from `main` and confirm a clean tree
    - Run `git switch main`, `git switch -c full-convert`, `git status` and confirm no changes
    - Do not change the version in any file
    - _Requirements: Delivery constraints (design)_

- [x] 2. Foundation: outcomes, TODO rescan, topic templates
  - [x] 2.1 Implement the shared outcome helper and analyzer template support
    - Add `outcome(open_count)` returning `success` or `incomplete`, used by `services/analysis.py` and `services/migration.py`
    - Analyze reports `incomplete` with the unresolved count and a list of each name when the count is above 0
    - Rescan TODO markers in the Fleet at the start of each stage so resolved TODOs are not reported open
    - Resolve `%`, `.format` and f-string topics over loop variables and parameters to templates such as `/{cart}/amcl_pose`, deduplicated, excluded from the unresolved count; other expressions count as unresolved
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 8.1, 8.2, 8.3, 8.4, 8.5_
  - [x] 2.2 Write tests for the foundation, then commit
    - **Property 4: Topic templates**
    - **Property 17: Outcome and TODO accounting**
    - **Validates: Requirements 2.1-2.5, 8.1-8.5**
    - Update `test_analysis` and migration tests; commit

- [x] 3. Python rospy rules
  - [x] 3.1 Extend `rules/python_rules.py` with rospy to rclpy conversion
    - Cover time, duration, sleep, Rate, shutdown calls, namespace, published topics, wait_for_message, service clients, ROSInterruptException and ServiceException, anonymous node names with a run-time suffix, default queue depth 10 with note
    - Run blocking nodes with a `MultiThreadedExecutor` on a daemon thread and use `node.get_clock().sleep_for` for sleeps
    - Decide on `rclpy_support`: inline the helper into migrated scripts when needed, because no installed import path is guaranteed
    - Convert the move_base `SimpleActionClient` to a NavigateToPose `ActionClient` with the same timeouts and outcomes
    - Map `gazebo_msgs` model_states and set_model_state to ros_gz equivalents; otherwise keep the code and add a TODO naming both the gazebo_msgs and ros_gz_bridge names
    - Unsupported rospy constructs stay in place with a TODO above them and are reported
    - Ensure no removed import name is still referenced
    - _Requirements: 1.1-1.10, 4.6, 4.7_
  - [x] 3.2 Write tests for the Python rules, then commit
    - **Property 1: Python migration is complete and valid**
    - **Property 2: Unsupported constructs are preserved and marked**
    - **Property 3: Blocking nodes get a background executor**
    - **Property 11: gazebo_msgs mapping or TODO**
    - **Validates: Requirements 1.1-1.10, 4.6, 4.7**
    - Add an example test per new rule; commit

- [x] 4. Vendored sources and overlays
  - [x] 4.1 Add the Source_Table, overlay files and dependency class
    - Create `data/vendored_sources.py` with frozen `VendoredPackage` entries validated at import; first entry `aws_robomaker_hospital_world` (branch `ros2`, commit `7161eb8448f5cba6a469da7a79ae5d660b0b7f58`)
    - Create `data/overlays/aws_robomaker_hospital_world/`: CMake patch removing the gazebo_ros and pip configure-time requirements, stdlib-only `fetch_fuel_models.py` that exits non-zero naming the failed model, and an environment hook that appends model and Fuel directories to `GZ_SIM_RESOURCE_PATH` without removing existing entries
    - Install models, worlds and Fuel models into the package share directory
    - Add every overlay file to `pyproject.toml` `force-include`
    - Write `fleet.repos` from the table during migrate when the Fleet depends on a vendored package
    - Add class `vendored` to `DEPENDENCY_CLASSES` in `services/jazzy_dependencies.py`, shown in analysis and changes output and never as "not on Jazzy"
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8_
  - [x] 4.2 Write tests for vendored sources, then commit
    - **Property 12: Source table validity**
    - **Validates: Requirements 5.1, 5.7, 5.8**
    - Example tests: Fuel download failure names the model (fake HTTP), the env hook keeps existing entries, the CMake patch applies; commit

- [x] 5. Launch converter
  - [x] 5.1 Extend `rules/launch_rules.py`, add `rules/nav2_params.py`, update `MigrationService`
    - Write one `<name>.launch.xml` per launch file in the same package; failed files stay unchanged and become TODOs
    - Convert include, `gazebo_ros` empty_world to `ros_gz_sim gz_sim.launch.py` with `gz_args`, rosparam (inline and YAML, with skip and report on missing or unparsable files), use_sim_time, robot_description, group ns, `required` to `on_exit="shutdown"`, `$(eval)`, `$(arg)`, `$(find)`, spawn_model to `ros_gz_sim create`, map_server with lifecycle manager, amcl to nav2_amcl names, move_base to a nav2_bringup include with the generated Nav2 params file (DWA to DWB, footprint, frames, inflation, observation sources; unmapped keys reported and omitted)
    - Add a reference-rewrite pass so no old launch name remains in any Fleet file after a rename
    - Make `MigrationService._is_input` admit `.urdf`, `.xacro`, `.sdf`, `.world`, `Dockerfile`, `docker-compose.y*ml` and move_base `.yaml` (the last as launch-converter input only)
    - _Requirements: 3.1-3.15_
  - [x] 5.2 Write tests for the launch converter, then commit
    - **Property 5: Launch conversion round trip**
    - **Property 6: Launch failures are isolated**
    - **Property 7: Nav2 parameter mapping**
    - **Property 8: Rename leaves no stale references**
    - **Validates: Requirements 3.1-3.15**
    - Example tests from `move_base_hospital.launch`, the empty_world include and spawn_model; commit

- [x] 6. Gazebo converter
  - [x] 6.1 Create `rules/gazebo_rules.py` and register it in the rule engine
    - URDF/xacro: replace Classic diff drive, laser and `Gazebo/<Color>` elements with Harmonic systems, sensors and materials
    - Generate one ros_gz_bridge YAML per robot with exactly the cmd_vel, odom, tf, scan and clock entries
    - World SDF: replace system plugins, keep sun and ground_plane, apply `rewrite_model_uri` so provided models (Fleet packages, vendored world and its Fuel list) keep `model://` and all others become Fuel URIs
    - Unparsable input stays unchanged, no output is written, and an error names the file
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.8_
  - [x] 6.2 Write tests for the Gazebo converter, then commit
    - **Property 9: Gazebo Classic elements are removed**
    - **Property 10: World conversion**
    - **Validates: Requirements 4.1-4.5, 4.8**
    - Commit

- [x] 7. Docker and compose converter
  - [x] 7.1 Create `rules/docker_rules.py` and register it
    - Dockerfile: Jazzy base image on every FROM, `ros-noetic-*` to `ros-jazzy-*` via `RENAME_TABLE`, catkin build to colcon build with vendored sources in the build context; unmapped packages stay and are reported
    - Compose: remove roscore services and `ROS_MASTER_URI`, replace roslaunch with `ros2 launch`
    - Unparsable files stay unchanged, a parse error is recorded, other files continue
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6_
  - [x] 7.2 Write tests for the Docker converter, then commit
    - **Property 13: Docker conversion**
    - **Property 14: Unparsable infrastructure files**
    - **Validates: Requirements 6.1-6.6**
    - Commit

- [x] 8. Build verification
  - [x] 8.1 Update `services/build.py` and add `data/verify_fleet.py`
    - Before colcon, clone each vendored package at its pinned commit and apply overlays; on failure stop with a non-zero exit naming the package and the step
    - After colcon exit 0, run in the same container: py_compile on Fleet Python files, banned-reference scan (`rospy`, `actionlib`, `tf` but not `tf2`/`tf2_ros`) over Python, package.xml, CMakeLists.txt and launch files, launch parse of every Fleet launch file, rosdep with vendored packages counted as workspace packages
    - Collect all failures with path and line, print a JSON report, parse it in `BuildService`
    - Report success only when colcon exits 0 and all four checks have zero failures
    - Add `verify_fleet.py` to `pyproject.toml` `force-include`
    - _Requirements: 5.9, 5.10, 7.1-7.9_
  - [x] 8.2 Write tests for build verification, then commit
    - **Property 15: Scan finds banned references**
    - **Property 16: Verification verdict**
    - **Validates: Requirements 5.9, 5.10, 7.1-7.9**
    - Use the existing fake process runner and fake containers for clone and overlay failures stopping before colcon; commit
  - [x] 8.3 Checkpoint - Ensure all tests pass, ask the user if questions arise.

- [x] 9. End to end on hospital_fleets
  - [x] 9.1 Run analyze, migrate and build on a fresh copy
    - Copy `examples/hospital_fleets` to a temporary directory outside the repo, run analyze, migrate and build in the Jazzy container (skip the build if Docker is unavailable)
    - Record the remaining TODOs and confirm only fleet-specific judgement items remain
    - Fix gaps found in the rules, then rerun
    - _Requirements: 8.6_
  - [x] 9.2 Add tests for gaps found, then commit
    - Add an end-to-end test using the existing fixture-migration pattern (build part skipped without Docker) and a test for every new rule lacking one
    - Keep `test_example_fleet_preservation.py` passing; commit
    - _Requirements: 8.6, 8.7_

- [x] 10. Documentation
  - [ ] 10.1 Update README and `skills/*/SKILL.md` together, then commit
    - Cover the `incomplete` outcome for analyze, new conversion rules, vendored packages and `fleet.repos`, and the build checks
    - Make no version bump and leave no scratch files in the repo
    - _Requirements: 8.1-8.4, 5.7, 7.8_

- [x] 11. Full test suite
  - [x] 11.1 Run the full test suite and fix failures
    - Run `pytest` for the whole repository and fix every failure; commit fixes
    - _Requirements: 8.7_

- [ ] 12. Push and pull request
  - [-] 12.1 Push `full-convert` and open a PR without merging
    - Confirm `git status` is clean and no scratch files are tracked
    - Push the branch and open a PR with `gh pr create`; list the remaining TODOs from task 9.1 in the description
    - Do not merge
    - _Requirements: Delivery constraints (design), 8.6_

## Notes

- All tasks are required; there are no optional markers
- Each test sub-task includes its property tests and cites the property number
- Commit once per major task with a short message
- Remaining TODOs from task 9.1 go into the PR description

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1"] },
    { "id": 2, "tasks": ["2.2"] },
    { "id": 3, "tasks": ["3.1"] },
    { "id": 4, "tasks": ["3.2"] },
    { "id": 5, "tasks": ["4.1"] },
    { "id": 6, "tasks": ["4.2"] },
    { "id": 7, "tasks": ["5.1"] },
    { "id": 8, "tasks": ["5.2"] },
    { "id": 9, "tasks": ["6.1"] },
    { "id": 10, "tasks": ["6.2"] },
    { "id": 11, "tasks": ["7.1"] },
    { "id": 12, "tasks": ["7.2"] },
    { "id": 13, "tasks": ["8.1"] },
    { "id": 14, "tasks": ["8.2"] },
    { "id": 15, "tasks": ["9.1"] },
    { "id": 16, "tasks": ["9.2"] },
    { "id": 17, "tasks": ["10.1"] },
    { "id": 18, "tasks": ["11.1"] },
    { "id": 19, "tasks": ["12.1"] }
  ]
}
```
