# Design Document: Doctor ROS Deploy, Packaging, Fleet Demo and Report (F6, F7, F8, F11)

## Overview

This design covers F6, F7, F8 and F11, plus the `deploy` CLI and MCP exposure under F10. `deploy` reads the verified robots, the Spec 3 fleet profile and the generated Open-RMF tree, and writes on-site rollout files under `migration/deploy/`. These are bridge mappings for pending robots, DDS and QoS settings, a rollout plan and the demo compose project. It never starts containers, talks to robots or touches the network. The Power package makes these tools and the guidance available in Kiro. The report step renders `migration/report.html` after every stage commit. `target: aws` (F9) is rejected; Spec 5 adds it. No code in this design calls a Language Model Service. A single robot is a fleet of one.

The design reuses: `FileSystem`, `GitRepository`, the `YamlParser` port, `StageContextLoader`, `StageCommitter`, `ArtifactPolicy`, `Diagnostic`/`ServiceResult`, the Spec 2 models (`VerificationReport`, `RobotVerification`, `TopicsSpec`, `TopicMapping`, `MAX_REPAIR_ATTEMPTS`, `verification/qos.normalize`), the Spec 3 models and helpers (`FleetProfile`, `Tagged`, `iter_tagged`, `fleet/emit.py`, `fleet/render.counts`, the `PROFILE_PATH`/`STATUS_PATH` constants), `services/images.ImagePreparer` and the `ros_containers`/`rmf_containers` marker pattern. It follows the Spec 2 and Spec 3 patterns: pure functions in their own package, one orchestrating service, deterministic emitters, one commit per stage outcome.

Design rules:

1. Settings merge, gate, bridge, DDS, QoS, rollout, demo generation and report rendering are pure functions over models and bytes.
2. Identical inputs give byte-identical outputs: sorted keys, LF, trailing newline, no timestamps, host paths or tool version.
3. What ros1_bridge or Open-RMF cannot express is listed as `unsupported`, never approximated.
4. The default test suite needs no Docker, ROS or Open-RMF.

## Kiro Power format decision

The current Kiro Powers docs (kiro.dev/docs/powers, updated November 2026) say Powers follow the Agent Plugins 1.0.0 specification. The package has a required `plugin.json` manifest, an optional `mcp.json` and Agent Skills under `skills/`. `POWER.md` with `steering/` is the legacy format. It still loads, but new Powers should use the Agent Plugins format. Agent Plugins has no portable hooks or steering; it puts client-specific files in a top-level reverse-domain directory. Published Powers use `dev.kiro/` for Kiro, but the Kiro docs do not document it (see Known limits). So the Power ships as:

```text
plugin.json                      # replaces POWER.md frontmatter
mcp.json                         # $schema + type: stdio
skills/migrate-fleet/SKILL.md    # replaces the POWER.md body: workflow, tools, CLI vs Kiro
skills/fill-fleet-profile/SKILL.md
skills/roll-out-fleet/SKILL.md
dev.kiro/steering/doctor-ros-rules.md
dev.kiro/hooks/verify-self-repair.json
```

The Power lives at the repository root, because Kiro's "Import power from GitHub" looks for `plugin.json` there. None of these files go into the wheel.

## Architecture

```text
 doctor-ros deploy (CLI)        MCP tool "deploy"
            \                       /
             +---- DeployService --+                 (services/deploy.py)
                   |            |
        FileSystem, YamlParser  pure pipeline (deploy/*)
                   |              settings -> gate -> bridge -> dds/qos
            StageCommitter        -> rollout -> demo -> emit / render
                   |
            ReportRefresher  --- pure report (report/*) ---> migration/report.html
```

`StageCommitter` calls an injected `ReportRefresher` with each stage commit. The refresher reads artifacts and renders the HTML, and the report is committed in that stage's own commit (see Known limits).

## Package structure

```text
src/doctor_ros/
  domain/deploy.py         # DeployRequest/Result, RobotGate, BridgeEntry, QosChoice, RolloutStep, DemoPhase
  domain/paths.py          # ArtifactPolicy gains "deploy" (prefix migration/deploy/) and "report"
  deploy/                  # pure functions only
    settings.py            # SETTINGS_DEFAULTS, skeleton, merge, validate
    gate.py                # fleet_config freshness, per-robot eligibility, outcome
    types.py               # ROS 1 -> ROS 2 message type mapping
    bridge.py              # parameter_bridge entries per pending robot
    dds.py                 # fleet.env, bridge env
    qos.py                 # QoS choice with source, qos_overrides documents
    rollout.py             # ordered steps, rollback, fleet state per step
    demo.py                # phases, compose document, demo script copies
    render.py              # rollout.md, deploy.json
  report/collect.py        # artifact texts -> ReportInputs (tolerates missing or broken files)
  report/render.py         # ReportInputs -> HTML string
  services/deploy.py       # DeployService
  services/report.py       # ReportRefresher
  services/staging.py      # STAGES gains "deploy" and "report"; post-commit refresh
  data/                    # ros1-bridge.Dockerfile, rmf-demo.Dockerfile, demo_robot.py, demo_fleet_adapter.py
  cli.py, mcp_server.py    # real deploy; scope stub removed
```

## Components and Interfaces

```python
DeployTarget = Literal["site", "aws"]

@dataclass(frozen=True)
class DeployRequest:
    context: StageContext
    target: DeployTarget = "site"

class DeployService(Protocol):
    def deploy(self, request: DeployRequest) -> DeployResult: ...
```

`DeployResult(ServiceResult)` adds `gates: tuple[RobotGate, ...]`, `rollout: tuple[RolloutStep, ...]`, `generated: tuple[str, ...]`, `unsupported: tuple[UnsupportedEntry, ...]` and `artifact_paths`. `RobotGate` has `robot_id`, `verdict` (`PASS`, `PARTIAL`, `FAIL`, `UNRESOLVED` or `missing`), `stack` (`ros1_move_base`, `ros2_nav2`), `eligible`, `reason` and `watch` (failed soft criteria).

## Inputs

| Input | Use |
| --- | --- |
| `.git/doctor-ros/state.yaml` (via `StageContextLoader`) | source branch and baseline commit for rollback |
| `migration/fleet/fleet-config.json` | gate: outcome `success`, `profile_sha256` |
| `migration/fleet/fleet-profile.yaml` | robots, `navigation_stack`, namespaces, state/e-stop/manual topics, fleet name |
| `migration/fleet/rmf/` | existence only; the demo mounts it by relative path |
| `migration/verification.json` | per-robot verdict, soft failures, QoS check `details.pairs` |
| `migration/baseline/<robot_id>/topics.yaml` | topic mappings, types, `expected_qos` |
| `migration/deploy/deploy-settings.yaml` | site values (created on the first run) |

## Deploy settings (Requirement 3.1, 3.2)

`migration/deploy/deploy-settings.yaml` uses schema `doctor-ros/deploy-settings`, version 1. Values are `Tagged` as in Spec 3, but only `provided` (source: the settings file itself, edited by the user or Kiro) or `default` (with a basis key) are allowed. Nothing in deploy is inferred.

| Field | Default (basis key) |
| --- | --- |
| `rmw_implementation` | `rmw_fastrtps_cpp` (`jazzy_default_rmw`) |
| `ros_domain_id` | `0` (`ros2_default_domain`) |
| `discovery_range` | `SUBNET` (`jazzy_default_discovery`) |
| `static_peers[]` | empty (`no_static_peers`) |
| `robots.<id>.ros_master_uri` | `http://localhost:11311` (`bridge_on_robot`: the bridge runs on the robot next to its roscore) |
| `rollout_order[]` | empty, meaning the computed order (`computed_order`) |
| `health_window_s` | `600` (`health_window`) |
| `state_timeout_s` | `5.0` (`state_timeout`) |
| `task_timeout_s` | `300` (`task_timeout`) |

`skeleton(profile)` gives one `robots` entry per profile robot. `merge(existing, skeleton)` keeps every existing field, adds missing ones and drops nothing. A robot that is in the settings but not in the profile is kept and reported with the warning `robot_not_in_profile`. `validate(settings, gates)` checks the schema name and version, `0 <= ros_domain_id <= 101` (the range the ROS 2 docs call safe on all platforms), `discovery_range` in `{SUBNET, LOCALHOST, OFF, SYSTEM_DEFAULT}`, peers as host names or IP addresses, master URIs as `http://host:port`, positive durations, and `rollout_order` as a permutation of the eligible pending robots. Each error carries its field path. The file is rewritten only when the merge changes it.

## Gate (Requirement 1)

`gate(fleet_status, profile_bytes, report, profile) -> GateResult`:

- `fleet_status` missing or with outcome other than `success` gives `fleet_config_required`. A `profile_sha256` that differs from the sha256 of the current profile bytes gives `fleet_config_stale`. Both stop the gate.
- A missing or unparsable `verification.json` gives `verification_missing`.
- For each profile robot, the result is `eligible = overall in {PASS, PARTIAL}`. A robot that is missing from the report gets the verdict `missing` and the reason `robot_not_verified`. For a PARTIAL robot, `watch` lists the criteria that have `hard: false, passed: false`.
- Outcome: `success` if every robot is eligible, `failure` if none is, `incomplete` otherwise.

Blocked robots get no step. Pending blocked robots keep their bridge, because they stay on ROS 1.

## Bridge (Requirement 2)

`bridge_entries(robot, topics_spec, profile) -> (tuple[BridgeEntry, ...], tuple[UnsupportedEntry, ...])` for each pending robot. Entries come from:

1. every `kind: topic` mapping in `topics.yaml`, with direction `output` mapped to ROS 1 → ROS 2 and `input` mapped to ROS 2 → ROS 1;
2. the profile's `state_tracking` odometry, battery and mode topics (1 → 2) and the `access` emergency-stop and manual-mode topics (2 → 1);
3. `<namespace>/move_base_simple/goal` as `geometry_msgs/msg/PoseStamped` (2 → 1). This is a documented default with basis `move_base_simple_goal`: every `move_base` subscribes to it, and the Open-RMF side uses it to command ROS 1 robots.

Entries are deduplicated by ROS 1 name and sorted. `deploy/types.py` maps `pkg/Type` to `pkg/msg/Type` for the standard packages (`std_msgs`, `geometry_msgs`, `nav_msgs`, `sensor_msgs`, `tf2_msgs`, `actionlib_msgs`, `diagnostic_msgs`). It also accepts a `ros2_type` recorded in `topics.yaml`. Unsupported entries:

| Reason | When |
| --- | --- |
| `ros1_bridge_actions_unsupported` | `kind: action` mapping (e.g. `move_base` → `NavigateToPose`) |
| `type_mapping_missing` | no recorded `ros2_type` and not a standard package |

A mapping whose `ros2_name` differs from `ros1_name` is bridged under the ROS 1 name, because ros1_bridge keeps names. It is listed as `renamed_at_switch`. `bridge/<id>.yaml` holds the parameter_bridge `topics` list for that robot and is loaded with `rosparam load` next to that robot's ROS master (see Known limits for robots that share a master). Each entry carries the topic, the ROS 2 type, `queue_size` (the QoS depth) and the QoS from the next section. Task 4.1 pinned these key names against the ros1_bridge README. No official ros1_bridge binary exists for Jazzy, so `rollout.md` says the bridge host needs a source-built Noetic `ros_comm` plus ros1_bridge image, like the bundled `ros1-bridge.Dockerfile`.

## DDS and QoS (Requirement 3)

`dds/fleet.env` contains `RMW_IMPLEMENTATION`, `ROS_DOMAIN_ID`, `ROS_AUTOMATIC_DISCOVERY_RANGE` and `ROS_STATIC_PEERS` (peers joined with `;`). Every ROS 2 participant uses it: switched robots, bridges, Open-RMF and the demo. `ROS_LOCALHOST_ONLY` is never written, because Jazzy deprecates it. `bridge/<id>.env` repeats those lines and adds `ROS_MASTER_URI`.

`choose_qos(mapping, verification_pairs, message_type) -> QosChoice(reliability, durability, history, depth, source)`. The first match wins:

1. `expected_qos` from `topics.yaml` (`source: topics.yaml#<ros1_name>`), with missing policies filled from rule 3;
2. the publisher QoS of a pair with `compatible: true` on the mapped ROS 2 topic in the robot's QoS check (`source: verification.json#robots/<id>/checks/qos`);
3. the default for the message type (`source: default:<basis>`): `sensor_msgs/*` scans, images and point clouds use best effort, volatile, keep last 5; `nav_msgs/OccupancyGrid` uses reliable, transient local, keep last 1; everything else uses reliable, volatile, keep last 10.

`qos/<id>.yaml` is a `/**: ros__parameters: qos_overrides: <topic>: publisher|subscription: {...}` document for each eligible robot. The bridge entries use the same `QosChoice` objects, so the bridge and the QoS files cannot disagree (Requirement 3.6). `rollout.md` notes that `qos_overrides` apply only to nodes that enable QoS overriding.

## Rollout plan (Requirement 4)

`plan(gates, settings, context, unsupported) -> Rollout`. The order is `rollout_order` if it is set, else PASS robots before PARTIAL robots, each group sorted by robot ID. Step *k* switches only robot *r_k* and contains:

- **Preconditions:** step *k−1* finished its health window; *r_k* is eligible in `verification.json` (with its sha256); the fleet config is fresh; *r_k*'s bridge is running.
- **Switch:** stop *r_k*'s ROS 1 stack and bridge, then start its migrated ROS 2 stack from the migration branch with `dds/fleet.env` and `qos/<id>.yaml`.
- **Health checks:** *r_k* appears in Open-RMF fleet state within `state_timeout_s`; no other robot's state gap exceeds `state_timeout_s`; one `go-to-place` task for *r_k* finishes within `task_timeout_s`; and the PARTIAL watch items hold for `health_window_s`.
- **Rollback trigger:** any failed health check.
- **Rollback:** stop *r_k*'s ROS 2 stack, restore its ROS 1 stack from the recorded source branch at the baseline commit, restart its bridge from `bridge/<id>.yaml`, set `navigation_stack: ros1_move_base` in the fleet profile and rerun `fleet_config`.
- **Fleet during the step:** a table that gives every robot's stack. Only *r_k* changes.
- **After success:** set *r_k*'s `navigation_stack: ros2_nav2`, then rerun `fleet_config` and `deploy`. The rerun drops *r_k*'s bridge, and *r_{k+1}* becomes step 1.

`render_rollout_md` adds sections for switched robots, blocked robots (verdict and reason), unsupported and renamed bridge entries, settings tagged `default` with their basis, and the full-fleet rollback (the completed steps undone in reverse order). `render_deploy_json` writes `schema_version`, `outcome`, `target`, input sha256s, `gates`, the `rollout` steps, the `qos` choices with sources, `unsupported`, generated paths with sha256 and the diagnostic codes.

## Fleet demo (Requirement 7)

`demo_files(profile, gates, rollout, settings) -> Mapping[str, bytes]` writes `demo/compose.yaml`, `demo/phases.json` and byte copies of the bundled `demo_robot.py` and `demo_fleet_adapter.py` under `demo/scripts/`.

- **Phases.** Phase 0 runs pending robots on ROS 1 and switched robots on ROS 2. Phase *k* switches step *k*'s robot. Blocked robots stay on ROS 1. *n* steps give *n + 1* phases.
- **Compose services** (one Compose project; every service uses `../dds/fleet.env`):
  - `rmf`: image `doctor-ros-rmf-demo`, which runs the Open-RMF common launch headless and the demo fleet adapter, and mounts `../../fleet/rmf` read-only.
  - `<id>-ros1`: image `doctor-ros-noetic`, which runs `roscore` and `demo_robot.py --ros 1`.
  - `<id>-bridge`: image `doctor-ros-ros1-bridge`, which runs the parameter_bridge with `../bridge/<id>.yaml` and `ROS_MASTER_URI=http://<id>-ros1:11311`.
  - `<id>-ros2`: image `doctor-ros-jazzy`, which runs `demo_robot.py --ros 2`.
  - ROS 1 services carry the Compose profile `ros1-<id>` and ROS 2 services carry `ros2-<id>`. `phases.json` lists the profiles that are active in each phase.
- **demo_robot.py** is a standalone script like the Spec 2 probes. Its pure `step(state, goal, limits, dt)` drives a straight line at the fleet's linear limit. It publishes odometry and battery at 10 Hz, and it takes goals on `move_base_simple/goal` (ROS 1) or `goal_pose` (ROS 2) under the robot namespace.
- **demo_fleet_adapter.py** loads the generated `fleet_adapter.yaml` and nav graph with `rmf_adapter.easy_full_control`. It reads each robot's `doctor_ros` block (stack and state topics), sends navigation as goal poses, and reports arrival within the fleet vicinity. It is the reference consumer of the Spec 3 `doctor_ros` block. A production fleet adapter is not in this spec.
- **Images.** `ImagePreparer` builds the images from the bundled Dockerfiles on first use: `rmf-demo.Dockerfile` (`ros:jazzy` plus the released Open-RMF Jazzy packages) and `ros1-bridge.Dockerfile` (`ros:jazzy` plus Noetic `ros_comm` and ros1_bridge built from source). `DOCTOR_ROS_BRIDGE_IMAGE` and `DOCTOR_ROS_RMF_IMAGE` select prepared images instead.

The `fleet_demo` test (opt-in, excluded by default) copies a deployed fixture repository and prepares the images. For each phase it runs `compose --profile …  up -d` and samples `/fleet_states` from the `rmf` container through a probe. It then dispatches a `go-to-place` task to the phase's switched robot and asserts Requirement 7.3 and 7.4. It skips with a reason when Docker or Podman is missing.

## Report (Requirement 8)

`collect(texts: Mapping[str, str | None]) -> ReportInputs` parses `migration/migration-state.yaml`, `analysis.json`, `changes.json`, `logs/build.json`, `verification.json`, `fleet/fleet-config.json`, `fleet/fleet-profile.yaml` and `deploy/deploy.json`. Each section is in one of three states: `not_run` (file missing), `unreadable` (parse error, with the path) or `ok`.

`render(inputs) -> str` has these sections:

- **Overview:** source and migration branches, the baseline commit, and a table of stage outcomes.
- **Analysis:** packages, files by kind, and Fleet Interface robots.
- **Changes:** rule IDs with counts and the open TODO markers.
- **Build:** the latest outcome and attempts.
- **Verification:** robot × check verdicts, overall verdict, attempts and failures with evidence paths.
- **Fleet assumptions:** `provided`/`inferred`/`default` counts, the inferred and default tables, and unsupported rules.
- **Rollout plan:** gates, steps, the bridge coverage and unsupported entries.

The output is HTML5 with one inline `<style>` and no `<script>`. It has no `src=` or `href=` attribute with a scheme, only `#` anchors. Every value goes through `html.escape`, rows are sorted, and each table shows at most 200 rows plus a "N more" line. The output has LF line endings and no timestamps or host paths. The only commit ID it shows is the baseline commit.

`ReportRefresher(filesystem, policy).refresh(stage, outcome) -> ReportOutcome` (as implemented; see Known limits for why the report shares the stage commit):

1. Check `migration/report.html` against `ArtifactPolicy` stage `report`, and read its old bytes.
2. Collect and render the new report from the artifacts on disk and the stage outcome.
3. If the bytes are unchanged, return an unchanged outcome.
4. Otherwise write the file and return a changed outcome.
5. On a render or write error, write the old bytes back (or remove the file if it did not exist) and return `report_refresh_failed` with the cause.

`StageCommitter` gets an optional `report_refresher`. When it commits `analyze`, `migrate`, `build`, `verify`, `fleet_config` or `deploy`, it first calls the refresher and adds `migration/report.html` to that stage's commit when the report changed. This covers success and failure outcomes; an unchanged report adds nothing, so a repeated stage stays a no-op. If the stage commit fails, the refresher restores the old report. The `ReportOutcome` goes into `StageCommitResult.data["report"]`, and the stage outcome never changes. The production service graph (`services/wiring.py`, used by the CLI and the MCP server) shares one committer with a refresher. Service defaults and injected committers keep their behavior.

## DeployService flow

1. Reject `target == "aws"` with `deploy_target_unsupported` before any read, write or branch check.
2. Call `StageCommitter._ensure_migration_branch(context, "deploy")`.
3. Read the inputs, then run the gate. On a gate stop, go to step 8 with `failure`.
4. Build the settings skeleton, merge and validate. If the settings are invalid, go to step 8 with `failure` and `deploy_settings_invalid`.
5. Read `topics.yaml` for each robot; a robot whose file is missing is blocked with `topics_missing`.
6. Build the bridge, DDS, QoS, rollout and demo files. With no eligible robot, the outcome is `failure` and only `deploy.json` and the settings are written.
7. Remove every file under `migration/deploy/` that is not in the new tree, except `deploy-settings.yaml`, then write the new files.
8. Write `deploy.json` (and `rollout.md` when there is a plan), then commit once as `deploy: <outcome>`. A failure removes all generated files except `deploy-settings.yaml` and `deploy.json` (Requirement 5.3).

## CLI and MCP (Requirement 5.4, 5.5)

`doctor-ros deploy [--repository PATH] [--state PATH] [--target {site,aws}] [--json]`. The MCP `deploy` schema gains `target` (enum `site`, `aws`, default `site`). Both build a `DeployRequest` and call the shared `DeployService`. Both serialize `outcome`, `target`, `gates`, `rollout`, `generated`, `unsupported`, `artifact_paths`, `report_path`, `diagnostics` and `committed`. The CLI exits 0 only for `success`. With deploy implemented, no command needs a scope status, so this removes `SCOPE_COMMANDS`, `_SCOPE_TO_CLI` and the scope dispatch branches. The `scope` slot of both service containers stays as an unused optional field, and `services/scope.py` with `ScopeStatus` stays, because existing Spec 1–3 tests build containers positionally with them. For `aws`, both adapters send `DeployRequest(None, "aws")`, so the rejection reads no state. The Spec 1–3 tests that asserted the deploy scope status change to assert the real deploy. The exact six-command and six-tool surfaces stay as they are.

## Artifact and commit policy

`ArtifactPolicy` gains stage `deploy`, with prefix `migration/deploy/` and no other path, and stage `report`, with the exact path `migration/report.html`. `migration/report.html` is also allowed in the commits of the six reported stages. `StageCommitter.STAGES` gains `deploy`, which joins `_BOUNDED_PENDING_STAGES`. The commit message is `deploy: <outcome>`; the report has no commit of its own. Deploy writes nothing outside `migration/deploy/`, and the report writes nothing except `migration/report.html`.

## Error Handling

New diagnostic codes: `deploy_target_unsupported`, `fleet_config_required`, `fleet_config_stale`, `verification_missing`, `robot_not_verified`, `topics_missing`, `deploy_settings_invalid` (per field: `settings_schema_invalid`, `domain_id_out_of_range`, `discovery_range_unknown`, `peer_invalid`, `master_uri_invalid`, `rollout_order_invalid`, `default_value_modified`), `robot_not_in_profile` (warning), `no_robot_eligible`, `artifact_write_failed` and `report_refresh_failed` (warning, in `data["report"]`). Each diagnostic carries the file in `path` and the field or robot in `configured_value`. A dirty tree fails before any write, as in Spec 1.

## Packaging details (Requirement 6)

- **`plugin.json`:** `$schema` `https://agent-plugins.org/schemas/1.0.0/plugin.schema.json`, `name: doctor-ros`, `version` equal to `doctor_ros.__version__`, a description, author, repository, `license: Apache-2.0` and 5–7 keywords (`ros`, `ros2`, `ros-migration`, `open-rmf`, `robot-fleet`, `jazzy`). Only the fields the closed schema allows.
- **`mcp.json`:** `$schema` mcp 1.0.0 and `mcpServers.doctor-ros = {type: stdio, command: uvx, args: ["doctor-ros-mcp==<version>"]}`. No `env`, `disabled` or `autoApprove`.
- **Skills:**
  - `migrate-fleet`: the stage order, when Kiro must act (TODO markers, build fixes, self-repair, reading fleet documents), the six tools and their arguments, and the README's CLI statement.
  - `fill-fleet-profile`: reading user documents into `fleet-profile.yaml` with `provided`/`inferred` tags and sources, and `unsupported_rules`. This is the guidance Spec 3 deferred to this spec.
  - `roll-out-fleet`: deploy settings, one step at a time, updating `navigation_stack` after a step, rollback, and the demo.
- **`dev.kiro/steering/doctor-ros-rules.md`:** never write Open-RMF files, `migration/deploy/`, `migration/report.html` or `verification.json` by hand; switch one robot at a time; ask before choosing another migration branch name; robot control stays on the robots.
- **`dev.kiro/hooks/verify-self-repair.json`:** `{"version": "v1", "hooks": [{"name": "Doctor ROS verify self-repair", "trigger": "PostToolUse", "matcher": "(^|[^a-z])verify$", "action": {"type": "agent", "prompt": …}}]}`. The prompt names `repair_allowed`, `repair_cycle`, `robot_ids`, `repair_attempts_exhausted` and the limit of 3 (`MAX_REPAIR_ATTEMPTS`). The server's `plan_attempt` already refuses a fourth attempt, so the hook cannot exceed the bound even if Kiro ignores the prompt.

## Testing strategy

The default suite needs no Docker, ROS or Open-RMF. Pure functions get example tests and Hypothesis property tests (100+ cases, tag `Feature: deploy-demo-report, Property N`). The services use the Spec 1 fake Git and filesystem. The fixture `tests/fixtures/deploy/` extends the Spec 3 fleet fixture with three robots, `verification.json` (PASS, PARTIAL, FAIL), `topics.yaml` with an action and a custom type, and a successful `fleet-config.json`. The new opt-in marker `fleet_demo` joins the default exclusion. The Power package is checked with a schema test that runs offline against vendored copies of the two Agent Plugins schemas.

## Correctness Properties

1. **Gate.** For any verdict assignment, a robot is eligible exactly when its verdict is PASS or PARTIAL, and the outcome is `success`/`incomplete`/`failure` as defined. *Validates 1.4, 1.5*
2. **Fresh fleet config.** Any change to the profile bytes after `fleet_config` gives `fleet_config_stale`, and no file under `migration/deploy/` other than the settings and `deploy.json` exists afterwards. *Validates 1.2, 5.3*
3. **Bridge coverage.** For any profile, bridge files exist exactly for the pending robots. Each `kind: topic` mapping is either in the bridge or in `unsupported`, never both, and no action mapping appears in a bridge file. *Validates 2.1–2.3, 2.5*
4. **Settings merge.** `merge` never changes an existing value and is idempotent. Every filled value is `default` with a known basis. *Validates 3.1*
5. **QoS agreement.** For every topic in both a bridge file and a QoS file, the four policies are equal, and the source follows the precedence order. *Validates 3.5, 3.6*
6. **One robot per step.** For any eligible set and order, the steps form a permutation of the eligible pending robots. Each step's fleet table differs from the previous one in exactly that robot. Blocked robots never change. *Validates 4.1, 4.4, 7.2*
7. **Rerun advances the plan.** Marking step 1's robot `ros2_nav2`, regenerating the fleet config and redeploying removes its bridge and makes the old step 2 the new step 1. *Validates 2.5, 4.6*
8. **Determinism.** Deploy files, demo files and the report are byte-identical across runs and across permutations of key and list order in the inputs, and contain no absolute path. *Validates 5.2, 7.1, 8.4*
9. **Self-contained report.** For any inputs, including hostile strings, the HTML has no `<script`, no scheme in `src`/`href`, and every artifact string appears only escaped. *Validates 8.3*
10. **Report isolation.** With a refresher that fails at render, write or commit, the stage outcome and commit are unchanged, the old report bytes are restored and the tree is clean. *Validates 8.5, 8.6*
11. **Bounded repair.** A driver that follows the hook protocol against an always-FAIL fake runs at most `MAX_REPAIR_ATTEMPTS` repair cycles per robot and ends with `repair_attempts_exhausted`. *Validates 6.5, 6.6*
12. **Adapter parity.** For equal arguments and fakes, the CLI and MCP call `DeployService` once with equal `DeployRequest`s and emit equal payloads. `aws` is rejected by both without a commit. Neither touches a Language Model Service. *Validates 1.1, 5.4–5.6*

## Known limits

- **Report commit (deviation from Requirement 8.1).** The approved design committed the report separately as `report: <stage> <outcome>` after each stage commit. That would change the last commit message after every stage, and the Spec 1–3 end-to-end tests assert it (for example `git log -1` is `fleet_config: success`). Those tests had to stay intact, so the report is regenerated just before each stage commit and travels in that commit. It still shows that stage's outcome, a failure never changes the stage outcome, and no `report:` commits exist.
- **Packaging data.** The new data files (`demo_robot.py`, `demo_fleet_adapter.py`, `rmf-demo.Dockerfile`, `ros1-bridge.Dockerfile`) reach the wheel through the package directory, not through new `force-include` entries, because the Spec 1 packaging test pins the exact `force-include` table. A default-suite test checks the built wheel.
- **ros1_bridge format (checked in task 4.1 against the ros2/ros1_bridge README, master branch).** The README documents a `topics` list whose entries have `topic` (same name on both sides), `type` (the ROS 2 type, e.g. `std_msgs/msg/String`), `queue_size` and an optional `qos` block (`history`, `depth`, `reliability`, `durability`). It also documents the service lists `services_1_to_2` and `services_2_to_1`. It documents no direction-specific topic lists, so every bridged topic is bidirectional; the direction each entry is needed for is kept in `deploy.json` only. The README loads the file with `rosparam load bridge.yaml` into the global parameter namespace and does not document loading it into a private node namespace. So robots that share one ROS master cannot each run their own `parameter_bridge` from separate files without further, unverified setup; for a shared master, load one robot's file at a time or merge the files by hand. The README also states that Ubuntu 24.04 (Jazzy) has no ROS 1 and no supported ros1_bridge, so the bridge host needs a source-built bridge such as the bundled `ros1-bridge.Dockerfile`.
- **Actions are not bridged.** The README documents topics and services only, so `kind: action` mappings (e.g. `move_base` → `NavigateToPose`) are listed as `ros1_bridge_actions_unsupported`. ROS 1 robots are commanded through `move_base_simple/goal` instead.
- **Power hooks and steering (checked in task 13.1 against kiro.dev).** The Kiro Powers docs (powers, create, installation) describe only `plugin.json`, `mcp.json` and `skills/`. They document no Kiro extension directory inside a Power, so they do not say whether `dev.kiro/steering/` or `dev.kiro/hooks/` load when the Power is installed. The Power still ships both files as the source of truth, and the same rules are in the `migrate-fleet` skill. The skill and the README tell the user to copy the hook into the workspace's `.kiro/hooks/` (the documented hook location) and the rules into `.kiro/steering/` if Kiro does not pick them up. The hook docs say MCP tools appear in hook events as `mcp_<server>_<tool>` and that a matcher is an unanchored regex against that ID. They do not give the exact ID after the `power-<power>-<server>` prefix is cleaned up, so the matcher `(^|[^a-z])verify$` accepts any ID that ends in `verify` after a non-letter. The hook cannot exceed the limit, because the server's `plan_attempt` refuses a fourth repair attempt.
- **Fleet demo not run here.** The demo images, the Open-RMF launch arguments (`rmf_demos` `common.launch.xml` on the `jazzy` branch: `headless`, `use_sim_time`, `initial_map`, `config_file`), the `dispatch_go_to_place` options (`-F`, `-R`, `-p`) and the easy full control calls (`RobotCallbacks(navigate, stop, action)`, `add_robot(name, state, configuration, callbacks)`) were checked against the `rmf_demos` sources. The `fleet_demo` test itself was not run, because this work must not start containers. The Ubuntu package names in `ros1-bridge.Dockerfile` (`ros-core-dev` and the `ros-*-msgs-dev` packages) are unverified, and the Open-RMF fleet state topic name `fleet_states` is assumed from the fleet adapter. `DOCTOR_ROS_BRIDGE_IMAGE` and `DOCTOR_ROS_RMF_IMAGE` select prepared images instead.
- **Emergency stop.** Fleet profile schema v1 records `access.emergency_stop` as a behavior (`pause`), not a topic, so only `access.manual_mode_topic` is bridged from the access section.

## Open questions

- The exact parameter_bridge key names (`topics`, `topics_1_to_2`/`topics_2_to_1`, per-entry `qos`) are pinned in task 4.1 against the ros1_bridge README and checked by the `fleet_demo` test.
- Kiro's loading of `dev.kiro/hooks/` and the steering front-matter inside a Power are pinned in task 13.1 against kiro.dev. If Kiro does not load hooks from a Power, the `migrate-fleet` skill tells the user how to add the hook through the Hook UI, and the file stays the source of truth.
- The Open-RMF launch file and the dispatch command used by the demo are pinned in task 12.1 against the released Jazzy `rmf_demos` packages.
