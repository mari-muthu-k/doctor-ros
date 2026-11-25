# Tasks

- [ ] 1. Restore the report index after a failed stage commit
  - [ ] 1.1 Add a regression test that records staged report bytes across an injected commit failure.
  - [ ] 1.2 Restage the restored report state after the failed commit.
- [ ] 2. Make AWS deploy rejection adapter-consistent
  - [ ] 2.1 Add a CLI/MCP regression test for AWS with a nonexistent state path.
  - [ ] 2.2 Defer CLI state resolution until a site deploy needs it.
- [ ] 3. Run the full non-container test suite
