# Design

Report refresh restoration will reuse the existing Git staging operation. When a reported stage commit fails after a changed report was staged, `StageCommitter` restores the report bytes and stages that restored state. Git then replaces the report's refreshed index entry with its pre-refresh bytes, or stages its deletion when the report did not exist. The normal stage artifacts remain staged for the existing failure-retry workflow.

CLI dispatch will resolve `--state` only in branches that need a `StageContext`. The AWS branch will run before state resolution and use the same `DeployRequest(None, "aws")` path as MCP. This is a control-flow-only change; site deployment keeps its existing validation and service call.
