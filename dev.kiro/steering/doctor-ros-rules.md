---
inclusion: always
---

# Doctor ROS rules

- Run the stages in order: analyze, migrate, build, verify, fleet_config, deploy. A single robot is a fleet of one and uses the same flow.
- Work only on the recorded migration branch. Never change, reset or delete the source branch or any other existing branch. If `ros2-jazzy` already exists and Doctor ROS did not create it, ask the user for another name.
- Never write generated files by hand: nothing under `migration/fleet/rmf/` or `migration/deploy/`, and never `migration/report.html` or `migration/verification.json`. Change the inputs instead (`fleet-profile.yaml`, `deploy-settings.yaml`, `topics.yaml`) and rerun the stage.
- Never edit verify attempt counters. Self-repair a robot only while its `repair_allowed` is `true`; a robot gets at most 3 repair attempts.
- Switch exactly one robot from ROS 1 to ROS 2 at a time, following `migration/deploy/rollout.md`, and keep every other robot on its current stack. Roll back with that step's rollback when a health check fails.
- Robot control stays on the robots. Doctor ROS writes files only; it does not start robots, containers on robots, or cloud resources.
- Rules that Open-RMF or ros1_bridge cannot express are listed as unsupported. Tell the user about them; never work around them.
- The CLI runs the mechanical steps and checks anywhere. The full migration needs Kiro.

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

Every message to the user is short and precise.

- **Results:** one line first with the stage, result and key numbers, for example `build: 2 of 3 robots pass, nav_pkg fails`. Then at most 5 short bullets with only what the user needs: failures with file and line, decisions needed, paths to open (`migration/report.html`), the next step.
- **Explaining:** 1 to 3 plain sentences. No background or theory, and no description of what a tool or stage does unless the user asks.
- **Asking:** one precise question, only when blocked, one at a time. Name the options, say in a few words what each does, and put the recommended one first.
- **Errors:** what failed, where, what to do next. One line each.
- **Never:** restate the request, recap the steps taken, add a closing summary or filler, or paste raw tool JSON. Point to the file under `migration/` instead.
- Use a table only for per-robot or per-package status.
- Go longer only when the user asks for detail.
