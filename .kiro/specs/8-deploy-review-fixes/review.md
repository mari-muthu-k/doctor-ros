# Deploy, Demo, and Report PR Review

Scope: `fleet_config...HEAD` for Spec 4 production changes under `src/doctor_ros/`, `plugin.json`, `mcp.json`, `skills/`, and `dev.kiro/`. Tests and fixtures were read only to validate the two findings below. The Spec 4 requirements and design Known limits were reviewed; documented Known limits are treated as accepted.

| Finding | Location | Severity | Failing scenario | Fix |
| --- | --- | --- | --- | --- |
| A failed stage commit leaves the regenerated report staged with its new content even after the old report is restored in the worktree. | `src/doctor_ros/services/staging.py:249-257`; `src/doctor_ros/services/report.py:82-91` | High | `report.html` exists, a reported stage refreshes it, `git stage` succeeds, and `git commit` fails. `restore()` rewrites the old report in the worktree but does not update the index, which still contains the regenerated report. A retry can therefore commit an unintended report and the report-refresh cleanup does not restore the repository state. | After restoring a changed report following commit failure, stage its restored prior state (or its deletion) so its index entry again matches the worktree/previous state. Preserve other staged failure artifacts. |
| The CLI validates `--state` before rejecting AWS, while MCP rejects AWS before loading the state. | `src/doctor_ros/cli.py:326-327, 400-404`; `src/doctor_ros/mcp_server.py:357-365` | Medium | `doctor-ros deploy --target aws --state missing.yaml` returns `missing_state`; MCP `deploy` with the equivalent arguments returns `deploy_target_unsupported`. The adapters do not produce equal AWS requests or payloads, contrary to Requirement 5.4. | Defer CLI state resolution until the site-deploy branch, so both adapters call the shared service with `DeployRequest(None, "aws")` and return the unsupported-target result without accessing the state file. |

## Non-findings

- Gate eligibility blocks `FAIL`, `UNRESOLVED`, and missing verification results; rollout steps are produced only for eligible pending robots and change one robot per step.
- Rollback instructions restore the recorded ROS 1 source branch/baseline, restart the bridge, and restore `navigation_stack: ros1_move_base`.
- Settings validation rejects non-integer/out-of-range DDS domain IDs, invalid discovery values, peers, master URIs, durations, and rollout permutations. Bridge and QoS entries share their selected QoS values.
- Deploy/report renderers sort generated content and use only artifact-relative paths. The report escapes dynamic values, includes no scripts or external URLs, and report writes are bounded to `migration/report.html`.
- `plugin.json` and `mcp.json` match version `0.1.0.dev0` and the checked Agent Plugins schema fixtures. The self-repair hook explicitly honors `repair_allowed` and the three-attempt server limit.
- The shared-master bridge, emergency-stop schema, Power loading, and container-runtime limits are documented in Spec 4's Known limits and are accepted for this review. No Windows path defect was established.
