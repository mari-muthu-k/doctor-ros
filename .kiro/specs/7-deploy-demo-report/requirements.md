# Requirements Document

## Introduction

This document defines Spec 4: Deploy (F6), Packaging (F7), Fleet Demo (F8) and Report (F11). It completes the fleet migration path. Deploy turns the verified robots and the generated Open-RMF configuration into on-site rollout files: a ros1_bridge mapping for robots still on ROS 1, DDS discovery and domain settings, QoS profiles and a plan that switches one robot at a time while the rest of the fleet keeps working. Packaging ships Doctor ROS as a Kiro Power. The fleet demo shows the rollout on a simulated Open-RMF fleet. The report collects every stage into one HTML file. A single robot is a fleet of one and uses the same flow. AWS deployment (F9) is Spec 5 and is not part of this spec.

## Glossary

- **Pending robot:** A robot whose fleet profile `navigation_stack` is `ros1_move_base`; it still runs ROS 1 and needs the bridge.
- **Switched robot:** A robot whose fleet profile `navigation_stack` is `ros2_nav2`.
- **Eligible robot:** A robot whose overall verdict in `migration/verification.json` is PASS or PARTIAL.
- **Blocked robot:** A robot that is not eligible, or that verification has no result for.
- **Deploy settings:** The Doctor ROS file `migration/deploy/deploy-settings.yaml` with site values for DDS, bridges and rollout, each tagged `provided` or `default`.
- **Rollout step:** One entry in the rollout plan that switches exactly one pending robot from ROS 1 to ROS 2.
- **Kiro Power:** The installable package defined by the Agent Plugins 1.0.0 specification that Kiro Powers use: `plugin.json`, `mcp.json`, `skills/`, and the Kiro extension directory `dev.kiro/`.
- **StageCommitter:** The migration-stage mechanism that commits each stage outcome on the migration branch.

## Requirements

### Requirement 1: Gate deploy on fleet configuration and per-robot verification

**User Story:** As a migration operator, I want deploy to plan only robots that passed verification against the current fleet configuration, so that no unverified robot is switched to ROS 2.

#### Acceptance criteria

1. **WHEN** `deploy` is invoked with target `aws`, **THEN** the system SHALL reject the request with the diagnostic `deploy_target_unsupported`, which names F9 and Spec 5, SHALL write no file, SHALL make no commit, and the CLI SHALL exit non-zero.
2. **WHEN** `migration/fleet/fleet-config.json` is missing or its outcome is not `success`, or its recorded profile sha256 differs from the current `migration/fleet/fleet-profile.yaml`, **THEN** deploy SHALL fail with `fleet_config_required` or `fleet_config_stale` and direct the operator to run `fleet_config`.
3. **WHEN** `migration/verification.json` is missing or unreadable, **THEN** deploy SHALL fail with `verification_missing` and direct the operator to run `verify`.
4. **WHEN** a robot's overall verdict is FAIL or UNRESOLVED, or the robot has no verification result, **THEN** deploy SHALL mark it blocked with its verdict and reason, SHALL give it no rollout step, and SHALL keep it on ROS 1 behind its bridge.
5. **WHEN** the gate completes, **THEN** the deploy outcome SHALL be `success` if every robot is eligible, `failure` if no robot is eligible, and `incomplete` otherwise.
6. **WHEN** the fleet contains one robot, **THEN** deploy SHALL use the same gate, files and commit flow as for a fleet of several robots.

### Requirement 2: Generate the ros1_bridge mapping for pending robots

**User Story:** As a migration operator, I want a bridge for every robot that still runs ROS 1, so that Open-RMF and the switched robots can keep exchanging fleet traffic with it during the rollout.

#### Acceptance criteria

1. **WHEN** deploy generates files, **THEN** it SHALL write `migration/deploy/bridge/<robot_id>.yaml` (ros1_bridge `parameter_bridge` configuration) and `migration/deploy/bridge/<robot_id>.env` for each pending robot, and none for a switched robot.
2. **WHEN** a bridge file is generated, **THEN** it SHALL contain the robot's `topic` mappings from `migration/baseline/<robot_id>/topics.yaml`, the state, emergency-stop and manual-mode topics from the fleet profile, and the `move_base_simple/goal` command topic, each with its ROS 2 message type, queue size and QoS.
3. **WHEN** a mapping is an action or has no known ROS 2 message type, **THEN** deploy SHALL list it as `unsupported` with its reason in `migration/deploy/rollout.md` and SHALL NOT approximate it in the bridge file.
4. **WHEN** a mapping's ROS 2 name differs from its ROS 1 name, **THEN** the bridge SHALL use the ROS 1 name and `rollout.md` SHALL list the topic as renamed at that robot's switch.
5. **WHEN** a robot changes from pending to switched between two deploy runs, **THEN** the second run SHALL remove that robot's bridge files.
6. **WHEN** a bridge env file is generated, **THEN** it SHALL set that robot's `ROS_MASTER_URI` from the deploy settings and the same DDS values as `migration/deploy/dds/fleet.env`.

### Requirement 3: Generate DDS discovery, domain and QoS configuration

**User Story:** As a migration operator, I want explicit DDS and QoS settings for the fleet, so that ROS 2 robots, bridges and Open-RMF discover each other and their topics match.

#### Acceptance criteria

1. **WHEN** `migration/deploy/deploy-settings.yaml` does not exist, **THEN** deploy SHALL write it with documented values tagged `default`; **WHEN** it exists, **THEN** deploy SHALL keep every existing value and add only missing ones.
2. **WHEN** the deploy settings contain an invalid value, including a domain ID outside 0 to 101, an unknown discovery range, a malformed peer or master URI, or a rollout order that is not a permutation of the eligible pending robots, **THEN** deploy SHALL fail with `deploy_settings_invalid` and report the field path.
3. **WHEN** deploy generates files, **THEN** it SHALL write `migration/deploy/dds/fleet.env` with `RMW_IMPLEMENTATION`, `ROS_DOMAIN_ID`, `ROS_AUTOMATIC_DISCOVERY_RANGE` and `ROS_STATIC_PEERS`.
4. **WHEN** deploy generates files, **THEN** it SHALL write `migration/deploy/qos/<robot_id>.yaml` for every eligible robot in the ROS 2 `qos_overrides` parameter format for the robot's fleet-facing topics.
5. **WHEN** a QoS value is chosen, **THEN** deploy SHALL take it from `expected_qos` in `topics.yaml`, else from a compatible publisher in the verification QoS evidence, else from the documented default for the message type, and SHALL record that source in `migration/deploy/deploy.json`.
6. **WHEN** a topic appears in both a bridge file and a QoS file, **THEN** both SHALL carry the same reliability, durability, history and depth.

### Requirement 4: Produce a one-robot-at-a-time rollout plan with rollback

**User Story:** As a migration operator, I want a step-by-step plan that switches one robot at a time and says how to undo each step, so that the rest of the fleet keeps working and a bad switch can be reversed.

#### Acceptance criteria

1. **WHEN** deploy generates the plan, **THEN** `migration/deploy/rollout.md` and the `rollout` section of `deploy.json` SHALL contain one rollout step per eligible pending robot, with exactly one robot per step, in the deploy settings `rollout_order` or else PASS robots before PARTIAL robots, each group sorted by robot ID.
2. **WHEN** a rollout step is written, **THEN** it SHALL list its preconditions, switch actions, health checks with the deploy settings thresholds, and the rollback trigger.
3. **WHEN** a rollout step is written, **THEN** its rollback SHALL stop the robot's ROS 2 stack, restore its ROS 1 stack from the recorded source branch, restart its bridge from its bridge file, and restore `navigation_stack: ros1_move_base` in the fleet profile before rerunning `fleet_config`.
4. **WHEN** a rollout step is written, **THEN** the plan SHALL state the stack of every other robot during that step and SHALL NOT change any robot other than the one in the step.
5. **WHEN** robots are blocked, switched, or PARTIAL, **THEN** the plan SHALL list blocked and switched robots separately with their verdicts, and SHALL list each PARTIAL robot's failed soft criteria as items to watch during its step.
6. **WHEN** a step completes, **THEN** the plan SHALL tell the operator to set the robot's `navigation_stack` to `ros2_nav2` and rerun `fleet_config` and `deploy`, after which the next eligible pending robot SHALL be first in the plan.

### Requirement 5: Commit deploy files and expose deploy through the CLI and MCP

**User Story:** As a migration operator or automation client, I want deploy to behave like the other stages in the CLI and MCP, so that its files are bounded, repeatable and traceable.

#### Acceptance criteria

1. **WHEN** deploy writes files, **THEN** every path SHALL be under `migration/deploy/` and SHALL pass the `ArtifactPolicy` boundary for stage `deploy`.
2. **WHEN** deploy runs twice on the same inputs, **THEN** it SHALL produce byte-identical files that contain no timestamps, host paths or tool version.
3. **WHEN** deploy reaches any outcome other than the `aws` rejection, **THEN** it SHALL commit that outcome through `StageCommitter` as `deploy: <outcome>`; **WHEN** the outcome is `failure`, **THEN** it SHALL remove generated files from earlier runs and keep only `deploy-settings.yaml` and `deploy.json`.
4. **WHEN** `doctor-ros deploy` or the MCP `deploy` tool runs, **THEN** both SHALL call the same deploy service with equal requests, accept `--target` or `target` with values `site` (default) and `aws`, and return equal payloads.
5. **WHEN** deploy is implemented, **THEN** it SHALL replace the last scope status stub, so that no CLI command or MCP tool returns a scope status, and the six commands and six tools SHALL stay unchanged.
6. **WHEN** deploy runs, **THEN** it SHALL only write files and SHALL NOT call a Language Model Service, start containers, open network connections, or change any robot.

### Requirement 6: Package Doctor ROS as a Kiro Power

**User Story:** As a Kiro user, I want to install Doctor ROS as one Power, so that Kiro gets the MCP tools, the migration guidance and the bounded self-repair hook together.

#### Acceptance criteria

1. **WHEN** the repository is imported as a Kiro Power, **THEN** its root SHALL contain a `plugin.json` that conforms to Agent Plugins 1.0.0, with the name `doctor-ros`, the Python package version, a description, and specific keywords.
2. **WHEN** the Power is installed, **THEN** its `mcp.json` SHALL declare one `stdio` server whose command is `uvx` and whose arguments pin `doctor-ros-mcp==<package version>`, with no Kiro-only fields and no secrets.
3. **WHEN** the Power is installed, **THEN** `skills/` SHALL contain `migrate-fleet`, `fill-fleet-profile` and `roll-out-fleet`, each `SKILL.md` SHALL have a `name` matching its directory and a `description` that starts with a verb, and together they SHALL document all six tools and the README sentence on the CLI.
4. **WHEN** the Power is installed, **THEN** `dev.kiro/steering/` SHALL contain the Doctor ROS rules, including never writing Open-RMF or generated files directly and never switching more than one robot at a time.
5. **WHEN** a Doctor ROS `verify` call returns, **THEN** the hook `dev.kiro/hooks/verify-self-repair.json` SHALL ask Kiro to repair only robots with `repair_allowed: true`, rerun `verify` with `repair_cycle: true` for those robots, stop for robots whose attempts are exhausted or whose UNRESOLVED result comes from a missing dependency, and never edit `migration/verification.json`.
6. **WHEN** a repair driver follows the hook protocol against a verify service that keeps returning FAIL, **THEN** at most 3 repair attempts SHALL run per robot and the result SHALL report `repair_attempts_exhausted`.

### Requirement 7: Generate and run the simulated fleet demo

**User Story:** As an evaluator, I want to watch a simulated Open-RMF fleet switch robots from ROS 1 to ROS 2 one at a time, so that I can see the rollout plan work before touching real robots.

#### Acceptance criteria

1. **WHEN** deploy generates files, **THEN** it SHALL write `migration/deploy/demo/compose.yaml`, `migration/deploy/demo/phases.json` and the demo scripts, using only relative paths and image names.
2. **WHEN** the demo phases are generated, **THEN** phase 0 SHALL run every pending robot on ROS 1 behind its bridge, each next phase SHALL switch exactly the next robot of the rollout plan to ROS 2, and blocked robots SHALL stay on ROS 1 in every phase.
3. **WHEN** the opt-in `fleet_demo` test runs with Docker or Podman, **THEN** at every phase every robot SHALL report state to Open-RMF, and the robot switched in that phase SHALL complete one `go-to-place` task.
4. **WHEN** a robot switches during the demo, **THEN** no other robot's Open-RMF state SHALL stop for longer than the deploy settings `state_timeout_s`.
5. **WHEN** the default test suite runs, **THEN** it SHALL collect no `fleet_demo` test and SHALL test the demo generation without Docker, ROS or Open-RMF.
6. **WHEN** the fleet has one pending robot, **THEN** the demo SHALL have exactly two phases.

### Requirement 8: Regenerate one self-contained migration report after each stage

**User Story:** As a migration operator, I want one up-to-date HTML report of the whole migration, so that I can review and share its state without opening many files.

#### Acceptance criteria

1. **WHEN** the `analyze`, `migrate`, `build`, `verify`, `fleet_config` or `deploy` stage commits any outcome, **THEN** the system SHALL regenerate `migration/report.html` and, if its content changed, commit it as `report: <stage> <outcome>`.
2. **WHEN** the report is rendered, **THEN** it SHALL contain sections for analysis, changes, build, verification, fleet assumptions and rollout plan, and SHALL mark a section whose artifact is missing as not run and one whose artifact is unreadable as unreadable.
3. **WHEN** the report is rendered, **THEN** it SHALL be one HTML file with inline styles, no scripts, no external URLs, and escaped artifact text.
4. **WHEN** the same artifacts are rendered twice, **THEN** the report SHALL be byte-identical and SHALL contain no timestamps, host paths or commit IDs other than the recorded baseline commit.
5. **WHEN** rendering, writing or committing the report fails, **THEN** the system SHALL restore the previous report, SHALL leave the stage outcome unchanged, and SHALL record `report_refresh_failed` in the stage result.
6. **WHEN** the report is written, **THEN** `migration/report.html` SHALL be the only path that the report step writes, enforced by `ArtifactPolicy` stage `report`.

## Feature mapping

| Requirement | Feature ID |
|---|---|
| Requirement 1: Gate deploy on fleet configuration and per-robot verification | F6 |
| Requirement 2: Generate the ros1_bridge mapping for pending robots | F6 |
| Requirement 3: Generate DDS discovery, domain and QoS configuration | F6 |
| Requirement 4: Produce a one-robot-at-a-time rollout plan with rollback | F6 |
| Requirement 5: Commit deploy files and expose deploy through the CLI and MCP | F6, F10 |
| Requirement 6: Package Doctor ROS as a Kiro Power | F7 |
| Requirement 7: Generate and run the simulated fleet demo | F8 |
| Requirement 8: Regenerate one self-contained migration report after each stage | F11 |
