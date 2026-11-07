# Requirements Document

## Introduction

This document defines Spec 3, Fleet Config (F5). Fleet configuration completes the migration path from the recorded ROS 1 fleet interface to an Open-RMF configuration that can support a rolling ROS 1-to-ROS 2 Jazzy rollout. A single robot uses the same fleet model as multiple robots and is represented as a fleet of one.

## Glossary

- **Fleet Interface:** The recorded analysis artifact at `migration/fleet/fleet-interface.yaml`, containing robots, namespaces, topics, frames, maps, mission files, and detected fleet configuration files.
- **Fleet profile:** The Doctor ROS summary at `migration/fleet/fleet-profile.yaml`, using a fixed, versioned schema and value provenance tags.
- **Open-RMF:** The target fleet-management framework whose configuration files are generated from the Doctor ROS fleet profile.
- **StageCommitter:** The migration-stage mechanism that records successful and failed stage outcomes.
- **Value provenance:** The tag identifying a value as `provided`, `inferred`, or `default`, including the required source details.

## Requirements

### Requirement 1: Require completed fleet analysis and discover fleet configuration inputs

**User Story:** As a migration operator, I want fleet configuration to use the completed fleet analysis, so that generated fleet behavior is grounded in the recorded robots, interfaces, maps, and mission data.

#### Acceptance criteria

1. **WHEN** `fleet_config` is invoked without `migration/fleet/fleet-interface.yaml` from a completed analysis, **THEN** the system SHALL fail and direct the operator to run `analyze`.
2. **WHEN** `migration/fleet/fleet-interface.yaml` exists from a completed analysis, **THEN** the system SHALL use its recorded robots, namespaces, topics, frames, maps, mission files, and detected fleet configuration files as fleet-configuration inputs.
3. **WHEN** the CLI receives a repeatable `--config <path>` option, **THEN** the `fleet_config` tool SHALL include each supplied path in the user configuration inputs.
4. **WHEN** the MCP tool receives a `config_paths` list, **THEN** the `fleet_config` tool SHALL include each supplied path in the user configuration inputs.
5. **WHEN** an external agent has written provided or inferred values from a YAML file, JSON file, spreadsheet, or written document into `fleet-profile.yaml`, **THEN** the `fleet_config` tool SHALL accept those values, check their provenance, and SHALL NOT parse the source document itself.
6. **WHEN** the same input describes one robot or multiple robots, **THEN** the system SHALL process it through the same fleet configuration flow without creating a separate single-robot path.

### Requirement 2: Produce and preserve the versioned fleet profile

**User Story:** As a migration operator, I want one stable Doctor ROS fleet summary file, so that I can review and maintain fleet intent independently from generated Open-RMF files.

#### Acceptance criteria

1. **WHEN** `migration/fleet/fleet-profile.yaml` does not exist and the Fleet Interface is available, **THEN** the `fleet_config` tool SHALL write a skeleton profile at that path from the Fleet Interface and SHALL stop without generating Open-RMF files.
2. **WHEN** the skeleton profile is written, **THEN** it SHALL include robots, namespaces, maps, topics, and each robot's navigation stack as `inferred` values with their Fleet Interface source recorded.
3. **WHEN** `migration/fleet/fleet-profile.yaml` exists, **THEN** the `fleet_config` tool SHALL preserve existing user and Kiro values, fill remaining required fields with documented `default` values, check value provenance, and continue to schema validation.
4. **WHEN** an existing profile contains a value tagged `provided` or `inferred`, **THEN** the `fleet_config` tool SHALL check the required path or repository source before schema validation and SHALL reject a value whose provenance is invalid.
5. **WHEN** fleet configuration runs again and `fleet-profile.yaml` contains user or Kiro edits, **THEN** the system SHALL preserve those edits unless the user explicitly changes them.
6. **WHEN** the system identifies `fleet-profile.yaml` as a Doctor ROS summary, **THEN** it SHALL use a fixed, versioned schema with sections for traffic and corridor control, macro state tracking, enterprise and order logic, fleet charging schedules, global map distribution, and access control and teleoperation, and SHALL keep it distinct from Open-RMF format.

### Requirement 3: Record value provenance and apply defined defaults

**User Story:** As a migration operator, I want every profile value to show where it came from, so that I can distinguish evidence, inference, and fallback behavior during rollout planning.

#### Acceptance criteria

1. **WHEN** a value comes from a user fleet configuration file, **THEN** the profile SHALL tag it `provided` and record the configuration file path.
2. **WHEN** a value is inferred from repository evidence, **THEN** the profile SHALL tag it `inferred` and record its source in the repository.
3. **WHEN** a required value remains unset after provided and inferred values are filled, **THEN** the `fleet_config` tool SHALL fill it with a documented value tagged `default`, including robot state from the analyzed odometry, battery, and mode topics, task types `patrol` and `go-to-place`, one charger per robot with recharge at 20%, one map level with an identity transform, no doors, and an emergency stop that pauses the robot.
4. **WHEN** an external agent has written provided or inferred values into `fleet-profile.yaml`, **THEN** the `fleet_config` tool SHALL check each value's tag and required source and SHALL NOT parse spreadsheets or free-form documents itself.
5. **WHEN** an inferred value has no repository source, **THEN** the system SHALL reject that value and report the missing source instead of treating it as valid inference.
6. **WHEN** no applicable traffic or routing value exists and waypoints are found only in mission files, provided configuration files, or the profile, **THEN** the system SHALL default to two-way lanes connecting only those waypoints; **WHEN** no such waypoints exist, **THEN** the system SHALL fail and ask the operator to provide waypoints instead of inventing them.

### Requirement 4: Generate deterministic Open-RMF configuration

**User Story:** As a migration operator, I want generated Open-RMF files to come from the reviewed Doctor ROS profile, so that regeneration is repeatable and does not bypass the profile review.

#### Acceptance criteria

1. **WHEN** the CLI or MCP fleet configuration operation is asked to generate Open-RMF files, **THEN** it SHALL require `migration/fleet/fleet-profile.yaml` to exist and pass schema validation after defaults are applied.
2. **WHEN** a profile passes schema validation after defaults are applied, **THEN** a deterministic generator SHALL produce Open-RMF files under `migration/fleet/rmf/`.
3. **WHEN** generation succeeds, **THEN** the output SHALL include the fleet adapter configuration, the building map, and navigation graphs.
4. **WHEN** the same profile that passes schema validation after defaults are applied and the same source map inputs are generated more than once, **THEN** the generator SHALL produce equivalent Open-RMF files.
5. **WHEN** map geometry is generated from ROS map files, **THEN** the generator SHALL use each map file's resolution and origin to establish Open-RMF map coordinates.
6. **WHEN** a profile contains both ROS 1 and ROS 2 robots, **THEN** the generated configuration SHALL retain each robot's recorded navigation stack so that both stacks can be configured during the rollout.

### Requirement 5: Validate fleet geometry and task compatibility before generation

**User Story:** As a migration operator, I want invalid fleet configurations blocked before files are generated, so that rollout artifacts cannot contain unreachable robots, chargers, lanes, or unsupported tasks.

#### Acceptance criteria

1. **WHEN** generation is requested, **THEN** the system SHALL run all fleet validation checks before writing generated Open-RMF files.
2. **WHEN** the navigation graph is disconnected, **THEN** validation SHALL fail and report the disconnected graph element.
3. **WHEN** a robot start point or charger is unreachable, **THEN** validation SHALL fail and report the unreachable robot or charger.
4. **WHEN** a lane extends outside the applicable map or crosses occupied cells in the ROS occupancy map, **THEN** validation SHALL fail and report the lane and map element involved, including the blocked cells for an occupied-cell crossing.
5. **WHEN** a task type is not supported by Open-RMF, **THEN** validation SHALL fail and report the unsupported task type.
6. **WHEN** any validation check fails, **THEN** the system SHALL block Open-RMF generation and report the failing element to the operator.

### Requirement 6: Document assumptions and unsupported rules

**User Story:** As a migration operator, I want assumptions and unsupported fleet rules recorded, so that I can decide what requires manual handling during the rollout instead of receiving hidden behavior changes.

#### Acceptance criteria

1. **WHEN** fleet configuration reaches an outcome, **THEN** the system SHALL maintain `migration/fleet/assumptions.md` for that outcome.
2. **WHEN** a profile value is tagged `inferred`, **THEN** `assumptions.md` SHALL list the value and its repository source.
3. **WHEN** a profile value is tagged `default`, **THEN** `assumptions.md` SHALL list the value and the documented default basis.
4. **WHEN** assumptions are listed, **THEN** `assumptions.md` SHALL include counts for `provided`, `inferred`, and `default` values.
5. **WHEN** a user fleet rule cannot be expressed by Open-RMF, **THEN** `assumptions.md` SHALL list that rule as `unsupported`.
6. **WHEN** a rule is listed as `unsupported`, **THEN** the system SHALL NOT work around or silently transform that rule into a different supported behavior.

### Requirement 7: Expose consistent CLI and MCP fleet configuration behavior

**User Story:** As a migration operator or automation client, I want the CLI and MCP tool to expose the same fleet configuration stage, so that manual and automated migration workflows report consistent results.

#### Acceptance criteria

1. **WHEN** the CLI executes `doctor-ros fleet-config`, **THEN** it SHALL invoke the same fleet configuration core used by the MCP `fleet_config` tool.
2. **WHEN** the MCP `fleet_config` tool is invoked, **THEN** it SHALL expose the same prerequisite, profile creation, default application, schema validation, generation, and fleet validation outcomes as the CLI.
3. **WHEN** fleet configuration is reported by either interface, **THEN** it SHALL replace the Spec 1 Scope Status for the fleet configuration stage.
4. **WHEN** the CLI is used for fleet configuration, **THEN** it SHALL perform only mechanical profile loading, default application, provenance checks, schema validation, generation, and fleet validation and SHALL NOT make Language Model Service calls.
5. **WHEN** the CLI or MCP tool receives paths whose contents require interpretation, **THEN** the `fleet_config` tool SHALL consume only the provided and inferred values already written into `fleet-profile.yaml` by an external agent and SHALL NOT parse spreadsheets or free-form documents itself; guidance for Kiro to read those documents belongs to Spec 4's shipped steering.
6. **WHEN** the CLI is invoked without `migration/fleet/fleet-profile.yaml`, **THEN** it SHALL write the Fleet Interface skeleton, report the missing profile failure, and SHALL NOT generate Open-RMF files; **WHEN** the profile exists, **THEN** the CLI SHALL fail only if schema validation fails after defaults are applied and SHALL NOT fail merely because required fields were absent before defaults.

### Requirement 8: Commit every outcome through the migration stage mechanism

**User Story:** As a migration operator, I want fleet configuration results committed like the earlier migration stages, so that both successful and failed attempts remain traceable without interrupting the rolling rollout.

#### Acceptance criteria

1. **WHEN** fleet configuration succeeds, **THEN** the system SHALL commit the resulting profile, generated Open-RMF files, assumptions, and stage status through `StageCommitter`.
2. **WHEN** fleet configuration fails because analysis is missing, **THEN** the system SHALL commit the failure outcome through `StageCommitter` and point to `analyze`.
3. **WHEN** fleet configuration fails because a value lacks valid inferred provenance, **THEN** the system SHALL commit the failure outcome through `StageCommitter` with the provenance error.
4. **WHEN** fleet configuration fails validation, **THEN** the system SHALL commit the failure outcome through `StageCommitter` with the failing element, SHALL remove files from a previous run under `migration/fleet/rmf/` or mark them stale in the stage outcome, and SHALL NOT leave failed generated files next to valid-looking Open-RMF files.
5. **WHEN** a fleet contains one robot, **THEN** the system SHALL commit it through the same fleet stage and artifact flow used for a fleet containing multiple robots.
6. **WHEN** the stage is rerun after a prior outcome, **THEN** the system SHALL retain user or Kiro edits to `fleet-profile.yaml` while recording the new outcome through `StageCommitter`.

## Feature mapping

| Requirement | Feature ID |
|---|---|
| Requirement 1: Require completed fleet analysis and discover fleet configuration inputs | F5 |
| Requirement 2: Produce and preserve the versioned fleet profile | F5 |
| Requirement 3: Record value provenance and apply defined defaults | F5 |
| Requirement 4: Generate deterministic Open-RMF configuration | F5 |
| Requirement 5: Validate fleet geometry and task compatibility before generation | F5 |
| Requirement 6: Document assumptions and unsupported rules | F5 |
| Requirement 7: Expose consistent CLI and MCP fleet configuration behavior | F5 |
| Requirement 8: Commit every outcome through the migration stage mechanism | F5 |
