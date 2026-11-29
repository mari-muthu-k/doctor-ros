# Requirements Document

## Introduction

This document defines Spec 10: the patient chart, an extension of Report (F11). The Power writes `migration/patient-chart.html`, a second self-contained HTML report that presents the migration as a medical chart: a patient header, a diagnosis per ROS package, build results, and test verdicts. The chart is written next to `migration/report.html` and regenerated with every stage commit. `migration/report.html` stays unchanged.

The chart serves the fleet migration. It reads the same fleet-wide artifacts as the report and shows every package and robot of the fleet. A single robot is a fleet of one and uses the same flow and the same chart; there is no separate single-robot path.

## Glossary

- **Chart_Writer**: The part of the Doctor ROS core that generates `migration/patient-chart.html`.
- **Patient_Chart**: The file `migration/patient-chart.html`.
- **Packaged_Logo**: The copy of `assets/doctor-ros-mark.svg` shipped inside the `doctor_ros` Python package as package data or a constant, so that it exists when the Power runs from the PyPI package in a fleet repository without `assets/`.
- **Report**: The existing file `migration/report.html` and its generator.
- **StageCommitter**: The migration-stage mechanism that commits each stage outcome on the migration branch.
- **Stage artifacts**: The files in `migration/` the chart reads: `changes.json`, `logs/build.json`, `verification.json` and the analysis and state files the Report already reads.
- **Condition**: A ROS 1 pattern found in a package. The required conditions are `rospy -> rclpy`, `roscpp -> rclcpp`, `catkin -> ament` (`CMakeLists.txt` and `package.xml`) and `XML launch (ROS 1) -> ROS 2 launch (XML)`. Message and service files (`msg/srv`) are a further condition shown when the package has them. A Condition is `found` for a package only when `changes.json` has an application or a TODO marker record from that rule family in that package, and `catkin -> ament` is also `found` when the package has `package.xml` or `CMakeLists.txt`. Before migrate has run, a Condition is shown as `not diagnosed yet`; when `changes.json` is unreadable, it is shown as `unreadable`.
- **Rule ID**: The identifier of a migration rule recorded in `changes.json`.
- **TODO marker**: A record in `changes.json` from the last migrate run of a change that needs a person or Kiro to resolve. The chart reads these records and does not scan source files.
- **Not run**: The state shown for a result that does not exist because its stage has not run or its artifact is missing.
- **Unreadable**: The state shown for an artifact that exists but cannot be parsed.
- **Overall condition**: One label for the migration as a whole, derived from the outcomes of the stages analyze, migrate, build, verify, fleet_config and deploy in the Stage artifacts. The labels are `healthy`, `in progress` and `critical`.
- **Verdict**: One of PASS, PARTIAL, FAIL, UNRESOLVED for a robot in `verification.json`, or `not run`.

## Requirements

### Requirement 1: Write the chart with every stage commit

**User Story:** As a migration operator, I want the patient chart regenerated with each stage commit, so that the chart always matches the committed state of the migration.

#### Acceptance Criteria

1. WHEN a stage commit is made, THE StageCommitter SHALL write `migration/patient-chart.html` in the same directory as `migration/report.html` and include the file in that stage commit.
2. THE StageCommitter SHALL allow `migration/patient-chart.html` for every stage under the artifact policy.
3. WHEN the Patient_Chart is generated, THE Chart_Writer SHALL leave the bytes of `migration/report.html` unchanged.
4. IF the Chart_Writer raises an error, THEN THE StageCommitter SHALL complete the stage commit with the same stage outcome, the same other committed files and the same exit status as without the chart, and SHALL record the chart error in the stage commit result data under the key `chart`.
5. WHEN a fleet contains one robot, THE Chart_Writer SHALL produce the Patient_Chart through the same code path as for a fleet of several robots.
6. WHEN the Chart_Writer is invoked twice on unchanged Stage artifacts, THE Chart_Writer SHALL produce byte-identical files.

### Requirement 2: Self-contained doom-green presentation

**User Story:** As a migration operator, I want a single offline file in the Doctor ROS look, so that I can open or send the chart anywhere without extra files.

#### Acceptance Criteria

1. THE Patient_Chart SHALL use background `#123524`, accent `#4CC38A` and text `#EDF2EF`, the colours of `assets/doctor-ros-mark.svg`.
2. THE Patient_Chart SHALL contain the content of the Packaged_Logo inline, read by the Chart_Writer from the `doctor_ros` Python package and not from `assets/` or the working directory.
3. THE Patient_Chart SHALL contain no `src` or `href` attribute, CSS `url()` or `@import` that refers to an `http`, `https` or protocol-relative address, no `<script>` element and no web font reference.
4. THE Patient_Chart SHALL show every state (passed, failed, not run, unreadable, and each Verdict) with a text label in addition to any colour.
5. THE Patient_Chart SHALL use text and state colours with a WCAG contrast ratio of at least 4.5:1 against their background.
6. IF the Packaged_Logo is missing or unreadable, THEN THE Chart_Writer SHALL write the Patient_Chart without the logo and with the text `Doctor ROS` in its place.

### Requirement 3: Patient header

**User Story:** As a migration operator, I want a header that identifies the migration, so that I know which repository, branch and stage the chart describes.

#### Acceptance Criteria

1. THE Patient_Chart SHALL show a header with the repository or fleet folder, the migration branch, the baseline commit, the current stage with its outcome, and the Overall condition.
2. THE Patient_Chart SHALL show the baseline commit as the full 40-character hash.
3. WHEN any stage that ran, including fleet_config and deploy, has outcome `failure`, THE Chart_Writer SHALL set the Overall condition to `critical`.
4. WHEN analyze, migrate, build and verify have all run with outcome `success` and no stage has outcome `failure`, THE Chart_Writer SHALL set the Overall condition to `healthy`, and in every other case, including a Stage artifact that is unreadable, THE Chart_Writer SHALL set it to `in progress`.
5. IF a header value cannot be read from the Stage artifacts, THEN THE Patient_Chart SHALL show that field as `not run` or `unreadable`, and SHALL still show the other fields.
6. THE Patient_Chart SHALL show the Overall condition together with the outcome of each stage it derives from.

### Requirement 4: Diagnosis per ROS package

**User Story:** As a migration operator, I want a diagnosis for each ROS package, so that I can see what was found, what changed and what is still open.

#### Acceptance Criteria

1. THE Patient_Chart SHALL show one diagnosis section per ROS package of the fleet, in ascending order of package name.
2. THE Patient_Chart SHALL list for each package the Conditions `rospy -> rclpy`, `roscpp -> rclcpp`, `catkin -> ament` and `XML launch (ROS 1) -> ROS 2 launch (XML)`, each marked `found` or `not found` according to the Condition definition in the Glossary, and SHALL add `msg/srv` when the package contains them.
3. WHEN a Condition has changes in `migration/changes.json`, THE Patient_Chart SHALL show for that Condition the changed files, the Rule IDs applied and the counts of changes per Rule ID and in total.
4. THE Patient_Chart SHALL show for each package the open TODO markers from the last migrate run (the TODO records in `changes.json`), with file path, Rule ID, marker text and, when known, line number, and SHALL show a count of zero when none exist.
5. WHEN `migration/changes.json` is missing, THE Patient_Chart SHALL show every Condition of every package as `not diagnosed yet`, and WHEN it is unreadable, THE Patient_Chart SHALL show every Condition of every package as `unreadable`, without inferring Conditions from file kinds.
6. WHEN the same package is present in more than one robot of the fleet, THE Patient_Chart SHALL show its diagnosis once and list the robots that run it.

### Requirement 5: Build results

**User Story:** As a migration operator, I want the build result per package, so that I can see which packages compile on ROS 2 Jazzy.

#### Acceptance Criteria

1. WHEN `migration/logs/build.json` contains a result for a package, THE Patient_Chart SHALL show that package as `passed` or `failed`.
2. WHEN `migration/logs/build.json` contains no result for a package, THE Patient_Chart SHALL show that package as `not run`.
3. WHEN the colcon output in `migration/logs/build.json` does not identify results per package, THE Patient_Chart SHALL show the overall build result and SHALL state in the Build section that the result is overall and not per package.
4. WHEN the colcon output identifies results per package, THE Patient_Chart SHALL state in the Build section that the results are per package.
5. WHEN a package has a `failed` result, THE Patient_Chart SHALL show the failing error text from the build log for that package, or for the overall result when no per-package text exists.
6. IF `migration/logs/build.json` is missing or unreadable, THEN THE Patient_Chart SHALL show the build of every package as `not run` or `unreadable` respectively.

### Requirement 6: Test verdicts per robot

**User Story:** As a migration operator, I want the verification verdict of each robot, so that I can see which robots are ready without a build-stage change.

#### Acceptance Criteria

1. THE Patient_Chart SHALL show for each robot the Verdict from `migration/verification.json` as `PASS`, `PARTIAL`, `FAIL`, `UNRESOLVED` or `not run`, in ascending order of robot ID.
2. WHEN the packages a robot runs are known from the Stage artifacts, THE Patient_Chart SHALL list those packages next to that robot's Verdict.
3. WHEN the packages a robot runs are not known, THE Patient_Chart SHALL show that robot's package list as `not known`.
4. THE Patient_Chart SHALL show package unit tests as `not run` for every package.
5. IF `migration/verification.json` is missing, THEN THE Patient_Chart SHALL show every robot's Verdict as `not run`, and IF the file is unreadable, THEN THE Patient_Chart SHALL show it as `unreadable`.
6. THE Chart_Writer SHALL make no change to the build stage or its inputs and outputs to produce the test section.

### Requirement 7: Robustness and deterministic output

**User Story:** As a migration operator, I want a chart that stays valid when artifacts are missing or hostile and does not create noisy commits, so that I can trust and review it.

#### Acceptance Criteria

1. IF a Stage artifact is missing, THEN THE Patient_Chart SHALL show the dependent section as `not run`.
2. IF a Stage artifact exists but is not valid JSON or YAML, or lacks an expected field, THEN THE Patient_Chart SHALL show the dependent section as `unreadable` and SHALL still show every section that does not depend on it.
3. THE Chart_Writer SHALL HTML-escape every value taken from the Stage artifacts, from repository files and from logs before writing it to the Patient_Chart.
4. THE Chart_Writer SHALL write sections, packages, robots, Rule IDs, files and TODO markers in a fixed sorted order.
5. THE Patient_Chart SHALL contain no wall-clock date or time and no absolute path of the machine that generated it.
6. WHEN the Stage artifacts are unchanged between two stage commits, THE StageCommitter SHALL leave `migration/patient-chart.html` unchanged in the second commit.

### Requirement 8: Documentation and regression tests

**User Story:** As a maintainer, I want the chart documented and covered by tests, so that later changes do not break it.

#### Acceptance Criteria

1. THE file `skills/migrate-fleet/SKILL.md` SHALL mention `migration/patient-chart.html` and state that the chart is regenerated with every stage commit.
2. THE README SHALL mention `migration/patient-chart.html` and state that `migration/report.html` is unchanged.
3. THE Power version number SHALL remain unchanged in every file that records it.
4. THE regression test suite SHALL include a test for each criterion in Requirements 1 to 7, including a test that a chart error leaves the stage outcome unchanged and a test that `report.html` is byte-identical with and without the chart.
5. THE regression test suite SHALL include an end-to-end test that runs analyze and migrate on a fixture shaped like `examples/my_hospital_fleet` and checks the Conditions, changed files, Rule IDs, counts and open TODO markers of each package in the Patient_Chart, a test that the Patient_Chart contains no external reference and no `<script>` element, and a test that two runs on the same fixture produce byte-identical files.
6. THE regression test suite SHALL include a test that the Packaged_Logo is byte-identical to `assets/doctor-ros-mark.svg`, and a test that `importlib.resources` finds the Packaged_Logo from the installed `doctor_ros` package, and a test that the built wheel contains the Packaged_Logo, which is skipped when no wheel can be built or found.

## Requirement to feature mapping

| Requirement | Feature ID |
| --- | --- |
| 1. Write the chart with every stage commit | F11 Report |
| 2. Self-contained doom-green presentation | F11 Report |
| 3. Patient header | F11 Report |
| 4. Diagnosis per ROS package | F11 Report |
| 5. Build results | F11 Report |
| 6. Test verdicts per robot | F11 Report |
| 7. Robustness and deterministic output | F11 Report |
| 8. Documentation and regression tests | F11 Report |
