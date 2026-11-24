# Tasks

- [x] 1. Fix replay field-presence comparison (R1)
  - [x] 1.1 Add a regression test proving an omitted mapped baseline numeric field fails replay.
  - [x] 1.2 Make replay field comparison report omitted expected fields as a hard mismatch.
  - [x] 1.3 Run `uv run pytest -q tests/test_verify_compare.py`.
- [ ] 2. Validate configured scenario maps (R2)
  - [ ] 2.1 Add a regression test proving a configured missing map is an asset-unavailable scenario result.
  - [ ] 2.2 Require a configured map before simulation and report only validated assets.
  - [ ] 2.3 Run `uv run pytest -q tests/test_verify_jazzy_runner.py`.
- [ ] 3. Enforce policy for pending verify changes (R3)
  - [ ] 3.1 Add a regression test proving an unrelated dirty path cannot enter a verify commit.
  - [ ] 3.2 Validate pending paths against the active stage artifact policy before staging.
  - [ ] 3.3 Run `uv run pytest -q tests/test_stage_committer.py`.
- [ ] 4. Run `uv run pytest -q` and correct any regression.
