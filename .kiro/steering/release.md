---
inclusion: manual
---

# Releasing doctor-ros

Use this when asked to release a new version (for example "release 2.0.0").
Replace OLD with the current version and NEW with the new one.

## Before you start

- Work on `main` only. `git switch main && git pull`.
- The working tree must be clean apart from `examples/` (a dev-only submodule; never touch or commit it).
- The PR that the release is for must already be merged on `main`. Check with `git log --oneline -5`.

## Steps

1. **Bump the version.** Change every OLD to NEW with `git grep -l "OLD" -- . ':!examples'`. There should be exactly these 12 files:
   - `src/doctor_ros/__about__.py`
   - `mcp.json` (`doctor-ros-mcp==NEW`)
   - `plugin.json`
   - `README.md`
   - `skills/fill-fleet-profile/SKILL.md`, `skills/migrate-fleet/SKILL.md`, `skills/open-dashboard/SKILL.md` (also the `uvx --from doctor-ros-mcp==NEW` line), `skills/roll-out-fleet/SKILL.md`
   - `tests/test_dashboard_cli.py`, `tests/test_dashboard_packaging.py`, `tests/test_packaging.py`
   - `tests/test_example_fleet_preservation.py`: it also has a regex with escaped dots (`1\.2\.x`), so a plain text replace misses it. Fix that line too.
   Stop and report if any other file contains the old version.
2. **Run the full test suite with the project venv**, not the global Python:
   `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`
   (the global Python can import an older installed doctor_ros and fail 3-4 subprocess tests that pass in the venv). Stop and report if anything fails.
3. **Commit and push.** `git add` only the 12 files, commit `bump to NEW`, `git push origin main`.
4. **Tag.** `git tag vNEW` (lightweight, like the earlier ones) and `git push origin vNEW`.
5. **Wait for the tag-push Release run** (`gh run list --workflow release.yml`). It runs tests, build, twine check and the tag/version check. Publish is skipped on a tag push; that is expected.
6. **Publish to PyPI.** Release.yml only uploads on a manual run. Check that no manual run exists yet for vNEW, then:
   `gh workflow run release.yml --ref vNEW`
   Wait for it to succeed and confirm `https://pypi.org/pypi/doctor-ros-mcp/NEW/json` lists both the wheel and the sdist.
   A PyPI upload cannot be undone, so never dispatch twice for the same version.
7. **GitHub Release.** `gh release create vNEW --generate-notes --verify-tag --title vNEW`.

## Rules

- Never merge PRs and never force-push.
- Commit messages: short and lowercase, no trailers.
- Leave no scratch files in the repo. The terminal here often drops output, so write long command output to a file under `%TEMP%` and read that file.
- When done, report: the bump commit, the tag, both Release run results, the PyPI files and the GitHub Release link.
