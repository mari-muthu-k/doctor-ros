# Design Document

## Overview

Spec 11 adds a documentation lookup path for the Agent and a Jazzy-aware dependency check for the deterministic tools, without changing the Power's version, tool count or runtime dependencies.

Two independent additions, tied together only by the data they share:

1. **Context7 for the Agent.** A second `mcpServers` entry in `mcp.json` (`streamable-http`, keyless, `https://mcp.context7.com/mcp`). Kiro calls it through `skills/migrate-fleet`, `skills/fill-fleet-profile`, `skills/roll-out-fleet` and `dev.kiro/steering/doctor-ros-rules.md` (not `skills/open-dashboard`, see component 2a) before it resolves a TODO marker, a "not on jazzy" dependency, or an unclear ROS 1 name. The MCP server, the CLI and all three stages (`analyze`, `migrate`, `build`) never import anything related to Context7 and make no network call Context7 would need (Requirement 1, 2).
2. **A Jazzy snapshot for Analyze, Migrate and Build.** A dev-only script reads the official `ros/rosdistro` `jazzy/distribution.yaml` and the Ubuntu noble rosdep data (`rosdep/base.yaml`, `rosdep/python.yaml`, `rosdep/ruby.yaml`) and writes a dated, deterministic snapshot shipped as `doctor_ros` package data. `analyze` uses it to classify every dependency and add a table to `migration/analysis.md`/`.json` (Requirement 3, 4). `migrate` gets a small Rename_Table, used to rewrite `package.xml`/`CMakeLists.txt` dependency names it can safely replace, and to leave documented TODO markers for the rest (Requirement 5, 6). `build` uses the same table plus an upfront `rosdep keys` + `rosdep resolve` pass in the Jazzy container to report every missing key at once instead of one per rebuild (Requirement 7).

Both pieces are documented and tested without a version bump (Requirement 8).

### Why this shape

| Decision | Alternative considered | Why this one |
| --- | --- | --- |
| Context7 as a second, separate `mcpServers` entry, not a new Doctor ROS tool | Add a `lookup_docs` tool to the existing MCP server | The MCP server is `doctor-ros-mcp`, a deterministic, offline, pinned Python package; routing documentation lookups through it would force a runtime HTTP dependency and break Requirement 2.6/2.7 and the "the server keeps exactly 6 tools" constraint (1.6). Context7 is already an MCP server; adding it as a sibling entry needs no new code. |
| A generated, dated snapshot shipped as package data | Hand-maintain a Python dict of "packages on Jazzy" | A hand list rots and the spec's own trigger (Migrate leaving ROS-1-only names un-flagged) is exactly that failure mode. Requirement 3.1 forbids hand-written entries outright. |
| Rosdep classification by set membership inside `analyze`/`migrate`/`build`, not a rosdep call at analyze/migrate time | Shell out to `rosdep resolve` during analyze | `analyze` and `migrate` must stay network-free and not require a container; the snapshot already has what `rosdep resolve` would compute for Ubuntu noble, Jazzy's platform. `build` is the one stage that already runs inside the Jazzy container, so it is the only stage allowed to call rosdep itself (see "Build" below). |
| One `rosdep keys` + `rosdep resolve` pass before colcon runs, inside the existing build container, with each key mapped back to its packages through the `package.xml` files | `rosdep check` or `rosdep install` and read its errors; classify against the Jazzy_Snapshot only; call the rosdep Python API from the host | `rosdep check` and `rosdep install` both go through `resolve_all`, which stores one error per package (the `errors` dict is keyed by package name, rosdep 0.27.0 `lookup.py`), so a package with several missing keys shows only the last one (`hospital_fleets` showed only `dwa_local_planner`). `rosdep resolve` loops over every key and reports each unknown key. A snapshot-only classification cannot see what the container's own rosdep database resolves, and the host API would need rosdep outside the container (a new dependency, Requirement 3.6). |
| Context7 library IDs fixed in the design and copied into the skill/steering text | Have the Agent call `resolve-library-id` every time | Requirement 2.2 requires the Agent to use "the Context7 library ID that the design lists"; fixing the ID removes one network round trip and one source of nondeterminism in what gets looked up, and the ID can be verified once here rather than guessed by the Agent at runtime. |

## Research summary

**Context7 transport and auth.** The hosted server is `https://mcp.context7.com/mcp`, confirmed reachable from this environment (JSON-RPC `initialize` returned `serverInfo.name: "Context7"`, protocol `2025-03-26`, SSE content type). Context7's own docs state the server works without a key with lower rate limits, and a key is sent as `Authorization: Bearer YOUR_API_KEY` ([Context7 all-clients guide](https://context7.com/docs/resources/all-clients)). The Agent Plugins `mcp.schema.json` used by `tests/test_power_package.py` defines a `streamableHttpServer` shape with `type: "streamable-http"`, `url`, and an optional `headers` object of strings (`tests/fixtures/power/mcp.schema.json`); Kiro's own MCP config format accepts the same `headers` object on a remote server entry ([kiro.dev MCP configuration](https://kiro.dev/docs/mcp/configuration/)). Context7 exposes exactly two tools, `resolve-library-id` and `query-docs` ([Context7 all-clients guide](https://context7.com/docs/resources/all-clients)).

**Context7 library IDs**, verified through `https://context7.com/api/v1/search?query=...` (same lookup `resolve-library-id` performs) on 2026-11-30:

| Documentation_Area | Context7 library ID | Title | Verified via |
| --- | --- | --- | --- |
| ROS 2 documentation | `/ros2/ros2_documentation` | ROS 2 | `context7.com/api/v1/search?query=ros2 documentation`, confirmed resolvable with `/ros2/ros2_documentation?type=txt&topic=jazzy` returning ROS 2 doc snippets |
| Nav2 | `/ros-navigation/docs.nav2.org` | Nav2 | `context7.com/api/v1/search?query=nav2`; highest trust score (9.2) and snippet count (3412) of the Nav2 entries; branch `rolling`, matches docs.nav2.org's own default branch |
| Gazebo with `ros_gz` | `/gazebosim/docs` | Gazebo | `context7.com/api/v1/search?query=gazebo sim`; confirmed resolvable with `/gazebosim/docs?type=txt&topic=ros_gz bridge` returning the `ros_gz` installation guide from `gazebosim/docs` |
| `ros2_control` | `/ros-controls/ros2_control` | ROS2 Control | `context7.com/api/v1/search?query=ros2_control`; only ros2_control-specific indexed library found, versions include `4.50.0` |

There is also `/ros-navigation/navigation2` (the Nav2 source repository itself, trust 9.2, 3476 snippets) as a close second for Nav2; `/ros-navigation/docs.nav2.org` is preferred because it indexes the published documentation site rather than source comments. No Context7 library indexes `docs.ros.org` directly or `gazebosim/ros_gz` by itself (`/gazebosim/ros_gz` returned 404 from Context7's own API); `/ros2/ros2_documentation` and `/gazebosim/docs` are the closest verified matches for those two areas and are what the design and the skill/steering text use.

**Context7 lookups on 2026-12-01 for RMF and `ros1_bridge`.** Searches through `context7.com/api/v1/search` with the queries `open-rmf`, `open-rmf robotics middleware framework`, `rmf_ros2`, `rmf fleet adapter`, `ros1_bridge` and `ros1 ros2 bridge ros1_bridge`, plus a direct probe of `/open-rmf/rmf_ros2` (404), found no library for Open-RMF (rmf docs, `rmf_ros2`) and none for `ros1_bridge`. Neither is added to the table, the skills or the steering; the skills that touch those topics say that docs for RMF and `ros1_bridge` are not on Context7. `/ros2/ros2_documentation` is indexed on branch `rolling` (its versions list is empty), and the Nav2 docs library also tracks `rolling`. A Context7 question therefore must contain the word `jazzy` (for example "configure the DWB controller on jazzy"), because the library has no Jazzy version to select.

**Context7 reachability caveat.** All lookups above succeeded from this environment. If a future session cannot reach `context7.com`, the Agent must follow Requirement 2.5 (tell the user Context7 was unavailable, make no edit) rather than guess an ID.

**Jazzy_Snapshot sources**, fetched from the `ros/rosdistro` `master` branch on 2026-11-30 (`jazzy/distribution.yaml`, `rosdep/base.yaml`, `rosdep/python.yaml`, `rosdep/ruby.yaml`; URLs: `https://raw.githubusercontent.com/ros/rosdistro/master/<path>`). `jazzy/distribution.yaml` has 877 repository entries; 2546 ROS package names have both a `release.version` and a `release.url` (an entry without a `version`/`url` is a still-pending or withdrawn release and is excluded, matching Requirement 3.1's "every entry... originate from one of those two sources"). Across `base.yaml` (1315 keys), `python.yaml` (850 keys) and `ruby.yaml` (17 keys), 1940 keys resolve to an installer in the first research pass (the generated snapshot below has 1934 system keys) (`apt`/`pip`/`source`/`gem`/`snap`) for Ubuntu, either explicitly for `noble` or through the `*`/wildcard default rule that `rosdep`'s own resolver falls back to ([rosdep `lookup.py`, `get_rule_for_platform`](https://raw.githubusercontent.com/ros-infrastructure/rosdep/master/src/rosdep2/lookup.py): "if the os_version is not defined and there is no wildcard... fallback to the wildcard"). None of those 1940 system keys collide with a ROS package name. A minified JSON snapshot of both sets together was estimated at about 85 KB in that pass; the generated file is about 110 KB (see the size note under component 3).

**Rename_Table documentation URLs**, checked for a `200` response on 2026-11-30 (`User-Agent: Mozilla/5.0`; `docs.ros.org` normally answers with a bot-check page to an unauthenticated client but still returns `200`, confirming the URL resolves):

| ROS 1 name | ROS 2 target | Documentation URL | HTTP check |
| --- | --- | --- | --- |
| `amcl` | `nav2_amcl` | `https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/others/configuring_amcl/` | 200 |
| `move_base` | `nav2_bringup` | `https://docs.nav2.org/jazzy/configuration_and_development/migration_guides/` | 200 |
| `dwa_local_planner` | `dwb_core` | `https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/controller_plugins/dwb_controller/` | 200 |
| `base_local_planner` | `dwb_core` | `https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/controller_plugins/dwb_controller/` | 200 |
| `navfn` | `nav2_navfn_planner` | `https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/planners_plugins/configuring_navfn/` | 200 |
| `global_planner` | `nav2_navfn_planner` | `https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/planners_plugins/configuring_navfn/` | 200 |
| `gazebo_ros` | `ros_gz_sim` | `https://gazebosim.org/docs/harmonic/migrating_gazebo_classic_ros2_packages/` | 200 |
| `gazebo_msgs` | `ros_gz_interfaces` | `https://gazebosim.org/docs/harmonic/migrating_gazebo_classic_ros2_packages/` | 200 |
| `tf` | `tf2_ros` | `https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Tf2/Introduction-To-Tf2.html` | 200 (bot-check page, still 200) |

The Gazebo migration documentation URL used for the `gazebo_plugins` TODO marker (Requirement 6.3; no Rename_Entry, so no row above) is the same page used for `gazebo_ros`/`gazebo_msgs`: `https://gazebosim.org/docs/harmonic/migrating_gazebo_classic_ros2_packages/` — it is the canonical "migrate a ROS 2 package that uses Gazebo Classic plugins to `ros_gz`" guide and explicitly covers plugin replacement by topic bridging, which is the manual work `gazebo_plugins` needs. Fetched content confirms it names `gazebo_ros_pkgs` plugins as the ROS 1 side and `ros_gz` bridging as the ROS 2 side ([Migrating ROS 2 packages that use Gazebo Classic](https://gazebosim.org/docs/harmonic/migrating_gazebo_classic_ros2_packages/)).

Every ROS 2 target above (`nav2_amcl`, `nav2_bringup`, `dwb_core`, `nav2_navfn_planner`, `ros_gz_sim`, `ros_gz_interfaces`, `tf2_ros`) was confirmed present in the fetched `jazzy/distribution.yaml` release packages during the research above, satisfying Requirement 5.2's "a package listed in the Jazzy_Snapshot".

**rosdep behavior for Build (rosdep 0.27.0, read from `src/rosdep2/main.py` and `lookup.py` on GitHub).**

- `rosdep check` (`command_check`) calls `RosdepInstaller.get_uninstalled`, which uses `resolve_all`. In `resolve_all` the `errors` dict is keyed by resource (package) name and written with `errors[resource_name] = e`, so one package keeps one error, the last one. `rosdep install` uses the same path. This is why `hospital_fleets` reported only `dwa_local_planner`, the last missing key in its `package.xml`.
- `rosdep keys --from-paths src --ignore-src` (`command_keys`) takes the union of the keys of every package (`get_keys`, a set), drops keys that name workspace packages (`prune_catkin_packages`), prints one key per line on stdout (`'\n'.join(...)`, so the order is not defined) and prints lookup problems as `WARNING: ...` on stderr. It exits 0.
- `rosdep resolve <keys...>` (`command_resolve`) loops over every key. With more than one key it first prints `#ROSDEP[<key>]` on stdout. A key that is in no rosdep source raises `KeyError` from `view.lookup`; the loop catches it, remembers it and continues with the next key. After the loop it prints, on stderr, one line per remembered key: `ERROR: no rosdep rule for 'key'`. The key is quoted with single quotes because the code formats the `KeyError` itself, so `%s` shows its `repr`. Resolved keys print `#<installer>` and the packages on stdout. The command returns 1 when at least one key was unknown (the process exits 1) and 0 otherwise. So one unknown key does not stop the others.
- Limit: only `KeyError` is caught inside the loop. A key that exists but has no rule for Ubuntu noble raises `ResolutionError` from `get_rule_for_platform`, outside the `try`; that aborts the whole command, and `rosdep_main` prints `ERROR: <message>` and exits 1 with no `no rosdep rule for` line for the other keys. The design treats this as unparsable output (fallback, Requirement 7.6).
- Offline: `keys` and `resolve` read the rosdep cache that `jazzy.Dockerfile`'s `rosdep update` already wrote into the image, so they need no network, matching Requirement 7.1.

## Architecture

```mermaid
flowchart TB
    subgraph Agent-only, online
        K[Kiro] -->|Lookup_Trigger| C7[Context7 MCP server<br/>mcp.json: context7]
        C7 -->|resolve-library-id, query-docs| K
    end
    subgraph Deterministic, offline
        A[analyze] -->|reads| SNAP[(Jazzy_Snapshot<br/>doctor_ros/data/jazzy-snapshot.json)]
        A -->|writes| AJ[migration/analysis.json<br/>+ jazzy dependencies table]
        M[migrate] -->|reads| RT[Rename_Table<br/>doctor_ros/rules/jazzy_rename.py]
        RT -->|checked against, dev-time only| SNAP
        M -->|writes| CH[migration/changes.json<br/>renames + TODO markers]
        B[build] -->|rosdep keys + rosdep resolve, in Jazzy container| RD[(container rosdep db)]
        B -->|cross-reference| RT
        B -->|writes| BL[migration/logs/build.json<br/>Missing_Keys_List]
    end
    DEV[Snapshot_Script<br/>dev-only, excluded from wheel] -->|fetches| ROSDISTRO[ros/rosdistro<br/>jazzy/distribution.yaml, rosdep/*.yaml]
    DEV -->|writes, checked in| SNAP
    K -.->|reads for context, never calls| AJ
    K -.->|reads, resolves TODOs via Context7, never calls| CH
    K -.->|reads, never calls| BL
```

The Agent and the deterministic tools share only files (`migration/*.json`, the Rename_Table's data, the snapshot). No code path lets `analyze`, `migrate` or `build` reach Context7, and no code path lets Context7 write a Doctor ROS artifact.

## Components and Interfaces

### 1. `mcp.json` — Context7 as a second server

```json
{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
  "mcpServers": {
    "doctor-ros": {
      "type": "stdio",
      "command": "uvx",
      "args": ["doctor-ros-mcp==1.0.0"]
    },
    "context7": {
      "type": "streamable-http",
      "url": "https://mcp.context7.com/mcp"
    }
  }
}
```

This is the full file. The `doctor-ros` entry is untouched (Requirement 1.6). `context7` has no `headers` key at all — not an empty object — so Requirement 1.2 ("no `headers` property") holds literally. This shape validates against `streamableHttpServer` in `tests/fixtures/power/mcp.schema.json` (`type` the literal `"streamable-http"`, `url` a non-empty string, `headers` optional).

Existing test `test_mcp_json_runs_the_pinned_server_with_uvx` destructures `config["mcpServers"].values()` into a single `[server]`; it is rewritten (Requirement 1.7) to look up `config["mcpServers"]["doctor-ros"]` by key instead, so it keeps checking the pinned `uvx` command without assuming server count. `test_example_fleet_preservation.py::test_shipped_mcp_json_pins_the_published_server` is rewritten the same way.

### 2. README — Context7 API key section (Requirement 1.4, 1.5)

A new subsection after "Dashboard", named "Context7 documentation lookups":

```markdown
## Context7 documentation lookups

Kiro reads current ROS 2, Nav2, Gazebo/`ros_gz` and `ros2_control` documentation through
the `context7` MCP server in `mcp.json` before it resolves a migration TODO marker. It
works without an account. If Context7 reports a rate limit, add your own API key: open
your MCP settings (not this repository's `mcp.json`), add a `headers` entry
`{"Authorization": "Bearer <your key>"}` to the `context7` server, and save. Get a key at
https://context7.com. The key is never stored in this repository.
```

### 2a. Skills and steering: Context7 lookup rule

The lookup rule is short text, written once per file that edits files or reads documentation: `skills/migrate-fleet/SKILL.md`, `skills/fill-fleet-profile/SKILL.md`, `skills/roll-out-fleet/SKILL.md` and `dev.kiro/steering/doctor-ros-rules.md`. `skills/open-dashboard/SKILL.md` gets none: it only starts a read-only local web server, edits no file and reads no documentation, so a lookup rule there would be dead text.

```markdown
## Documentation lookups (Context7)

Before the first edit for a TODO marker, a "not on jazzy" dependency or an unclear ROS 1 name, query the `context7` server with the library ID of the matching area. Put "jazzy" in the question text (for example "configure the DWB controller on jazzy"); the Nav2 library tracks rolling.

| Area | Library ID |
| --- | --- |
| ROS 2 | `/ros2/ros2_documentation` |
| Nav2 | `/ros-navigation/docs.nav2.org` |
| Gazebo with `ros_gz` | `/gazebosim/docs` |
| `ros2_control` | `/ros-controls/ros2_control` |

Docs for Open-RMF and `ros1_bridge` are not on Context7. If there is no result or Context7 is unreachable, make no edit, leave the TODO marker, and say so in one line naming the item.
```

- `migrate-fleet` additionally states that only the Agent uses Context7, never `analyze`, `migrate` or `build` (Requirement 2.8).
- `fill-fleet-profile` and `roll-out-fleet` keep the table and the Open-RMF/`ros1_bridge` sentence unchanged, because their topics (fleet profile values, bridge hosts, Nav2 stacks) are the ones with no Context7 library; they use Context7 only for the four verified areas.
- The reporting follows "Talking to the user": one line per result, at most 5 bullets, no recap of lookups, no raw tool JSON (Requirement 2.9).

### 3. `jazzy-snapshot.json` — generated package data

Format (minified JSON; one line per top-level key, JSON requires no particular formatting but the Snapshot_Script writes with `indent=2, sort_keys=True` so diffs are readable and the file is still deterministic):

```json
{
  "schema_version": 1,
  "snapshot_date": "2026-11-30",
  "sources": [
    {"url": "https://raw.githubusercontent.com/ros/rosdistro/<commit>/jazzy/distribution.yaml", "commit": "<40-hex>"},
    {"url": "https://raw.githubusercontent.com/ros/rosdistro/<commit>/rosdep/base.yaml", "commit": "<40-hex>"},
    {"url": "https://raw.githubusercontent.com/ros/rosdistro/<commit>/rosdep/python.yaml", "commit": "<40-hex>"},
    {"url": "https://raw.githubusercontent.com/ros/rosdistro/<commit>/rosdep/ruby.yaml", "commit": "<40-hex>"}
  ],
  "packages": ["ackermann_msgs", "...", "zstd_vendor"],
  "system_keys": ["ack", "...", "zstd"]
}
```

- `packages`: every ROS package name with a `release.version` and a `release.url` in `jazzy/distribution.yaml`, ascending byte order. 2546 entries as generated.
- `system_keys`: every key in `rosdep/base.yaml`, `rosdep/python.yaml`, `rosdep/ruby.yaml` that resolves to an installer for Ubuntu (`ubuntu` key present with an installer or `noble`/`*` entry, matching rosdep's own `get_rule_for_platform` fallback), minus anything already in `packages`. 1934 entries as generated.
- `sources`: all 4 files, each with its fetched URL (pinned to the commit the Snapshot_Script resolved on `master`, not a floating `master` URL) and the 40-hex commit SHA of `ros/rosdistro` at fetch time (Requirement 3.2; all 4 files come from one commit of one repository, so all 4 `commit` values are equal by construction).
- As generated: snapshot date 2026-11-30, `ros/rosdistro` commit `9d7f66576bd3418c031f00d00485855be6209295`, 2546 packages, 1934 system keys.
- Size: about 110 KB as generated (`indent=2`); shipped uncompressed as package data like the existing Dockerfiles, well under any wheel-size concern.

Location: `src/doctor_ros/data/jazzy-snapshot.json`, read through `bundled_resource("jazzy-snapshot.json")` / a new `resources.read_jazzy_snapshot() -> dict` that parses it with `json.loads`, following the existing `read_logo_svg()` / `read_jazzy_dockerfile()` pattern. `pyproject.toml`'s `[tool.hatch.build.targets.wheel.force-include]` gets one more line, and `tests/test_packaging.py`'s `EXPECTED_DEPENDENCIES`-adjacent force-include assertion and `tests/test_power_package.py`-style data manifest gain the new filename, mirroring how `doctor-ros-mark.svg` was added in spec 10.

### 4. `dev/generate_jazzy_snapshot.py` — the Snapshot_Script

Not part of the installed package; lives at the repository root under `dev/` (a new, `sdist`/wheel-excluded directory, parallel to how `examples/` is excluded from both archives via `.gitignore`/`pyproject.toml` `exclude`). Entry point: `python dev/generate_jazzy_snapshot.py [--date YYYY-MM-DD] [--rosdistro-ref <ref>]`.

```python
def fetch_source(url: str) -> tuple[str, str]: ...        # (text, resolved commit sha) via raw.githubusercontent.com/<org>/<repo>/<ref>/<path>
def parse_distribution(text: str) -> list[str]: ...        # packages with release.version and release.url, sorted
def parse_rosdep_keys(texts: dict[str, str]) -> list[str]: # base.yaml, python.yaml, ruby.yaml -> noble/ubuntu/* installer keys, sorted, minus packages
def build_snapshot(packages, system_keys, sources, date) -> dict: ...
def main(argv) -> int: ...
```

- Uses only the Python standard library (`urllib.request`, `json`) plus `PyYAML`, which is already a runtime dependency of `doctor-ros-mcp` (`pyproject.toml` lists `PyYAML>=6.0`); no new entry in `dependencies` (Requirement 3.6).
- Network: each of the 4 raw-file GETs has a 60-second timeout (`urllib.request.urlopen(req, timeout=60)`); the commit SHA comes from resolving the branch ref through the GitHub API (`api.github.com/repos/ros/rosdistro/commits/<ref>`, also 60s timeout) so the recorded commit is exact, not "whatever `master` happened to be" with no record.
- Determinism (Requirement 3.4): packages and system keys are sorted with Python's default string ordering, which is byte-wise for the ASCII-only names rosdep/rosdistro use; the Snapshot_Date is the explicit `--date` value if given, otherwise the UTC date of the resolved commit (from the GitHub API's commit `author.date` / `committer.date`), not `datetime.now()`. Re-running on the same resolved commits with the same `--date` (or no `--date`, since the commit's date doesn't change) byte-for-byte reproduces the file, because every other input (packages, keys, sources) is a pure function of the fetched text.
- Failure handling (Requirement 3.5): each fetch is wrapped; on any exception (timeout, non-200, YAML parse error), the script prints `f"jazzy snapshot: could not fetch {url}: {exc}"` to stderr and exits 1 **before** writing anything — the output path is only opened once every source has parsed successfully, and the write itself goes through the same `write_bytes_atomic`-style temp-file-then-rename helper the rest of the codebase uses (`ports/filesystem.py`), so a crash mid-write cannot leave a partial file either.
- Refresh command, documented in the README (Requirement 8.2): `uv run python dev/generate_jazzy_snapshot.py`.

### 5. `rules/jazzy_rename.py` — the Rename_Table

```python
@dataclass(frozen=True)
class RenameEntry:
    ros1_name: str
    ros2_target: str
    doc_url: str
    config_rename: bool   # True = Migrate rewrites the dependency name but leaves a TODO for config/launch/plugin work

RENAME_TABLE: dict[str, RenameEntry] = {
    "amcl":               RenameEntry("amcl", "nav2_amcl", "https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/others/configuring_amcl/", True),
    "move_base":          RenameEntry("move_base", "nav2_bringup", "https://docs.nav2.org/jazzy/configuration_and_development/migration_guides/", True),
    "dwa_local_planner":  RenameEntry("dwa_local_planner", "dwb_core", "https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/controller_plugins/dwb_controller/", True),
    "base_local_planner": RenameEntry("base_local_planner", "dwb_core", "https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/controller_plugins/dwb_controller/", True),
    "navfn":              RenameEntry("navfn", "nav2_navfn_planner", "https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/planners_plugins/configuring_navfn/", True),
    "global_planner":     RenameEntry("global_planner", "nav2_navfn_planner", "https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/planners_plugins/configuring_navfn/", True),
    "gazebo_ros":         RenameEntry("gazebo_ros", "ros_gz_sim", "https://gazebosim.org/docs/harmonic/migrating_gazebo_classic_ros2_packages/", True),
    "gazebo_msgs":        RenameEntry("gazebo_msgs", "ros_gz_interfaces", "https://gazebosim.org/docs/harmonic/migrating_gazebo_classic_ros2_packages/", True),
    "tf":                 RenameEntry("tf", "tf2_ros", "https://docs.ros.org/en/jazzy/Tutorials/Intermediate/Tf2/Introduction-To-Tf2.html", False),
}
GAZEBO_PLUGINS_DOC_URL = "https://gazebosim.org/docs/harmonic/migrating_gazebo_classic_ros2_packages/"
```

- `tf` is not a Config_Rename: `tf2_ros` is a drop-in API replacement for the dependency declaration itself (`metadata_rules.py` already maps the `tf` roscpp/rospy *import* to `tf2_ros` in `_ROS2_DEPENDENCIES`; this table entry makes the *dependency tag* rewrite consistent with that existing import rewrite, with no further config work implied).
- Everything else matches Requirement 6.2's explicit Config_Rename list.
- Rule IDs for renames: `metadata.dependency_rename.package_xml` and `metadata.dependency_rename.cmake_find_package`, chosen to sit next to the existing `build.dependency.package_xml` / `build.dependency.cmake` family in `metadata_rules.py` (same module, same naming convention: `<area>.<what>.<location>`).

### 6. Hooking renames into `package.xml`/`CMakeLists.txt` rewriting

The existing `_package_transform` (package.xml format-3 conversion) and `_cmake_transform` (catkin→ament_cmake conversion) in `rules/metadata_rules.py` already walk every `<depend>`-family tag and every `find_package`/`COMPONENTS` list and run each name through `_ros2_dependency()`. The Rename_Table plugs into exactly that function:

```python
def _ros2_dependency(name: str, uses_cpp: bool) -> str | None:
    if name == "actionlib":
        return "rclcpp_action" if uses_cpp else None
    if name in RENAME_TABLE:
        return RENAME_TABLE[name].ros2_target
    return _ROS2_DEPENDENCIES.get(name, name)
```

This one change means every existing call site (`_package_transform`'s dependency list, `_cmake_transform`'s `find_package`/`COMPONENTS` and `CATKIN_DEPENDS` handling) picks up Rename_Table targets automatically, with no duplicated rewrite logic, satisfying Requirement 5.3's "at most once per dependency tag type" / "at most once per `find_package` list" for free — `_package_transform` already deduplicates `dependencies` with `if mapped is not None and mapped not in dependencies`, and `_cmake_transform` does the same for its `find_package` line list.

TODO markers (Requirement 6.1) are added as a second step in `_package_transform`/`_cmake_transform`: after building `dependencies`, for each `ros1_dependencies` entry that is a Config_Rename, append one `StructuredRuleResult`-shaped TODO through the same `todos` list `migrate()` already collects, with:

```python
reason = f"{entry.ros2_target} replaces {entry.ros1_name}; port its config manually, see {entry.doc_url}"
```

The `gazebo_plugins` marker reads `gazebo_plugins needs a manual port, see <url>`. Both are one sentence and never say "automatically port" (Requirement 6.4). `TodoMarker` gained the optional fields `ros1_name`, `ros2_target` and `doc_url`, which are omitted from `changes.json` when unset, and `StructuredRuleResult` gained `extra_changes` and `extra_todos` so a rule can return the rename changes and markers next to its main rewrite. Deduplication per `(rule_id, file path, ROS 1 name)` combination (Requirement 6.1) comes from the fact that `_package_transform`/`_cmake_transform` already build `ros1_dependencies` as a flat list per *file*, and the TODO is appended once per distinct name found while iterating it, using a per-call `set()` guard — matching how `_ros2_dependency`'s own `dependencies` list is deduplicated.

The `gazebo_plugins` TODO (Requirement 6.3) is a separate, narrower check next to the Rename_Table scan: when a dependency tag or `find_package`/`COMPONENTS` entry equals exactly `"gazebo_plugins"` and `"gazebo_plugins" not in RENAME_TABLE`, the file is left unchanged for that name and one TODO is added referencing `GAZEBO_PLUGINS_DOC_URL`. This is the only such special case (Requirement 6.3's "only TODO_Marker for a name without a Rename_Entry"); any other unmapped name is passed through unchanged with no TODO (Requirement 6.6), exactly as `_ros2_dependency`'s fallthrough (`_ROS2_DEPENDENCIES.get(name, name)`) already does today.

Idempotence (Requirement 5.5): a second `migrate` run sees `package.xml`/`CMakeLists.txt` already containing the ROS 2 target names, not the ROS 1 names; `_ros2_dependency` is only consulted for names found in the *input* file, so a file with `nav2_bringup` already in it produces no further rename (there is no "undo" direction registered), and `_package_transform`'s existing `old_format == "3" and not has_ros1_buildtool` short-circuit already returns the file unchanged once format 3 is reached. The `gazebo_plugins` TODO is emitted only when the file is actually rewritten. A file already on format 3 / ament_cmake returns early, so it gets no renames and no TODO, and a second `migrate` run does not repeat the marker. The rename TODOs behave the same way: the Config_Rename names are gone after the first rewrite, so no second TODO appears.

### 7. Build — `rosdep keys` + `rosdep resolve` for the Missing_Keys_List

`ContainerRuntime.run_build()` (`ports/containers.py`) runs the resolve step as its own exec first, in the same running container:

```python
resolve = self._exec(
    container, image,
    "source /opt/ros/jazzy/setup.bash && rosdep keys --from-paths src --ignore-src > \"$tmp\" "
    "&& xargs -r -d '\\n' rosdep resolve -- < \"$tmp\" 2>&1; echo \"rosdep_resolve_exit=$?\"",
    environment, timeout=timeout,
)
```

The keys go into a temp file, then `xargs -r -d '\n' rosdep resolve --` passes each line as one argument (`-r` skips the call when there are no keys). The output ends with a `rosdep_resolve_exit=<n>` marker. An exit of 123 means xargs ran `rosdep resolve` and it failed (for example on an unknown key).

`run_build()` takes a `resolve_gate` callback. It receives the resolve result and decides whether the `rosdep install` and colcon execs run at all. `run_build()` returns a `BuildRun`, a 2-tuple subclass with a `.resolve` field, so existing two-value unpacking keeps working.

`parse_missing_keys(resolve_output: str, manifests: dict[str, frozenset[str]]) -> list[MissingRosdepKey] | None` is a pure function (no I/O) in `services/missing_keys.py`, next to `read_workspace_manifests`, which reads the workspace `package.xml` files. It does the rest:

1. Collect the keys from every line matching `ERROR: no rosdep rule for '<key>'` (the key is single-quoted, see Research).
2. For each key, find every package whose `package.xml` declares it in any dependency tag (`depend`, `build_depend`, `buildtool_depend`, `build_export_depend`, `buildtool_export_depend`, `exec_depend`, `test_depend`, `doc_depend`). `manifests` maps package name to its declared keys and is read from the workspace `package.xml` files (the same `mount.rglob("package.xml")` helper `_dependency_source_path` uses).
3. Emit one `(package, key)` pair per declaring package, enrich with `ros2_target` and `documentation_url` when the key is in `RENAME_TABLE`, sort by `(package, rosdep_key)` and drop duplicates.
4. Return `None` (list unavailable) when the output has an `ERROR:` line that is not `no rosdep rule for`, when the exit marker shows a non-zero exit with no `no rosdep rule for` line, or when a reported key is declared by no package.

An empty `keys` output or an exit of 0 with no `ERROR` line gives an empty list. `BuildService.build()` supplies the `resolve_gate`, which calls `parse_missing_keys` before the rosdep-install/colcon execs start. If the list has at least one entry (Requirement 7.2): colcon is never invoked this run, outcome is `failure`, and `migration/logs/build.json` gets:

```json
{
  "missing_keys": [
    {"package": "my_hospital_fleet", "rosdep_key": "dwa_local_planner", "ros2_target": "dwb_core", "documentation_url": "https://docs.nav2.org/jazzy/configuration_and_development/configuration_guide/controller_plugins/dwb_controller/"},
    {"package": "my_hospital_fleet", "rosdep_key": "move_base"}
  ]
}
```

The `ros2_target`/`documentation_url` pair is present only when `rosdep_key in RENAME_TABLE` (Requirement 7.4); otherwise the two fields are absent, not `null`.

**Why this mechanism over the alternatives:**
- *`rosdep install` or `rosdep check`*: both use `resolve_all`, which keeps one error per package, so a package with several unresolved keys reports only the last. This is the `hospital_fleets` symptom.
- *Classify keys against the Jazzy_Snapshot only*: the snapshot says what exists on Jazzy and noble, not what this container's rosdep database resolves right now, so it can disagree with what rosdep install would do.
- *Parse colcon's CMake errors*: colcon stops at the first package CMake cannot find, which is again one key per run.

**Limits and fallback (Requirement 7.6):** the `ERROR: no rosdep rule for` text is not a documented machine contract. If `parse_missing_keys` returns `None`, `BuildService` falls back to the existing behavior unchanged: run `rosdep install`/colcon as today, classify through `_classify_colcon_failure`, and record in `build.json` `{"missing_keys_unavailable": true, "reason": "<cause>"}`. A key that exists but has no noble rule aborts `rosdep resolve` (see Research) and takes this path.

### 8. Analyze — the Dependency_Table

New module `services/jazzy_dependencies.py`:

```python
def classify(dependency: str, package: str, snapshot: JazzySnapshot) -> DependencyClass:
    """First match wins: workspace, renamed, on jazzy, system key, not on jazzy."""

def build_dependency_table(package_xmls: dict[str, str], snapshot: JazzySnapshot) -> DependencyTable:
    """One row per (package, dependency) pair across every package.xml of the fleet."""
```

- `workspace`: the dependency name equals the `<name>` of another `package.xml` found in the same analyze run (reusing `MigrationService._package_names`' logic of reading `<name>` from each manifest, applied read-only here — `AnalysisService` does not import `MigrationService`; the small manifest-name-reading helper is factored out to `services/repository.py`, which both already depend on, to avoid a new cross-service import).
- `renamed`: the name is a key of `RENAME_TABLE`.
- `on jazzy`: the name is in `snapshot.packages`.
- `system key`: the name is in `snapshot.system_keys`.
- `not on jazzy`: none of the above.

`AnalysisService.analyze()` gains one step after inventory collection: for every `package.xml` already found as a `source`-category input, parse its dependency tags (reusing the same `NamespaceAwareXmlParser`/dependency-tag set `_DEPENDENCY_TAGS` that `metadata_rules.py` already defines — that constant moves to `domain/models.py` or stays duplicated as a 6-item frozenset literal, since importing a rules module from the analysis service would be a layering inversion; the existing codebase already tolerates small duplicated literals like this, e.g. `_PACKAGE_HEAD_TAGS`), classify each `(package, dependency)` pair, and attach:

```json
"jazzy_dependencies": {
  "snapshot_date": "2026-11-30",
  "counts": {"on jazzy": 41, "renamed": 3, "workspace": 2, "system key": 5, "not on jazzy": 1},
  "rows": [
    {"package": "my_hospital_fleet", "dependency": "dwa_local_planner", "class": "renamed", "ros2_target": "dwb_core",
     "robots": ["linen_bot", "meal_bot", "waste_bot"]},
    {"package": "my_hospital_fleet", "dependency": "move_base", "class": "renamed", "ros2_target": "nav2_bringup", "robots": ["..."]}
  ]
}
```

to `payload` before it is written, and a "## Jazzy dependencies" section to `analysis.md` (counts line + one table, columns Package/Dependency/Class/ROS 2 target/Robots), following the existing `_markdown()` function's table-building style. Rows are sorted `(package, dependency)` ascending by Unicode code point (Requirement 4.6); `robots` per row comes from the same `fleet_interface.robots[].source_locations` → package mapping the patient chart's `robot_packages()` (`chart/packages.py`) already computes — that function is reused directly (`from doctor_ros.chart.packages import robot_packages`; it is a pure, already-isolated function with no chart-specific state) rather than duplicated, satisfying Requirement 4.5 without a second implementation of "which robots have this package".

If the snapshot cannot be read or a `package.xml` cannot be parsed (Requirement 4.7), `analyze()` reports an error naming the missing snapshot or the affected file, exits non-zero (the existing `outcome = "failure"` path, same as other analyze read failures), and does not call the artifact writers at all for this section — the existing `analysis.json`/`.md` from a prior successful run are left untouched because `AnalysisService.analyze()` already only calls `write_text_atomic` once, at the very end, after every input has been processed; a failure recorded before that point simply skips the write, which is the existing behavior for every other analyze failure path and needs no new code to preserve the old files.

## Data Models

```python
@dataclass(frozen=True)
class JazzySnapshot:
    schema_version: int
    snapshot_date: str           # ISO 8601 date
    sources: tuple[SnapshotSource, ...]
    packages: frozenset[str]
    system_keys: frozenset[str]

@dataclass(frozen=True)
class SnapshotSource:
    url: str
    commit: str                  # 40 hex chars

DependencyClass = Literal["workspace", "renamed", "on jazzy", "system key", "not on jazzy"]

@dataclass(frozen=True)
class DependencyRow:
    package: str
    dependency: str
    dependency_class: DependencyClass
    ros2_target: str | None      # set only when dependency_class == "renamed"
    robots: tuple[str, ...]

@dataclass(frozen=True)
class MissingRosdepKey:
    package: str
    rosdep_key: str
    ros2_target: str | None = None
    documentation_url: str | None = None
```

`RenameEntry` and `RENAME_TABLE` (shown under Components) complete the model. `TodoMarker` and `MigrationChange` (`domain/models.py`) are unchanged — rename-sourced TODOs are ordinary `TodoMarker` instances with a `rule_id` of `metadata.dependency_rename.package_xml`/`.cmake` or `metadata.gazebo_plugins`.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Four properties are worth a generated-input test. Every other acceptance criterion is covered by example tests (see Testing Strategy) or is agent behavior that no code test can check.

### Property 1: Snapshot generation is deterministic

For any set of fixture source files standing in for `jazzy/distribution.yaml`, `rosdep/base.yaml`, `rosdep/python.yaml` and `rosdep/ruby.yaml`, and any fixed `--date`, running the Snapshot_Script twice with network access blocked produces byte-identical output, with `packages` and `system_keys` each in ascending order and without duplicates.

**Validates: Requirements 3.4, 8.5**

### Property 2: Every dependency gets exactly one class

For any set of `package.xml` fixtures, any Rename_Table and any Jazzy_Snapshot, `build_dependency_table` produces exactly one row per distinct `(package, dependency)` pair, and each row has exactly one of `workspace`, `renamed`, `on jazzy`, `system key`, `not on jazzy`, the first one that matches in that order.

**Validates: Requirements 4.1, 4.2**

### Property 3: A second migrate run changes nothing

For any `package.xml` and `CMakeLists.txt` with an arbitrary mix of Rename_Table names and other names, running `migrate` on the output of a first `migrate` run produces byte-identical files and records zero rename changes.

**Validates: Requirements 5.5**

### Property 4: The Missing_Keys_List is complete, sorted and deduplicated

For any set of unknown keys and any map of packages to declared keys, `parse_missing_keys` returns every `(package, key)` pair for each unknown key and each package that declares it, exactly once, sorted by package name then key.

**Validates: Requirements 7.3, 7.5, 8.7**

## Error Handling

| Failure | Where | Behavior |
| --- | --- | --- |
| Context7 unreachable or returns no match | Agent (skill/steering text, not code) | No file edit for that item; TODO marker left unchanged; one line telling the user the item name and "no documentation found" / "Context7 was unavailable" (Requirement 2.4, 2.5) |
| A Snapshot_Script source times out (60s), returns non-success, or fails to parse | `dev/generate_jazzy_snapshot.py` | Exit 1, stderr names the failing source, no output file touched |
| Jazzy_Snapshot missing or unreadable at analyze time | `AnalysisService.analyze()` | `artifact_write_failed`-style diagnostic naming the snapshot, outcome `failure`, existing `analysis.*` left untouched |
| A `package.xml` in the fleet cannot be parsed, for the dependency table | `AnalysisService.analyze()` | Same as above, naming the file instead of the snapshot |
| `package.xml`/`CMakeLists.txt` unreadable or unparsable, for a rename | `rules/metadata_rules.py` (existing `_result(..., reason)` path) | File left unchanged, existing parser-failure diagnostic, no Rename_Table replacement attempted |
| A Config_Rename entry has no doc URL or no snapshot-listed target | `rules/metadata_rules.py` (table well-formedness check, really a startup/test-time invariant checked by an example test) | The table is static, so Requirement 6.8 is covered at the table level by `check_rename_table()`, which returns an error naming the entry and the missing field. `migrate` has no runtime error path for it. |
| `rosdep resolve` output cannot be parsed into a Missing_Keys_List (unexpected `ERROR:` line, non-zero exit without `no rosdep rule for` lines, or a key no package declares) | `BuildService.build()` | Falls back to existing `rosdep install`/colcon + `_classify_colcon_failure` path; `build.json` records `missing_keys_unavailable: true` and a reason (Requirement 7.6) |
| Missing_Keys_List non-empty | `BuildService.build()` | colcon skipped, outcome `failure`, full list written to `build.json` and the result |

## Testing Strategy

Four properties use `hypothesis` (already a dev dependency, used in `test_foundation_properties.py` and others). Each is one test with at least 100 examples, tagged `# Feature: jazzy-deps, Property N: <property text>` in its docstring, as in the repository's existing property tests. All other checks are ordinary example tests. No further property tests are mandated.

**Property tests (4):** snapshot determinism (Property 1), one class per dependency (Property 2), second migrate run changes nothing (Property 3), Missing_Keys_List complete, sorted, deduplicated (Property 4).

**Example tests**, grouped by area:
- *Power files:* `mcp.json` shape and schema (1.1-1.3, 1.6, 1.7), README sections (1.4, 1.5, 8.2), version unchanged (8.1), 6 MCP tools (8.9), snapshot packaged and readable through `importlib.resources`, wheel contents with a skip when no wheel can be built (3.3, 3.7, 8.4).
- *Skills and steering:* the lookup rule, the 4 library IDs and the word `jazzy` appear in `migrate-fleet`, `fill-fleet-profile`, `roll-out-fleet` and the steering file; `open-dashboard` has no Context7 text; no Open-RMF or `ros1_bridge` library ID anywhere; the "Agent only" sentence in `migrate-fleet` (2.2, 2.3, 2.8, 2.9). No analyze/migrate/build module in the import graph mentions Context7 (2.6, 2.7, 8.8).
- *Snapshot script:* a failing source (timeout, bad status, bad YAML) exits non-zero, names the source and leaves the existing files byte-identical (3.5); no new dependency in `pyproject.toml` (3.6).
- *Analyze:* one test per Dependency_Class, the `renamed` row shows its target, counts sum to the number of rows with 0 for empty classes, a dependency shared by several packages and robots lists each once, two runs give identical output, a missing snapshot or unreadable `package.xml` leaves the old `analysis.*` untouched (4.1-4.7, 8.6).
- *Migrate:* every Rename_Table entry has an `https://` URL and a target in the snapshot (5.2, 8.3); the 9 required entries exist (5.1); renamed names replaced, other names untouched and in place, each target written once per tag type or `find_package` list (5.3, 5.6); unreadable file left unchanged (5.7); one TODO per distinct Rule ID, file and name with all five fields, text one sentence and at most 200 characters (6.1, 6.4); `gazebo_plugins` case (6.3); names outside the table untouched with no TODO (6.6); no Nav2, launch or Gazebo files touched (6.7); any TODO gives outcome `incomplete` and a listing in `changes.md` (6.5); a table entry with a missing field (6.8).
- *Build:* with a scripted runtime, `parse_missing_keys` on real-format samples (quoted keys, `#ROSDEP[...]` headers, `WARNING:` lines), key declared in several packages, key declared in no package gives the fallback, a `ResolutionError` abort gives the fallback, a non-empty list skips colcon and writes the same list to `build.json` and the result, an empty list runs colcon and the existing fixes unchanged (7.1-7.7, 8.7).
- *End to end:* one `hospital_fleets`-shaped fixture checks the Dependency_Table, renames, TODO markers and a Missing_Keys_List with every missing key (8.10).

**Existing tests that change:**
- `tests/test_power_package.py::test_mcp_json_runs_the_pinned_server_with_uvx` looks up `config["mcpServers"]["doctor-ros"]` by key; new tests for the `context7` entry and the exact 2-key set (1.7).
- `tests/test_example_fleet_preservation.py::test_shipped_mcp_json_pins_the_published_server`: same by-key rewrite.
- `tests/test_power_package.py`: skill and steering text assertions listed above.
- `tests/test_packaging.py`: `jazzy-snapshot.json` added to the force-include and data-manifest assertions, as `doctor-ros-mark.svg` was for spec 10.
- `tests/test_build.py`: the scripted runtimes gain a `rosdep keys`/`rosdep resolve` step before the existing `rosdep install` and colcon steps.
- `tests/test_fixture_migration_e2e.py`: extended, or a new file for the end-to-end fixture; either is acceptable at task planning.

## Open Questions / Risks

- **`rosdep resolve` output format stability.** The `ERROR: no rosdep rule for '<key>'` line was read from rosdep 0.27.0 source, not from a documented contract; the fallback path (Requirement 7.6) is the safety net if a later rosdep release changes it. The container's rosdep version should be checked at task time.
- **Context7 library ID drift.** IDs were verified 2026-11-30; Context7 occasionally re-indexes or renames branches (e.g. Nav2's `/ros-navigation/navigation2` vs `/ros-navigation/docs.nav2.org`). If a lookup returns no match at runtime, Requirement 2.4 already covers it — no code change needed, but the design's ID table may need a refresh in a later spec.
- **`ros/rosdistro` `master` branch is a moving target.** The Snapshot_Script resolves a commit SHA at run time and records it, so each snapshot is traceable to an exact revision even though "latest" drifts; re-running the script is the documented way to refresh (README, Requirement 8.2).
- **Dependency table robot/package attribution reuses `chart.packages.robot_packages`.** That function currently lives in a chart-specific module; if a future chart refactor changes its signature, `jazzy_dependencies.py`'s import needs to move in lockstep. Low risk, flagged for the task-planning phase to confirm the exact function stays stable or gets relocated to a shared module.
