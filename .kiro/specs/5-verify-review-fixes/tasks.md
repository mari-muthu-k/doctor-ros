# Tasks

- [x] 1. Fix replay field-presence comparison (R1)
  - [x] 1.1 Add a regression test proving an omitted mapped baseline numeric field fails replay.
  - [x] 1.2 Make replay field comparison report omitted expected fields as a hard mismatch.
  - [x] 1.3 Run `uv run pytest -q tests/test_verify_compare.py`.
- [x] 2. Validate configured scenario maps (R2)
  - [x] 2.1 Add a regression test proving a configured missing map is an asset-unavailable scenario result.
  - [x] 2.2 Require a configured map before simulation and report only validated assets.
  - [x] 2.3 Run `uv run pytest -q tests/test_verify_jazzy_runner.py`.
- [x] 3. Enforce policy for pending verify changes only (R3)
  - [x] 3.1 Add regression tests proving an unrelated dirty path cannot enter a verify commit and a build commit still includes a pending source fix.
  - [x] 3.2 Validate pending paths against the artifact policy only for verify before staging.
  - [x] 3.3 Run `uv run pytest -q tests/test_stage_committer.py`.
- [x] 4. Run `uv run pytest -q` and correct any regression.
