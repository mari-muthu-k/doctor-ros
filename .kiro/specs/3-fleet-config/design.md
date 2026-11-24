# Design Document: Doctor ROS Fleet Config (F5)

## Overview

This design covers only F5 and its CLI/MCP exposure under F10. `fleet_config` turns the recorded Fleet Interface and a reviewed Doctor ROS summary, `migration/fleet/fleet-profile.yaml`, into Open-RMF configuration under `migration/fleet/rmf/`. A single robot is a fleet of one and uses the same profile, generator, validation and commit path.

Kiro (or the user) fills `fleet-profile.yaml` from whatever documents the user has. The tool never parses spreadsheets or free-form documents; it reads only the profile, the Fleet Interface, `migration/analysis.json`, structured mission YAML in the repository and ROS map files. Kiro never writes Open-RMF files; one deterministic generator does. Deploy, packaging, steering, the fleet demo, HTML reporting and AWS are out of scope. No code in this design calls a Language Model Service.

The design reuses: `FileSystem`, `GitRepository`, the `YamlParser` port, `StageContextLoader`, `StageCommitter`, `ArtifactPolicy`, the Fleet Interface models (`FleetInterface`, `RobotInterface`, `InterfaceEndpoint`, `FleetConfigRecord`) with `fleet_interface_from_dict` from `services/baseline.py`, the `migration/analysis.json` inventory (already read by `verification/topics_draft.py`), `Diagnostic`/`ServiceResult`, and the Spec 2 patterns: pure functions in their own package, a single orchestrating service, deterministic renderers without timestamps or host paths, one commit per outcome. It replaces the `fleet-config` scope stub in `cli.py` and `mcp_server.py`; `deploy` keeps `ScopeStatusProvider`.

Design rules:

1. Profile merge, provenance checks, default application, schema validation, map decoding, nav graph building, fleet validation, generation and rendering are pure functions over domain models and bytes.
2. Identical profile and map bytes give byte-identical output files.
3. Rules Open-RMF cannot express are listed as `unsupported` in `assumptions.md` and are never generated or approximated.
4. The default test suite needs no Open-RMF, ROS or container runtime.

## Architecture

```text
  doctor-ros fleet-config (CLI)      MCP tool "fleet_config"
              \                          /
               +--- FleetConfigService --+            (services/fleet_config.py)
                      |              |
            FileSystem, YamlParser   pure pipeline (fleet/*)
                      |                skeleton -> merge -> provenance -> defaults
               StageCommitter          -> schema -> maps -> graph -> validate
                                       -> generate -> emit / assumptions
```

`FleetConfigService` does all I/O: it reads inputs as text and bytes, calls the pure pipeline, writes the results and commits once. The pipeline never touches the filesystem; checks that need repository facts receive them as a `frozenset` of existing repository paths.

## Package structure

```text
src/doctor_ros/
  domain/
    fleet_profile.py     # Tagged, profile sections, FleetConfigRequest/Result, load/dump
    paths.py             # ArtifactPolicy gains stage "fleet_config"
  fleet/                 # pure functions only, no I/O
    skeleton.py          # skeleton profile from Fleet Interface + inventory + mission waypoints
    merge.py             # existing profile wins, skeleton only adds
    provenance.py        # provided / inferred / default checks
    defaults.py          # DEFAULTS table + apply_defaults
    schema.py            # structural and reference validation
    maps.py              # ROS map YAML + PGM decoding, MapGrid, frame transforms
    graph.py             # NavGraph per level from the profile
    validate.py          # connectivity, reachability, lanes in map, task types
    generate.py          # Open-RMF documents as plain data
    emit.py              # deterministic YAML/JSON bytes
    render.py            # assumptions.md and fleet-config.json
  ports/filesystem.py    # + remove(path) on the port, adapter and fake
  services/
    fleet_config.py      # FleetConfigService
    staging.py           # STAGES gains "fleet_config"
  cli.py, mcp_server.py  # real fleet_config replaces the scope stub
```

## Components and Interfaces

```python
@dataclass(frozen=True)
class FleetConfigRequest:
    context: StageContext
    config_paths: tuple[str, ...] = ()     # repository-relative; CLI --config, MCP config_paths

class FleetConfigService(Protocol):
    def fleet_config(self, request: FleetConfigRequest) -> FleetConfigResult: ...
```

`FleetConfigResult(ServiceResult)` adds `profile_path`, `generated: tuple[str, ...]`, `validation: tuple[ValidationFailure, ...]`, `counts: Mapping[str, int]` and `unsupported: tuple[UnsupportedRule, ...]`.

Config paths must normalize inside the repository (`normalize_repository_relative_path`), so provenance sources stay portable and no host path reaches an artifact. A path outside the repository gives `config_path_outside_repository`; a missing file gives `config_path_missing`. The config inputs are the request paths plus every resolved `FleetConfigRecord.path` in the Fleet Interface. The tool only checks that these files exist; it never reads them.

## Data Models

`domain/fleet_profile.py`. Every leaf value, and every list item as a whole, is a `Tagged`:

```python
Provenance = Literal["provided", "inferred", "default"]

@dataclass(frozen=True)
class Tagged(Generic[T]):
    value: T
    provenance: Provenance
    source: str | None = None    # provided: config path; inferred: repo path[#fragment|:line]
    basis: str | None = None     # default: key into DEFAULTS
```

Profile schema (`schema: doctor-ros/fleet-profile`, `version: 1`). It is a Doctor ROS format, not an Open-RMF one. Sections follow the six F5 areas:

| Section | Fields |
| --- | --- |
| `fleet` | `name`, physical limits (`linear`, `angular`, `footprint`, `vicinity`, `reversible`), battery and mechanical system |
| `traffic` | `waypoints[]` (`name`, `level`, `x`, `y`), `lanes[]` (`from`, `to`, `bidirectional`, `speed_limit`, `closed`) |
| `state_tracking` | per robot: `odometry_topic`, `battery_topic`, `mode_topic` |
| `tasks` | `task_types[]` |
| `charging` | per robot: `charger`; fleet: `recharge_threshold`, `recharge_soc` |
| `maps` | `levels[]` (`name`, `map_file`, `elevation`); per robot: `level`, `transform` (`tx`, `ty`, `yaw`, `scale`) |
| `access` | `doors[]` (`name`, `lane`, `type`), `emergency_stop`, `manual_mode_topic` |
| `robots[]` | `id` (structural key, untagged), `namespace`, `navigation_stack` (`ros1_move_base`, `ros2_nav2`), `start` |
| `unsupported_rules[]` | `area`, `description`, `reason` (`not_expressible_in_open_rmf`, `not_in_profile_schema_v1`) |

Kiro places a rule it cannot map to a schema field in `unsupported_rules`; the tool never generates those entries. Lifts and charging windows are not in schema v1 and go there with reason `not_in_profile_schema_v1`, so they are never mislabeled as impossible in Open-RMF.

Waypoint coordinates are in the ROS map frame of their level's `map_file`. A robot `transform` maps that robot's own map frame into the level frame; the default is identity.

## Profile lifecycle (Requirements 1, 2, 3)

**Skeleton.** `skeleton(fleet, inventory, missions) -> FleetProfile` writes only `inferred` values with a source. Per robot: `namespace` (`migration/fleet/fleet-interface.yaml#robots/<id>/namespace`), `navigation_stack: ros1_move_base` (the Fleet Interface describes the ROS 1 code), and topic candidates from the robot's endpoints by message type (`nav_msgs/Odometry`, `sensor_msgs/BatteryState`) with the endpoint's `source_location`. Levels come from `map` inventory entries that are map YAML files. Waypoints come from mission YAML files in the inventory that match the documented shape `waypoints: [{name, x, y}]`, tagged with the mission path. Other mission shapes are left for Kiro.

**Merge.** `merge(existing, skeleton)` is matched by robot `id`, waypoint `name`, lane `(from, to)`, level `name` and door `name`. Every field present in `existing` wins; the skeleton only adds missing entries. `merge(p, p) == p`. A profile robot that is absent from the Fleet Interface is kept and reported as the warning `robot_not_in_fleet_interface`.

**Provenance.** `check_provenance(profile, repo_paths, config_inputs) -> tuple[ProvenanceError, ...]` runs before schema validation:

- `provided` needs a `source` in `config_inputs` that exists.
- `inferred` needs a `source` whose path part is repository-relative, exists in `repo_paths`, and is not the profile itself. A missing source gives `inferred_source_missing`.
- `default` needs a `basis` key in `DEFAULTS` and a value equal to that default. An edited default gives `default_value_modified`, asking the user to retag the value as `provided`.

**Defaults.** `apply_defaults(profile, fleet) -> FleetProfile | DefaultsError` fills only unset required fields and tags them `default` with a basis key. The `DEFAULTS` table is the documentation and is rendered into `assumptions.md`:

| Basis key | Value |
| --- | --- |
| `state_from_analyzed_topics` | odometry, battery and mode topics chosen by message type from the robot's analyzed endpoints |
| `task_types` | `patrol`, `go-to-place` |
| `charger_per_robot` | one charger per robot: the waypoint named `<robot_id>_charger`, else the robot's only waypoint flagged as a charger in a mission |
| `recharge_threshold` | 0.20 (recharge at 20%), `recharge_soc` 1.0 |
| `start_at_charger` | the robot starts at its charger |
| `single_level` | one level, identity transform |
| `no_doors` | no doors |
| `estop_pause` | emergency stop pauses the robot |
| `two_way_lanes` | two-way lanes between consecutive waypoints of each source sequence (each mission file, then the profile order), deduplicated |
| `fleet_physics` | documented limits, footprint, battery, mechanical and power values |
| `fleet_settings` | park when idle, account for battery drain, publish fleet state at 10 Hz |
| `fleet_name` | fleet name `fleet` |

Defaults never create waypoints or coordinates. With no lanes and no waypoints, `apply_defaults` returns `waypoints_missing`. With no charger candidate, it returns `charger_missing` for that robot. Both ask the operator for the data. `apply_defaults` is idempotent and never changes a `provided` or `inferred` value.

**Schema.** `validate_schema(profile) -> tuple[SchemaError, ...]` checks the schema name and version, types, enums, ranges (0 < threshold ≤ soc ≤ 1, speeds > 0, scale > 0), and references: lane ends, robot `start` and `charger` name existing waypoints; waypoint and robot `level` name existing levels; door lanes exist. Per Requirement 7.6, a field that is absent before defaults is never an error by itself.

The profile is rewritten only when the merge or defaults change its content. YAML comments are not preserved; the values are. `dump_profile` uses the same emitter as the generator, so an unchanged profile stays byte-identical.

## Maps (Requirement 4.5, 5.4)

`load_map(map_yaml_text, image_bytes) -> MapGrid` decodes ROS map YAML (`image`, `resolution`, `origin [x, y, yaw]`, `negate`, `occupied_thresh`) and binary or ASCII PGM (P5/P2) in pure Python. Other image formats give `map_image_unsupported` with the file path and fail validation; nothing is skipped. A cell is occupied when its occupancy probability (`(255 - v) / 255`, or `v / 255` with `negate: 1`) exceeds `occupied_thresh`.

`world_to_cell(grid, x, y)` applies the inverse origin rotation, `col = floor(dx / res)`, `row = height - 1 - floor(dy / res)`. `cell_to_world` is its inverse at the cell centre. Open-RMF coordinates for a level are its map-frame metres, so the resolution and origin of each map file fix the generated coordinates.

## Nav graph and validation (Requirement 5)

`build_graph(profile) -> dict[level, NavGraph]`: vertices are waypoints in sorted name order, and each lane gives one directed edge, or two when `bidirectional`. Closed lanes stay in the graph and are listed for the runtime closure file (see generation).

`validate(profile, graphs, grids) -> tuple[ValidationFailure, ...]` runs every check and returns all failures, sorted by `(check, element)`. Each `ValidationFailure` has `check`, `element`, `detail` and `cells`.

- **Connected.** Each level's graph is one weakly connected component. Otherwise the failure names every component except the largest by its vertices.
- **Reachable.** Each robot's `start` and `charger` are graph vertices on the robot's level, the charger is reachable from the start along directed open lanes, and the start from the charger. A failure names the robot and the unreachable vertex.
- **Lanes inside the map.** Each lane is rasterized over its level's grid with a supercover line. Any cell outside the image gives `lane_outside_map`, and occupied cells give `lane_crosses_occupied`. Both name the lane `(from, to)`, the map file and the sorted `(row, col)` cells.
- **Task types.** Each type must be in `SUPPORTED_TASK_TYPES = {patrol, go-to-place, delivery}`, the types the generator maps to Open-RMF task capabilities. Others give `unsupported_task_type`.

Any failure blocks generation (Requirement 5.6).

## Generation (Requirement 4)

`generate(profile, grids, map_bytes) -> Mapping[str, bytes]` returns the full output tree under `migration/fleet/rmf/`. The layout follows the Open-RMF Jazzy `rmf_demos` conventions:

- `fleet_adapter.yaml`: `rmf_fleet` with `name`, `limits`, `profile`, `reversible`, `battery_system`, `mechanical_system`, `recharge_threshold`, `recharge_soc`, `task_capabilities` (`patrol` → `loop: true`, `delivery` → `delivery: true`; `go-to-place` needs no flag) and `robots.<id>.charger`. `reference_coordinates.<level>` holds four `rmf`/`robot` point pairs computed from each robot transform. A per-robot `doctor_ros` block carries the `navigation_stack`, the state topics, the `emergency_stop` behavior and the `manual_mode_topic` for the Spec 4 adapter, so ROS 1 and ROS 2 robots keep their own stack (Requirement 4.6).
- `<fleet>.building.yaml`: levels with elevation, a drawing reference to the copied map image, vertices in map-frame metres, lanes, and doors.
- `nav_graphs/<fleet>.yaml`: per level `vertices: [[x, y, {name, is_charger, is_parking_spot}]]` and directed `lanes: [[i, j, {speed_limit, door_name?}]]`.
- `lane_closures.yaml`: indices of `closed` lanes for a startup lane-closure request. The lanes stay in the graph, so the closure is reversible and not worked around.
- `maps/<level>.pgm`: byte copy of each level image.

`emit.py` writes YAML with sorted keys, block style, LF line endings, a trailing newline and floats in shortest round-trip `repr` after rounding to 6 decimals. JSON uses `sort_keys=True, indent=2`. Outputs contain no timestamps, host paths or tool version.

## Assumptions and stage status (Requirement 6)

`render_assumptions(profile, unsupported, outcome, diagnostics) -> str` writes `migration/fleet/assumptions.md` for every outcome. It holds the counts of `provided`, `inferred` and `default` values, a table of inferred values (field path, value, source), a table of defaults (field path, value, basis text from `DEFAULTS`), the `unsupported_rules` with area, description, reason and provenance, and the outcome with its blocking diagnostics. When no profile exists yet, the counts are zero and the outcome section explains the next step.

`render_status(...) -> str` writes `migration/fleet/fleet-config.json`: `schema_version`, `outcome`, the profile sha256, input map file sha256s, generated paths with sha256, validation failures, counts and diagnostic codes.

## FleetConfigService flow

1. Load the context (adapters use `StageContextLoader`) and call `StageCommitter._ensure_migration_branch(context, "fleet_config")`.
2. Read the Fleet Interface. If it is missing or invalid, record `fleet_interface_missing` ("run analyze"), remove `rmf/`, write assumptions and status, and commit `failure` (Requirements 1.1, 8.2).
3. Resolve the config inputs; a bad path is a request failure that is committed the same way.
4. Read the `analysis.json` inventory and parse matching mission YAML with `YamlParser`, then build the skeleton.
5. If the profile does not exist: write the skeleton, remove `rmf/`, write assumptions and status, and commit `failure` with `fleet_profile_missing` (Requirements 2.1, 7.6).
6. Parse the profile, merge, check provenance, apply defaults and validate the schema. The first stage with errors stops the flow with `profile_provenance_invalid`, `defaults_unresolved` or `profile_schema_invalid`.
7. Read each level's map YAML and image bytes, then build grids, graphs and run `validate`. On failures: `fleet_validation_failed`.
8. On success, generate the output tree, remove every file under `migration/fleet/rmf/` that is not in it, and write the new files.
9. Write the profile (if changed), `assumptions.md` and `fleet-config.json`, and commit once with stage `fleet_config`.

On every failure after step 2, all existing files under `migration/fleet/rmf/` are removed in the same commit, so no failed or stale output sits next to valid-looking files (Requirement 8.4). Removal uses the new `FileSystem.remove`, and `StageCommitter` stages the deletions. Commit outcome: `success` only when files were generated, otherwise `failure`. The CLI exits 0 only for `success`.

## CLI and MCP (Requirement 7)

`doctor-ros fleet-config [--repository PATH] [--state PATH] [--config PATH ...] [--json]`

The MCP tool `fleet_config` takes `config_paths` (a list of strings) plus the common `repository` and `state`. Both adapters build a `FleetConfigRequest` and call the shared `FleetConfigService`. `fleet-config` is removed from `SCOPE_COMMANDS`, and `fleet_config` from `_SCOPE_TO_CLI`. Both `ServiceContainer`s gain `fleet_config`, and the tool description changes. Both serialize the same payload: `outcome`, `profile_path`, `generated`, `validation`, `counts`, `unsupported`, `artifact_paths`, `diagnostics` and `committed`. The Spec 1 and Spec 2 tests that asserted the fleet-config scope status are updated, and the deploy assertions are kept.

## Artifact and commit policy

`ArtifactPolicy` gains stage `fleet_config` with exact paths `migration/fleet/fleet-profile.yaml`, `migration/fleet/assumptions.md` and `migration/fleet/fleet-config.json`, plus the prefix `migration/fleet/rmf/`. `fleet-interface.yaml` stays analyze-only. `StageCommitter.STAGES` gains `fleet_config`, and pending paths are validated against the allow-list as for `verify`. Nothing outside `migration/fleet/` is written. Commit message: `fleet_config: <outcome>`.

## Error Handling

New diagnostic codes: `fleet_interface_missing`, `fleet_interface_invalid`, `config_path_missing`, `config_path_outside_repository`, `fleet_profile_missing`, `fleet_profile_invalid_yaml`, `profile_provenance_invalid` (per-value `provenance_invalid`, `provided_source_invalid`, `inferred_source_missing`, `inferred_source_not_found`, `default_basis_unknown`, `default_value_modified`), `defaults_unresolved` (`waypoints_missing`, `charger_missing`), `profile_schema_invalid`, `map_file_missing`, `map_image_unsupported`, `fleet_validation_failed`, `robot_not_in_fleet_interface` (warning) and `artifact_write_failed`. Each carries the profile field path or file in `path` and the element in `configured_value`. A dirty tree fails before any write, as in Spec 1.

## Testing strategy

The default suite needs no Open-RMF, ROS or container runtime. Pure functions get example and Hypothesis property tests (100+ cases, tag `Feature: fleet-config, Property N`). The service is tested with the Spec 1 fake Git and filesystem. Fixture `tests/fixtures/fleet/` holds a two-robot Fleet Interface, an `analysis.json` inventory, a small PGM map with a wall, mission YAML with waypoints, and complete, minimal and broken profiles. Opt-in marker `rmf_containers` (excluded by default like `ros_containers`) loads the generated files with `rmf_building_map_tools` and the fleet adapter config parser in an Open-RMF Jazzy container.

## Correctness Properties

1. **Merge preserves edits.** For any existing profile and skeleton, every field present in `existing` is unchanged in `merge`, and `merge(p, p) == p`. *Validates 2.3, 2.5, 8.6*
2. **Defaults fill only gaps.** For any profile, `apply_defaults` changes no `provided` or `inferred` value, tags every filled value `default` with a known basis, and is idempotent. *Validates 2.3, 3.3*
3. **Provenance.** An `inferred` value without an existing repository source, a `provided` value whose source is not a config input, and a `default` value that differs from its basis are each rejected, naming the field. *Validates 2.4, 3.1, 3.2, 3.5*
4. **No invented waypoints.** For any profile and missions, every default lane joins two existing waypoints, and with no waypoints `apply_defaults` fails with `waypoints_missing`. *Validates 3.6*
5. **Determinism.** For any valid profile, `generate` is byte-identical across calls and across permutations of mapping key and list order in the input profile. *Validates 4.2, 4.4*
6. **Map frame.** For any resolution, origin and yaw, `cell_to_world(world_to_cell(p))` is within `resolution·√2/2` of `p`, and generated vertex coordinates equal the profile's map-frame metres. *Validates 4.5*
7. **Connectivity and reachability.** For any random graph, `validate` reports `disconnected` exactly when the graph has more than one weak component. Removing the only path between a start and its charger reports that robot. *Validates 5.2, 5.3*
8. **Lane raster.** On a free grid an in-bounds lane passes. Marking one cell of its supercover occupied reports exactly that cell. Moving an end outside the image reports `lane_outside_map`. *Validates 5.4*
9. **Gate.** For any profile with at least one validation failure, no file under `migration/fleet/rmf/` exists after the run, and each failure names its element. *Validates 5.1, 5.5, 5.6, 8.4*
10. **Assumptions.** The counts in `assumptions.md` equal the tag counts in the profile, every inferred and default value is listed once, and no `unsupported_rules` entry appears in any generated file. *Validates 6.2–6.6*
11. **Fleet of one.** A one-robot fleet produces the same file set and schemas as a multi-robot fleet, and its robot entries equal those of the same robot in a larger fleet with the same shared data. *Validates 1.6, 8.5*
12. **Adapter parity.** For equivalent arguments and fakes, CLI and MCP call `FleetConfigService` once with equal `FleetConfigRequest`s and emit equal payloads. Neither touches a Language Model Service. *Validates 7.1–7.5*

## Open questions

- The exact Open-RMF Jazzy key names for the building map coordinate system and the fleet adapter config are pinned in task 8.1 against the `rmf_demos` reference files and checked by the `rmf_containers` test.
- Charging windows go to `unsupported_rules` in schema v1. If `rmf_charging_schedule` is adopted later, they move into the schema.
