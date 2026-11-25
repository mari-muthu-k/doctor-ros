# Implementation Plan: Doctor ROS Deploy, Packaging, Fleet Demo and Report (F6, F7, F8, F11)

## Overview

This plan builds F6, F7, F8 and F11 on the Spec 1–3 foundation. `deploy` gates on a fresh successful `fleet_config` and a PASS or PARTIAL verdict per robot, and rejects `target: aws` for Spec 5. It writes `deploy-settings.yaml` with `provided`/`default` tags, a ros1_bridge mapping per pending robot, `dds/fleet.env`, QoS override files, a one-robot-at-a-time rollout plan with rollback, and the demo compose project. All of these go under `migration/deploy/` and are committed through `StageCommitter`. `deploy` replaces the last scope stub in the CLI and MCP server. The Power ships in the Agent Plugins format (`plugin.json`, `mcp.json`, `skills/`, `dev.kiro/` steering and the bounded verify self-repair hook). `migration/report.html` is regenerated and committed after every stage commit. All logic except the services is pure. The default suite needs no Docker, ROS or Open-RMF, and no task calls a Language Model Service.

## Tasks

- [x] 1.1 Add the deploy and report models and stage boundaries.
  - Create `domain/deploy.py` with `DeployTarget`, `DeployRequest`, `RobotGate`, `BridgeEntry`, `QosChoice`, `UnsupportedEntry`, `RolloutStep`, `DemoPhase` and `DeployResult`, with `to_dict`/`from_dict` and the path constants under `migration/deploy/`.
  - Add stage `deploy` (prefix `migration/deploy/` only) and stage `report` (exact `migration/report.html`) to `ArtifactPolicy`. Add both to `StageCommitter.STAGES` and `_BOUNDED_PENDING_STAGES`. Add the keyword-only `message` override to `commit`.
  - Tests: serialization round trips; ArtifactPolicy allow and reject cases (`migration/fleet/rmf/x` rejected for `deploy`, everything except `migration/report.html` rejected for `report`); a fake-Git `report` commit with a custom message; existing commit messages unchanged.
  - _Requirements: 5.1, 8.6_

- [x] 2.1 Implement the deploy settings.
  - Implement `deploy/settings.py`: the `SETTINGS_DEFAULTS` table with basis keys, `skeleton(profile)`, `merge(existing, skeleton)` with the `robot_not_in_profile` warning, and `validate(settings, gates)` with every per-field code and its field path. Reuse `Tagged`, `iter_tagged` and `fleet/emit.py`.
  - Tests: property 4; each invalid field gives its code and path; domain IDs 0 and 101 pass and 102 fails; `rollout_order` that is not a permutation of the eligible pending robots fails; an edited `default` value gives `default_value_modified`; an unchanged file stays byte-identical.
  - _Requirements: 3.1, 3.2_

- [x] 3.1 Implement the deploy gate.
  - Implement `deploy/gate.py`: `fleet_config_required` and `fleet_config_stale` from `fleet-config.json` and the profile sha256, `verification_missing`, per-robot eligibility with `robot_not_verified`, PARTIAL watch items from soft failed criteria, the `navigation_stack` stack per robot, and the outcome rule.
  - Tests: property 1; property 2 at gate level; a robot missing from `verification.json` is blocked; a one-robot fleet uses the same result shape as a three-robot fleet.
  - _Requirements: 1.2, 1.3, 1.4, 1.5, 1.6_

- [x] 4.1 Implement the bridge mapping.
  - Pin the ros1_bridge `parameter_bridge` key names, per-entry QoS and private-namespace loading against the ros1_bridge README, and record the reference in a module docstring.
  - Implement `deploy/types.py` (standard-package type mapping, recorded `ros2_type` first) and `deploy/bridge.py`: entries from `topics.yaml` topic mappings, profile state, e-stop and manual-mode topics, and `move_base_simple/goal`, deduplicated and sorted, with directions, plus `ros1_bridge_actions_unsupported`, `type_mapping_missing` and `renamed_at_switch`.
  - Tests: property 3; golden `bridge/<id>.yaml` for the fixture; the `move_base` action mapping is unsupported and absent from the bridge; a renamed topic is bridged under the ROS 1 name and listed.
  - _Requirements: 2.1, 2.2, 2.3, 2.4_

- [x] 5.1 Implement the DDS environment and QoS profiles.
  - Implement `deploy/dds.py` (`dds/fleet.env` and `bridge/<id>.env` with sorted lines, peers joined with `;`, no `ROS_LOCALHOST_ONLY`) and `deploy/qos.py` (`choose_qos` with the three-level precedence and its source, the message-type defaults, and the `qos_overrides` documents). Make the bridge entries take their QoS from the same `QosChoice`.
  - Tests: property 5; each precedence level is chosen when the higher ones are absent; an incompatible verification pair is never used as a source; the bridge env equals `fleet.env` plus `ROS_MASTER_URI`.
  - _Requirements: 2.6, 3.3, 3.4, 3.5, 3.6_

- [x] 6.1 Implement the rollout plan and the deploy renderers.
  - Implement `deploy/rollout.py`: the step order (settings order, else PASS before PARTIAL by robot ID), preconditions, switch, health checks with the settings thresholds, rollback from the recorded source branch and baseline commit, the per-step fleet table, the after-success instructions, and the full-fleet rollback in reverse order.
  - Implement `deploy/render.py`: `rollout.md` (steps; switched, blocked, unsupported and renamed entries; defaults with basis) and `deploy.json` (outcome, target, input and output sha256s, gates, rollout, QoS sources, unsupported, diagnostic codes).
  - Tests: property 6; golden `rollout.md` and `deploy.json` for the fixture; PARTIAL watch items appear in the step; rendering is byte-identical on repeat.
  - _Requirements: 3.5, 4.1, 4.2, 4.3, 4.4, 4.5, 4.6_

- [x] 7.1 Implement `DeployService` and the deploy commit.
  - Orchestrate the design flow: `aws` rejection before any I/O, the branch check, input reads, gate, settings, `topics_missing`, bridge, DDS, QoS, rollout and demo files, stale-file removal under `migration/deploy/` (keeping the settings), writes, and one `deploy: <outcome>` commit.
  - Tests with fakes: `aws` writes and commits nothing; a missing, failed or stale fleet config commits `failure` and leaves only the settings and `deploy.json`; a FAIL robot gives `incomplete` with no step and a kept bridge; property 7; property 8 for deploy files; a rerun keeps edited settings.
  - _Requirements: 1.1, 1.2, 1.3, 1.6, 2.5, 3.1, 5.1, 5.2, 5.3, 5.6_

- [x] 8.1 Replace the deploy scope stub in the CLI and MCP server.
  - Add `--target {site,aws}` to `doctor-ros deploy` and `target` to the MCP `deploy` schema. Wire `DeployService` into both `ServiceContainer`s. Remove `SCOPE_COMMANDS`, `_SCOPE_TO_CLI`, the scope dispatch branches, the `scope` container field and `services/scope.py`. Serialize the shared payload and exit 0 only for `success`.
  - Tests: property 12; the exact six-command and six-tool surfaces are unchanged; no command or tool returns `scope_status`; the Spec 1–3 tests that asserted the deploy scope status now assert the real deploy.
  - _Requirements: 1.1, 5.4, 5.5, 5.6_

- [x] 9.1 Implement the pure report collector and renderer.
  - Implement `report/collect.py` (the eight artifact parsers with `not_run`, `unreadable` and `ok` states) and `report/render.py` (sections, inline `<style>`, no `<script>`, `#` anchors only, `html.escape`, sorted rows, a 200-row cap with a "N more" line, LF).
  - Tests: property 9 with Hypothesis strings that include `<script>` and `javascript:`; property 8 for the report; a missing and a broken artifact give their states; the only commit ID in the output is the baseline commit.
  - _Requirements: 8.2, 8.3, 8.4_

- [x] 10.1 Regenerate and commit the report after each stage commit.
  - Implement `services/report.py` `ReportRefresher` (read old bytes, render, no-op when unchanged, write, commit `report: <stage> <outcome>`, restore on any failure). Give `StageCommitter` the optional `report_refresher` and call it after every non-`report` commit, with the outcome in `data["report"]`. Give each service's default committer a refresher on that service's filesystem.
  - Tests: property 10; a refresh follows `analyze`, `migrate`, `build`, `verify`, `fleet_config` and `deploy` commits, including failure outcomes; an unchanged report makes no commit; an injected committer without a refresher behaves as before; update the Spec 1–3 tests whose commit counts change.
  - _Requirements: 8.1, 8.5, 8.6_

- [x] 11.1 Implement the demo generator.
  - Implement `deploy/demo.py`: phases from the gates and rollout (blocked robots stay on ROS 1), `phases.json`, and the `compose.yaml` document with the `rmf`, `<id>-ros1`, `<id>-bridge` and `<id>-ros2` services, the profiles `ros1-<id>` and `ros2-<id>`, relative mounts of `../../fleet/rmf`, `../bridge`, `../qos` and `../dds/fleet.env`, and the image names only. Copy the bundled demo scripts byte for byte into `demo/scripts/`.
  - Tests: one robot gives two phases; *n* steps give *n + 1* phases, each switching exactly one robot; the compose document has no absolute path and is byte-identical on repeat; the active profiles per phase match the fleet tables of the rollout.
  - _Requirements: 7.1, 7.2, 7.5, 7.6_

- [x] 12.1 Ship the demo images and scripts and add the opt-in demo test.
  - Pin the Open-RMF Jazzy launch file, the fleet-state topic and the `go-to-place` dispatch command against the released `rmf_demos` packages. Add `data/rmf-demo.Dockerfile`, `data/ros1-bridge.Dockerfile`, `data/demo_robot.py` (pure `step` plus ROS 1 and ROS 2 shims) and `data/demo_fleet_adapter.py` (easy full control over the `doctor_ros` block), with resource readers, `pyproject.toml` force-includes and `ImagePreparer` defaults.
  - Register the `fleet_demo` marker and add it to the default exclusion. Under the marker, prepare the images, run each phase with `compose --profile`, sample fleet states, dispatch one `go-to-place` task per switched robot, and skip with a reason when Docker or Podman is missing.
  - Tests: `demo_robot.step` reaches a goal at the linear limit without ROS installed; the wheel contains the new data files; the default `pytest` run collects no `fleet_demo` test; `pytest -m fleet_demo` selects only the demo test.
  - _Requirements: 7.3, 7.4, 7.5_

- [x] 13.1 Write the Kiro Power package.
  - Check kiro.dev for how a Power loads `dev.kiro/steering/` front-matter and `dev.kiro/hooks/`, and record the result in the `migrate-fleet` skill.
  - Write `plugin.json`, `mcp.json`, `skills/migrate-fleet/SKILL.md`, `skills/fill-fleet-profile/SKILL.md`, `skills/roll-out-fleet/SKILL.md`, `dev.kiro/steering/doctor-ros-rules.md` and `dev.kiro/hooks/verify-self-repair.json` as in the design. Add an "Install as a Kiro Power" section to the README.
  - Tests: covered by task 14.1.
  - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5_

- [x] 14.1 Test the Power package and the bounded self-repair contract.
  - Vendor the Agent Plugins 1.0.0 `plugin.schema.json` and `mcp.schema.json` under `tests/fixtures/power/`. Validate `plugin.json` and `mcp.json` offline: closed fields, name rules, `version == __version__`, `uvx` as a single token, `doctor-ros-mcp==<version>`, and no `env`, `disabled` or `autoApprove`.
  - Check every `SKILL.md` (name equals the directory, the description starts with a verb and is at most 1024 characters, all six tool names and the README CLI sentence appear across the skills), the steering rules, and the hook (valid triggers; the matcher matches `verify` and a namespaced verify tool but none of the other five tools; the prompt names `repair_allowed`, `repair_cycle` and the value of `MAX_REPAIR_ATTEMPTS`). Check that no package file contains an absolute path or secret.
  - Tests: property 11, a driver that follows the hook protocol against `VerifyService` with always-FAIL fakes.
  - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6_

- [x] 15.1 Add the deploy fixture and the end-to-end checkpoint.
  - Create `tests/fixtures/deploy/` from the Spec 3 fleet fixture: three robots, `verification.json` with PASS, PARTIAL and FAIL, `topics.yaml` with an action and a custom type, and a successful `fleet-config.json`.
  - Add a default-suite end-to-end test in a temporary Git repository. It runs `doctor-ros analyze`, `fleet-config` and `deploy` with the fixture verification, then `deploy --target aws`. It then marks step 1's robot `ros2_nav2`, runs `fleet-config` and `deploy` again, and finally breaks the profile and runs `deploy`.
  - The test asserts the `migration/deploy/` tree, the `deploy:` and `report:` commits on the migration branch, `report.html` contents after each stage, an untouched source branch, a clean tree, and unchanged fixture bytes.
  - Tests: as above; byte-identical deploy files and report across two fresh runs.
  - _Requirements: 1.1–8.6_

## Notes

- All implementation and test sub-tasks are required.
- The pure packages (`deploy/`, `report/`) have no I/O. Services and adapters depend on them, never the reverse.
- Container tests run only with `pytest -m fleet_demo` (and the existing `ros_containers`/`rmf_containers` markers).
- `target: aws` stays rejected until Spec 5.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1", "3.1", "9.1"] },
    { "id": 2, "tasks": ["4.1", "5.1", "10.1"] },
    { "id": 3, "tasks": ["6.1", "11.1"] },
    { "id": 4, "tasks": ["7.1", "12.1"] },
    { "id": 5, "tasks": ["8.1", "13.1"] },
    { "id": 6, "tasks": ["14.1", "15.1"] }
  ]
}
```
