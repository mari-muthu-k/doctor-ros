---
name: "migrate-fleet"
description: "Migrate a ROS 1 robot fleet to ROS 2 Jazzy and Open-RMF with the Doctor ROS tools, one stage at a time. Use when the user wants to analyze, migrate, build, verify, configure or deploy a ROS 1 fleet, or a single ROS 1 robot (a fleet of one)."
license: "Apache-2.0"
compatibility: "Needs uv (for uvx), Git and Docker or Podman for build and verify. Runs on Windows, macOS and Linux."
metadata:
  author: "Doctor ROS contributors"
  version: "1.2.6"
---

# Migrate a ROS 1 fleet with Doctor ROS

## Overview

Doctor ROS moves a ROS 1 robot fleet to ROS 2 Jazzy and Open-RMF, one robot at a time, while the rest of the fleet keeps working. A single robot is a fleet of one and follows the same flow. All work happens on a migration branch (default `ros2-jazzy`); existing branches are never changed. Every stage writes its results under `migration/` and commits them, including failures, and `migration/report.html` is regenerated with each stage commit. The patient chart `migration/patient-chart.html` is regenerated with every stage commit too.

The CLI runs the mechanical steps and checks anywhere. The full migration needs Kiro.

## Prerequisites Checklist

- [ ] The ROS 1 code is in a Git repository with a clean working tree.
- [ ] `uv` is installed, so `uvx doctor-ros-mcp` can start the MCP server.
- [ ] Docker or Podman is installed for `build` and `verify`.
- [ ] The user has said which branch name to use if `ros2-jazzy` already exists and was not created by Doctor ROS.

## The six tools

| Tool | CLI | What it does | Key arguments |
| --- | --- | --- | --- |
| `analyze` | `doctor-ros analyze` | Creates the migration branch on first use, inventories ROS 1 code, launch files, params, QoS and the fleet interface, and detects fleet configuration files. Reports `incomplete` with each unresolved name while any remain. | `repository`, `branch` |
| `migrate` | `doctor-ros migrate` | Applies rule-based ROS 1 to ROS 2 conversions with rule IDs (Python, launch, Gazebo, Dockerfile and compose) and leaves TODO markers for the rest. Reports `incomplete` while TODO markers are open. | `repository` |
| `build` | `doctor-ros build` | Builds with colcon in a Jazzy container, applies up to 3 automatic fixes, then checks that the fleet is converted. | `runtime`, `image` |
| `verify` | `doctor-ros verify` | Replays the ROS 1 baseline, compares graphs and QoS and runs a Gazebo scenario per robot. | `robots`, `record_baseline`, `repair_cycle` |
| `fleet_config` | `doctor-ros fleet-config` | Turns `migration/fleet/fleet-profile.yaml` into Open-RMF configuration. | `config_paths` |
| `deploy` | `doctor-ros deploy` | Writes on-site rollout files under `migration/deploy/`. | `target` (`site`; `aws` is not supported yet) |

## Step-by-Step Guide

### 1. Analyze

Call `analyze`. If the branch `ros2-jazzy` exists and Doctor ROS did not create it, ask the user for another name and pass it as `branch`. Read `migration/analysis.md` and give a short summary: robot count, topology, unresolved items.

The outcome is `success` only when nothing is unresolved. Otherwise it is `incomplete` and lists each unresolved name with the count. Topics built with `%`, `.format` or f-strings over loop variables and parameters are reported as templates such as `/{cart}/amcl_pose` and do not count as unresolved; any other expression does. TODO markers are rescanned at the start of each stage, so a marker you resolved is not reported open. Vendored dependencies (see below) are shown as `vendored`, not `not on jazzy`.

### 2. Migrate and resolve TODO markers

Call `migrate`. Read `migration/changes.md`. Resolve each TODO marker in the migrated source on the migration branch, one at a time, and state each change in one line. Never edit files on the source branch. `migrate` is `success` only at 0 open TODO markers, otherwise `incomplete`; call it again after resolving markers to confirm.

What `migrate` converts:

- **Python:** `rospy` to `rclpy`: time and duration, sleep (on the node clock), `Rate`, shutdown calls, `wait_for_message`, service clients, `ROSInterruptException` and `ServiceException`, and `anonymous` `init_node` (run-time suffix). The `queue_size` default of 10 is noted. Blocking nodes spin in a `MultiThreadedExecutor` on a background thread. The `move_base` `SimpleActionClient` becomes a `NavigateToPose` `ActionClient`. `gazebo_msgs` model states map to `ros_gz` equivalents, otherwise a TODO names both. Unsupported constructs stay in place with a TODO.
- **Launch:** each `.launch` becomes a ROS 2 `.launch.xml` in the same package, and references to the old name are rewritten. Includes, `rosparam`, `use_sim_time` (`set_parameter`), `robot_state_publisher`, the `gazebo_ros` world to a `ros_gz_sim` `gz_sim` include, `spawn_model` to `ros_gz_sim create`, and `map_server`, `amcl` and `move_base` to Nav2 (`nav2_bringup` with a generated Nav2 params file) are converted. `move_base` keys with no Nav2 mapping are reported and left out. A file that fails to convert stays unchanged with a TODO.
- **Gazebo Harmonic:** URDF, xacro and world files lose Gazebo Classic plugins, and one `ros_gz_bridge` YAML is generated per robot (`cmd_vel`, `odom`, `tf`, `scan`, `clock`).
- **Docker:** Dockerfiles move to a Jazzy base image, `ros-noetic-*` to `ros-jazzy-*` and `catkin` to `colcon`. Compose files lose `roscore` and `ROS_MASTER_URI`, and `roslaunch` becomes `ros2 launch`.
- **Vendored dependencies:** packages with no Jazzy release that Doctor ROS carries (currently `aws_robomaker_hospital_world`, pinned to a commit with an overlay) are written to `fleet.repos` and shown as `vendored`.

### 3. Build

Call `build`. It clones the vendored packages from `fleet.repos` and applies their overlays, then runs `rosdep` and `colcon`. After colcon succeeds it checks the fleet: `py_compile` on its Python files, a scan for leftover `rospy`, `actionlib` and `tf` (not `tf2`), a parse of every launch file, and `rosdep` for build and exec keys with vendored packages counted as workspace packages. Build `success` means the fleet is converted, so any failure of these checks fails the build and is reported with path and line. If it fails after its own 3 automatic fixes, read `migration/logs/build.json`, fix the reported error in the migrated source, and call `build` again.

### 4. Verify, with bounded self-repair

Call `verify` with `record_baseline: true` the first time. For each robot with FAIL or UNRESOLVED:

- Act only when the robot's `repair_allowed` is `true`. Fix the reported failure in the migrated source, then call `verify` with `repair_cycle: true` and `robots` set to those robots only.
- Stop when `repair_allowed` is `false` or the result reports `repair_attempts_exhausted`. A robot gets at most 3 repair attempts, and the server refuses a fourth.
- An UNRESOLVED result caused by a missing dependency (runtime, image, simulator, asset or baseline) cannot be fixed by editing code. Stop and ask the user.
- Never edit `migration/verification.json` or the attempt counters.

`verify` starts each robot from its compose service and records the launch file and arguments in `migration/baseline/<robot_id>/topics.yaml` (`launch.ros1`, `launch.ros2`, `launch.ros1_args`, `launch.ros2_args`). In `inputs.yaml`, a `scenario` can set two optional fields when the robot launch spawns the cart and runs its own localization and navigation: `world_launch` (`ros1` and `ros2` paths of the launch that brings up the world and the map) and `robot_spawns_itself: true`. The harness then starts `world_launch`, skips its own spawn and Nav2 bringup, and waits for the robot's own `move_base` or `navigate_to_pose`. Ask the user for these paths when the robot launch spawns itself.

The hook in `dev.kiro/hooks/verify-self-repair.json` repeats these rules after every `verify` call (see "Install the hook" below).

### 5. Fleet configuration

Follow the `fill-fleet-profile` skill to fill `migration/fleet/fleet-profile.yaml`, then call `fleet_config` with the user's documents in `config_paths`. Never write Open-RMF files yourself.

### 6. Deploy and roll out

Follow the `roll-out-fleet` skill.

## Documentation lookups (Context7)

Only the Agent uses Context7, never `analyze`, `migrate` or `build`, in the CLI or the MCP server.

Before the first edit for a TODO marker that needs a ROS 2 replacement, a dependency that is `not on jazzy`, or an unclear ROS 1 name, query the `context7` server with the library ID of the matching area. Put `jazzy` in the question text (for example "configure the DWB controller on jazzy"); the Nav2 docs track rolling.

| Area | Library ID |
| --- | --- |
| ROS 2 | `/ros2/ros2_documentation` |
| Nav2 | `/ros-navigation/docs.nav2.org` |
| Gazebo with `ros_gz` | `/gazebosim/docs` |
| `ros2_control` | `/ros-controls/ros2_control` |

If there is no result or Context7 is unreachable, make no edit, leave the TODO marker, and say so in one line naming the item. Report each result in one line, at most 5 bullets, with no recap of the lookups and no raw tool JSON.

## Talking to the user

Follow "Talking to the user" in `dev.kiro/steering/doctor-ros-rules.md`: outcome in one line, at most 5 bullets, no recap, no raw tool JSON. Example result reply:

```text
build: 2 of 3 robots pass, nav_pkg fails
- nav_pkg: src/nav_pkg/src/planner.cpp:42, missing include
- Next: fix it and rebuild
- Log: migration/logs/build.json
```

## Install the hook

The Kiro docs do not say whether hooks inside a Power load on their own. If the Agent Hooks panel does not list "Doctor ROS verify self-repair", copy `dev.kiro/hooks/verify-self-repair.json` from this Power into the workspace's `.kiro/hooks/` folder, or create it from the Agent Hooks panel with the same trigger, matcher and prompt.

## Troubleshooting

### `subfolder_confirmation_required`
The fleet folder is a subfolder of a larger Git repository, and nothing has been changed yet. Tell the user the Git top level, the fleet prefix and the migration branch from the result, and ask once whether that folder is the fleet root. If they agree, call the same tool again with `confirm_subfolder: true`. Do not ask again on later stages. If a leftover `.git` folder from version 0.1.0 sits in the fleet folder, tell the user they can delete it. Doctor ROS never deletes it.

### `dirty_working_tree`
Commit or stash the user's own changes first. Doctor ROS never discards work.

### `deploy_target_unsupported`
`target: aws` is planned for a later release. Use `target: site`.

### A stage failed but committed
Doctor ROS commits failure outcomes on purpose. Read the stage's report under `migration/` and `migration/report.html`.
