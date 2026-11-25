# Tasks

- [x] 1. Restore the report index after a failed stage commit
  - [x] 1.1 Add a regression test that records staged report bytes across an injected commit failure.
  - [x] 1.2 Restore the staged report entry after the failed commit.
- [x] 2. Make AWS deploy rejection adapter-consistent
  - [x] 2.1 Add a CLI/MCP regression test for AWS with a nonexistent state path.
  - [x] 2.2 Defer CLI state resolution until a site deploy needs it.
- [x] 3. Run the full non-container test suite
