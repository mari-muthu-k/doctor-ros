---
name: "fill-fleet-profile"
description: "Fill the Doctor ROS fleet profile (migration/fleet/fleet-profile.yaml) from the user's fleet documents, with provided, inferred and default tags. Use when fleet_config reports fleet_profile_missing, provenance errors or missing waypoints, or when the user supplies spreadsheets, YAML, JSON or written fleet rules."
license: "Apache-2.0"
metadata:
  author: "Doctor ROS contributors"
  version: "1.2.4"
---

# Fill the fleet profile

## Overview

`migration/fleet/fleet-profile.yaml` is a Doctor ROS summary with a fixed schema (`schema: doctor-ros/fleet-profile`, `version: 1`). It is not an Open-RMF format. `fleet_config` turns it into Open-RMF files under `migration/fleet/rmf/` with a deterministic generator. The tool never reads spreadsheets or free-form documents; you read them and write the values into the profile.

## Prerequisites Checklist

- [ ] `analyze` has run, so `migration/fleet/fleet-interface.yaml` exists.
- [ ] `fleet_config` has run once and wrote the skeleton profile.
- [ ] You have the user's fleet documents (YAML, JSON, spreadsheets or written rules).

## Step-by-Step Guide

### 1. Read the skeleton

The skeleton lists robots, namespaces, maps, topics and each robot's `navigation_stack` as `inferred` values with their sources. Keep every value that is already there unless the user asks to change it.

### 2. Tag every value you add

Every leaf value is a tagged mapping:

```yaml
recharge_threshold: {value: 0.25, provenance: provided, source: docs/fleet.xlsx}
odometry_topic: {value: /robot_1/odom, provenance: inferred, source: "src/base.py:12"}
```

- `provided`: the value comes from a user document. Set `source` to that document's repository path and pass the same path in `config_paths` when you call `fleet_config`.
- `inferred`: the value comes from repository evidence. Set `source` to the repository path (with `#fragment` or `:line`). An inferred value without an existing source is rejected.
- `default`: leave these to `fleet_config`. If the user wants a different value, retag it as `provided`.

### 3. Cover the six areas

- **Traffic and corridors:** waypoints with coordinates in the level's map frame, lanes, one-way lanes, speed limits and closed lanes. Never invent waypoints or coordinates; ask the user.
- **State tracking:** odometry, battery and mode topics per robot.
- **Tasks:** task types (`patrol`, `delivery`, `go-to-place`).
- **Charging:** charger waypoint per robot, recharge threshold and state of charge.
- **Maps:** levels, map files and per-robot transforms.
- **Access:** doors, emergency stop behavior and manual mode topic.

### 4. List what Open-RMF cannot express

Put each rule you cannot map to a schema field under `unsupported_rules` with `area`, `description` and `reason` (`not_expressible_in_open_rmf` or `not_in_profile_schema_v1`). Lifts and charging windows use `not_in_profile_schema_v1`. Never work around such a rule.

### 5. Run fleet_config

Call `fleet_config` with `config_paths`. Fix what it reports: provenance errors, missing waypoints or chargers, disconnected graphs, unreachable chargers, lanes through walls and unsupported task types. Read `migration/fleet/assumptions.md` and list only the assumptions the user must confirm.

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
Where is the charger for robot_2? Give the waypoint name from your map, or I leave it unset and fleet_config reports it.
```

## Best Practices

- Never write files under `migration/fleet/rmf/` yourself.
- After a robot switches to ROS 2 in the rollout, set its `navigation_stack` to `ros2_nav2` and rerun `fleet_config`.
