# Requirements Document

## Introduction

Verify whether each migrated robot preserves the recorded ROS 1 behavior and fleet interface after migration to ROS 2 Jazzy. A single robot SHALL be handled through the same Fleet Interface flow as a fleet of one. Verification SHALL cover baseline recording, replay, graph comparison, QoS compatibility, and a headless Gazebo Harmonic navigation scenario.

The verification feature SHALL NOT include fleet configuration, deployment, packaging, hooks, the fleet demo, HTML reporting, AWS deployment, or a Language Model Service.

## Glossary

- **Baseline:** The recorded ROS 1 bags, graph, navigation outcomes, mappings, tolerances, and related evidence used as the reference for verification.
- **Fleet Interface:** The robot-facing interface recorded by analysis and used consistently for a single robot or multiple robots.
- **Migration Branch:** The branch where migration artifacts and verification results are stored.
- **PARTIAL:** A verdict where required checks pass but a soft criterion, such as latency, does not.
- **UNRESOLVED:** A verdict used when a required baseline, build, asset, simulator, or other dependency is unavailable, so the check cannot be evaluated.

## Requirements

### Requirement 1: Record ROS 1 baselines

**User Story:** As a migration operator, I want to record the baseline commit's ROS 1 behavior before migration so that verification has an authoritative baseline for each robot.

#### Acceptance criteria

1. **WHEN** the operator requests baseline recording through the `verify` operation with its baseline-recording option, **THEN** the system SHALL read the baseline commit from `.git/doctor-ros/state.yaml`, create a temporary Git worktree for that commit, and record the original ROS 1 code from that worktree in a Noetic container; it SHALL NOT check out another branch, change the working tree, or expose baseline recording as a new top-level command.
2. **WHEN** the Noetic container is prepared for baseline recording, **THEN** the container SHALL use the bundled `noetic.Dockerfile` as package data and SHALL provide Gazebo Classic for the baseline navigation scenario.
3. **WHEN** baseline recording runs for robot `<robot_id>`, **THEN** the system SHALL accept either scripted inputs from `migration/baseline/<robot_id>/inputs.yaml` or an existing ROS 1 bag imported by the user as the baseline; when scripted inputs are used, it SHALL play them and store the resulting bag under `migration/baseline/<robot_id>/`, and when an imported bag is used, it SHALL store or reference that imported bag under the same baseline directory.
4. **WHEN** baseline recording runs with an available scripted input file or imported ROS 1 bag, **THEN** the system SHALL run the navigation scenario in Gazebo Classic in the Noetic container, send the scenario's navigation goals, and store each goal's reached-or-not outcome, order, time to goal, and path length under `migration/baseline/<robot_id>/`; **WHEN** neither `inputs.yaml` nor an imported ROS 1 bag is available, **THEN** baseline-dependent checks SHALL be UNRESOLVED.
5. **WHEN** baseline recording completes, **THEN** the system SHALL store the ROS 1 node and topic graph under `migration/baseline/<robot_id>/` and SHALL generate a draft `migration/baseline/<robot_id>/topics.yaml` from the Fleet Interface and `migration/changes.json`, including input topics, output topics, ROS 1-to-ROS 2 topic and message type mappings, known rule mappings such as `move_base` to `NavigateToPose`, and documented default tolerances.
6. **WHEN** a user or Kiro has edited the generated `topics.yaml`, **THEN** re-recording a baseline SHALL preserve those edits and SHALL retain semantic mappings, including equivalent target-pose semantics where ROS 1 and ROS 2 message types differ.

### Requirement 2: Replay baseline behavior

**User Story:** As a migration operator, I want to replay recorded inputs against only the migrated nodes so that I can detect behavioral differences introduced by ROS 2 migration.

#### Acceptance criteria

1. **WHEN** replay verification starts for a robot with a complete baseline, **THEN** the system SHALL convert the baseline bag to ROS 2 using the `rosbags` library.
2. **WHEN** the converted baseline is replayed, **THEN** the system SHALL run only the migrated application nodes in the Jazzy container and **SHALL** enable simulated time.
3. **WHEN** replay verification runs, **THEN** the system SHALL play the recorded baseline input topics into the migrated nodes.
4. **WHEN** replay comparison runs, **THEN** the system SHALL report whether every expected output topic is covered and SHALL identify missing or unexpected output topics.
5. **WHEN** replay comparison runs, **THEN** the system SHALL compare message counts and SHALL identify count differences for each mapped output.
6. **WHEN** mapped messages contain numeric fields, **THEN** the system SHALL compare those fields using the tolerances in `topics.yaml`, preserve recorded message order for comparison, and report ordering violations.

### Requirement 3: Compare ROS 1 and ROS 2 graphs

**User Story:** As a migration operator, I want to compare the recorded ROS 1 graph with the running ROS 2 graph so that missing migration interfaces are visible before rollout.

#### Acceptance criteria

1. **WHEN** graph verification starts for a robot with a recorded baseline graph, **THEN** the system SHALL collect the running ROS 2 node, topic, publisher, and subscriber graph from the migrated application.
2. **WHEN** the ROS 1 and ROS 2 graphs are compared, **THEN** the system SHALL use the mappings recorded in `topics.yaml` where ROS 1 and ROS 2 names differ.
3. **WHEN** a baseline node has no corresponding running ROS 2 node, **THEN** the graph check SHALL report the missing node with its expected identity and evidence.
4. **WHEN** a baseline input or output topic has no corresponding running ROS 2 topic, **THEN** the graph check SHALL report the missing topic with its expected mapping and evidence.
5. **WHEN** a baseline publisher-to-subscriber connection has no corresponding ROS 2 connection, **THEN** the graph check SHALL report the missing connection with its source, destination, and evidence.
6. **WHEN** graph comparison completes, **THEN** the result SHALL distinguish missing nodes, missing topics, and missing connections and SHALL provide coverage evidence for the interfaces that were found.

### Requirement 4: Check QoS compatibility

**User Story:** As a migration operator, I want every migrated publisher and subscriber pair checked for QoS compatibility so that DDS settings do not silently break the fleet interface.

#### Acceptance criteria

1. **WHEN** QoS verification starts, **THEN** the system SHALL discover every publisher/subscriber pair in the running migrated ROS 2 graph that corresponds to a mapped Fleet Interface topic.
2. **WHEN** a publisher/subscriber pair is checked, **THEN** the system SHALL evaluate reliability compatibility according to ROS 2 QoS rules.
3. **WHEN** a publisher/subscriber pair is checked, **THEN** the system SHALL evaluate durability compatibility according to ROS 2 QoS rules.
4. **WHEN** a publisher/subscriber pair is checked, **THEN** the system SHALL evaluate history compatibility and SHALL include the relevant history settings in the result.
5. **WHEN** a pair is incompatible on reliability, durability, or history, **THEN** the QoS check SHALL report the pair, the conflicting settings, the expected compatibility, and the observed settings.
6. **WHEN** all discovered pairs are compatible, **THEN** the QoS check SHALL report PASS; **WHEN** any required pair is incompatible, **THEN** the QoS check SHALL report FAIL and SHALL NOT report PASS.

### Requirement 5: Run the simulated navigation scenario

**User Story:** As a migration operator, I want to run the migrated application in a repeatable simulator scenario so that navigation behavior is checked beyond topic-level replay.

#### Acceptance criteria

1. **WHEN** the scenario check runs, **THEN** the system SHALL use headless Gazebo Harmonic with Nav2 and the migrated application in a container built from the separate bundled `jazzy-sim.Dockerfile` package data.
2. **WHEN** the scenario image is first needed, **THEN** the system SHALL build the `jazzy-sim.Dockerfile` image on first use using the same image-build behavior as the Spec 1 image.
3. **WHEN** the scenario starts, **THEN** the system SHALL load the scenario assets required by the baseline and SHALL report the asset path for each loaded asset.
4. **WHEN** the scenario executes, **THEN** the system SHALL send the baseline navigation goals using the ROS 2 navigation interface and SHALL preserve their recorded order.
5. **WHEN** the scenario completes, **THEN** the system SHALL compare the number of goals reached with the baseline and SHALL report goals that were not reached.
6. **WHEN** the scenario completes, **THEN** the system SHALL compare goal order, time to goal, and path length with the baseline using configured tolerances, while treating exact timing as unnecessary; **WHEN** Gazebo, Nav2, the migrated application, or a required scenario asset is unavailable, **THEN** the scenario check SHALL be UNRESOLVED and SHALL include the unavailable dependency as evidence rather than reporting PASS.

### Requirement 6: Produce verification verdicts and artifacts

**User Story:** As a migration operator, I want consistent verdicts and durable evidence so that I can decide whether a robot is ready for the next migration stage.

#### Acceptance criteria

1. **WHEN** verification runs, **THEN** the system SHALL produce a verdict for replay, graph, QoS, and scenario checks for each robot in the Fleet Interface.
2. **WHEN** a check has no failed hard criteria and only soft criteria such as latency fail, **THEN** the check SHALL report PARTIAL; **WHEN** all required criteria pass, **THEN** it SHALL report PASS; **WHEN** a required criterion fails, **THEN** it SHALL report FAIL.
3. **WHEN** the latest build outcome in `migration/logs/` is not success, **THEN** `verify` SHALL return UNRESOLVED for all checks and SHALL include the build log path as evidence.
4. **WHEN** all checks for a robot finish, **THEN** the system SHALL produce an overall verdict using the precedence FAIL > UNRESOLVED > PARTIAL > PASS and SHALL identify the checks that determine it.
5. **WHEN** a required baseline, input, asset, simulator, or other check dependency is missing or unavailable, **THEN** the affected check SHALL report UNRESOLVED and SHALL never be shown as PASS.
6. **WHEN** verification finishes with any outcome, **THEN** the system SHALL write `migration/verification.md` and `migration/verification.json` with per-robot and per-check verdicts, commit the artifacts through `StageCommitter` including FAIL and UNRESOLVED outcomes, and include each failure's check, expected behavior, observed behavior, severity, and evidence path.

### Requirement 7: Support structured repair attempts and fault-injection tests

**User Story:** As a migration workflow, I want machine-readable failure details and bounded reruns so that a later self-repair hook can fix and reverify a robot without unbounded execution.

#### Acceptance criteria

1. **WHEN** a check fails or is unresolved, **THEN** the verification result SHALL include structured failure details identifying the check, affected robot, expected behavior, observed behavior, severity, and evidence path.
2. **WHEN** verification is run as part of a repair cycle, **THEN** `migration/verification.json` SHALL store the current attempt counter separately for each robot.
3. **WHEN** a robot's attempt counter reaches 3 without an overall PASS, **THEN** the verification result SHALL prevent a fourth self-repair attempt and SHALL preserve the final failure evidence; **WHEN** that robot's overall verdict is PASS, **THEN** its stored attempt counter SHALL reset to zero.
4. **WHEN** verification is invoked without a repair-cycle driver, **THEN** it SHALL report failures and structured details without implementing or invoking a self-repair hook.
5. **WHEN** tests inject a wrong waypoint, an inverted threshold, or a wrong QoS setting into a copy of migrated fixture code, **THEN** the relevant verification run SHALL return FAIL.
6. **WHEN** fault-injection tests run, **THEN** they SHALL modify only a copy of migrated fixture code and SHALL NOT modify the migrated source used for normal verification.

### Requirement 8: Expose one verification capability through CLI and MCP

**User Story:** As an operator or automation client, I want the CLI and MCP server to run the same verification checks so that CI and Kiro use consistent fleet-migration results.

#### Acceptance criteria

1. **WHEN** the CLI invokes `doctor-ros verify`, **THEN** it SHALL execute the same verification service and Fleet Interface checks exposed by the MCP `verify` tool.
2. **WHEN** the MCP `verify` tool is invoked, **THEN** it SHALL expose baseline recording through a verify option and SHALL NOT expose baseline recording as a separate top-level tool.
3. **WHEN** either interface verifies a single robot, **THEN** it SHALL use the Fleet Interface model with that robot represented as a fleet of one and SHALL produce the same result schema as a multi-robot run.
4. **WHEN** either interface runs verification, **THEN** it SHALL perform only mechanical checks and SHALL NOT call a Language Model Service.
5. **WHEN** either interface runs verification, **THEN** it SHALL return the paths to `migration/verification.md` and `migration/verification.json` and SHALL expose each check verdict, overall verdict, failure details, and attempt counter.
6. **WHEN** verification is requested for multiple robots, **THEN** the system SHALL isolate results by robot while producing one migration verification artifact set for the run and SHALL commit the outcome through `StageCommitter`.

## Feature mapping

| Requirement | Feature ID |
|---|---|
| Requirement 1: Record ROS 1 baselines | F4 |
| Requirement 2: Replay baseline behavior | F4 |
| Requirement 3: Compare ROS 1 and ROS 2 graphs | F4 |
| Requirement 4: Check QoS compatibility | F4 |
| Requirement 5: Run the simulated navigation scenario | F4 |
| Requirement 6: Produce verification verdicts and artifacts | F4 |
| Requirement 7: Support structured repair attempts and fault-injection tests | F4 |
| Requirement 8: Expose one verification capability through CLI and MCP | F4, F10 |
