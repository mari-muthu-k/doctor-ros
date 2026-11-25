# Implementation Plan: Doctor ROS Verify (F4)

## Overview

Implement F4 on top of the Spec 1 foundation: baseline recording from a temporary Git worktree in a Noetic container, rosbags conversion and replay, graph and QoS checks, a headless Gazebo Harmonic + Nav2 scenario, verdicts with FAIL > UNRESOLVED > PARTIAL > PASS precedence, per-robot attempt counters, `migration/verification.md|json` committed through `StageCommitter`, and the real `verify` in the CLI and MCP server. Every container, simulator, rosbags and ROS graph call sits behind a port. The default test suite needs neither Docker nor ROS. No task calls a Language Model Service.

## Tasks

- [x] 1.1 Add verification domain models, verdict functions, and the `verify` stage boundary.
  - Create `domain/verification.py` with `Verdict`, `CheckName`, `Criterion`, `Failure`, `CheckResult`, `RobotVerification`, `VerificationReport`, `VerifyRequest` and `VerifyResult`, with `to_dict`/`from_dict` and no timestamps or host paths.
  - Implement the pure `verification/verdicts.py`: `check_verdict`, `overall` (precedence plus deciding checks), `build_gate` over `migration/logs/build.json`, `unavailable_result` (Unavailable → UNRESOLVED criterion + Failure) and `next_attempt`.
  - Add stage `verify` to `ArtifactPolicy` (exact `migration/verification.md`, `migration/verification.json`; prefixes `migration/baseline/`, `migration/verification/`) and to `StageCommitter.STAGES`.
  - Tests: Hypothesis properties 1, 2, 3, 9 and 11; serialization round trips; ArtifactPolicy allow/reject cases for `verify`; a StageCommitter fake-Git test for a `verify` commit message per outcome.
  - _Requirements: 6.2, 6.3, 6.4, 6.5, 7.1, 7.2, 7.3_

- [x] 2.1 Add baseline models and the pure `topics.yaml` draft and merge.
  - Create `domain/baseline.py` with `TopicMapping`, `Tolerances` (documented defaults), `TopicsSpec`, `RosGraph`, `EndpointInfo`, `GoalOutcome`, `MessageSample`, `InputsSpec` and `BaselineManifest`, with safe-YAML/JSON load and dump.
  - Implement `verification/topics_draft.py`: `draft()` from the Fleet Interface, `changes.json` rule IDs, the analysis launch inventory and the ROS 1 graph, including the `move_base` → `NavigateToPose` `target_pose` semantic and `queue_size`/`latch` → `expected_qos`. Also implement `merge()`, where existing fields win and the draft only adds entries.
  - Tests: draft from the Spec 1 Python fixture's Fleet Interface; property 8 (edits preserved, idempotent merge); a semantic mapping across differing types survives re-drafting; invalid YAML gives a diagnostic.
  - _Requirements: 1.5, 1.6, 3.2_

- [x] 3.1 Implement the pure graph diff and QoS compatibility checks.
  - Implement `verification/graph_diff.py`. It maps names through `node_map` and topic mappings, reports missing nodes, topics and (publisher, topic, subscriber) connections separately with expected identity and evidence, and lists found items as coverage.
  - Implement `verification/qos.py` with the ROS 2 reliability and durability rules, history and depth plus durability against `expected_qos`, reported observed and expected settings per pair, unknown QoS as `passed=None`, and UNRESOLVED when nothing is evaluable.
  - Tests: properties 4 and 5; the full reliability × durability table; history mismatch and latch → transient_local cases; empty-graph and unknown-QoS cases never PASS.
  - _Requirements: 3.2, 3.3, 3.4, 3.5, 3.6, 4.1, 4.2, 4.3, 4.4, 4.5, 4.6_

- [x] 4.1 Implement the pure replay and scenario comparisons.
  - Implement `verification/replay_compare.py`: output coverage (missing/unexpected), per-topic count difference, index-aligned numeric comparison with `field_map`, `ignore_fields` and abs/rel tolerances, ordering violations versus value mismatches, and soft latency.
  - Implement `verification/scenario_compare.py`: reached-goal set and unreached list, order of reached goals, and path length (hard), time to goal (soft), and loaded asset paths as evidence.
  - Tests: properties 6 and 7; a numeric perturbation at and just beyond tolerance; a swapped-sample ordering case; time-only deviation gives PARTIAL; an unreached goal gives FAIL.
  - _Requirements: 2.4, 2.5, 2.6, 5.4, 5.5, 5.6_

- [x] 5.1 Ship the Noetic and jazzy-sim images and extract the shared image preparation.
  - Add `data/noetic.Dockerfile` (`ros:noetic`, Gazebo Classic via `gazebo_ros_pkgs`, navigation stack, map_server, xacro, catkin, `apt-get update`, `rosdep update`) and `data/jazzy-sim.Dockerfile` (`ros:jazzy`, `ros_gz` for Gazebo Harmonic, Nav2 and bringup, rosbag2 mcap storage, colcon, kept apt lists, `rosdep update`).
  - Add `data/ros1_probe.py` and `data/ros2_probe.py` (`graph` and `navigate` subcommands emitting JSON), resource readers in `resources.py`, and `pyproject.toml` force-includes for all four files.
  - Extract `services/images.py` `ImagePreparer` from `BuildService._prepare_image`, parameterised by Dockerfile resource and default image name, and make `BuildService` use it.
  - Tests: wheel and sdist contain the new data files; installed-resource loading without a checkout; Dockerfile content checks for the required packages; first-use build of `doctor-ros-noetic:latest` and `doctor-ros-jazzy-sim:latest` with a recording runtime for Docker and Podman; all Spec 1 build tests still pass unchanged.
  - _Requirements: 1.2, 5.1, 5.2_

- [x] 6.1 Add container sessions, Git worktree operations, the ROS port protocols and the test fakes.
  - Add `Mount`, `ContainerSession` and `start_session()` to `ports/containers.py` for Docker and Podman (detached start, `exec`, always `rm --force`, host paths only in `--mount` argv).
  - Add `add_worktree()` and `remove_worktree()` (with `worktree prune`) to `GitRepository`, the real adapter and the Spec 1 fake.
  - Create `ports/ros.py` with `Unavailable`, `BaselineRecorder`, `MigratedRunner`, `BagConverter`, `BagReader`, `BaselinePlan`, `VerificationPlan`, `BaselineObservation` and `MigratedObservation`. Create `tests/fakes/verify.py` with configurable fakes for each port.
  - Tests: recording-runner argv for session start, exec and guaranteed removal on exception; a start failure raises; real-Git temp-repo test that a worktree is created at a commit and removed while the working tree, branch and status are unchanged; fakes satisfy the protocols.
  - _Requirements: 1.1, 2.2, 3.1, 4.1, 5.1_

- [x] 7.1 Implement the rosbags converter and reader adapters.
  - Add the `rosbags` dependency (pinned range) and `ports/bags.py`: ROS 1 → ROS 2 conversion, ROS 1 and mcap reading into `MessageSample`s with flattened dotted numeric/string/bool fields, and failures mapped to `Unavailable("bag")`.
  - Tests: write a small ROS 1 bag and an mcap bag with rosbags writers in `tmp_path`; conversion preserves topics, counts and order; flattened fields match; corrupt or missing bags give `Unavailable` with the bag path.
  - _Requirements: 2.1, 2.3, 2.6_

- [x] 8.1 Implement the real Noetic baseline recorder adapter.
  - Implement the recorder in `ports/ros_containers.py` on `ContainerSession`. It mounts the worktree read-only using `WorkspaceLayoutDetector`, runs rosdep and `catkin_make`, `roslaunch` of `launch_ros1`, `ros1_probe.py graph`, scripted input playback with `rosbag record`, and headless Gazebo Classic with `ros1_probe.py navigate`.
  - Map a missing runtime, image, container, Gazebo, asset or launch failure to `Unavailable` with the session log path; write session output to the observation log.
  - Tests: recording `ProcessRunner`/runtime asserts the command sequence, mounts, robot namespace, the imported-bag path (no recording) and the no-inputs path (graph only); each injected failure maps to the right `Unavailable` dependency.
  - _Requirements: 1.2, 1.3, 1.4, 1.5_

- [x] 9.1 Implement the real jazzy-sim migrated runner adapter.
  - Implement the runner: Spec 1 mount layout, rosdep then colcon, launch of only `launch_ros2` with `use_sim_time:=true`, `ros2_probe.py graph` with QoS and rosbag2/ros2cli/probe nodes excluded, `ros2 bag play --clock` of the input topics with `ros2 bag record -s mcap` of the output topics, then `gz sim -s -r`, Nav2 bringup and `ros2_probe.py navigate` in the recorded goal order.
  - Map runtime, image, build, Gazebo, Nav2 lifecycle timeout, missing app nodes and missing assets to `Unavailable`; record loaded asset paths.
  - Tests: recording runtime asserts the command order, `use_sim_time`, `--clock`, topic filters, headless `-s`, and goal order; each injected failure gives the matching `Unavailable` and never a value.
  - _Requirements: 2.2, 2.3, 3.1, 4.1, 5.1, 5.3, 5.4, 5.6_

- [x] 10.1 Implement `BaselineService`.
  - Read `baseline_commit` from the stage context, ensure the migration branch, and create and always remove the temporary worktree. Prepare the Noetic image, call `BaselineRecorder`, and write `baseline.bag` (recorded or a copy of the imported bag), `graph.json`, `navigation.json`, `baseline.yaml` and the merged `topics.yaml` under `migration/baseline/<robot_id>/`.
  - Record `source: none` when neither `inputs.yaml` nor an imported bag exists. Reject `import_bag` unless exactly one robot is selected.
  - Tests with fakes: property 12 (snapshot identical, no worktree left, including when the recorder raises); scripted, imported and none sources; existing `topics.yaml` edits preserved on re-record; worktree failure gives `worktree_failed` and leaves the repository unchanged.
  - _Requirements: 1.1, 1.3, 1.4, 1.5, 1.6_

- [x] 11.1 Implement `VerifyService`, the reports and the stage commit.
  - Orchestrate per the design flow: load the context, Fleet Interface, `changes.json` and the previous `verification.json`; select robots; optionally record baselines; apply the build gate; per robot, isolated, convert the bag, call `MigratedRunner` once, read the bags and run the four pure checks; compute overall verdicts and attempts.
  - Implement `verification/render.py` for deterministic `verification.md` and `verification.json` (per-robot and per-check verdicts, deciding checks, failures with check, robot, expected, observed, severity and evidence path, attempt and `repair_allowed`). Write the evidence under `migration/verification/<robot_id>/` and commit once with stage `verify` for every outcome.
  - Tests with fakes: a failed or missing build log makes every check UNRESOLVED with no container call; each `Unavailable` dependency gives UNRESOLVED, never PASS; one robot raising does not affect another; property 10 (fleet of one); repair cycle at attempt 3 is blocked and keeps the stored evidence; PASS resets the counter; byte-identical artifacts on rerun; a commit is made for PASS, FAIL and UNRESOLVED.
  - _Requirements: 2.1, 2.2, 2.3, 3.1, 4.1, 5.3, 6.1, 6.3, 6.4, 6.5, 6.6, 7.1, 7.2, 7.3, 7.4, 8.6_

- [x] 12.1 Replace the verify scope stub in the CLI and MCP server.
  - Add `--robot` (repeatable), `--record-baseline`, `--import-bag`, `--repair-cycle` and `--runtime` to `doctor-ros verify`. Add `robots`, `record_baseline`, `import_bag`, `repair_cycle` and `runtime` to the MCP `verify` schema. Remove `verify` from `SCOPE_COMMANDS` and `_SCOPE_TO_CLI`, and add `verify` to both `ServiceContainer`s.
  - Map the outcome to exit code (0 only for `success`) and serialize the shared payload: overall, check verdicts, failures, attempt, `repair_allowed`, artifact paths and diagnostics. Keep `fleet-config` and `deploy` on `ScopeStatusProvider`.
  - Tests: property 13 (equal `VerifyRequest`s and payloads from CLI and MCP with recording services); no separate baseline command or tool; exact six-command and six-tool surfaces unchanged; no Language Model Service access; update the Spec 1 tests that asserted the verify scope status.
  - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5_

- [x] 13.1 Add the verify fixture and the fault-injection tests.
  - Create `tests/fixtures/verify/`: a migrated ROS 2 Python package (a battery monitor with a threshold constant and publisher QoS in code, plus `waypoints.yaml`), its `topics.yaml`, `inputs.yaml`, baseline graph, navigation outcomes and a baseline bag generated by a rosbags-writer helper.
  - Add a fixture-aware fake `MigratedRunner` that derives the graph/QoS (via `ast`), replay outputs (threshold) and goal outcomes (YAML) from a `tmp_path` copy of the package.
  - Tests: the unmodified copy gives PASS on all four checks; an injected wrong waypoint gives a scenario FAIL, an inverted threshold gives a replay FAIL, and a wrong QoS gives a QoS FAIL, each with complete failure details; the original fixture bytes are unchanged after every test.
  - _Requirements: 7.5, 7.6, 2.6, 4.6, 5.5_

- [x] 14.1 Add the opt-in real-container tests and a final end-to-end checkpoint.
  - Register the `ros_containers` marker with `addopts = "-m 'not ros_containers'"`. Under the marker, record a real Noetic baseline for the fixture, run a real jazzy-sim verify, and repeat the three fault injections; skip with a reason when Docker/Podman is absent.
  - Add a default-suite end-to-end test: in a temporary Git repo with fakes, run `doctor-ros analyze`, `migrate`, `build`, then `verify --record-baseline` and `verify`. Assert the artifacts, the `verify` commits on the migration branch, an untouched source branch, a clean tree, and that `fleet-config` and `deploy` still return the scope status.
  - Tests: the default `pytest` run collects no `ros_containers` test and needs no Docker or ROS; `pytest -m ros_containers` selects only the real-container tests.
  - _Requirements: 1.1–8.6_

## Notes

- All implementation and test sub-tasks are required.
- Pure functions (tasks 1–4) have no I/O; services and adapters depend on them, never the reverse.
- Real-container tests run only with `pytest -m ros_containers`.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1", "3.1", "4.1"] },
    { "id": 2, "tasks": ["5.1", "6.1"] },
    { "id": 3, "tasks": ["7.1", "8.1", "9.1"] },
    { "id": 4, "tasks": ["10.1"] },
    { "id": 5, "tasks": ["11.1"] },
    { "id": 6, "tasks": ["12.1", "13.1"] },
    { "id": 7, "tasks": ["14.1"] }
  ]
}
```
