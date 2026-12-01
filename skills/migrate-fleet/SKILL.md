---
name: "migrate-fleet"
description: "Migrate a ROS 1 robot fleet to ROS 2 Jazzy and Open-RMF with the Doctor ROS tools, one stage at a time. Use when the user wants to analyze, migrate, build, verify, configure or deploy a ROS 1 fleet, or a single ROS 1 robot (a fleet of one)."
license: "Apache-2.0"
compatibility: "Needs uv (for uvx), Git and Docker or Podman for build and verify. Runs on Windows, macOS and Linux."
metadata:
  author: "Doctor ROS contributors"
  version: "1.1.3"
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
| `analyze` | `doctor-ros analyze` | Creates the migration branch on first use, inventories ROS 1 code, launch files, params, QoS and the fleet interface, and detects fleet configuration files. | `repository`, `branch` |
| `migrate` | `doctor-ros migrate` | Applies rule-based ROS 1 to ROS 2 conversions with rule IDs and leaves TODO markers for the rest. | `repository` |
| `build` | `doctor-ros build` | Builds with colcon in a Jazzy container and applies up to 3 automatic fixes. | `runtime`, `image` |
| `verify` | `doctor-ros verify` | Replays the ROS 1 baseline, compares graphs and QoS and runs a Gazebo scenario per robot. | `robots`, `record_baseline`, `repair_cycle` |
| `fleet_config` | `doctor-ros fleet-config` | Turns `migration/fleet/fleet-profile.yaml` into Open-RMF configuration. | `config_paths` |
| `deploy` | `doctor-ros deploy` | Writes on-site rollout files under `migration/deploy/`. | `target` (`site`; `aws` is not supported yet) |

## Step-by-Step Guide

### 1. Analyze

Call `analyze`. If the branch `ros2-jazzy` exists and Doctor ROS did not create it, ask the user for another name and pass it as `branch`. Read `migration/analysis.md` and give a short summary: robot count, topology, unresolved items.

### 2. Migrate and resolve TODO markers

Call `migrate`. Read `migration/changes.md`. Resolve each TODO marker in the migrated source on the migration branch, one at a time, and state each change in one line. Never edit files on the source branch.

### 3. Build

Call `build`. If it fails after its own 3 automatic fixes, read `migration/logs/build.json`, fix the reported error in the migrated source, and call `build` again.

### 4. Verify, with bounded self-repair

Call `verify` with `record_baseline: true` the first time. For each robot with FAIL or UNRESOLVED:

- Act only when the robot's `repair_allowed` is `true`. Fix the reported failure in the migrated source, then call `verify` with `repair_cycle: true` and `robots` set to those robots only.
- Stop when `repair_allowed` is `false` or the result reports `repair_attempts_exhausted`. A robot gets at most 3 repair attempts, and the server refuses a fourth.
- An UNRESOLVED result caused by a missing dependency (runtime, image, simulator, asset or baseline) cannot be fixed by editing code. Stop and ask the user.
- Never edit `migration/verification.json` or the attempt counters.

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
