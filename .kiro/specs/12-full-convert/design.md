# Design Document

## Overview

Extend the existing analyze, migrate and build stages so `examples/hospital_fleets` converts to Jazzy, Gazebo Harmonic and Open-RMF and builds together with a vendored `aws_robomaker_hospital_world`. No new stage or architecture is added. Each requirement lands in the module that already owns that concern.

Decisions fixed by the requirements:

- A run with unresolved names (analyze) or open TODOs (migrate) reports the outcome `incomplete`, never `failure`. `MigrationService` already uses `incomplete` for TODOs; analyze adopts the same value.
- A world `model://` URI stays `model://` when a Fleet package or Vendored_Package provides the model. It resolves through `GZ_SIM_RESOURCE_PATH`. Every other Classic model URI becomes a Fuel URI.

## Architecture

```mermaid
flowchart LR
  A[AnalysisService] -->|templates, vendored marks| M[MigrationService]
  M --> RE[MigrationRuleEngine]
  RE --> PY[python_rules]
  RE --> LR[launch_rules]
  RE --> GZ[gazebo_rules NEW]
  RE --> DK[docker_rules NEW]
  M -->|writes| RF[fleet.repos]
  ST[(vendored_sources table NEW)] --> M
  ST --> B[BuildService]
  B --> VC[verify_fleet NEW, runs in container]
```

Data flow: analyze records templates and dependency classes. Migrate walks the workspace, dispatches each file to a rule, writes `migration/changes.*` and `fleet.repos`. Build clones vendored packages, applies overlays, runs colcon, then runs the post-build checks in the same container.

## Components and Interfaces

Findings from existing code that shape the design:

- `MigrationRuleEngine` dispatches `.py`, C++ and structured rules (`StructuredRuleResult`, one rule per file, `RuleSpec` registry). New file types register as `RuleSpec` entries.
- `MigrationService._is_input` only admits sources, interfaces, launch files and package metadata. It must also admit `.urdf`, `.xacro`, `.sdf`, `.world`, `Dockerfile`, `docker-compose.y*ml` and move_base `.yaml` (the last only as launch-converter input, not as a rule target).
- `rules/jazzy_rename.RENAME_TABLE` is the single rename table. Docker apt names reuse `_ros2_dependency`/`RENAME_TABLE`, as `jazzy_dependencies.py` already does.
- Wheel data is listed in `pyproject.toml` under `force-include`. New data files must be added there.

| Area | Module (existing unless marked NEW) | Change |
|---|---|---|
| Req 1 | `rules/python_rules.py` | Add rospy to rclpy mappings, move_base SimpleActionClient to NavigateToPose. New TODO text per unsupported construct. Add a support helper `rules/rclpy_support.py` (NEW) emitted into migrated scripts only when needed (clock-driven sleep, background executor, anonymous suffix). The script must import it by a path that exists after install, otherwise the helper is inlined. |
| Req 2 | `services/analysis.py` (`_analyze_python`) | Resolve `%`, `.format`, f-string topics to templates `/{var}/x`. Dedupe by template. Only loop variables, parameters and literals qualify. |
| Req 3 | `rules/launch_rules.py` | Add include, rosparam, `required`, `$(eval)`, spawn_model, map_server, amcl, move_base conversion. New `rules/nav2_params.py` (NEW) builds the Nav2 params file. Renames go through a new `MigrationService` reference-rewrite pass. |
| Req 4 | `rules/gazebo_rules.py` (NEW) | URDF/xacro, world SDF, bridge YAML. gazebo_msgs usage mapping stays in `python_rules.py`. |
| Req 5 | `data/vendored_sources.py` (NEW) plus overlay files in `data/overlays/` | Table, repos file writer, overlay. `services/jazzy_dependencies.py` adds class `vendored`. |
| Req 6 | `rules/docker_rules.py` (NEW) | Line-based Dockerfile and YAML-based compose conversion. |
| Req 7 | `services/build.py` plus `data/verify_fleet.py` (NEW, runs inside the container like `ros2_probe.py`) | Post-colcon checks. |
| Req 8 | `services/analysis.py`, `services/migration.py` | Outcome mapping, TODO resolution filtering. |

### Verified external details

Checked against current docs (Nav2, ros_gz jazzy, ros2/launch).

- **XML launch.** `on_exit="shutdown"` on a node is the ROS 1 `required="true"` equivalent. `$(eval ...)`, `$(var)`, `$(find-pkg-share)`, `$(command)` are supported. The existing `launch_rules._substitution` already maps `$(arg)` and `$(find)`. Include is `<include file="..."><arg name=".." value=".."/></include>`.
- **ros_gz_sim.** `ros_gz_sim gz_sim.launch.py` takes `gz_args` (`-r` runs, `-s` server only, then the world file). Spawn with `ros_gz_sim create` using `-world`, `-name`, `-file` (a path or a Fuel URL), and pose flags `-x -y -z -Y`.
- **ros_gz_bridge YAML.** A list of entries with `ros_topic_name`, `gz_topic_name`, `ros_type_name`, `gz_type_name`, `direction` (`GZ_TO_ROS`, `ROS_TO_GZ`, `BIDIRECTIONAL`). YAML supports no substitutions, so the per-robot file is generated with the robot name already resolved. Pass it as `config_file` on `ros_gz_bridge parameter_bridge`.
- **Nav2.** Parameters are nested under `<node>: ros__parameters:`. DWB is `plugin: "dwb_core::DWBLocalPlanner"` inside the `FollowPath` section of `controller_server`. `nav2_bringup` `navigation_launch.py` takes `namespace`, `params_file`, `use_sim_time`. AMCL keeps names such as `odom_frame_id`, `base_frame_id`, `global_frame_id`, `min_particles`, `max_particles`, `laser_max_range`, `update_min_d`, `update_min_a`. It adds `robot_model_type`, `scan_topic` and `set_initial_pose`.
- **Gazebo model path.** `GZ_SIM_RESOURCE_PATH` is the Harmonic search path. A colon-separated append in an ament environment hook is used.

### Key decisions

1. **One launch output per source, same base name, same package.** The ROS 2 file is `<name>.launch.xml`. All references to `<name>.launch` are rewritten in every Fleet file. The migrated `.launch` file is removed by the rename. A launch file that cannot be converted stays unchanged and becomes a TODO (3.15).
2. **Template placeholders use the variable name** (`/{cart}/amcl_pose`). They do not count as unresolved.
3. **Blocking nodes spin in a `MultiThreadedExecutor` on a daemon thread.** Sleep is `node.get_clock().sleep_for(Duration)`, so it follows simulated time.
4. **Anonymous node names** are `name_<random hex>` generated at run time, not at migration time.
5. **Vendored sources are data, not code.** The table is a frozen tuple of dataclass entries with validation at import.
6. **Post-build checks run in the container** through one script that prints a JSON report. `BuildService` parses it, as it already does for rosdep output.
7. **TODO resolution is recomputed, not tracked.** A TODO is open when its marker is still in the file at the start of the next stage. Resolved TODOs disappear because the stage rescans markers instead of reading the old report.

## Data Models

```python
@dataclass(frozen=True)
class VendoredPackage:
    name: str
    git_url: str
    branch: str
    commit: str                       # 40 lowercase hex
    overlay_files: tuple[str, ...]    # package-data relative paths

SOURCE_TABLE: dict[str, VendoredPackage]   # first entry: aws_robomaker_hospital_world
```

Entry: `https://github.com/aws-robotics/aws-robomaker-hospital-world`, branch `ros2`, commit `7161eb8448f5cba6a469da7a79ae5d660b0b7f58`.

Other shapes (reuse existing types):

- Templates are recorded in the analysis payload as `{"template": "/{cart}/amcl_pose", "variables": ["cart"]}` entries.
- TODOs use `TodoMarker`. Build check failures use `Diagnostic` with `path`, `line`, `cause`.
- `fleet.repos` is `repositories: {name: {type: git, url, version: <sha>}}`.
- Dependency class `vendored` is added to `DEPENDENCY_CLASSES` and rendered in both the analysis and changes output.
- Overlay files ship under `doctor_ros/data/overlays/aws_robomaker_hospital_world/`. They are a CMake patch file, a stdlib-only `fetch_fuel_models.py` and an environment hook template. Each is listed in `pyproject.toml` `force-include`.

### Core algorithms

- **World URI rewrite** `rewrite_model_uri(uri, provided_models) -> str`: if the model name is in `provided_models` (Fleet packages' `models/` dirs plus the vendored world's models and its CMake Fuel list), return the input. Otherwise return the Fuel URI `https://fuel.gazebosim.org/1.0/<owner>/models/<name>` (`OpenRobotics` is the owner for Classic stock models).
- **Bridge YAML** `bridge_entries(robot) -> list[dict]`: exactly five entries for cmd_vel (`ROS_TO_GZ`, `geometry_msgs/msg/Twist` to `gz.msgs.Twist`), odom (`GZ_TO_ROS`, `nav_msgs/msg/Odometry` to `gz.msgs.Odometry`), tf (`GZ_TO_ROS`, `tf2_msgs/msg/TFMessage` to `gz.msgs.Pose_V`), scan (`GZ_TO_ROS`, `sensor_msgs/msg/LaserScan` to `gz.msgs.LaserScan`), clock (`GZ_TO_ROS`, `rosgraph_msgs/msg/Clock` to `gz.msgs.Clock`).
- **Outcome** `outcome(open_count) -> "success" | "incomplete"` shared by analyze and migrate.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system. Properties bridge human-readable requirements and machine-verifiable guarantees.*

Hypothesis is already used in the repo (`.hypothesis/`). Config, YAML and Docker I/O, container steps and colcon itself are covered by example and integration tests, not properties.

### Property 1: Python migration is complete and valid

For any generated rospy node using constructs from criteria 1.1 to 1.8, the migrated source parses with `ast.parse`, contains no TODO comment, and every name it uses is defined or imported.

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.7, 1.8, 1.9**

### Property 2: Unsupported constructs are preserved and marked

For any file mixing supported constructs with one unsupported rospy call, the unsupported call is unchanged, the line above it holds a TODO, and the supported constructs are still converted.

**Validates: Requirements 1.10**

### Property 3: Blocking nodes get a background executor

For any file containing a Blocking_Node, the migrated source starts an executor thread before the first blocking call. For any file without one, no executor thread is emitted.

**Validates: Requirements 1.5, 1.6**

### Property 4: Topic templates

For any topic built from a `%`, `.format` or f-string over loop variables or parameters, the recorded template has one placeholder per variable in source order and the unresolved count is unchanged. For any topic built from another expression, the unresolved count rises by one and no template is recorded. Recording the same template twice yields one entry.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5**

### Property 5: Launch conversion round trip

For any valid ROS 1 launch file made of include, arg, param, rosparam, group ns, node (with `required`), the output parses as ROS 2 XML launch, has the same base name, keeps every arg and param name and value, and converting the output again changes nothing.

**Validates: Requirements 3.1, 3.2, 3.4, 3.6, 3.7**

### Property 6: Launch failures are isolated

For any set of launch files where some are malformed, the malformed ones are unchanged and listed as TODOs, and every well-formed one is converted.

**Validates: Requirements 3.5, 3.15**

### Property 7: Nav2 parameter mapping

For any move_base config, every key with a Nav2 mapping appears in the Nav2 params file with its original value, and every unmapped key is absent from it and present once in the TODO list with its source file.

**Validates: Requirements 3.10, 3.12, 3.13**

### Property 8: Rename leaves no stale references

For any Fleet where launch files are renamed, no file contains the old name after migration.

**Validates: Requirements 3.14**

### Property 9: Gazebo Classic elements are removed

For any URDF or xacro with Classic diff drive, laser or `Gazebo/<Color>` elements, the output contains none of them. The output has exactly one bridge entry each for cmd_vel, odom, tf, scan and clock. For any unparsable input, the input is unchanged and no output exists.

**Validates: Requirements 4.1, 4.2, 4.8**

### Property 10: World conversion

For any world SDF with a set of Classic model URIs and a set of provided models, each provided URI is unchanged, each other URI becomes a Fuel URI, and the sun and ground_plane models remain.

**Validates: Requirements 4.3, 4.4, 4.5**

### Property 11: gazebo_msgs mapping or TODO

For any gazebo_msgs usage, if a ros_gz mapping exists the usage is replaced. Otherwise the code is unchanged and the line above holds a TODO naming both the gazebo_msgs name and the ros_gz_bridge name.

**Validates: Requirements 4.6, 4.7**

### Property 12: Source table validity

For any entry in `SOURCE_TABLE`, the URL is non-empty, the commit matches `^[0-9a-f]{40}$`, and every overlay file exists in package data. For any Fleet depending on a vendored package, `fleet.repos` holds exactly that entry's URL and commit, and the dependency class is `vendored`, never `not on jazzy`.

**Validates: Requirements 5.1, 5.7, 5.8**

### Property 13: Docker conversion

For any Dockerfile, every FROM is the Jazzy base image, every mapped ros-noetic apt package is its ros-jazzy name, no catkin build command remains, and unmapped packages stay unchanged and are reported. For any compose file, no roscore service and no ROS_MASTER_URI remain, and no roslaunch command remains.

**Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**

### Property 14: Unparsable infrastructure files

For any unparsable Dockerfile or compose file, the file is unchanged, a parse error names it, and the other files are still converted.

**Validates: Requirements 6.6**

### Property 15: Scan finds banned references

For any Fleet tree with a known set of injected `rospy`, `actionlib` or `tf` references (not `tf2`, `tf2_ros`), the scan reports exactly those file and line pairs. For any tree with none, it reports none.

**Validates: Requirements 7.3, 7.4**

### Property 16: Verification verdict

For any combination of colcon exit code, py_compile failures, scan hits, launch parse failures and unresolved rosdep keys, the build reports success only when colcon exits 0 and all four counts are zero. Every failure is listed with its path.

**Validates: Requirements 7.1, 7.2, 7.5, 7.6, 7.7, 7.8, 7.9**

### Property 17: Outcome and TODO accounting

For any unresolved count or TODO count n, the outcome is `success` when n is 0 and `incomplete` otherwise, with n reported and n entries listed. For any migrated tree where a subset of TODO markers is removed, the next stage lists exactly the remaining ones.

**Validates: Requirements 8.1, 8.2, 8.3, 8.4, 8.5**

## Error Handling

- Every rule returns a `StructuredRuleResult` or `RuleResult` with status `todo` and a reason. It does not raise. `MigrationService` already converts exceptions into a `migration.rule.failure` TODO and continues.
- Parse failures leave the input untouched and write no output (3.15, 4.8, 6.6).
- Build prerequisites (clone, overlay apply, Fuel download) fail fast with a non-zero exit and a message naming the package, step or model. They run before colcon, so a partial workspace is never built.
- Post-build checks collect all failures before failing, so one run lists every offending path.
- Report schema stays `schema_version: 1`. Added fields are additive.

## Testing Strategy

Property tests use Hypothesis, at least 100 examples each (`@settings(max_examples=100)`), one test per property, tagged `# Feature: 12-full-convert, Property N: <title>`. Extend the existing test files (`test_python_rules`, `test_analysis`, `test_launch_rules`, `test_build`, `test_jazzy_dependencies`) and add `test_gazebo_rules.py`, `test_docker_rules.py`, `test_vendored_sources.py`, `test_verify_fleet.py`.

Example and integration tests cover:

- Each new conversion rule has at least one example test (8.7). Examples are taken from the hospital fleet files (move_base_hospital.launch, empty_world include, spawn_model).
- Overlay: Fuel download failure names the model (fake HTTP), environment hook appends and keeps existing entries.
- Builder: clone failure and overlay failure stop before colcon, using the existing fake process runner and fake containers.
- End-to-end on a copy of `examples/hospital_fleets` through the existing fixture-migration pattern: analyze `success`, migrate with only fleet-judgement TODOs, and a Jazzy container build when Docker is available (skipped otherwise, as the existing e2e tests do).
- The `examples/hospital_fleets` preservation test (`test_example_fleet_preservation.py`) keeps passing: migration runs on a copy.

## Delivery Constraints (for the tasks phase)

- Branch `full-convert` from `main`.
- Short, lazy commit messages.
- No scratch or temporary files in the repository.
- Keep README and `skills/*/SKILL.md` in sync with each behavior change (new outcome name, new rules, vendored packages, build checks).
- No version bump.
- Push the branch and open a PR. Do not merge it.
- List the remaining TODOs in the PR description.
