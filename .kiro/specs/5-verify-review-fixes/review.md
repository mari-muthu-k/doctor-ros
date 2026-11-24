# PR #4 verification review

Scope: `main...verify_migration`, limited to changes under `src/doctor_ros/`. Tests, fixtures, `uv.lock`, and `.kiro` were excluded from review except where needed to confirm a finding.

## Findings

| ID | Severity | Location | Failing scenario | Minimal fix |
|---|---|---|---|---|
| R1 | medium | `src/doctor_ros/verification/replay_compare.py:48-52` | A baseline message has `temperature` and `pressure`; the migrated message has only a matching `temperature`. The comparator considers only shared keys and returns PASS although the mapped numeric `pressure` field was not evaluated. | Compare key sets before values. A missing expected comparable field must fail replay; mapped renamed fields remain supported. |
| R2 | medium | `src/doctor_ros/ports/ros_containers.py:258-265` | A scenario configures valid Harmonic world and robot model but `map: maps/missing.yaml`. The runner claims the map loaded, launches Nav2 with it, then returns an unrelated Nav2 UNRESOLVED result. | Require `map` whenever configured and expose loaded assets only after successful validation. |
| R3 | medium | `src/doctor_ros/services/staging.py:245-277` | On the migration branch, a user has an unrelated dirty `README.md` or source change and runs verify. The committer stages and commits it alongside verification evidence, bypassing the verify artifact allow-list. | Validate pending paths against the stage policy before staging; reject disallowed pending work without staging it. |

No high- or low-severity real defects were confirmed. No confirmed defects were found in QoS rules, verdict precedence, CLI/MCP schemas or exit codes, worktree/branch switching, subprocess/container argument quoting, or Windows path handling.
