# Design Document: Doctor ROS Verify (F4)

## Overview

This design covers only F4 and its CLI/MCP exposure under F10. `verify` checks, per robot in the Fleet Interface, that the migrated ROS 2 Jazzy code preserves the recorded ROS 1 behavior through four checks: replay, graph, QoS and a headless Gazebo Harmonic navigation scenario. A single robot is a fleet of one and uses the same path, models and result schema. Baseline recording is an option of `verify`, not a new command or tool.

Fleet configuration, deploy, packaging, hooks, the fleet demo, HTML reporting, AWS and self-repair hooks are out of scope. No code in this design calls a Language Model Service.

The design reuses the Spec 1 foundation: `ProcessRunner`, `FileSystem`, `GitRepository`, `ContainerRuntime` (Docker/Podman), the parser ports, `StageContextLoader`, `StageCommitter`, `ArtifactPolicy`, the Fleet Interface models, `migration/analysis.json`, `migration/changes.json` and the build log `migration/logs/build.json`. It replaces the `verify` scope stub in `cli.py` and `mcp_server.py`; `fleet-config` and `deploy` keep using `ScopeStatusProvider`.

Design rules:

1. Every container, simulator, rosbags and ROS graph call sits behind a port. Services and checks are tested with fakes.
2. Graph diff, QoS compatibility, replay comparison, scenario comparison, verdict precedence, the build gate and the attempt counter are pure functions over domain models.
3. A missing runtime, image, Gazebo, Nav2, asset, baseline, build or migrated app produces UNRESOLVED with evidence. No code path turns an unevaluated criterion into PASS.
4. Baseline recording runs from a temporary Git worktree and never changes the working tree or the active branch.

## Architecture

```text
  doctor-ros verify (CLI)        MCP tool "verify"
            \                       /
             +---- VerifyService ---+          (services/verify.py)
                  |            |
          BaselineService   pure checks (verification/*)
                  |            ^
       +----------+------------+---------------------------+
       |          |            |                           |
  GitRepository  FileSystem  ROS ports (ports/ros.py)   StageCommitter
  (+worktree)                 BaselineRecorder  MigratedRunner
                              BagConverter      BagReader
                                   |                 |
                     ports/ros_containers.py    ports/bags.py (rosbags)
                                   |
                      ContainerRuntime.start_session (Docker/Podman)
                                   |
                     noetic.Dockerfile / jazzy-sim.Dockerfile (package data)
```

`VerifyService` orchestrates; it never builds a container command itself. The ROS ports return observations in which every part is either a value or an `Unavailable` record. Pure check functions turn observations plus baseline into `CheckResult`s.

## Package structure

New and changed modules, following the Spec 1 layout (real adapters live in `ports/`):

```text
src/doctor_ros/
  data/
    jazzy.Dockerfile          # unchanged (Spec 1)
    noetic.Dockerfile         # new: ROS 1 Noetic + Gazebo Classic + navigation
    jazzy-sim.Dockerfile      # new: Jazzy + ros_gz (Harmonic) + Nav2 + rosbag2 mcap
    ros1_probe.py             # new: in-container graph + navigate helper (rospy)
    ros2_probe.py             # new: in-container graph/QoS + navigate helper (rclpy)
  domain/
    baseline.py               # inputs.yaml, topics.yaml, graph, navigation models
    verification.py           # Verdict, Criterion, Failure, CheckResult, reports
  verification/               # pure functions only, no I/O
    topics_draft.py           # draft + merge of topics.yaml
    graph_diff.py
    qos.py
    replay_compare.py
    scenario_compare.py
    verdicts.py               # check verdict, overall precedence, build gate, attempts
    render.py                 # verification.md / verification.json payloads
  ports/
    containers.py             # + ContainerSession, start_session()
    git.py                    # + add_worktree(), remove_worktree()
    ros.py                    # ROS port protocols + Unavailable
    ros_containers.py         # real BaselineRecorder / MigratedRunner
    bags.py                   # rosbags BagConverter / BagReader
  services/
    images.py                 # ImagePreparer extracted from BuildService._prepare_image
    baseline.py               # BaselineService
    verify.py                 # VerifyService
    staging.py                # STAGES gains "verify"
  domain/paths.py             # ArtifactPolicy gains the "verify" stage
  resources.py                # readers for the new package data
  cli.py, mcp_server.py       # real verify replaces the scope stub
```

`pyproject.toml` force-includes the four new data files, adds the runtime dependency `rosbags`, and registers the pytest marker `ros_containers` with `addopts = "-m 'not ros_containers'"`.

## Components and Interfaces

```python
@dataclass(frozen=True)
class VerifyRequest:
    context: StageContext
    robot_ids: tuple[str, ...] = ()          # empty = every robot in the Fleet Interface
    record_baseline: bool = False
    import_bag: Path | None = None           # requires exactly one selected robot
    repair_cycle: bool = False
    runtime: Literal["docker", "podman"] = "docker"

class VerifyService(Protocol):
    def verify(self, request: VerifyRequest) -> VerifyResult: ...
```

`VerifyResult(ServiceResult)` adds `report: VerificationReport` and `artifact_paths = ("migration/verification.md", "migration/verification.json")`.

### Container sessions

`ContainerRuntime` gains one method; `run_build` is unchanged.

```python
@dataclass(frozen=True)
class Mount:
    source: str          # host path or volume name
    target: str          # container path
    kind: Literal["bind", "volume"]
    readonly: bool = False

class ContainerSession(Protocol):
    def exec(self, command: str, *, detach: bool = False, timeout: float | None = None) -> ProcessResult: ...

class ContainerRuntime(Protocol):
    @contextmanager
    def start_session(self, image: str, mounts: Sequence[Mount], env: Mapping[str, str]) -> Iterator[ContainerSession]: ...
```

`start_session` uses the same detached `run ... sleep infinity`, `exec bash -lc`, and always-`rm --force` pattern as `run_build`. Host paths appear only in `--mount` argv values, never in the in-container command string. A failed start raises `RuntimeError`, which adapters convert to `Unavailable("container", ...)`.

### Image preparation

`ImagePreparer.prepare(runtime, image, dockerfile_resource)` is the body of `BuildService._prepare_image`, parameterised by the package-data Dockerfile name. `BuildService` calls it with `jazzy.Dockerfile`; verify calls it with `noetic.Dockerfile` (`doctor-ros-noetic:latest`) and `jazzy-sim.Dockerfile` (`doctor-ros-jazzy-sim:latest`). Missing images are built on first use with the selected runtime from `importlib.resources`, and each operation is recorded. Spec 1 build tests must still pass unchanged.

### Git worktree

`GitRepository` gains `add_worktree(path, commit)` (`git worktree add --detach -- <path> <commit>`) and `remove_worktree(path)` (`git worktree remove --force -- <path>` then `git worktree prune`). The worktree path is a fresh `tempfile.mkdtemp()` directory outside the repository. Only `.git/worktrees/` metadata changes, and removal runs in `finally`.

### ROS ports

```python
@dataclass(frozen=True)
class Unavailable:
    dependency: Literal["runtime", "image", "container", "gazebo", "nav2", "asset",
                        "baseline", "build", "migrated_app", "bag"]
    detail: str
    evidence_path: str | None

T = TypeVar("T")
Observed = T | Unavailable

class BaselineRecorder(Protocol):     # Noetic + Gazebo Classic
    def record(self, plan: BaselinePlan) -> BaselineObservation: ...

class MigratedRunner(Protocol):       # jazzy-sim: build, launch, probe, replay, scenario
    def run(self, plan: VerificationPlan) -> MigratedObservation: ...

class BagConverter(Protocol):
    def to_ros2(self, ros1_bag: Path, out_dir: Path) -> Observed[Path]: ...

class BagReader(Protocol):
    def read(self, bag: Path, topics: Sequence[str]) -> Observed[Mapping[str, tuple[MessageSample, ...]]]: ...
```

`BaselineObservation` holds `bag: Observed[Path]`, `graph: Observed[RosGraph]`, `navigation: Observed[tuple[GoalOutcome, ...]]` and `log_path`. `MigratedObservation` holds `graph: Observed[RosGraph]` (with QoS per endpoint), `output_bag: Observed[Path]`, `navigation: Observed[tuple[GoalOutcome, ...]]`, `loaded_assets: tuple[str, ...]` and `log_path`.

Real adapters (`ports/ros_containers.py`):

- **Noetic recorder.** It mounts the worktree read-only at `/ws/src` (or `/ws/src/<pkg>`, reusing `WorkspaceLayoutDetector`), runs `rosdep install` and `catkin_make`, then `roslaunch` of the robot's ROS 1 launch file. It runs `ros1_probe.py graph` (master `getSystemState`/`getTopicTypes`), then either plays scripted inputs while `rosbag record` captures the input and output topics, or skips recording when an imported bag is supplied. Last, it starts Gazebo Classic headless (`gui:=false`) and runs `ros1_probe.py navigate` (move_base action goals; time to goal from sim time; path length integrated from the odometry topic).
- **Jazzy runner.** It builds the migrated workspace with the same mount layout and rosdep-then-colcon sequence as Spec 1, then launches only the migrated application launch file with `use_sim_time:=true`. It runs `ros2_probe.py graph`, which reports QoS through `get_publishers_info_by_topic`/`get_subscriptions_info_by_topic` and excludes `rosbag2_*`, `_ros2cli_*` and the probe node itself. It then runs `ros2 bag play --clock --topics <inputs>` alongside `ros2 bag record -s mcap --topics <outputs>`. For the scenario it starts `gz sim -s -r <world>` headless with Nav2 bringup and runs `ros2_probe.py navigate`, which sends `NavigateToPose` goals in the recorded order.
- Each adapter maps failures to `Unavailable`: a missing runtime executable maps to `runtime`, a failed image build to `image`, a missing `gz` or a server exit to `gazebo`, Nav2 lifecycle nodes not active within the timeout to `nav2`, a launch exit or no nodes to `migrated_app`, and a missing world, map or model file to `asset` (checked on the host before the session starts). Session stdout/stderr is written to the observation's `log_path`.

`ports/bags.py` implements `BagConverter` with the rosbags converter API (version pinned in `pyproject.toml`) and `BagReader` with rosbags' ROS 1/ROS 2 readers. ROS 1 bags embed their message definitions and Jazzy mcap bags embed schemas, so custom types deserialize without a ROS install. `MessageSample` is `(index, time_ns, fields: Mapping[str, float | int | str | bool])` with flattened dotted field paths.

## Data Models

`domain/baseline.py`:

```python
@dataclass(frozen=True)
class TopicMapping:
    ros1_name: str; ros2_name: str
    ros1_type: str; ros2_type: str
    direction: Literal["input", "output"]
    semantic: str | None = None                 # e.g. "target_pose"
    field_map: Mapping[str, str] = {}           # ros1 field path -> ros2 field path
    rule_id: str | None = None                  # from changes.json, e.g. move_base -> NavigateToPose
    expected_qos: Mapping[str, str] = {}        # reliability, durability, history, depth

@dataclass(frozen=True)
class Tolerances:                               # documented defaults
    numeric_abs: float = 1e-6
    numeric_rel: float = 1e-3
    count_abs: int = 0
    path_length_rel: float = 0.25               # hard
    time_to_goal_rel: float = 0.5               # soft
    latency_ms: float = 200.0                   # soft
    ignore_fields: tuple[str, ...] = ("header.stamp", "header.seq")

@dataclass(frozen=True)
class TopicsSpec:                               # migration/baseline/<robot_id>/topics.yaml
    robot_id: str
    launch_ros1: str | None; launch_ros2: str | None
    odometry_topic: str | None
    node_map: Mapping[str, str]                 # ros1 node -> ros2 node
    topics: tuple[TopicMapping, ...]
    tolerances: Tolerances

@dataclass(frozen=True)
class RosGraph:
    nodes: frozenset[str]
    topics: Mapping[str, str]                   # name -> type
    publishers: Mapping[str, tuple[EndpointInfo, ...]]
    subscribers: Mapping[str, tuple[EndpointInfo, ...]]
    # EndpointInfo(node, qos: Mapping[str, str] | None); ROS 1 qos is None

@dataclass(frozen=True)
class GoalOutcome:
    goal_id: str; order: int; reached: bool
    time_to_goal_s: float | None; path_length_m: float | None
```

`inputs.yaml` (user-provided, optional) contains `topics:` (scripted messages with type, rate and payloads) and `scenario:` (`classic_world`, `harmonic_world`, `map`, `robot_model`, `spawn`, ordered `goals` with `id`, `x`, `y`, `yaw`). Asset paths are repository-relative.

`domain/verification.py`:

```python
Verdict = Literal["PASS", "PARTIAL", "FAIL", "UNRESOLVED"]
CheckName = Literal["replay", "graph", "qos", "scenario"]

@dataclass(frozen=True)
class Criterion:
    name: str; hard: bool
    passed: bool | None            # None = not evaluable
    expected: str; observed: str; evidence_path: str | None

@dataclass(frozen=True)
class Failure:
    check: CheckName; robot_id: str
    expected: str; observed: str
    severity: Literal["hard", "soft", "unresolved"]
    evidence_path: str

@dataclass(frozen=True)
class CheckResult:
    check: CheckName; robot_id: str; verdict: Verdict
    criteria: tuple[Criterion, ...]; failures: tuple[Failure, ...]
    evidence: tuple[str, ...]

@dataclass(frozen=True)
class RobotVerification:
    robot_id: str; checks: tuple[CheckResult, ...]   # always all four, fixed order
    overall: Verdict; deciding_checks: tuple[CheckName, ...]
    attempt: int; repair_allowed: bool

@dataclass(frozen=True)
class VerificationReport:
    schema_version: int; baseline_commit: str; migration_branch: str
    build_log: Mapping[str, str]; overall: Verdict
    robots: tuple[RobotVerification, ...]             # sorted by robot_id
```

Reports contain no timestamps or host paths, so identical inputs give byte-identical artifacts.

## Baseline recording (Requirement 1)

`BaselineService.record(context, robot, import_bag)`:

1. Read `baseline_commit` from `StageContext` (loaded from `.git/doctor-ros/state.yaml`). Ensure the migration branch with `StageCommitter._ensure_migration_branch`.
2. Create the temporary worktree at `baseline_commit`. Inside `try/finally`: prepare `doctor-ros-noetic:latest`, then call `BaselineRecorder.record` with the worktree path, the robot's namespace, and `inputs.yaml` if present. Remove the worktree afterwards.
3. Write to `migration/baseline/<robot_id>/`: `baseline.bag` (recorded, or a copy of the imported bag), `graph.json`, `navigation.json` (when the scenario ran), `baseline.yaml` (commit, source `scripted|imported`, sha256 of the bag, recorder log path) and `topics.yaml`.
4. Without `inputs.yaml` or an imported bag, the graph and `topics.yaml` are still recorded because they need only the launch file. `baseline.yaml` records `source: none`, so replay and scenario become UNRESOLVED (`dependency: baseline`).

`topics_draft.draft(fleet_interface, changes, ros1_graph, analysis)` is pure. It takes the robot's endpoints as inputs and outputs (subscribed endpoints are inputs, published ones are outputs). ROS 2 names and types come from `changes.json` (rule IDs and in-place paths), and known rule mappings get a semantic, for example `move_base` / `MoveBaseAction` → `navigate_to_pose` / `nav2_msgs/action/NavigateToPose` with `semantic: target_pose` and `field_map: {goal.target_pose: pose}`. `expected_qos` comes from `queue_size` → depth and `latch` → transient_local. The draft also sets the launch file paths from the analysis inventory and uses the default `Tolerances`.

`topics_draft.merge(existing, draft)` is pure. Existing entries win field by field, matched by `ros1_name` (topics) and by key (nodes, tolerances, launch). The draft only adds entries that are missing. Re-recording therefore keeps every edit, including semantic mappings across differing types. `merge(draft, draft) == draft`.

## Checks

All functions below are pure and return a `CheckResult`.

**Build gate (Req 6.3).** `build_gate(log: Mapping | None) -> Unavailable | None` reads `outcome` from `migration/logs/build.json`. A missing file, unreadable JSON or any outcome other than `success` returns `Unavailable("build", ..., "migration/logs/build.json")`. The service then returns all four checks UNRESOLVED for every robot without starting a container.

**Replay (Req 2).** `compare_replay(spec, baseline_samples, observed_samples, latency)`. Hard criteria are output coverage (missing and unexpected output topics after mapping), per-output count difference within `count_abs`, and numeric fields compared index by index under `numeric_abs`/`numeric_rel` after `field_map` and `ignore_fields`. An index that fails tolerance but matches a different baseline index is reported as an ordering violation; otherwise it is a value mismatch. Latency is soft: the delay from the first input to each output's first message must stay within `latency_ms`.

**Graph (Req 3).** `diff_graph(baseline, observed, spec)` maps ROS 1 names through `node_map` and topic mappings (identity when unmapped). It reports `missing_nodes`, `missing_topics` and `missing_connections`, where a connection is a (publisher node, topic, subscriber node) triple. Each missing item carries its expected identity or mapping and the evidence path. Found items are listed as coverage. Extra ROS 2 items are informational only.

**QoS (Req 4).** `check_qos(observed, spec)` checks each mapped topic's publisher × subscriber pairs against the ROS 2 rules: a BEST_EFFORT publisher with a RELIABLE subscription is incompatible, and a VOLATILE publisher with a TRANSIENT_LOCAL subscription is incompatible. ROS 2 matches any history, so history is checked against `expected_qos` (KEEP_LAST with depth equal to the recorded `queue_size`), and both endpoints' history settings are reported. Durability is also checked against `expected_qos`, where `latch` means transient_local. Each incompatibility lists the pair, the conflicting setting, the expected and observed values. All criteria are hard. A topic with unknown QoS gives `passed=None`, and no pairs and no expectations give UNRESOLVED.

**Scenario (Req 5).** `compare_scenario(baseline_goals, observed_goals, tolerances)`. Hard criteria are the same set of reached goals (unreached goals are listed), the same order of reached goals, and path length within `path_length_rel`. Time to goal within `time_to_goal_rel` is soft. Every loaded asset path is listed in `evidence`. Unavailable Gazebo, Nav2, app or asset maps to UNRESOLVED with that dependency.

**Verdicts (Req 6.2, 6.4, 6.5).**

```python
def check_verdict(criteria) -> Verdict:
    if not criteria: return "UNRESOLVED"
    if any(c.hard and c.passed is False for c in criteria): return "FAIL"
    if any(c.passed is None for c in criteria): return "UNRESOLVED"
    if any(not c.hard and c.passed is False for c in criteria): return "PARTIAL"
    return "PASS"

PRECEDENCE = ("FAIL", "UNRESOLVED", "PARTIAL", "PASS")
def overall(checks) -> tuple[Verdict, tuple[CheckName, ...]]  # worst verdict + checks that have it
```

An `Unavailable` becomes one criterion with `passed=None` and a `Failure(severity="unresolved")` whose evidence path points at the session log or missing file. Every non-PASS check has at least one `Failure`.

**Attempts (Req 7.2–7.4).** `next_attempt(stored, repair_cycle, overall) -> (attempt, repair_allowed, run)`. With `repair_cycle` and `stored >= 3`, `run=False`: the robot is not re-verified, its stored result and evidence are kept, and the diagnostic `repair_attempts_exhausted` is added. With `repair_cycle` otherwise, `attempt = stored + 1`. Without it, the stored value is kept. An overall PASS resets the counter to 0. `repair_allowed = overall != "PASS" and attempt < 3`. Verify never runs a repair itself.

## VerifyService flow

1. Load `StageContext` with `StageContextLoader`, ensure the migration branch, then load `migration/fleet/fleet-interface.yaml`, `migration/changes.json` and the previous `migration/verification.json`. Select robots (an unknown `robot_id` is a request failure). A single robot is a fleet of one.
2. If `record_baseline`, run `BaselineService.record` for each selected robot.
3. Apply the build gate.
4. For each robot, in sorted order and isolated from the others: load the baseline and `topics.yaml` (missing means `Unavailable("baseline")`), check the scenario assets on the host, convert `baseline.bag` with `BagConverter`, prepare `doctor-ros-jazzy-sim:latest`, and call `MigratedRunner.run` once. Then read both bags with `BagReader` and run the four pure checks. One robot's exception becomes UNRESOLVED for that robot only.
5. Compute overall verdicts and attempts, render `verification.md` and `verification.json` with `render.py`, write per-check evidence to `migration/verification/<robot_id>/{graph,qos,replay,scenario}.json` plus session logs, and commit once through `StageCommitter.commit(context, "verify", outcome, artifacts)`.

Commit outcome mapping: the run's overall FAIL gives `failure`, UNRESOLVED gives `incomplete`, and PASS or PARTIAL gives `success`. The CLI exits 0 only for `success`.

## CLI and MCP (Requirement 8)

`doctor-ros verify [--repository PATH] [--robot ID ...] [--record-baseline] [--import-bag PATH] [--repair-cycle] [--runtime docker|podman] [--json]`

The MCP tool `verify` takes the same arguments in snake_case: `robots`, `record_baseline`, `import_bag`, `repair_cycle`, `runtime`. Both build a `VerifyRequest` and call the shared `VerifyService` directly. `verify` is removed from `SCOPE_COMMANDS` and `_SCOPE_TO_CLI`, and the tool description changes. Both adapters serialize the same payload: `outcome`, `overall`, per-robot `checks` with verdicts and failures, `attempt`, `repair_allowed`, `artifact_paths`, `diagnostics` and `committed`. The Spec 1 tests that asserted the verify scope status are updated; the `fleet-config` and `deploy` assertions are kept.

## Artifact and commit policy

`ArtifactPolicy` gains the stage `verify` with exact paths `migration/verification.md` and `migration/verification.json`, plus the prefixes `migration/baseline/` and `migration/verification/`. `StageCommitter.STAGES` gains `verify`. Nothing outside `migration/` is written. Recorded bags are committed as regular files; Git LFS is not handled.

## Error Handling

Diagnostics reuse `Diagnostic` with new codes: `build_not_successful`, `baseline_missing`, `inputs_missing`, `asset_missing`, `runtime_unavailable`, `image_unavailable`, `gazebo_unavailable`, `nav2_unavailable`, `migrated_app_unavailable`, `bag_conversion_failed`, `worktree_failed`, `repair_attempts_exhausted` and `unknown_robot`. Worktree creation failure leaves the repository untouched, and the baseline-dependent checks become UNRESOLVED. Artifacts are written and committed for every outcome when the migration branch is available. A dirty tree fails before any write, as in Spec 1.

## Testing strategy

The default suite needs neither Docker nor ROS. Pure functions get example and Hypothesis property tests (100+ cases, tag `Feature: verify, Property N`). Services are tested with fakes in `tests/fakes/verify.py`: `FakeBaselineRecorder`, `FakeMigratedRunner`, `FakeBagConverter`, `FakeBagReader`, a recording `ContainerRuntime`, and the Spec 1 fake Git and filesystem. Real-Git tests cover worktree add and remove. Command construction for the real adapters is tested with a recording `ProcessRunner`. rosbags tests write small ROS 1 and mcap bags with rosbags' writers in `tmp_path`.

Fault injection uses `tests/fixtures/verify/`, a migrated ROS 2 Python package with a battery monitor (threshold constant, publisher QoS in code), `waypoints.yaml`, baseline artifacts and `topics.yaml`. A fixture-aware fake runner derives its observations from a `tmp_path` copy of that package: QoS and the threshold via `ast`, goals via YAML. Wrong waypoint, inverted threshold and wrong QoS are each injected into the copy only and must give FAIL. A test asserts that the original fixture bytes are unchanged.

Real containers run only with `pytest -m ros_containers`: one Noetic baseline recording and one jazzy-sim verify of the fixture, plus the three fault injections.

## Correctness Properties

1. **Precedence.** For any list of check verdicts, `overall` returns the first of FAIL > UNRESOLVED > PARTIAL > PASS present and exactly the checks with that verdict. *Validates 6.4*
2. **Never PASS when unevaluated.** For any criteria list that is empty or contains `passed=None` and no hard failure, `check_verdict` is UNRESOLVED; with a hard failure, FAIL; soft-only failures give PARTIAL. *Validates 5.6, 6.2, 6.5*
3. **Build gate.** For any build log that is missing, malformed or not `success`, every check of every robot is UNRESOLVED with `migration/logs/build.json` as evidence. *Validates 6.3*
4. **Graph diff.** For any graph, `diff_graph(g, g)` reports nothing missing. Removing one node, topic or connection from the observed graph reports exactly that item in its own category. Renaming through a mapping is not reported. *Validates 3.2–3.6*
5. **QoS rules.** For all reliability × durability combinations, a pair is incompatible exactly when the publisher is BEST_EFFORT and the subscriber RELIABLE, or the publisher is VOLATILE and the subscriber TRANSIENT_LOCAL. Any incompatibility gives FAIL, never PASS. *Validates 4.2–4.6*
6. **Replay.** For any sample sets, identical samples give PASS. A perturbation beyond tolerance gives FAIL naming the field. A count change beyond `count_abs` is reported per topic. Swapping two distinct samples is reported as an ordering violation. *Validates 2.4–2.6*
7. **Scenario.** For any goal lists, identical outcomes give PASS. An unreached goal is listed and gives FAIL. A time-only deviation gives PARTIAL. *Validates 5.5, 5.6*
8. **topics.yaml merge.** For any existing spec and draft, every field present in `existing` is unchanged in the merge result, and `merge(x, x) == x`. *Validates 1.5, 1.6*
9. **Attempts.** For any stored counter and verdict sequence, the counter never exceeds 3, a repair run at 3 does not run and keeps the stored result, and PASS resets to 0. *Validates 7.2, 7.3*
10. **Fleet of one.** For any fleet, verifying one robot produces a report with the same schema as a multi-robot run and that robot's results are identical to its entry in the full run. *Validates 6.1, 8.3, 8.6*
11. **Failure completeness.** Every non-PASS check has at least one `Failure` with check, robot, expected, observed, severity and evidence path. *Validates 6.6, 7.1*
12. **Worktree isolation.** For any recorder outcome, including raised errors, the repository snapshot (active branch, branch heads, tracked hashes, status) is identical before and after baseline recording, and no worktree remains. *Validates 1.1*
13. **Adapter parity.** For equivalent arguments and fakes, CLI and MCP call `VerifyService` once with equal `VerifyRequest`s and emit equal payloads. Neither touches a Language Model Service. *Validates 8.1–8.5*
