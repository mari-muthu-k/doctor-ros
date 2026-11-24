# Verification review bug fixes

## R1: Replay must fail when mapped fields disappear

### Current Behavior
Replay compares only field names shared by the baseline and observed messages. A missing mapped numeric field can therefore be omitted while the replay check reports PASS.

### Expected Behavior
Replay must compare every non-ignored, mapped baseline field. If an observed message omits one, the values criterion fails and the replay verdict cannot be PASS.

**Acceptance criteria**
- A baseline numeric field missing from its observed counterpart produces a FAIL replay result.
- The failure identifies the absent field and records a missing observed value.
- Existing `field_map` renames still compare successfully.

### Unchanged Behavior
Tolerance calculations, ignored fields, count checks, ordering detection, and UNRESOLVED results for messages with no comparable fields remain unchanged.

## R2: Scenario maps must be validated as required assets

### Current Behavior
A configured Harmonic scenario map is not checked for existence before Nav2 starts. It is reported as loaded even when absent, obscuring the real unavailable dependency.

### Expected Behavior
A configured map is a required scenario asset. An absent map makes scenario navigation UNRESOLVED with dependency `asset`, and it is not reported as loaded.

**Acceptance criteria**
- A configured missing map returns an asset-unavailable navigation result before Nav2 is launched.
- The unavailable detail contains the configured map path.
- Valid world, map, and robot assets retain their existing loaded-assets report.

### Unchanged Behavior
Scenarios without a configured map retain their existing navigation-launch behavior. World and robot-model validation remains required.

## R3: Verify commits only permitted verification artifacts

### Current Behavior
`StageCommitter` adds every dirty path already on the migration branch to a verify commit without validating each one against the verify artifact policy.

### Expected Behavior
Before staging pending changes for `verify`, `StageCommitter` validates them against the verify artifact policy. A disallowed pending path rejects the operation without staging or committing it.

**Acceptance criteria**
- A verify commit with a dirty unrelated file fails with `artifact_policy_violation`.
- No paths are staged and no commit is made in that case.
- Pending allowed verification evidence continues to be included in a verify commit.
- A build commit continues to include pending migration-branch source fixes.

### Unchanged Behavior
Analyze, migrate, and build retain their current behavior of including pending migration-branch work in their stage commits. Migration-stage source paths remain allowed where the migration artifact policy permits them. Existing branch-target and dirty-source-branch safety remain unchanged.
