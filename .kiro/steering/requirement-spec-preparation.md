---
inclusion: manual
---

# Preparing spec documents

**Vision:** Doctor ROS is a Kiro Power that moves a ROS 1 robot fleet to ROS 2 Jazzy and Open-RMF, rolling out one robot at a time while the rest keep working. A single robot is a fleet of one, so there is only one flow. This repo holds only the Power; ROS 1 code lives in a separate repo.

## Core features

- F0 Setup: validate repo, create the migration branch (default `ros2-jazzy`; if that name already exists and Doctor ROS didn't create it, ask the user for another name), never touch existing branches
- F1 Analyze: ROS 1 code, launch, params, QoS, fleet interface; detect fleet config files
- F2 Migrate: rule-based conversion with rule IDs
- F3 Build: colcon in a Jazzy container, auto-fix up to 3 attempts
- F4 Verify: replay, graph, QoS, Gazebo scenario; self-repair up to 3 attempts
- F5 Fleet config: generate Open-RMF config for the 6 areas below
- F6 Deploy: bridge, discovery, QoS profiles, rollout plan (files only)
- F7 Packaging: POWER.md, mcp.json, steering, hooks
- F8 Fleet demo: simulated Open-RMF fleet, robots switch one at a time
- F9 AWS deploy (optional, stretch): only fleet management goes to AWS; robots stay on site. `deploy` with `target: aws` generates AWS CDK (Python) for Open-RMF core, API server, dashboard and a Zenoh router (relays ROS 2 messages between site and cloud). On site, one Zenoh bridge on a gateway machine translates the robots' local DDS traffic and connects out to the router over TLS; robots don't change and no inbound ports open at the site

- F10 CLI: the same core as the MCP tools, as `doctor-ros analyze | migrate | build | verify | fleet-config | deploy`. It runs only the mechanical steps and checks: full analyze, build, verify and deploy; partial migrate (rules plus TODO markers); fleet-config only from a complete `fleet-profile.yaml`. Resolving TODOs, fixing errors, self-repair and reading free-form fleet docs need Kiro. No LLM calls in the CLI. Main uses: `verify` in CI, `analyze` for scoping. README states: "The CLI runs the mechanical steps and checks anywhere. The full migration needs Kiro."
- F11 Report: one self-contained `migration/report.html` with analysis, changes, verification, fleet assumptions and rollout plan; regenerated after each stage

Spec 1 = F0–F3, F10 · Spec 2 = F4 · Spec 3 = F5 · Spec 4 = F6–F8, F11 · Spec 5 = F9

## Fleet config areas (F5)

1. Kiro reads whatever the user provides (YAML, JSON, spreadsheets, written docs) and fills one Doctor ROS summary file with a fixed schema: `migration/fleet/fleet-profile.yaml`. This is not an Open-RMF format.
2. A deterministic generator turns `fleet-profile.yaml` into Open-RMF's own config files: fleet adapter config, building map, nav graphs. Kiro never writes Open-RMF files directly.
3. Every value in `fleet-profile.yaml` is tagged `provided`, `inferred` (with its source) or `default`. `migration/fleet/assumptions.md` lists the inferred and default values with counts.
4. Generated config is validated: the nav graph is connected, every robot start and charger is reachable, lanes stay inside the map, task types are ones Open-RMF supports.
5. Rules Open-RMF can't express are listed as unsupported in `assumptions.md`, never worked around.

| Area | Open-RMF output | If missing, infer from |
| --- | --- | --- |
| Traffic & corridor control | nav graph lanes, one-way corridors, speed limits, lane closures | ROS 1 map and waypoint/route files; default: two-way lanes between known waypoints |
| Macro state tracking | robot state in the fleet adapter: pose, battery, mode, current task | odometry, battery and mode topics found by analyze |
| Enterprise & order logic | task types and dispatch rules: patrol, delivery, priorities | existing mission or task code; default: patrol and go-to-place |
| Fleet charging schedules | charger waypoints, battery thresholds, charging windows | docking code and battery params; default: one charger per robot, recharge at 20% |
| Global map distribution | building map, levels, robot-map to fleet coordinate transforms | ROS 1 map files; default: one level, identity transform |
| Access control & teleoperation | doors and lifts, lane closures, emergency stop, manual mode | existing teleop and e-stop nodes; default: no doors, e-stop pauses the robot |

## Fixed decisions

One Python core; the local MCP server (via uvx) and the CLI are thin wrappers over the same services · containers via Docker or Podman · tools: analyze, migrate, build, verify, fleet_config, deploy · Jazzy only · reports in `migration/` · plain names · the Power runs on Windows, macOS or Linux · robots run on their own platforms; migrated code targets ROS 2 Jazzy.

## Rules

1. Before writing, reply with the spec's scope in 3–5 bullets and wait for "go".
2. Write requirements.md only: max 8 requirements, 6 criteria each, testable, EARS. End with a table mapping each requirement to a feature ID.
3. Nothing outside this spec's features. Unsure? Ask, don't add.
4. Every spec states how it serves the fleet migration. Never design a separate single-robot path; a single robot is a fleet of one. Spec 1 must record the fleet interface, because Specs 3 and 4 build on it.
5. Stop after requirements, design and tasks. Wait for "approved" each time.
6. Revisions: change only what I name, reply with a short change list.
7. Tasks: max 15, 1–2 h each. Run only after "start", one at a time.
8. Don't run commands or read extra files while writing specs.
9. AWS deploy: never create AWS resources without showing what will be created and getting an explicit yes. Use the user's own AWS profile; never store credentials. Always generate a teardown command. Robot control stays on the robots.