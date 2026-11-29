# Design Document

## Overview

Spec 10 adds `migration/patient-chart.html`, a second self-contained HTML report that presents the migration as a medical chart: a patient header, one diagnosis per ROS package, build results and test verdicts. It is part of F11 Report. `migration/report.html` and its generator are not changed in behaviour.

The design copies the structure of the existing report so that the chart behaves the same way at every integration point:

| Concern | Report today | Chart (this design) |
| --- | --- | --- |
| Pure collect and render | `doctor_ros/report/collect.py`, `render.py` | new `doctor_ros/chart/` package |
| Refresh at commit time | `ReportRefresher` in `services/report.py` | `ChartRefresher` in new `services/chart.py` |
| Hook | `StageCommitter.commit()` in `services/staging.py` | the same method, a second optional refresher |
| Artifact boundary | `ArtifactPolicy.REPORT_PATH` and `_EXACT["report"]` in `domain/paths.py` | `CHART_PATH` and `_EXACT["chart"]` |
| Wiring | `create_service_bundle()` in `services/wiring.py` | the same function passes `chart_refresher` |

A fleet of one robot goes through the same collect and render functions as a fleet of many. No function branches on robot count.

### Key design decisions

1. **A separate package, not an extension of the report.** `report/render.py` has a light-theme `STYLE` constant and section bodies that differ from the chart. Reusing its helpers (`_e`, `_table`, `_badge`, `STATE_TEXT`, `MAX_ROWS`) and its parsing helpers (`_json`, `_yaml`, `_text`, `_list`, `_mapping`, `_robots`) gives the same escaping and not run / unreadable behaviour without touching report output.
2. **The chart is stricter than the report about unreadable artifacts.** `report/collect.py` treats a missing field as empty. Requirement 7.2 says a missing expected field is `unreadable`, so the chart validates the fields it needs and reports `unreadable` when one is absent.
3. **Package and condition data are derived, not read.** Neither `analysis.json` nor `build.json` records packages or conditions (see Open Questions). The chart derives packages from `package.xml` locations and conditions from the `applications` and `todos` records in `changes.json` (never from file kinds, except that `package.xml` or `CMakeLists.txt` marks `catkin -> ament`), and reads per-package build results from the colcon status lines in `build.json`.
4. **The chart never raises into a stage commit.** One try/except in `StageCommitter.commit()` wraps the chart only, and every section is isolated inside the collector.
5. **The logo is a package data file** (`doctor_ros/data/doctor-ros-mark.svg`), read through `importlib.resources` using the existing `bundled_resource()` in `doctor_ros/resources.py`.

### Research summary

- **Contrast.** WCAG 2.1 defines the contrast ratio as (L1 + 0.05) / (L2 + 0.05) over relative luminance ([WCAG 2.1, contrast ratio](https://www.w3.org/TR/WCAG21/#dfn-contrast-ratio)). The ratios in this document were computed with that formula for the exact hex values in the stylesheet.
- **Package data.** `bundled_resource()` already reads files from `doctor_ros/data/` with `importlib.resources.files("doctor_ros")` ([importlib.resources](https://docs.python.org/3/library/importlib.resources.html)). `pyproject.toml` already lists data files under `[tool.hatch.build.targets.wheel.force-include]`, and `tests/test_packaging.py` asserts that list exactly.
- **Source reading.** The design reads these modules: `services/staging.py` (`StageCommitter`), `services/report.py` (`ReportRefresher`, `ReportOutcome`), `report/collect.py`, `report/render.py`, `domain/paths.py` (`ArtifactPolicy`), `services/wiring.py` (`create_service_bundle`), `services/analysis.py` (`AnalysisService`), `services/migration.py` (`MigrationService`, `_package_names`), `services/build.py` (`BuildService`), `verification/render.py` and `domain/verification.py`, `rules/*`, `domain/models.py`, and the test layout under `tests/`.

## Architecture

```mermaid
flowchart LR
    S[Stage service<br/>analyze / migrate / build / verify / fleet_config / deploy] -->|writes artifacts| A[(migration/*.json<br/>logs/build.json)]
    S -->|commit stage outcome| C[StageCommitter.commit]
    C -->|1. refresh| R[ReportRefresher]
    C -->|2. refresh, isolated| CR[ChartRefresher]
    CR -->|reads texts| A
    CR --> COL[chart.collect]
    COL --> PK[chart.packages<br/>chart.buildlog<br/>chart.overall]
    COL --> REN[chart.render]
    REN -->|bytes| CR
    CR -->|write_bytes_atomic| F[(migration/patient-chart.html)]
    C -->|stage with artifacts + report + chart| G[git commit]
    R -->|write| RF[(migration/report.html)]
```

Data flow inside one refresh:

```mermaid
sequenceDiagram
    participant C as StageCommitter
    participant CR as ChartRefresher
    participant FS as FileSystem port
    participant COL as chart.collect
    participant REN as chart.render
    C->>CR: refresh(stage, outcome)
    CR->>FS: read 7 artifact texts (shared reader)
    CR->>COL: manifest_paths(texts)
    CR->>FS: read each package.xml
    CR->>COL: collect_chart(texts, stage, outcome, redactions)
    COL-->>CR: ChartInputs (every section ok / not_run / unreadable)
    CR->>REN: render(inputs, logo_svg)
    REN-->>CR: str
    CR->>FS: write_bytes_atomic if bytes differ
    CR-->>C: ReportOutcome(path, changed, code, cause, previous)
```

### Module layout

All new code lives inside the `doctor_ros` package.

| Path | Purpose |
| --- | --- |
| `src/doctor_ros/chart/__init__.py` | exports `render_chart`, `collect_chart` |
| `src/doctor_ros/chart/model.py` | frozen dataclasses and the closed state vocabulary |
| `src/doctor_ros/chart/collect.py` | `collect_chart(texts, *, stage, outcome, redactions)`, `manifest_paths(texts)`, per-section builders, text cleaning |
| `src/doctor_ros/chart/packages.py` | manifest to package assignment, condition evidence, robot to package mapping, TODO rows |
| `src/doctor_ros/chart/buildlog.py` | colcon status-line parsing and the per-package or overall build result |
| `src/doctor_ros/chart/overall.py` | `derive_overall(stage_rows)` for the Overall condition |
| `src/doctor_ros/chart/style.py` | `PALETTE`, `STYLE`, state to CSS class map |
| `src/doctor_ros/chart/render.py` | `render_chart(inputs, logo_svg)` |
| `src/doctor_ros/services/chart.py` | `ChartRefresher`, `CHART_PATH` |
| `src/doctor_ros/data/doctor-ros-mark.svg` | the packaged logo (a copy of `assets/doctor-ros-mark.svg`) |
| `src/doctor_ros/resources.py` | new `read_logo_svg()` using `bundled_resource()` |

Changes to existing files, each small:

| File | Change |
| --- | --- |
| `domain/paths.py` | add `CHART_PATH`, `_EXACT["chart"]`, one `is_allowed` branch |
| `services/staging.py` | new `chart_refresher` keyword and one isolated block in `commit()` |
| `services/wiring.py` | pass `ChartRefresher(filesystem)` to `StageCommitter` |
| `services/report.py` | extract the body of `ReportRefresher._text` into a module function `read_artifact_text(filesystem, path)`. `_text` calls it. Behaviour is identical, so `report.html` bytes do not change. |
| `pyproject.toml` | one `force-include` line for the logo |
| `tests/test_packaging.py` | the expected `force-include` set gains the logo name |
| `skills/migrate-fleet/SKILL.md`, `README.md` | one sentence each |

`report/render.py` and `report/collect.py` are imported but not edited.

### Reused helpers

| Helper | Source | Used for |
| --- | --- | --- |
| `_e` | `report/render.py` | the single HTML escape (`html.escape(..., quote=True)`) |
| `_table`, `MAX_ROWS` (200) | `report/render.py` | sorted tables with a row cap and a "None." fallback |
| `_badge`, `STATE_TEXT` | `report/render.py` | state label text for `ok`, `not_run`, `unreadable` |
| `_json`, `_yaml`, `_mapping`, `_list`, `_text`, `_robots` | `report/collect.py` | parsing and tolerant field access |
| `INPUT_PATHS` constants (`STATE_PATH`, `ANALYSIS_PATH`, `CHANGES_PATH`, `BUILD_PATH`, `VERIFICATION_PATH`) | `report/collect.py` | artifact paths, so there is one definition of each |
| `STATUS_PATH` of `domain/fleet_profile.py` and of `domain/deploy.py` | those modules | the `fleet_config` and `deploy` outcome artifacts |
| `read_artifact_text` (extracted) with `_UNREADABLE` | `services/report.py` | missing returns `None`, undecodable or I/O error returns the `"\x00"` sentinel that never parses |
| `ReportOutcome` | `services/report.py` | the refresher result type, including `previous` bytes for restore |
| `bundled_resource`, `read_bundled_resource` | `resources.py` | reading the logo |
| `FileSystem` port, `write_bytes_atomic`, `remove` | `ports/filesystem.py` | all chart I/O |

New code that has a close counterpart elsewhere gets a parity test instead of an import. `chart/packages.py` assigns each file to its nearest `package.xml` with the same rule as `MigrationService._package_names`. `chart/overall.py` maps a verification verdict to a stage outcome with the same table as `_COMMIT_OUTCOME` in `services/verify.py`. Both functions are private in heavy modules, so importing them would couple the chart to the migration and verify services.

## Components and Interfaces

### `ChartRefresher` (`services/chart.py`)

```python
CHART_PATH = ArtifactPolicy.CHART_PATH
CHART_INPUT_PATHS = (STATE_PATH, ANALYSIS_PATH, CHANGES_PATH, BUILD_PATH, VERIFICATION_PATH,
                     FLEET_CONFIG_STATUS_PATH, DEPLOY_STATUS_PATH)
# FLEET_CONFIG_STATUS_PATH = "migration/fleet/fleet-config.json" (domain/fleet_profile.py STATUS_PATH)
# DEPLOY_STATUS_PATH       = "migration/deploy/deploy.json"       (domain/deploy.py STATUS_PATH)

class ChartRefresher:
    def __init__(self, filesystem: FileSystem, policy: ArtifactPolicy | None = None, *, renderer: Any = None): ...
    def refresh(self, stage: str, outcome: str) -> ReportOutcome: ...
    def restore(self, outcome: ReportOutcome) -> None: ...
```

`refresh()` follows `ReportRefresher.refresh()` step for step:

1. `policy.validate("chart", CHART_PATH)`.
2. Read the previous chart bytes (`None` when absent or unreadable).
3. Read the seven artifact texts with `read_artifact_text`. Call `manifest_paths(texts)` and read each `package.xml` the same way. Read the logo with `read_logo_svg()` and catch every exception into `None`.
4. Render with the injectable `renderer(texts, stage, outcome)`. The default renderer is `render_chart(collect_chart(texts, stage=stage, outcome=outcome, redactions=roots), logo)`.
5. If the new bytes equal the previous bytes, return `ReportOutcome(path, False, previous=previous)`. Otherwise `write_bytes_atomic`. A render or write error returns `ReportOutcome(path, False, "chart_refresh_failed", cause, previous)` after `restore()`.
6. `restore()` rewrites the previous bytes, or removes the file when there was none.

The injectable renderer exists only for failure-injection tests, as in `test_report_refresh.py`.

`roots` are the strings that must never appear in the output: `filesystem.root` in POSIX and native form, the `workspace_mount` value from `build.json`, and `Path.home()`.

### `StageCommitter` hook (`services/staging.py`)

New constructor keyword: `chart_refresher: Any = None`. In `commit()`, the early return becomes `if (self.report_refresher is None and self.chart_refresher is None) or stage not in REPORTED_STAGES`. The report block is unchanged. The chart block follows it:

```python
chart = None
chart_data = None
if self.chart_refresher is not None:
    try:
        chart = self.chart_refresher.refresh(stage, outcome)
        if chart.failed:
            chart_data = chart.to_dict()      # code "chart_refresh_failed"
            chart = None
    except Exception as exc:                  # the chart must never break a stage commit
        chart = None
        chart_data = {"path": CHART_PATH, "changed": False,
                      "code": "chart_refresh_failed", "cause": str(exc)}

paths = (tuple(artifacts)
         + ((REPORT_PATH,) if report is not None and report.changed else ())
         + ((CHART_PATH,) if chart is not None and chart.changed else ()))
result = self._commit(context, stage, outcome, paths, source_paths=source_paths)

if chart is not None:
    if chart.changed and not result.committed:
        self._restore_chart(chart)            # restore bytes, then unstage; every step in try/except
        chart_data = {**chart.to_dict(), "changed": False, "code": "chart_refresh_failed",
                      "cause": "the stage commit failed; the previous chart was restored"}
    else:
        chart_data = chart.to_dict()
```

The return value adds `"chart": chart_data` to `data` next to `"report"`. The chart block neither reads nor writes `migration/report.html`, never changes `outcome`, and adds no `Diagnostic`, so `StageCommitResult.outcome`, `committed`, `diagnostics` and the staged set (apart from the chart path) equal the run without a chart. The chart block runs after the branch check (`_ensure_migration_branch`) and after the report block so that both files land on the migration branch.

### `ArtifactPolicy` (`domain/paths.py`)

```python
CHART_PATH = "migration/patient-chart.html"
_EXACT["chart"] = frozenset({CHART_PATH})
# in is_allowed(), next to the REPORT_PATH branch:
if normalized == self.CHART_PATH:
    return not source_path and (stage == "chart" or stage in self.REPORTED_STAGES)
```

`REPORTED_STAGES` is reused: the chart travels in the commit of every stage that the report travels in. `"chart"` is not a member of `StageCommitter.STAGES`, so `commit(..., "chart", ...)` raises `ValueError`, as it does for `"report"`. The bounded stages (`verify`, `fleet_config`, `deploy`) validate pending dirty paths through the same `is_allowed`, so a pending chart file is accepted there too.

### Collector (`chart/collect.py`)

```python
def manifest_paths(texts: Mapping[str, str | None]) -> tuple[str, ...]: ...
def collect_chart(texts, *, stage=None, outcome=None, redactions=()) -> ChartInputs: ...
```

`manifest_paths` leniently reads `analysis.json` inventory and `changes.json` change rows and returns the sorted, deduplicated paths whose file name is `package.xml`. It never raises.

`collect_chart` builds each section in its own `try/except`. A raised error, a missing expected field or a wrong type makes that section `unreadable` and leaves the others alone (Requirement 7.2). All free text goes through `clean(text, redactions)` once, at collection time (see Determinism). Escaping happens only in the renderer.

Validators for the "expected field" rule:

| Artifact | Required for `ok` |
| --- | --- |
| `migration-state.yaml` | a mapping; each header value is its own field, so one bad field does not hide the others (Requirement 3.5) |
| `analysis.json` | mapping with `inventory` list and `fleet_interface` mapping |
| `changes.json` | mapping with `outcome` string, `changes` list, `todos` list, `applications` list. A missing file gives `not_diagnosed` conditions, an unreadable one gives `unreadable` conditions. |
| `logs/build.json` | mapping with `outcome` string |
| `fleet/fleet-config.json` | mapping with `outcome` string |
| `deploy/deploy.json` | mapping with `outcome` string |
| `verification.json` | mapping with `overall` string and `robots` mapping or list; each robot needs `robot_id` and an `overall` in `PASS, PARTIAL, FAIL, UNRESOLVED` |

A single robot row with a bad shape becomes an `unreadable` row; the other rows stay.

### Renderer (`chart/render.py`)

`render_chart(inputs: ChartInputs, logo_svg: str | None) -> str` returns one HTML document with LF line endings and a final newline. Section order: header, overall condition and stage outcomes, diagnoses (one per package), build, tests. Navigation uses in-page `#` anchors with index-based ids (`pkg-1`, `pkg-2`) so that no artifact value is ever used inside an attribute.

## Data Models

All models are frozen dataclasses in `chart/model.py`. State values form a closed vocabulary:

```python
SectionState = Literal["ok", "not_run", "unreadable"]
BuildState   = Literal["passed", "failed", "not_run", "unreadable"]
Verdict      = Literal["PASS", "PARTIAL", "FAIL", "UNRESOLVED", "not_run", "unreadable"]
Healthiness  = Literal["healthy", "critical", "in_progress"]
ConditionState = Literal["found", "not_found", "not_diagnosed", "unreadable"]
```

### Header (Requirement 3)

```python
@dataclass(frozen=True)
class HeaderField:  state: SectionState; value: str = ""
@dataclass(frozen=True)
class StageRow:     stage: str; state: SectionState; outcome: str      # outcome in success|failure|incomplete|""
@dataclass(frozen=True)
class OverallCondition: label: Healthiness; rows: tuple[StageRow, ...]
@dataclass(frozen=True)
class Header:
    fleet_folder: HeaderField      # SetupState.fleet_prefix, or "(repository root)" when empty
    migration_branch: HeaderField
    source_branch: HeaderField
    baseline_commit: HeaderField   # shown verbatim, never abbreviated
    current_stage: str | None; current_outcome: str | None   # the arguments of refresh()
    overall: OverallCondition
```

Source of each field: `migration/migration-state.yaml` parsed with `_yaml` (`source_branch`, `migration_branch`, `baseline_commit`, optional `fleet_prefix`; the file is written by `SetupState.to_yaml`). The absolute repository path is not recorded and is never shown.

### Packages (Requirement 4)

```python
@dataclass(frozen=True)
class ConditionRow:
    key: str                          # "rospy", "roscpp", "catkin", "launch", "interfaces"
    label: str                        # "rospy -> rclpy", ...
    state: Literal["found", "not_found", "not_diagnosed", "unreadable"]
    evidence: Literal["records", "manifest", "both", "none"]   # records: applications/todos in changes.json; manifest: package.xml or CMakeLists.txt (catkin only)
    changed_files: tuple[str, ...]    # sorted
    rule_counts: tuple[tuple[str, int], ...]   # sorted by rule_id; count of status == "changed" rows
    total: int                        # sum of rule_counts

@dataclass(frozen=True)
class TodoRow:  path: str; line: int | None; rule_id: str; text: str

@dataclass(frozen=True)
class PackageBuild:
    state: BuildState
    scope: Literal["package", "overall"]
    error_text: str                   # "" unless state == "failed"

@dataclass(frozen=True)
class PackageChart:
    name: str
    manifest_path: str                # "" when the package is known only by a changed file
    robots: tuple[str, ...]           # sorted
    conditions: tuple[ConditionRow, ...]    # fixed order: rospy, roscpp, catkin, launch, then interfaces when found
    other_rules: tuple[tuple[str, int], ...]   # changed rows whose rule_id maps to no condition, so totals reconcile
    todos: tuple[TodoRow, ...]        # sorted by (path, line or 0, rule_id, text)
    build: PackageBuild
    unit_tests: Literal["not_run"] = "not_run"
```

`ChartInputs` also carries `changes_state: SectionState` (so the renderer can say "change details: not run / unreadable" for every package, Requirement 4.5) and `packages_state: SectionState`.

### Build (Requirement 5)

```python
@dataclass(frozen=True)
class BuildSection:
    state: SectionState
    mode: Literal["per_package", "overall", "none"]
    overall: BuildState               # derived from build.json "outcome"
    overall_error: str                # bounded stderr tail or diagnostics cause
```

### Tests (Requirement 6)

```python
@dataclass(frozen=True)
class RobotRow:
    robot_id: str
    verdict: Verdict
    packages: tuple[str, ...] | None  # None renders "not known"
```

`ChartInputs` also carries `verification_state: SectionState`, used when the whole file is missing or unreadable (every robot row then shows `not run` or `unreadable`).

## How each requirement is met

### Overall condition (Requirement 3)

Six stage rows are derived from the artifacts the chart reads:

| Stage | Artifact | Stage outcome |
| --- | --- | --- |
| analyze | `analysis.json` | its `outcome` |
| migrate | `changes.json` | its `outcome` |
| build | `logs/build.json` | its `outcome` |
| verify | `verification.json` | `overall` mapped `FAIL` to `failure`, `UNRESOLVED` to `incomplete`, `PARTIAL` and `PASS` to `success` (the `_COMMIT_OUTCOME` table in `services/verify.py`) |
| fleet_config | `migration/fleet/fleet-config.json` (written by `FleetConfigService`, `render_status` in `fleet/render.py`) | its `outcome` |
| deploy | `migration/deploy/deploy.json` (written by `DeployService`, `render_deploy_json` in `deploy/render.py`) | its `outcome` |

`derive_overall(rows)` is a pure function:

1. Any row that ran (state `ok`) with outcome `failure` gives `critical`.
2. Otherwise, if analyze, migrate, build and verify are all `ok` with outcome `success` and no row failed, `healthy`. The fleet_config and deploy rows do not need to have run.
3. Otherwise `in_progress` (an `incomplete` outcome, a stage not run, or an unreadable artifact row, which counts as in progress).

The renderer always prints the label next to the six rows, so the reader sees what it was derived from (3.6).

### Packages and conditions (Requirement 4)

**Package set.** Package roots come from `package.xml` paths found in `analysis.json` inventory and `changes.json` change rows (`manifest_paths`). The refresher reads each manifest. The package name is the `<name>` child of the root element, falling back to the manifest's directory name when the file cannot be read or has no name, the same fallback as `MigrationService._package_names`. Each repository path is assigned to the package whose root is its deepest ancestor directory. Paths outside every package root belong to no package and appear in no diagnosis.

**Conditions.** The chart does not guess conditions from file kinds. A condition is `found` for a package only when `changes.json` has an `applications` record (path in `source_location.path`) or a `todos` record (`source_path`) in that package whose `rule_id` belongs to the condition's rule family. `catkin -> ament` is also `found` when the package has a `package.xml` or `CMakeLists.txt` (the manifest is known from `manifest_paths`; `CMakeLists.txt` is looked up in the `analysis.json` inventory under the package root).

| Condition (label) | Rule family (`changes.json` `rule_id`) | Other evidence |
| --- | --- | --- |
| `rospy -> rclpy` | `python.*` | none |
| `roscpp -> rclcpp` | `cpp.*` | none |
| `catkin -> ament` | `metadata.*` | `package.xml` or `CMakeLists.txt` in the package |
| `XML launch (ROS 1) -> ROS 2 launch (XML)` | `launch.ros2_xml` | none |
| `msg/srv` (shown only when found) | `interfaces.rosidl` | none |

The first four rows always appear. No parameter rule family exists in `rules/`, so no `parameters` row can be `found` and none is shown; it would be added together with such a rule. Rule IDs are the ones defined in `rules/python_rules.py` (`PYTHON_RULE_IDS`), `rules/cpp_rules.py` (`CPP_RULE_IDS`), `rules/metadata_rules.py` and `rules/launch_rules.py`.

**Condition state by `changes.json` state.** For every condition of every package: `changes.json` missing gives `not_diagnosed` (label `not diagnosed yet`), including `catkin -> ament` even when a manifest exists; `changes.json` unreadable gives `unreadable`; a readable file gives `found` or `not_found` by the rule above. Package diagnosis sections still appear, because packages come from `manifest_paths`. The `evidence` field says why a row is found: `records`, `manifest` (catkin only) or `both`; it is `none` for every other state.

**Changes per condition.** From `changes.json` `changes` rows with `status == "changed"` whose `source_path` belongs to the package and whose `rule_id` maps to the condition: the distinct `source_path` values (changed files), a count per `rule_id`, and the total. Rows with `todo` or `unchanged` status are not counted as changes. Rows whose rule maps to no condition (for example `migration.parser.unsupported`) go to `other_rules` so the package totals reconcile with `changes.json`.

**TODO markers.** Shown as open from the last migrate run: the `changes.json` `todos` records (`rule_id`, `source_path`, `reason`, `robot_id`) assigned to the package by `source_path`. The line number comes from a matching entry in `applications` (`source_location.line`, which Python rules fill) or, for C++, from the `line N:` prefix that `_todo()` in `rules/cpp_rules.py` puts in `reason`. When neither exists, the line is shown as `-`. The count is shown per package and is `0` when there are none (4.4).

**Shared packages.** The package list is a set keyed by package name, so a package appears once. `robots` lists every robot that runs it (4.6).

### Robot to package source (Requirement 6.2, 6.3, 4.6)

`analysis.json` `fleet_interface.robots[].source_locations[].path` lists files per robot (`RobotInterface.source_locations`). Each path is assigned to a package with the rule above. A robot's packages are the union. A robot with no source location that maps to a package gets `packages = None` and the renderer prints `not known`. When `analysis.json` is missing or unreadable, every robot shows `not known`. Robot IDs for the test table are the union of `analysis.json` robots and `verification.json` robots, sorted. A robot absent from `verification.json` shows `not run`.

For compose fleets, `AnalysisService._apply_compose_robots` gives every robot the same list of source files, so every robot lists every package. That is the best data the artifacts hold (Open Questions).

### Build per package or overall (Requirement 5)

`chart/buildlog.py` reads `build.json` `colcon.stdout` and `colcon.stderr` (written by `BuildService._process_data`). `payload["colcon"]` holds the latest run. The parser looks for colcon's per-package status lines:

```
Finished <<< pkg [1.2s]
Failed   <<< pkg [0.5s, exited with code 2]
Aborted  <<< pkg [..]
```

| Condition | Mode | Result |
| --- | --- | --- |
| at least one status line | `per_package` | `Finished` is `passed`, `Failed` is `failed`, any other package, including `Aborted`, is `not run` |
| no status line | `overall` | `outcome == "success"` is `passed`, `"failure"` is `failed`, anything else (`incomplete` after a rosdep failure, where colcon did not run) is `not run` |
| `build.json` missing | `none` | every package `not run` |
| `build.json` unreadable | `none` | every package `unreadable` |

The Build section prints one sentence naming the mode: "Results are per package" or "The result is overall and not per package" (5.3, 5.4). In `overall` mode each package shows the overall result labelled `(overall)`.

Failure text: for a `failed` package, the block between `--- stderr: <pkg>` and the closing `---` when present, otherwise the last 20 lines of `colcon.stderr`, otherwise the `cause` of the first diagnostic in `build.json`. Text is cleaned (see Determinism), cut to `MAX_ERROR_LINES = 40` lines and `MAX_TEXT = 2000` characters, and escaped (5.5).

### Unit tests always `not run` (Requirement 6.4, 6.6)

Every `PackageChart` has `unit_tests = "not_run"` as a class constant default. The collector has no code path that sets another value, and no new field is read from or written to any build artifact. The build stage code is not modified (6.6).

### Header values (Requirement 3.1, 3.2, 3.5)

Each header field has its own state. A missing file gives `not run` for all four fields. A readable file with a missing key gives `unreadable` for that field only. `baseline_commit` is written as recorded, so a 40-character hash is shown in full.

## The packaged logo

- **Location.** `src/doctor_ros/data/doctor-ros-mark.svg`, a byte copy of `assets/doctor-ros-mark.svg`. `assets/` stays for the README. A package data file is used rather than a constant so the SVG is a single reviewable file, and a test compares the two files byte for byte.
- **Reading.** `resources.py` gains `read_logo_svg()` returning `read_bundled_resource("doctor-ros-mark.svg")`. That function already uses `importlib.resources.files("doctor_ros")` and rejects names with path separators, so no path from `assets/` or the working directory is involved.
- **Use.** The renderer places the SVG text unchanged inside `<span class="logo">…</span>` after CRLF to LF normalization and trailing whitespace trimming.
- **Fallback.** `ChartRefresher` catches every exception from `read_logo_svg()` and passes `None`. The renderer also rejects text that does not start with `<svg` or contains `<script`, and treats it as missing. A missing logo renders `<span class="logo-text">Doctor ROS</span>` (2.6).
- **Packaging.** `pyproject.toml` gets one line in `[tool.hatch.build.targets.wheel.force-include]`:
  `"src/doctor_ros/data/doctor-ros-mark.svg" = "doctor_ros/data/doctor-ros-mark.svg"`. `packages = ["src/doctor_ros"]` already includes files below the package directory, but the existing convention lists data files explicitly and `test_packaging.py` pins that list, so the expected set in that test gains `doctor-ros-mark.svg`.
- **No version bump.** `__about__.py`, `plugin.json`, `mcp.json`, the three `skills/*/SKILL.md` front matters and the pin in `README.md` stay `0.1.1`. The existing assertions in `test_packaging.py` and `test_example_fleet_preservation.py` keep checking this.

## HTML and CSS approach

- One `<style>` element, no `<script>`, no `<link>`, no `@import`, no `url()`, no web font. `font-family: system-ui, sans-serif`. The only `href` values are `#pkg-n` anchors.
- The inline SVG contains the string `http://www.w3.org/2000/svg` in its `xmlns` attribute. That is a namespace name and is never fetched. The external-reference test therefore checks `src` and `href` attributes, `url(` and `@import`, not the substring `http`.
- Every state is shown as a text label. Colour is an addition (Requirement 2.4). Badges are coloured text on the surface, not filled boxes, so one contrast pair describes each state.
- Page background `#123524`, accent `#4CC38A` and text `#EDF2EF` are the colours of the mark (2.1). Tables and header cards use a panel colour `#1B4A33`, a slightly lighter green.

### Palette and contrast ratios

Ratios are WCAG 2.1 contrast ratios computed from the hex values below. The requirement is at least 4.5:1.

| Use | Colour | on page `#123524` | on panel `#1B4A33` |
| --- | --- | --- | --- |
| body text | `#EDF2EF` | 11.89 | 8.94 |
| secondary text, table headers | `#B9CCC1` | 7.99 | 6.01 |
| headings, accent | `#4CC38A` | 6.08 | 4.57 |
| in-page links | `#8FE3B8` | 8.87 | 6.68 |
| passed, PASS, healthy, found | `#4CC38A` | 6.08 | 4.57 |
| failed, FAIL, critical | `#FF9C94` | 6.69 | 5.03 |
| not run, not found, not diagnosed yet | `#C4CEC8` | 8.34 | 6.27 |
| unreadable, PARTIAL, in progress | `#FFD27A` | 9.45 | 7.11 |
| UNRESOLVED | `#C9B8FF` | 7.55 | 5.68 |

The lowest ratio is 4.57 for the accent on the panel. The test recomputes every pair from `PALETTE` rather than trusting this table, so a later colour change that drops below 4.5 fails.

### State labels

| State | Label shown | CSS class |
| --- | --- | --- |
| passed | `passed` | `s-ok` |
| failed | `failed` | `s-bad` |
| not run | `not run` | `s-idle` |
| unreadable | `unreadable` | `s-warn` |
| PASS, PARTIAL, FAIL, UNRESOLVED | the verdict word | `s-ok`, `s-warn`, `s-bad`, `s-unres` |
| healthy, critical, in progress | `healthy`, `critical`, `in progress` | `s-ok`, `s-bad`, `s-warn` |
| found, not found | `found`, `not found` | `s-ok`, `s-idle` |
| not_diagnosed (conditions only) | `not diagnosed yet` | `s-undiag` |

`unreadable`, `PARTIAL` and `in progress` share a colour; their labels differ. `s-undiag` reuses the `not run` colour `#C4CEC8` (8.34 on the page, 6.27 on the panel, both above 4.5), so no new colour enters `PALETTE`; the label alone tells `not diagnosed yet` from `not run` and `not found`.

## Escaping strategy

1. **One choke point.** Every value placed in the document goes through `_e()` from `report/render.py`, which calls `html.escape(value, quote=True)`. The renderer has no other string-building path for artifact values, and the logo is the only text inserted unescaped (packaged and checked for `<svg`).
2. **No artifact value in structural positions.** Ids and classes are generated from indexes and the closed state vocabulary. No value is used in an attribute name, URL, style or script position.
3. **Cleaning before escaping.** `clean(text, redactions)` normalizes `\r\n` and `\r` to `\n`, replaces control characters other than `\n` and `\t` (including `\x00`) with U+FFFD, replaces each redaction root with `<repo>`, and truncates. Escaping then runs on the cleaned text.
4. **Bounded output.** Tables use the report's `MAX_ROWS` cap, with a "N more rows are not shown" line.

## Determinism

| Source of variation | Handling |
| --- | --- |
| order | packages by name, robots by id, rule IDs, files, TODOs, conditions in fixed order, all with plain `sorted()` on `str` (code-point order, no locale) |
| JSON key order and list order in artifacts | the collector never relies on input order; every sequence is sorted and deduplicated before rendering |
| time | no call to `datetime`, `time` or `date`; the only dates in the output would come from artifact values, and the chart reads none |
| paths | repository-relative paths only; `clean()` replaces the repository root, `workspace_mount`, and the home directory with `<repo>` |
| newlines | `clean()` normalizes to `\n`; the document is joined with `\n`, ends with one `\n`, and is written as UTF-8 bytes through `write_bytes_atomic`, so Windows does not translate line endings |
| unchanged chart | `ChartRefresher.refresh()` compares bytes and reports `changed=False`, so the committer stages nothing for it (Requirement 7.6) |

## Error Handling

| Condition | Result | Requirement |
| --- | --- | --- |
| artifact file missing | section `not_run`, text "Not run yet: `<path>` does not exist." | 7.1 |
| artifact present but not valid JSON or YAML | section `unreadable`, other sections unaffected | 7.2 |
| artifact valid but expected field missing or wrong type | section `unreadable` | 7.2 |
| one robot row malformed | that row `unreadable`, other rows shown | 7.2 |
| `package.xml` unreadable | package name falls back to the directory name | 4.1 |
| `changes.json` missing or unreadable | package change details `not run` or `unreadable`; every condition of every package `not diagnosed yet` (missing) or `unreadable` (unreadable), never inferred from file kinds | 4.5 |
| `build.json` missing or unreadable | every package build `not run` or `unreadable` | 5.6 |
| `verification.json` missing or unreadable | every robot verdict `not run` or `unreadable` | 6.5 |
| no `package.xml` known | diagnosis area shows "No packages are known yet." | 4.1 |
| logo missing, unreadable, or not an SVG | `Doctor ROS` text | 2.6 |
| render raises | `ReportOutcome` code `chart_refresh_failed`, previous chart restored | 1.4 |
| write fails | same, previous chart restored | 1.4 |
| `ChartRefresher.refresh()` itself raises | caught in `StageCommitter.commit()`, recorded in `data["chart"]` | 1.4 |
| stage commit fails after the chart was written | chart bytes restored, index entry unstaged, error recorded; the commit failure is reported as before | 1.4 |
| restore or unstage raises | swallowed inside the chart block; the cause is added to `data["chart"]` | 1.4 |

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Prework reflection: determinism (1.6), ordering (4.1, 6.1, 7.4) and unchanged-chart (7.6) were merged into one permutation property. The two derivation criteria for the Overall condition (3.3, 3.4) and its display (3.6) were merged. Section isolation (4.5, 5.6, 6.5, 7.1, 7.2) became one property. Criteria that are single examples (policy table, wiring, palette, logo, documentation) are covered in the Testing Strategy, not as properties.

### Property 1: The report is independent of the chart

For any set of stage artifacts, stage and outcome, the bytes of `migration/report.html` written by a `StageCommitter` with a chart refresher equal the bytes written by one without it.

**Validates: Requirements 1.3**

### Property 2: A chart failure never changes the stage result

For any stage in `analyze, migrate, build, verify, fleet_config, deploy`, any outcome, and any chart failure (render error, write error, commit failure after the chart was written), the `outcome`, `committed`, `diagnostics`, and staged files other than the chart path are equal to those of a run without a chart refresher, the previous chart bytes are restored, and `data["chart"]["code"]` is `chart_refresh_failed`.

**Validates: Requirements 1.4**

### Property 3: Output is deterministic and independent of input order

For any set of stage artifacts, rendering twice gives identical bytes, and rendering any permutation of the lists and of the JSON object key order gives the same bytes. The output has no `\r`.

**Validates: Requirements 1.6, 4.1, 6.1, 7.4, 7.6**

### Property 4: The document is self-contained and escapes hostile values

For any artifact string values containing markup, quotes, ampersands, control characters or URLs, the output has no `<script>` element, no `src` or `href` attribute that is not a `#` anchor, no `url(` and no `@import`, and parsing it with `html.parser` yields only tags and attributes from the renderer's fixed set.

**Validates: Requirements 2.3, 7.3**

### Property 5: Every state has a text label

For any value of every state in the closed vocabulary (section states, build states, verdicts, overall condition, found, not found and not diagnosed yet), the rendered state element contains its label text.

**Validates: Requirements 2.4**

### Property 6: No timestamp and no host path

For any artifact set where the repository root, `workspace_mount` or home directory strings are embedded in build output, TODO text or branch names, the output contains none of those strings, and the chart module reads no clock.

**Validates: Requirements 7.5**

### Property 7: The Overall condition is derived from the stage rows

For any six stage rows (analyze, migrate, build, verify, fleet_config, deploy) whose states are in `ok, not_run, unreadable` and whose outcomes are in `success, failure, incomplete`: the label is `critical` when any `ok` row has outcome `failure`; otherwise `healthy` when analyze, migrate, build and verify are `ok` with `success`; otherwise `in_progress` (an unreadable row counts as in progress). The output shows the label together with the six stage rows.

**Validates: Requirements 3.3, 3.4, 3.6**

### Property 8: The header shows recorded values verbatim and independently

For any `migration-state.yaml` content, each header field shows its recorded value, a 40-character hexadecimal `baseline_commit` appears in full, and removing or corrupting one field changes only that field to `not run` or `unreadable`.

**Validates: Requirements 3.1, 3.2, 3.5**

### Property 9: Packages are unique, sorted, and listed with their robots

For any set of manifests, robot source locations and file paths, the chart has exactly one diagnosis per distinct package name, in ascending name order. Each package lists exactly the robots whose source locations map into it, and a robot with no mappable location shows `not known`.

**Validates: Requirements 4.1, 4.6, 6.2, 6.3**

### Property 10: Condition state follows `changes.json` records and counts reconcile

For any inventory and any `changes.json` state: when `changes.json` is missing, every condition of every package is `not_diagnosed` and rendered as `not diagnosed yet`; when it is unreadable, every condition of every package is `unreadable`, with no inference from file kinds in either case. When it is readable, a condition is `found` if and only if the package has an `applications` or `todos` record from the condition's rule family (or, for `catkin -> ament`, a `package.xml` or `CMakeLists.txt`), and otherwise `not_found`. The launch condition is labelled `XML launch (ROS 1) -> ROS 2 launch (XML)` in every state. For each package the per-rule counts of a condition sum to its total, and the sum of all condition totals and `other_rules` equals the number of `changed` rows assigned to that package.

**Validates: Requirements 4.2, 4.3**

### Property 11: Every TODO marker of a package is listed

For any `todos` rows, each package lists exactly its rows with path, rule ID and text, a line number exactly when one is known, and the shown count equals the number of rows (zero when there are none).

**Validates: Requirements 4.4**

### Property 12: Build results match the colcon status lines

For any generated colcon output with `Finished` and `Failed` lines for a subset of packages, those packages are `passed` and `failed`, every other package is `not run`, and the Build section states that results are per package. For any output with no status line, the Build section states that the result is overall and every package carries the overall result.

**Validates: Requirements 5.1, 5.2, 5.3, 5.4**

### Property 13: Verdict rows are complete and unit tests are not run

For any set of robots and verdicts, the test section has one row per robot sorted by `robot_id` with that robot's verdict, and for any set of packages every package shows unit tests as `not run`.

**Validates: Requirements 6.1, 6.4**

### Property 14: A broken artifact affects only its own sections

For any one artifact replaced by a missing file or by arbitrary text, the sections that do not depend on it are byte-identical to the same sections rendered from the intact artifacts, and the dependent sections show `not run` or `unreadable` respectively (package conditions show `not diagnosed yet` or `unreadable`).

**Validates: Requirements 4.5, 5.6, 6.5, 7.1, 7.2**

## Testing Strategy

The chart's collect, derive and render layers are pure functions of text, so property-based testing applies to them. The commit hook, policy, wiring, packaging and documentation checks are example-based.

**Library and configuration.** `hypothesis` (already in the `dev` dependency group). Each property is one test with `@settings(max_examples=100, deadline=None)` or higher, and a docstring tag in the existing style: `Feature: 10-patient-chart, Property N: <text>`. Tests follow the existing layout: flat files under `tests/`, `fakes.verify.FakeGit`, `FileSystemAdapter(tmp_path)`, and `from hypothesis import given, settings, strategies as st` (see `tests/test_report_render.py` and `tests/test_report_refresh.py`).

### Test files

| File | Content |
| --- | --- |
| `tests/test_chart_collect.py` | Properties 7, 8, 9, 10, 11, 12, 13, 14 over generated artifact texts; manifest assignment parity with `MigrationService._package_names`; verdict mapping parity with `services.verify._COMMIT_OUTCOME` |
| `tests/test_chart_render.py` | Properties 3, 4, 5, 6; contrast test; logo fallback; fleet of one versus many through one code path |
| `tests/test_chart_refresh.py` | the hook: Properties 1 and 2; policy table; unchanged chart makes no extra commit; wiring |
| `tests/test_chart_e2e.py` | end-to-end on a `my_hospital_fleet`-shaped fixture |
| `tests/test_packaging.py` (edited) | expected `force-include` gains the logo; logo byte-identical; `importlib.resources` finds the logo from the installed package; wheel contains the logo (skipped when no wheel can be built or found) |

### Unit and integration tests

- **Commit hook** (mirrors `test_report_refresh.py`, parametrized over the six stages and `success, failure, incomplete`): the chart path is staged in the same commit, beside the report path (1.1); `ArtifactPolicy.is_allowed(stage, CHART_PATH)` is true for every reported stage and false with `source_path=True` and for other paths, and `commit(..., "chart", ...)` raises `ValueError` (1.2); a second commit on unchanged artifacts makes no extra commit (7.6); `create_service_bundle` gives one shared committer with a `ChartRefresher` (wiring).
- **Failure injection** for Property 2: a renderer that raises, a filesystem wrapper whose `write_bytes_atomic` raises for `patient-chart.html` (like `_BrokenWrites`), and a `FakeGit(fail="commit")` with the index-tracking subclass used in `test_report_refresh.py`. The baseline run is the same committer without a chart refresher.
- **Fleet of one**: render one robot and three robots; assert the same function is used and the document structure differs only in rows (1.5).
- **Contrast** (2.5): recompute the WCAG ratio for each foreground in `PALETTE` against the page and panel colours and assert at least 4.5. Also assert that `#123524`, `#4CC38A`, `#EDF2EF` appear in `STYLE` (2.1).
- **Logo**: the packaged file is byte-identical to `assets/doctor-ros-mark.svg` (8.6); with the working directory changed to an empty folder and `assets/` absent from the temporary repository, the chart contains the logo markup (2.2); a patched `read_logo_svg` that raises gives `Doctor ROS` text and no `<svg` (2.6).
- **Logo found by `importlib.resources`** (8.6): a test calls `importlib.resources.files("doctor_ros")` and `read_logo_svg()` from the installed package, and asserts that `read_logo_svg()` returns the bytes of `assets/doctor-ros-mark.svg`. It runs in a subprocess with the working directory set to an empty folder, so neither `assets/` nor the checkout is used.
- **Wheel contents** (8.6): the test builds a wheel into `tmp_path` with `hatchling.build.build_wheel` when `hatchling` is importable, and otherwise uses an existing `dist/*.whl` as `test_packaging.py` does today. It is skipped (`pytest.skip`) when no wheel can be built or found. When it runs, it asserts `doctor_ros/data/doctor-ros-mark.svg` is in the archive, extracts the wheel to a temporary directory, and runs `python -c` with that directory on `PYTHONPATH` and a different working directory to read the logo through `read_logo_svg()`. That proves the data file is found without the checkout.
- **Launch label**: assertions in the collector, render and e2e tests use `XML launch (ROS 1) -> ROS 2 launch (XML)` literally.
- **Chart error reporting** (1.4): the failure-injection tests assert `data["chart"]["code"] == "chart_refresh_failed"` and the cause text.
- **Documentation** (8.1, 8.2): assert the phrases in `skills/migrate-fleet/SKILL.md` and `README.md`, as `test_power_package.py` and `test_packaging.py` do for other files.
- **Version** (8.3): the existing version assertions are unchanged and must still pass.
- **Colcon golden sample**: a stored sample of real `colcon build` output with one failing package, used for 5.5 and for the parser, because the design relies on the status-line format (see Open Questions).
- **Criteria traceability** (8.4): `tests/test_chart_*.py` docstrings name the requirement numbers they cover, and the table below maps each requirement to its tests.

| Requirement | Tests |
| --- | --- |
| 1 | hook tests, Properties 1, 2, 3, fleet-of-one test |
| 2 | palette and contrast tests, logo tests, Properties 4, 5 |
| 3 | Properties 7, 8; header missing-field example |
| 4 | Properties 9, 10, 11, 14; `changes.json` missing example |
| 5 | Property 12, 14; golden colcon sample; `build.json` missing and unreadable examples |
| 6 | Properties 9, 13, 14; unit-tests-not-run example; build stage tests unchanged (6.6) |
| 7 | Properties 3, 4, 6, 14; unchanged-chart commit test |
| 8 | documentation, version, packaging and wheel tests; e2e test |

### End-to-end test

`tests/test_chart_e2e.py` builds a temporary Git repository shaped like `examples/my_hospital_fleet` without depending on the `examples/` submodule. It reuses `HOSPITAL_COMPOSE`, `HOSPITAL_LAUNCH`, `MISSION_SCRIPT` and `MONITOR_SCRIPT` from `tests/test_compose_robots.py`, and adds two packages with `package.xml` and `CMakeLists.txt` so the diagnosis is not trivial: `src/my_hospital_fleet/` (Python scripts and `robot.launch`) and a second package with a C++ node, a `.msg`, and a parameter file. It then runs real `analyze` and `migrate` through `create_service_bundle` on `GitRepositoryAdapter`, with the fake Jazzy runtime pattern from `test_fixture_migration_e2e.py` for `build` when needed, and checks:

- the Conditions found per package, the changed files, the Rule IDs, the per-rule and total counts, and the open TODO markers match `migration/changes.json`;
- `migration/patient-chart.html` is in the stage commit next to `migration/report.html`;
- no `<script>`, no external reference (checked on attributes, as described above);
- two runs of `analyze` and `migrate` on two copies of the fixture produce byte-identical charts;
- `report.html` equals the report produced by a run with no chart refresher.

### Risks to handle during implementation

- Tests that enumerate every file committed through `create_service_bundle`, `main()` or `MCPServer` will see `migration/patient-chart.html`. Search for assertions on `migration/report.html` and add the chart path where they list committed files.
- `tests/test_packaging.py::test_project_metadata_has_authoritative_version_and_exact_entry_points` compares the full `force-include` mapping, so its expected tuple must change together with `pyproject.toml`.

## Open Questions

These points are still unresolved. The design shows the choice made so far and what would change.

1. **`build.json` has no per-package data.** `BuildService` writes `outcome`, `automatic_fix_attempts`, `diagnostics`, `layout.package_name` (single-package layouts) and the raw `colcon` and `rosdep` process results. There is no per-package result field. The design parses colcon's `Finished <<<` and `Failed <<<` status lines from `colcon.stdout` and `colcon.stderr`. The repository has no real colcon sample (the fake runtime in `tests/test_fixture_migration_e2e.py` prints `colcon ok`), so today's tests always exercise the overall fallback of Requirement 5.3. The line format should be confirmed against a real log. `build.json` holds only the latest colcon run in `colcon` (earlier runs are in `build_runs`).
2. **Aborted state.** `Aborted <<<` has no matching state in the requirement vocabulary, so the design shows that package as `not run`.
3. **Compose fleets: robots' packages.** `RobotInterface` stores `source_locations` (file paths), not packages. For compose fleets `_apply_compose_robots` gives every robot the compose file plus all source, launch and fleet-configuration files, so every robot lists every package. Requirement 6.2 ("the packages a robot runs") is met only approximately. Requirement 6.3 (`not known`) applies when a robot has no source location or `analysis.json` is not usable.
4. **Header: repository or fleet folder.** `migration-state.yaml` stores `fleet_prefix` only for subfolder fleets. The design shows that value, or `(repository root)` when it is empty, because an absolute path is forbidden by Requirement 7.5 and no repository name is recorded. Fixtures in the tests use short values for `baseline_commit`; the chart shows whatever is recorded and does not check the length.
5. **Requirement 2.3 and the logo (`xmlns` substring).** The SVG contains `xmlns="http://www.w3.org/2000/svg"`. The design treats it as allowed because Requirement 2.3 names `src`, `href`, `url()` and `@import`. A stricter check for any `http` substring would fail on the required logo.

## Resolved decisions

- **Overall condition.** Six stage rows (analyze, migrate, build, verify, fleet_config, deploy). The fleet_config and deploy outcomes are read from `migration/fleet/fleet-config.json` and `migration/deploy/deploy.json`, which both carry an `outcome` field. `healthy` needs analyze, migrate, build and verify to be `success` with nothing failed, and an unreadable row counts as `in progress`.
- **Conditions.** Found only from `changes.json` application and TODO records (plus `package.xml` or `CMakeLists.txt` for `catkin -> ament`). `not diagnosed yet` when `changes.json` is missing, `unreadable` when it is unreadable. If analyze should record ROS 1 usage per package, that would be a change to Spec 1 and is not needed.
- **TODO markers.** Accepted: "open" means listed in the `todos` records of the last migrate run. A marker resolved by Kiro stays listed until `migrate` runs again, and the chart does not scan source. The line number exists only for Python rules (`applications[].source_location.line`) and, as a `line N:` prefix of the reason, for C++ rules; otherwise it is shown as `-`.
- **Launch label.** `XML launch (ROS 1) -> ROS 2 launch (XML)` everywhere. The launch rule `launch.ros2_xml` is not changed.
- **Error reporting.** The chart error is recorded in `data["chart"]` with code `chart_refresh_failed`, as Requirement 1.4 says. No `Diagnostic` is added, so the diagnostics list and exit status do not change.
- **Wheel and logo tests.** An `importlib.resources` test and a wheel-contents test are in the Testing Strategy; the wheel test is skipped when no wheel can be built or found.