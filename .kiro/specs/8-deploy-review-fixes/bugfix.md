# Deploy Review Bugfixes

## Restore the report index after a failed stage commit

### Current Behavior

For reported stages, `StageCommitter` refreshes and stages `migration/report.html` with the stage artifacts. If `git commit` then fails, it restores the old report only in the worktree. The index still contains the refreshed HTML, so the repository state is inconsistent and a later commit can include the unintended report.

### Expected Behavior

A failed reported-stage commit restores the prior report in both the worktree and the index without unstaging the stage's other failure artifacts.

#### Acceptance criteria

- Given an existing report and an injected commit failure, the report bytes staged after cleanup equal the report bytes that existed before refresh.
- Given no prior report and an injected commit failure, the report remains absent from both the worktree and the staged tree.
- The stage result preserves its existing failure outcome and reports `report_refresh_failed`.
- Existing non-report stage commit-failure behavior continues to preserve its staged artifacts.

### Unchanged Behavior

Spec 1–3 behavior remains unchanged. The report still travels in the stage outcome commit, as specified by the accepted Spec 4 Known limit. A report refresh never creates a separate report commit.

## Make AWS deploy rejection adapter-consistent

### Current Behavior

The CLI resolves and validates `--state` before checking `--target aws`. MCP checks the target first. An invalid state therefore yields different CLI and MCP payloads for the same AWS deploy request.

### Expected Behavior

Both adapters reject an AWS deploy before state loading and invoke the shared deploy service with `DeployRequest(None, "aws")`.

#### Acceptance criteria

- CLI and MCP with target `aws` and a nonexistent state path both return `deploy_target_unsupported`.
- Neither adapter loads or validates the supplied state path for AWS.
- CLI and MCP send equal AWS requests to the deploy service and retain equal deploy payloads.
- Site deploy continues to validate a supplied state path before loading the stage context.

### Unchanged Behavior

Spec 1–3 behavior remains unchanged. Site deploy state validation, CLI exit rules, target validation, and the six CLI/MCP command surfaces remain unchanged.
