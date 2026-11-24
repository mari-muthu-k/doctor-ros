# Design

The fixes remain localized to the existing comparison, scenario-runner, and commit-policy boundaries.

- **Replay:** extend `first_mismatch()` so a key absent from the observed comparable fields is a mismatch. Missing expected fields take precedence over value comparison and enter the existing value-mismatch path.
- **Scenario:** derive required asset names from the configured scenario. World and robot model are always required for a goals scenario; map joins that set when configured. Only validated asset values populate `loaded_assets`.
- **Staging:** reuse `ArtifactPolicy.validate(stage, path)` for every dirty pending path after normalization and before `git.stage()`. Existing failure handling converts policy violations to `pending_path_invalid`; refine this to the established `artifact_policy_violation` outcome so clients receive the same boundary signal as explicit artifacts.

Each change gets a focused unit regression test first. Only the affected test module runs before its fix commit. A complete test run follows all fixes.
