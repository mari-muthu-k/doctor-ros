# Bugfix Requirements Document

## Introduction

Running the doctor-ros Power from Kiro on `https://github.com/mari-muthu-k/example-fleets` (fleet in the `my_hospital_fleet` subfolder, `analyze` called with `repository = ...\example-fleets\my_hospital_fleet`) exposed seven defects. They are grouped below by the order in which they were found:

- A. A fleet in a subfolder of a Git repo fails at every stage and leaves a stray `.git` folder in the subfolder.
- B. A variable used as a topic name becomes a literal topic, and non-literal QoS values are written as Python AST reprs.
- C. A fleet started once per container from `docker-compose.yaml` is reported as a single robot with an unresolved namespace.
- D. A binary PGM map is read as text and fails to decode.
- E. `git checkout --end-of-options` fails on git 2.34 (Ubuntu 22.04).
- F. The `analysis.md` inventory repeats rows with no item name, and an empty section gives no explanation.
- G. The README does not explain how to test the Power against a local checkout.

Terms: the fleet folder is the folder passed as `repository`. The Git top level is the directory reported by `git rev-parse --show-toplevel`. The prefix is the fleet folder path relative to the Git top level. F is the code before the fix and F' the code after it.

Each defect is covered by a regression test, and the full test suite stays green. This spec changes documents only; implementation follows in a later step. The version is not bumped and the shipped `mcp.json` is not changed.

## Bug Analysis

### Current Behavior (Defect)

**A. Fleet in a subfolder of a Git repo**

1.1 WHEN the fleet folder is inside a Git repo but is not its top level, and the MCP server runs setup THEN the system (`mcp_server._repository_root`, which does not check for the Git top level, unlike `cli._repository_root`) treats the subfolder as the repository root and writes `.git/doctor-ros/state.yaml` inside it, creating a stray `my_hospital_fleet/.git` folder.

1.2 WHEN a stage commits artifacts for a fleet in a subfolder THEN the system builds `git add` pathspecs from `git status` output, which is relative to the Git top level (`my_hospital_fleet/migration/analysis.json`), but runs `git add` inside the subfolder. The stage fails with `stage_failed` and `fatal: pathspec 'my_hospital_fleet/migration/analysis.json' did not match any files`, and the artifacts stay untracked.

1.3 WHEN the fleet folder is a subfolder THEN the system does not ask the user to confirm that the subfolder is the fleet root. It silently uses it, so there is no recorded decision and no point at which the user can correct the folder.

1.4 WHEN other code runs git or builds repo-relative paths for a subfolder fleet (`ls-files` hashes, the verify baseline worktree, the build mount and `.gitignore`, report paths, `fleet_config` and `deploy` outputs) THEN the system assumes the fleet folder is the Git top level, so paths, hashes, the baseline worktree location and mounts are wrong or fail.

1.5 WHEN a migration branch already holds a doctor-ros migration for a different fleet folder in the same repo THEN the system does not detect the mismatch, so two fleets can share one branch and one state record.

1.6 WHEN a leftover `<fleet>/.git` folder written by doctor-ros 0.1.0 exists that holds only a `doctor-ros/` directory (no real Git data such as `HEAD`, `objects` or `refs`) THEN the system treats it as a Git repo or reads state from it, so the fleet folder looks like a repo top level and the stale state is used.

**B. Variable used as a topic name**

1.7 WHEN analysis reads `rospy.Subscriber(topic, String, self.cb, (self.status, robot))` (`fleet_monitor.py` line 24) and the topic argument is a variable THEN the system creates an endpoint with the literal topic name `topic`, instead of reporting it as unresolved as it does for line 25.

1.8 WHEN a call has more positional arguments than the type, for example the fourth `Subscriber` argument THEN the system treats the fourth positional argument as `qos`, although in rospy it is `callback_args`.

1.9 WHEN a QoS value is not a literal THEN the system writes the Python repr of the AST node (for example `<ast.Name object at 0x...>`) into `analysis.json` and `fleet-interface.yaml`.

**C. Only one robot found**

1.10 WHEN a launch file is started once per container from `docker-compose.yaml` with `name:=$ROBOT_NAME` and `ROBOT_NAME` set to `linen_bot`, `meal_bot` and `waste_bot` THEN the system reports one robot, `robot_1`, whose namespace is the unresolved text `$(arg name)`, with topology unresolved.

1.11 WHEN a launch substitution cannot be resolved THEN the system writes the raw substitution text (such as `$(arg name)`) as a namespace.

1.12 WHEN a launch file passes an argument through `<include>` (for example `robot.launch` includes `move_base_hospital.launch` with `<arg name="robot_name" value="$(arg name)"/>`, and the compose services pass `name:=$ROBOT_NAME`) THEN the system does not resolve the argument from the including launch, reports `launch argument robot_name is not set` for `move_base_hospital.launch`, and the real `my_hospital_fleet` analysis ends `incomplete` for that reason.

**D. Binary map**

1.13 WHEN analysis reads `maps/hospital.pgm` THEN the system opens the image as text and fails with `'utf-8' codec can't decode byte 0xfe`.

**E. git 2.34**

1.14 WHEN setup runs `git checkout --quiet --end-of-options ros2-jazzy --` on git 2.34 THEN the system fails with `fatal: only one reference expected, 2 given`.

**F. analysis.md readability**

1.15 WHEN analysis lists inventory items THEN the system writes one row per item with only file and category (for example `move_base_hospital.launch | parameter`, repeated 100+ times), so the rows cannot be told apart.

1.16 WHEN no fleet configuration files are found THEN the system writes an empty "Fleet configuration files" section with no statement that none were found.

**G. README**

1.17 WHEN a user wants to test the Power against a local checkout THEN the README gives no instructions, while `mcp.json` pins `doctor-ros-mcp==0.1.0` from PyPI.

### Expected Behavior (Correct)

**A. Fleet in a subfolder of a Git repo**

2.1 WHEN the fleet folder is inside a Git repo, is not its top level, and the call is not confirmed THEN the system SHALL change nothing (no branch, no state, no files, no `.git` folder) and return the outcome `subfolder_confirmation_required`. The payload names the Git top level, the prefix and the migration branch.

2.2 WHEN an MCP tool returns `subfolder_confirmation_required` THEN the system SHALL accept the same call again with the argument `confirm_subfolder: true` and proceed. WHEN the CLI runs in an interactive terminal THEN it SHALL show a y/N prompt with the same three facts. WHEN the CLI has `--yes` THEN it SHALL proceed without prompting. WHEN the CLI is non-interactive without `--yes` THEN it SHALL return the same no-change `subfolder_confirmation_required` outcome.

2.3 WHEN the subfolder is confirmed THEN the system SHALL record the confirmation in the state, keyed by the fleet folder. Later stages and re-runs for that folder SHALL NOT ask again. Another subfolder of the same repo SHALL still ask once.

2.4 WHEN the fleet is in a subfolder THEN the system SHALL treat the fleet folder as the fleet root. `migration/` stays inside it, analysis covers only files inside it, and stage commits include only paths inside it. Other branches never change, and files outside the fleet folder are never staged, even if they have changes.

2.5 WHEN the system stores state THEN it SHALL store it under the real Git directory (resolved with `git rev-parse --git-dir` / `--git-common-dir`, so worktrees work), keyed by the fleet folder so two fleets in one repo do not clash. It SHALL NEVER create a `.git` folder inside the fleet folder.

2.6 WHEN a migration branch already holds a doctor-ros migration for a different fleet folder in the same repo THEN the system SHALL return the existing branch conflict outcome, so the agent asks the user for another branch name. The same folder re-running on its own branch SHALL NOT conflict.

2.7 WHEN the fleet folder is not in any Git repo THEN the system SHALL return `missing_repository`, identically in the CLI and MCP.

2.8 WHEN git runs or repo-relative paths are built for a subfolder fleet THEN the system SHALL resolve them correctly for the prefix in all of these places: status, add and commit pathspecs, `ls-files` hashes, the verify baseline worktree (the fleet is at `<worktree>/<prefix>`), the build mount and `.gitignore`, report paths, and `fleet_config` and `deploy` outputs. Each SHALL give the same results as for a fleet at the Git top level.

2.9 WHEN `skills/migrate-fleet/SKILL.md` describes the tool flow THEN it SHALL instruct the agent that, when a tool returns `subfolder_confirmation_required`, it asks the user once and calls again with `confirm_subfolder: true`. The README SHALL document fleets in a subfolder, the confirmation, the CLI `--yes` flag, and where state is stored.

2.10 WHEN a `<fleet>/.git` folder holds only a `doctor-ros/` directory and no real Git data (`HEAD`, `objects`, `refs`) THEN the system SHALL NOT treat it as a Git repo and SHALL NOT read its contents as state. The enclosing real repo, if any, is used to decide the top level; if there is none, the system returns `missing_repository`.

2.11 WHEN such a leftover folder is found THEN the `subfolder_confirmation_required` outcome and the CLI prompt SHALL mention it, with its path, so the user can delete it. Doctor ROS SHALL NEVER delete it itself.

**B. Variable used as a topic name**

2.12 WHEN the topic (or service, action or other name) argument of a rospy call is not a literal string THEN the system SHALL add an unresolved diagnostic like the one for line 25 and SHALL NOT create an endpoint.

2.13 WHEN arguments are read by position THEN the system SHALL follow the rospy signatures (for example `Subscriber(name, data_class, callback, callback_args, queue_size, ...)`, where the fourth argument is `callback_args`, not `qos`) for every call type analysis handles.

2.14 WHEN a QoS value is not a literal THEN the system SHALL mark that value unresolved and SHALL NEVER write an AST repr or any Python object repr into `analysis.json`, `fleet-interface.yaml` or any report.

**C. Only one robot found**

2.15 WHEN a compose file starts the same launch file once per container with `name:=$ROBOT_NAME` and `ROBOT_NAME` values `linen_bot`, `meal_bot` and `waste_bot` THEN the system SHALL report three robots with those names, resolved namespaces, per-robot endpoints and per-robot topology, and SHALL cite the compose file as the source of each robot.

2.16 WHEN a launch substitution remains unresolved THEN the system SHALL mark the namespace unresolved and SHALL NEVER write the raw substitution text as a namespace.

2.17 WHEN a launch file passes an argument through `<include>` THEN the system SHALL resolve the included launch's argument from the including launch, per robot (for `linen_bot`, `meal_bot` and `waste_bot` the included `robot_name` resolves to that robot's name), and from the compose arguments when the including launch is itself started by compose. An argument that stays unresolved SHALL remain an unresolved diagnostic and SHALL NEVER be written as a raw substitution, and the real `my_hospital_fleet` analysis SHALL NOT end `incomplete` for this reason.

**D. Binary map**

2.18 WHEN analysis reads a PGM map THEN the system SHALL read the image as bytes, parse the P5 or P2 header (dimensions and max value), and take resolution and origin from the map's YAML file (`hospital.yaml`). An unreadable or unsupported image SHALL produce a diagnostic and SHALL NOT abort analysis.

**E. git 2.34**

2.19 WHEN setup checks out the migration branch THEN the system SHALL run `git checkout` without `--end-of-options`, which works on git 2.34 and later (branch names are already validated). `git branch` SHALL keep `--end-of-options`.

**F. analysis.md readability**

2.20 WHEN analysis writes the inventory THEN the system SHALL group rows by path and category with a count, or show the item name, so no two rows look identical.

2.21 WHEN no fleet configuration files are found THEN the system SHALL write in the "Fleet configuration files" section that none were found.

**G. README**

2.22 WHEN a user wants to test the Power against a local checkout THEN the README SHALL explain how, for example `uvx --from <local doctor-ros path> doctor-ros-mcp`, without changing the shipped `mcp.json`.

### Unchanged Behavior (Regression Prevention)

3.1 WHEN the fleet folder is the Git top level THEN the system SHALL CONTINUE TO set up, analyze, commit and report exactly as before, with no confirmation prompt and the same outcomes and payloads.

3.2 WHEN an existing top-level fleet already has state in `.git/doctor-ros/state.yaml` THEN the system SHALL CONTINUE TO read it and continue the migration without re-running setup.

3.3 WHEN a nested folder has real Git data (`HEAD`, `objects`, `refs`) THEN the system SHALL CONTINUE TO treat it as a Git repo.

3.4 WHEN the requested migration branch exists and doctor-ros did not create it THEN the system SHALL CONTINUE TO return the existing branch conflict outcome, and SHALL CONTINUE TO never modify existing branches.

3.5 WHEN a topic, service or action name is a string literal, or a QoS value is a literal THEN the system SHALL CONTINUE TO create the endpoint and record the value as before, and calls with other valid positional or keyword arguments SHALL CONTINUE TO resolve the same.

3.6 WHEN a launch file is started once, or a robot namespace is fully resolved from launch arguments THEN the system SHALL CONTINUE TO report the same robots, namespaces and topology as before.

3.7 WHEN a launch file is not included by any other launch file, or a single launch is analyzed, or an included argument is already set by default or by the including launch THEN the system SHALL CONTINUE TO resolve arguments and report diagnostics exactly as before.

3.8 WHEN a map file is a text-readable format, or the map has no image THEN the system SHALL CONTINUE TO be processed as before.

3.9 WHEN git is a version that accepts `--end-of-options` for checkout THEN the system SHALL CONTINUE TO check out the migration branch, and branch names SHALL CONTINUE TO be validated before use.

3.10 WHEN the inventory has one item per path and category, or fleet configuration files exist THEN the system SHALL CONTINUE TO list them, and all `analysis.json` data SHALL CONTINUE TO be complete.

3.11 WHEN the CLI and MCP tools run for any input THEN the system SHALL CONTINUE TO use the same core services, the six tool surfaces SHALL CONTINUE TO exist, and the shipped `mcp.json` SHALL CONTINUE TO pin `doctor-ros-mcp==0.1.0`.

### Bug Condition (derived)

```pascal
FUNCTION isBugCondition(X)
  INPUT: X of type FleetRun (folder, git layout, sources, git version)
  OUTPUT: boolean

  RETURN (X.folder IN GitRepo AND X.folder != GitTopLevel(X.folder)
          OR X.folder HAS leftover .git folder holding only doctor-ros/
             (no HEAD, objects or refs))                               // A
      OR (X.source HAS rospy call with non-literal name or non-literal qos
          OR positional arg beyond the rospy signature)                // B
      OR (X.compose STARTS launch per container with $ENV substitution
          OR X.launch INCLUDES a launch file with an argument set from the including launch) // C
      OR (X.maps CONTAINS binary PGM)                                  // D
      OR (X.git IS older git such as 2.34 AND setup runs checkout)                 // E
      OR (X.analysis.inventory HAS duplicate-looking rows
          OR X.analysis HAS zero fleet config files)                   // F
END FUNCTION

// Property: Fix Checking
FOR ALL X WHERE isBugCondition(X) DO
  result <- run'(X)
  ASSERT no_crash(result) AND no_stray_git_dir(X.folder)
     AND no_ast_repr(result) AND no_raw_substitution_namespace(result)
     AND matches_expected(2.1 .. 2.22)
END FOR

// Property: Preservation Checking
FOR ALL X WHERE NOT isBugCondition(X) DO
  ASSERT run(X) = run'(X)
END FOR
```

Counterexamples: a repo with a leftover `fleet/.git/doctor-ros/` folder (no `HEAD`) and no other Git data; a repo with a `fleet/` subfolder holding a rospy script and `analyze` with `repository=<repo>/fleet`; `rospy.Subscriber(topic, String, self.cb, (self.status, robot))`; `my_hospital_fleet/docker-compose.yaml` with `ROBOT_NAME=linen_bot|meal_bot|waste_bot`; `robot.launch` including `move_base_hospital.launch` with `<arg name="robot_name" value="$(arg name)"/>`; `maps/hospital.pgm`; `git checkout --quiet --end-of-options ros2-jazzy --` on git 2.34.
