---
name: "roll-out-fleet"
description: "Plan and follow the on-site rollout that switches one robot at a time from ROS 1 to ROS 2 with the Doctor ROS deploy tool, including bridges, DDS and QoS settings, rollback and the simulated fleet demo. Use when verify and fleet_config have succeeded, or when the user asks how to roll out, roll back or demo the migration."
license: "Apache-2.0"
metadata:
  author: "Doctor ROS contributors"
  version: "2.0.0"
---

# Roll out the fleet one robot at a time

## Overview

`deploy` only writes files under `migration/deploy/`. It never starts containers, changes robots or opens network connections. Robot control stays on the robots. It plans only robots whose verify verdict is PASS or PARTIAL against a fresh, successful `fleet_config`. `target: aws` is rejected for now.

| File | Purpose |
| --- | --- |
| `deploy-settings.yaml` | Site values: domain ID, discovery range, static peers, ROS master URI per robot, rollout order and health thresholds. The user edits these as `provided`. |
| `bridge/<robot_id>.yaml`, `.env` | The ros1_bridge `parameter_bridge` topics for a robot that still runs ROS 1, and its ROS master. |
| `dds/fleet.env` | `RMW_IMPLEMENTATION`, `ROS_DOMAIN_ID`, `ROS_AUTOMATIC_DISCOVERY_RANGE`, `ROS_STATIC_PEERS` for every ROS 2 participant. |
| `qos/<robot_id>.yaml` | `qos_overrides` parameters for the robot's fleet-facing topics. |
| `rollout.md` | The plan: one robot per step, with health checks and rollback. |
| `deploy.json` | Machine-readable status, gates, QoS sources and hashes. |
| `demo/` | A compose project for a simulated Open-RMF fleet. |

## Prerequisites Checklist

- [ ] `verify` gave each robot to switch a PASS or PARTIAL verdict.
- [ ] `fleet_config` succeeded for the current `migration/fleet/fleet-profile.yaml`.
- [ ] The user has confirmed the domain ID, discovery range and each robot's ROS master URI in `deploy-settings.yaml`.

## Step-by-Step Guide

### 1. Run deploy

Call `deploy` with `target: site`. If it reports `fleet_config_stale` or `fleet_config_required`, run `fleet_config` first. If it reports `verification_missing`, run `verify`. An `incomplete` outcome means some robots are blocked. They stay on ROS 1 behind their bridges.

### 2. Review the plan with the user

Read `rollout.md` and give at most 5 bullets: the robot in step 1, its health checks, its rollback, the unsupported bridge entries (actions such as `move_base`, and types without a ROS 2 mapping) and the topics renamed at the switch. Add one line that the bridge host needs a source-built ros1_bridge. Point to `rollout.md` for the rest.

### 3. Switch exactly one robot

The user switches the robot of step 1 only, following the plan. Never suggest switching two robots at once. If any health check fails, follow that step's rollback.

### 4. Advance the plan

After the health window passes, set the robot's `navigation_stack` to `ros2_nav2` in the fleet profile. Then run `fleet_config`, then `deploy`. The new plan drops that robot's bridge, and the next robot becomes step 1.

### 5. Optional: the simulated fleet demo

`migration/deploy/demo/phases.json` lists the compose profiles of each phase: phase 0 is the current fleet, and each next phase switches one robot. Doctor ROS runs the demo only in its opt-in test (`uv run pytest -m fleet_demo`), which needs Docker or Podman with compose.

## Documentation lookups (Context7)

Before the first edit for a TODO marker that needs a ROS 2 replacement, a dependency that is `not on jazzy`, or an unclear ROS 1 name, query the `context7` server with the library ID of the matching area. Put `jazzy` in the question text (for example "configure the DWB controller on jazzy"); the Nav2 docs track rolling.

| Area | Library ID |
| --- | --- |
| ROS 2 | `/ros2/ros2_documentation` |
| Nav2 | `/ros-navigation/docs.nav2.org` |
| Gazebo with `ros_gz` | `/gazebosim/docs` |
| `ros2_control` | `/ros-controls/ros2_control` |

Docs for Open-RMF and `ros1_bridge` are not on Context7 (no library ID is listed). If there is no result or Context7 is unreachable, make no edit, leave the TODO marker, and say so in one line naming the item. Report each result in one line, at most 5 bullets, with no recap of the lookups and no raw tool JSON.

## Talking to the user

Follow "Talking to the user" in `dev.kiro/steering/doctor-ros-rules.md`: outcome in one line, at most 5 bullets, one question only when blocked. Example question:

```text
Which robot goes first? robot_2 (recommended: lowest risk, no bridge-only topics) or robot_1 (runs the busiest lanes)?
```

## Troubleshooting

### `deploy_settings_invalid`
The diagnostic names the field, for example `ros_domain_id` (use 0 to 101) or `rollout_order` (list each eligible robot that still runs ROS 1 exactly once).

### `default_value_modified`
A value tagged `default` was edited. Retag it as `provided`.
