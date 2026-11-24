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
