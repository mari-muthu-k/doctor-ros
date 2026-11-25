# Implementation Plan: Doctor ROS Fleet Config (F5)

## Overview

Implement F5 on top of the Spec 1 and Spec 2 foundation: a versioned `fleet-profile.yaml` with `provided`/`inferred`/`default` tags, a skeleton from the Fleet Interface, merge that keeps user and Kiro edits, provenance checks, documented defaults, schema validation, pure ROS map decoding, nav graph validation (connected, reachable starts and chargers, lanes inside the map and off occupied cells, supported task types), one deterministic Open-RMF generator, `assumptions.md` and `fleet-config.json` committed through `StageCommitter`, and the real `fleet_config` in the CLI and MCP server. All logic except the service is pure. The default test suite needs no Open-RMF, ROS or container runtime. No task calls a Language Model Service.

## Tasks

- [x] 1.1 Add the fleet profile models and the `fleet_config` stage boundary.
  - Create `domain/fleet_profile.py` with `Tagged`, the section models, `RobotProfile`, `UnsupportedRule`, `FleetProfile`, `ValidationFailure`, `FleetConfigRequest` and `FleetConfigResult`, plus `load_profile` (safe YAML via `YamlParser`) and `to_dict`/`from_dict`.
  - Create `fleet/emit.py` (sorted keys, block style, LF, rounded shortest floats, sorted-key JSON) and `dump_profile` on top of it.
  - Add stage `fleet_config` to `ArtifactPolicy` (exact `fleet-profile.yaml`, `assumptions.md`, `fleet-config.json`; prefix `migration/fleet/rmf/`) and to `StageCommitter.STAGES`, validating pending paths as for `verify`. Add `remove(path)` to the `FileSystem` port, adapter and fake.
  - Tests: profile round trips; `dump_profile(load_profile(x))` stable; emitter byte stability across key-order permutations; ArtifactPolicy allow/reject cases (`fleet-interface.yaml` rejected for `fleet_config`); a fake-Git commit that stages a deletion under `rmf/`.
  - _Requirements: 2.6, 4.4, 8.1_

- [x] 2.1 Implement the skeleton and the profile merge.
  - Implement `fleet/skeleton.py`: robots, namespaces, `navigation_stack: ros1_move_base`, state-topic candidates by message type, levels from map YAML inventory entries, and waypoints from mission YAML in the documented shape, each `inferred` with its Fleet Interface, endpoint or file source.
  - Implement `fleet/merge.py`, keyed by robot id, waypoint name, lane ends, level and door name, with the `robot_not_in_fleet_interface` warning.
  - Tests: skeleton from a one-robot and a two-robot Fleet Interface share one code path and schema; mission files of other shapes add no waypoints; property 1.
  - _Requirements: 1.2, 1.6, 2.1, 2.2, 2.5, 8.6_

- [x] 3.1 Implement provenance checks and defaults.
  - Implement `fleet/provenance.py` over `repo_paths` and `config_inputs` with `provided_source_invalid`, `inferred_source_missing`, `inferred_source_not_found` and `default_value_modified`.
  - Implement `fleet/defaults.py` with the `DEFAULTS` table and `apply_defaults`, covering the state topics, task types, charger per robot, 20% recharge, start at charger, single level with identity transform, no doors, e-stop pause, two-way lanes between consecutive waypoints, fleet physics, `waypoints_missing` and `charger_missing`.
  - Tests: properties 2, 3 and 4; a profile with values written by Kiro from a spreadsheet keeps them and only checks tags; no default writes a coordinate.
  - _Requirements: 1.5, 2.3, 2.4, 3.1, 3.2, 3.3, 3.4, 3.5, 3.6_

- [x] 4.1 Implement schema validation.
  - Implement `fleet/schema.py`: schema name and version, types, enums, ranges and references (lane ends, start, charger, levels, door lanes), returning every error with its field path.
  - Tests: each error kind with its field path; a minimal profile that is valid only after defaults passes after `apply_defaults` and is not rejected for fields absent before defaults.
  - _Requirements: 2.6, 4.1, 7.6_

- [x] 5.1 Implement ROS map decoding and frame transforms.
  - Implement `fleet/maps.py`: ROS map YAML fields, binary and ASCII PGM decoding, the occupancy rule with `negate` and `occupied_thresh`, `world_to_cell`/`cell_to_world` with origin yaw, robot-to-level transforms, and `map_image_unsupported`.
  - Tests: property 6; P2 and P5 of the same image decode equally; `negate` flips occupancy; a PNG map gives `map_image_unsupported`.
  - _Requirements: 4.5, 5.4_

- [x] 6.1 Implement the nav graph and fleet validation.
  - Implement `fleet/graph.py` (sorted vertices, directed edges, closed lanes kept) and `fleet/validate.py` (weak connectivity per level, start ↔ charger reachability over open directed lanes, supercover rasterization with `lane_outside_map` and `lane_crosses_occupied` including sorted cells, and `SUPPORTED_TASK_TYPES`).
  - Tests: properties 7 and 8; a one-way lane that makes a charger unreachable is reported; an unsupported task type is reported; failures are sorted and complete.
  - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5_

- [x] 7.1 Implement the Open-RMF generator.
  - Pin the key names of `fleet_adapter.yaml`, `<fleet>.building.yaml` and `nav_graphs/<fleet>.yaml` against the Open-RMF Jazzy `rmf_demos` reference files and record the reference versions in a module docstring.
  - Implement `fleet/generate.py`: the `rmf_fleet` block, task capabilities, chargers, `reference_coordinates` from transforms, the per-robot `doctor_ros` block (navigation stack, state topics, e-stop, manual mode), building map levels, vertices, lanes and doors, nav graph vertices and directed lanes with speed limits and doors, `lane_closures.yaml` and the `maps/` copies.
  - Tests: property 5; golden files for the fixture profile; a mixed ROS 1 / ROS 2 fleet keeps each robot's stack; a closed lane stays in the graph and appears in `lane_closures.yaml`.
  - _Requirements: 4.2, 4.3, 4.4, 4.5, 4.6_

- [x] 8.1 Implement the assumptions and status renderers.
  - Implement `fleet/render.py`: `assumptions.md` (counts, inferred table, defaults table with basis text, unsupported rules, outcome and blocking diagnostics, the no-profile case) and `fleet-config.json` (outcome, hashes, generated paths, validation failures, counts, diagnostic codes).
  - Tests: property 10; byte-identical rendering on repeat; an unsupported lift rule is listed with `not_in_profile_schema_v1` and absent from every generated file.
  - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6_

- [x] 9.1 Implement `FleetConfigService` and the stage commit.
  - Orchestrate the design flow: branch check, Fleet Interface, config inputs, inventory and mission parsing, skeleton, merge, provenance, defaults, schema, maps, validation, generation, removal of stale `rmf/` files, writes and one `fleet_config` commit per outcome.
  - Tests with fakes: missing analysis commits `failure` pointing at `analyze`; a missing profile writes the skeleton, generates nothing and commits `failure`; a provenance error commits `failure` with the error; a validation failure after a successful run removes the old `rmf/` files in the same commit (property 9); a rerun keeps profile edits and is byte-identical; property 11; config paths outside the repository are rejected; the source documents behind `--config` are never read.
  - _Requirements: 1.1, 1.3, 1.4, 1.5, 2.1, 2.3, 2.5, 4.1, 5.6, 6.1, 8.1, 8.2, 8.3, 8.4, 8.5, 8.6_

- [x] 10.1 Replace the fleet-config scope stub in the CLI and MCP server.
  - Add repeatable `--config` to `doctor-ros fleet-config` and `config_paths` to the MCP `fleet_config` schema. Remove `fleet-config` from `SCOPE_COMMANDS` and `fleet_config` from `_SCOPE_TO_CLI`. Add `fleet_config` to both `ServiceContainer`s and update the tool description.
  - Map the outcome to an exit code (0 only for `success`) and serialize the shared payload. Keep `deploy` on `ScopeStatusProvider`.
  - Tests: property 12; exact six-command and six-tool surfaces unchanged; `deploy` still returns the scope status; no Language Model Service access; update the Spec 1 and Spec 2 tests that asserted the fleet-config scope status.
  - _Requirements: 1.3, 1.4, 7.1, 7.2, 7.3, 7.4, 7.5, 7.6_

- [x] 11.1 Add the fleet fixture and the end-to-end checkpoint.
  - Create `tests/fixtures/fleet/`: a two-robot Fleet Interface, an `analysis.json` inventory, a small PGM map with a wall and its YAML, mission YAML with waypoints, and complete, minimal (defaults only), provenance-broken, disconnected, wall-crossing and unsupported-task profiles.
  - Add a default-suite end-to-end test: in a temporary Git repo, run `doctor-ros analyze`, then `fleet-config` (skeleton, failure), fill the profile as Kiro would, rerun `fleet-config` (success), break a lane through the wall and rerun (failure, `rmf/` removed). Assert the artifacts, the `fleet_config` commits on the migration branch, an untouched source branch, a clean tree and `deploy` still on the scope status.
  - Tests: each broken profile gives its named failure; the original fixture bytes are unchanged.
  - _Requirements: 1.1–8.6_

- [x] 12.1 Add the opt-in Open-RMF container check.
  - Register the `rmf_containers` marker and add it to the default exclusion next to `ros_containers`. Under the marker, load the generated building map with `rmf_building_map_tools` and the fleet adapter config and nav graph with the Open-RMF Jazzy parsers in a container; skip with a reason when Docker/Podman is absent.
  - Tests: the default `pytest` run collects no `rmf_containers` test; `pytest -m rmf_containers` selects only these tests.
  - _Requirements: 4.2, 4.3_

## Notes

- All implementation and test sub-tasks are required.
- Pure functions (tasks 1–8) have no I/O; the service and adapters depend on them, never the reverse.
- Open-RMF container tests run only with `pytest -m rmf_containers`.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1", "3.1", "5.1"] },
    { "id": 2, "tasks": ["4.1", "6.1"] },
    { "id": 3, "tasks": ["7.1", "8.1"] },
    { "id": 4, "tasks": ["9.1"] },
    { "id": 5, "tasks": ["10.1"] },
    { "id": 6, "tasks": ["11.1", "12.1"] }
  ]
}
```
