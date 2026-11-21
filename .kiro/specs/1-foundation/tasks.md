# Implementation Plan: Doctor ROS ROS 1 to ROS 2 Jazzy Migration Foundation

## Overview

Implement the Python foundation for F0–F3 and F10: repository-safe setup, ROS 1 analysis and Fleet Interface recording, deterministic ROS 1 to ROS 2 migration, isolated Docker/Podman Jazzy builds, the six-command CLI, and the local `uvx` stdio MCP wrapper. The CLI and MCP server call shared services directly and do not access a Language Model Service. F4–F9 and all AWS behavior remain excluded.

## Tasks

- [x] 1.1 Establish the shared Python foundation, package metadata, and its required tests if it's not created already.
  - Create `pyproject.toml` from the start with the standard Hatchling build backend, distribution name `doctor-ros-mcp`, src-layout package `src/doctor_ros/`, Python `>=3.10`, Apache-2.0 license, repository `README.md` as the long description, project URLs, and one authoritative version location in `src/doctor_ros/__about__.py` set exactly to `0.1.0.dev0`; state that the first real release will be `0.1.0`.
  - Configure package data so bundled Dockerfiles under `src/doctor_ros/data/` are included in both wheel and sdist distributions, and define exactly two console scripts: `doctor-ros-mcp` for the MCP server and `doctor-ros` for the CLI.
  - Create the `src/doctor_ros/` package, domain models, result types, structured diagnostics, request/result models, port protocols, normalized repository-relative path handling, and the `ArtifactPolicy` boundary.
  - Implement models and protocols for repository snapshots, stage context, Fleet Interface records, migration changes and TODO markers, build configuration and requests, diagnostics, service outcomes, and scope status.
  - Keep domain models free of process, filesystem, Git, container, CLI, and MCP side effects.
  - Write focused unit and property tests for model validation, serialization boundaries, result mapping, path containment, allowed and rejected artifact paths, and side-effect-free domain behavior.
  - Add required packaging tests for project metadata, authoritative version consistency, wheel and sdist package-data inclusion, and the exact two console entry points.
  - _Requirements: 1.1, 2.1–2.4, 3.1–3.5, 4.1–4.6, 5.1–5.6, 6.1–6.6_

- [x] 2.1 Create ROS 1 Noetic fixtures and fixture validation tests.
  - Create `tests/fixtures/` with Python and C++ ROS 1 Noetic packages containing package metadata, source, interfaces, configuration, and launch inputs.
  - Make the Python package exercise `rospy`, declared parameters through `rosparam`, an `actionlib` `move_base` client, a latched publisher, `queue_size`, and ROS 1 launch XML, with `setup.py` and package metadata.
  - Make the C++ package exercise `roscpp`, a custom message and service, a `tf` listener, publishers with `queue_size`, catkin CMake configuration, and package metadata.
  - Include source locations, namespaces, frame names, topic/service/action declarations, and fleet configuration inputs so the fixtures cover every analysis and rule family.
  - Add validation and deterministic-input tests that verify required constructs, valid Noetic-style package inputs, deterministic path ordering, repeated discovery equality, and stable content identities.
  - _Requirements: 2.1–2.3, 3.1–3.5_

- [x] 3.1 Implement safe repository setup with fake-port properties and real-Git integration tests.
  - Implement the argv-based `ProcessRunner`, Git repository adapter, filesystem adapter, repository snapshot/restore support, and `SetupService` transaction for `.git/doctor-ros/state.yaml`, branch selection, alternative branch validation, and rollback.
  - Capture active branch, all local branches, HEAD, tracked hashes, staged paths, unstaged paths, and untracked paths before mutation; reject dirty trees without mutation and report every affected path.
  - Reuse `ros2-jazzy` only when Doctor ROS owns it; otherwise accept only a verified unused alternative branch; write and commit `migration/migration-state.yaml` only on the selected migration branch while keeping the authoritative state uncommitted and readable across branches.
  - Restore branch references and workspace files after injected branch-operation failures and report rollback failures separately.
  - Add fake-port property tests for state round trips, dirty-tree non-mutation, branch ownership and alternative selection, complete diagnostics, and rollback, covering Properties 1–4.
  - Add temporary real-Git integration tests for snapshots, branch creation and checkout, setup commits, clean-tree behavior, and source-branch protection.
  - _Requirements: 1.1–1.6_

- [x] 4.1 Implement stage context and commit orchestration with its tests.
  - Implement `StageContext` loading and validation plus `StageCommitter` for checking out the recorded migration branch when the tree is clean, rejecting dirty branch switches, enforcing `ArtifactPolicy`, staging permitted files, including pending migration-branch changes, committing outcome messages, and verifying post-commit cleanliness.
  - Refuse source-branch or other-branch commits, preserve failure artifacts when commit verification fails, and avoid reset, force-reset, amend, or discard operations.
  - Wire reusable stage-commit behavior for analysis, migration, and build outcomes, including success, failure, and incomplete commits.
  - Add fake-port tests for recorded-branch checkout, dirty-tree rejection, permitted staging, pending-change inclusion, stage/outcome commit messages, branch targeting, commit failures, and clean-tree verification.
  - _Requirements: 1.1, 2.5, 3.6, 4.6_

- [x] 5.1 Implement analysis and Fleet Interface recording with property, parser, fixture, and temporary-Git tests.
  - Implement `AnalysisService` and deterministic source walking/parsing using Python `ast`, `tree-sitter-cpp`, namespace-aware XML, and safe YAML parsing.
  - Inventory source, launch, parameter, map, mission, and fleet configuration files; record endpoints, message types, QoS names and values, frames, namespaces, capabilities, ROS 1 master topology, source locations, robot scope, and unresolved fields.
  - Normalize one robot to exactly one Fleet Interface robot entry, preserve fleet-scope data, invoke setup when state is absent, and use the recorded migration branch for generated artifacts.
  - Write exactly `migration/analysis.md`, `migration/analysis.json`, and `migration/fleet/fleet-interface.yaml`; commit those artifacts and pending migration-branch changes through `StageCommitter` for success, failure, and incomplete outcomes.
  - Preserve successful records when inputs are unreadable or fields unresolved, mark incomplete results, and record a detected format or a format-failure reason for every fleet configuration file.
  - Add required property, parser, fixture, and temporary-Git integration tests covering Properties 5–9, exact artifact paths, single-robot normalization, partial failures, configuration formats, stage commits, branch protection, and clean results.
  - _Requirements: 2.1–2.6_

- [x] 6.1 Implement Python `ast` migration rules and their deterministic tests.
  - Implement the ordered Python rule registry using `ast` only to locate supported constructs and their source positions, with stable Rule IDs and no regex-based source interpretation, network access, or Language Model Service access.
  - Apply each supported conversion as a text edit to the original source at the located positions; never regenerate source with `ast.unparse`.
  - Convert supported `rospy` usage to `rclpy`, ROS 1 parameters to declared ROS 2 parameters, `queue_size` to QoS Depth, `latch` to Transient Local, supported actionlib `move_base` clients to Nav2 `NavigateToPose`, and supported `tf` usage to `tf2_ros`.
  - Require comments, formatting, whitespace, and untouched lines to remain byte-identical, preserve unsupported or human-decision constructs byte-for-byte, and emit changed, unchanged, or TODO outcomes with source paths, reasons, and Rule IDs.
  - Add parser, fixture, property-based, determinism, preservation, and idempotence tests covering Properties 10–12 and 14 where applicable, including allow-listed dispatch, stable IDs, parameter/QoS/navigation/transform conversion, byte-preserved TODO input, and a second-pass no-new-changes result.
  - Add a required Python fixture containing comments and assert that every comment remains after migration alongside the existing Python rule tests.
  - _Requirements: 3.1, 3.3, 3.4_

- [x] 7.1 Implement C++ `tree-sitter-cpp` migration rules and their deterministic tests.
  - Implement the ordered C++ rule registry using `tree-sitter-cpp`, with stable Rule IDs and structured parsing rather than regex-based source interpretation.
  - Convert the `roscpp`, `tf`, actionlib and interface headers and the `pkg::Msg` interface type names, which are correct in isolation. Preserve constructs that need the `rclcpp::Node` structure (NodeHandle, publishers with `queue_size`/latch, subscriptions, services, parameters, logging, `tf` listeners, actionlib `move_base` clients, `ros::init`/`ros::spin`) as TODO Markers whose reasons name the ROS 2 replacement, such as `create_publisher<pkg::msg::T>(topic, rclcpp::QoS(depth).transient_local())`.
  - Preserve unsupported or human-decision constructs byte-for-byte and emit deterministic changed, unchanged, or TODO outcomes with Rule IDs, source paths, and reasons.
  - Add parser, fixture, property-based, determinism, preservation, and idempotence tests covering Properties 10–12 and 14 where applicable, including parser dispatch, stable IDs, parameter/QoS/navigation/transform conversion, unsupported constructs, and repeatable output.
  - _Requirements: 3.1, 3.3, 3.4_

- [x] 8.1 Implement metadata, interfaces, and launch rules with their tests.
  - Implement deterministic structured rules for `package.xml` to format 3, catkin `CMakeLists.txt` to `ament_cmake` with `rosidl_generate_interfaces`, a TODO Marker for ROS 1 catkin `setup.py` (the package becomes `ament_cmake`), and in-place `.msg`/`.srv`/`.action` validation for `rosidl_generate_interfaces`.
  - Convert ROS 1 launch XML to ROS 2 launch XML while preserving argument names and values, remaps, namespaces, and parameter assignments, using namespace-aware structured XML parsing.
  - Register stable Rule IDs and preserve unsupported or decision-required metadata and launch constructs with TODO Markers rather than inferring behavior.
  - Add metadata, interface, launch parser, fixture, property-based, preservation, determinism, and idempotence tests covering Properties 10, 12, and 14, including declaration preservation despite serialized ordering changes and coverage of both ROS 1 fixtures.
  - _Requirements: 3.1, 3.3, 3.4_

- [x] 9.1 Implement `MigrationService` with migration, property, artifact-policy, and commit tests.
  - Compose the ordered Python, C++, metadata, interface, and launch rules into `MigrationService`; preserve each source robot's Fleet Interface association for every change and TODO.
  - Replace changed source files at their original workspace paths on the migration branch, preserve unsupported and decision-required constructs byte-for-byte, and emit TODO Markers containing Rule ID, source path, and reason.
  - Write exactly `migration/changes.md` and `migration/changes.json`, listing every converted path, unchanged path, TODO Marker, and applied Rule ID; commit reports, in-place replacements, permitted metadata, and pending migration-branch changes through `StageCommitter` for every outcome.
  - Add migration-service property, fixture, temporary-Git, artifact-policy, and commit integration tests covering Properties 10–15, deterministic allow-listed rules, idempotence, launch preservation, in-place paths, safe artifact locations, byte-preserving TODOs, robot association, exact reports, migration-stage commits, and clean migration-branch results.
  - _Requirements: 3.1–3.6_

- [x] 10.1 Implement Jazzy container configuration and build execution with fake-runtime, process, packaging-resource, and integration tests.
  - Add `doctor_ros/data/jazzy.Dockerfile` as package data inside the `doctor_ros` package, based on `ros:jazzy`, including `colcon`, and running `apt-get update` and `rosdep update` during image preparation.
  - Load the bundled Dockerfile with `importlib.resources` from the installed package and never from repository-relative paths, current-working-directory paths, or `__file__` parent paths; ensure the running `uvx`-started MCP server can access it without a checkout.
  - Implement `WorkspaceLayout` detection for catkin workspaces versus single packages, Docker and Podman runtime adapters, configuration validation, external-volume and verified-gitignored output modes, and diagnostics.
  - When the default image is missing locally, have Build Service build it from the installed package-data Dockerfile using the selected runtime (`docker build` or `podman build`); custom images remain pulled or verified as before.
  - Keep the build-time sequence explicit: source the Jazzy environment, run `rosdep install --from-paths src --ignore-src -y`, then run `colcon build`; mount catkin workspaces at `/ws` with packages under `/ws/src`, and single packages at `/ws/src/<package-name>`.
  - Record runtime, image, migration branch, detected layout, package name, container source path, workspace mount, rosdep/colcon commands and results, and the default-image build operation when performed without leaking host paths into container commands.
  - Add fake-runtime, process, Docker/Podman, Dockerfile, installed-resource, and integration tests verifying package-data availability, installed-resource loading, default-image detection and selected-runtime build commands, custom-image verification, Dockerfile preparation and build sequence, `ros:jazzy` and `colcon` availability, `apt-get update` and `rosdep update`, build-time `rosdep install --from-paths src --ignore-src -y` followed by `colcon build`, catkin versus single-package layout and mounts, host-path isolation, output safety, infrastructure diagnostics, source preservation, logged process results, and build-log recording of the image-build operation.
  - _Requirements: 4.1–4.3, 4.5, 4.6_

- [x] 11.1 Implement bounded build fixes and outcome commits with their tests.
  - Implement the build-fix loop so only missing dependency additions to `package.xml` or `CMakeLists.txt` are automatic, each fix is recorded before retrying the rosdep-then-colcon sequence, and no more than three attempts occur per request.
  - Distinguish rosdep failures from colcon failures: record rosdep failure as incomplete, skip colcon and automatic fixes, and report ineligible or exhausted colcon failures for Kiro to fix.
  - Write versioned success, failure, or incomplete logs under `migration/logs/` containing image, runtime, migration branch, layout, commands and results, output-location safety, fix count, ordered fix attempts, diagnostics, and process results.
  - Commit logs, allowed dependency fixes, and pending migration-branch changes through `StageCommitter` for every outcome with a stage-named build commit and clean migration branch.
  - Add fake-runtime property tests and temporary-Git/process/container integration tests covering Properties 16–17, eligible ordered fixes, the three-attempt bound, pre-retry recording, rosdep behavior, infrastructure source preservation, complete logs, allowed changes, build commits, and clean-tree verification.
  - _Requirements: 4.4–4.6_

- [x] 12.1 Implement the six-command CLI with parser, dispatch, isolation, repeatability, and error tests.
  - Implement the local `argparse` adapter with exactly `analyze`, `migrate`, `build`, `verify`, `fleet-config`, and `deploy`; reject unknown top-level commands before service dispatch.
  - Dispatch directly to Analysis, Migration, or Build Service, or to the deterministic Scope Status provider; support repository, alternative branch, state, and machine-readable output options without loading MCP or Language Model Service configuration.
  - Map success, incomplete, failure, parser failure, and scope-status outcomes to the required process results; write errors to stderr and result data to stdout; never label a failed operation completed.
  - Add parser, property, recording-service, adapter-isolation, repeatability, stdout/stderr, and error-mapping tests covering Properties 18–22 and verifying no MCP Tool, credential, or Language Model Service access.
  - _Requirements: 5.1–5.6, 6.4, 6.6_

- [x] 13.1 Implement the local MCP server and `uvx` packaging with registration, dispatch, isolation, repeatability, and installed-package stdio tests.
  - Implement `mcp_server.py` and package entry-point configuration for local stdio startup with `uvx`, registering exactly `analyze`, `migrate`, `build`, `verify`, `fleet_config`, and `deploy`.
  - Translate tool arguments directly to shared request models and call shared services or the Scope Status provider; map `fleet_config` to the same provider as CLI `fleet-config`.
  - Do not prompt from MCP, spawn the CLI, import CLI dispatch control flow, call another adapter, read Language Model Service credentials, or access a Language Model Service.
  - Serialize stable outcomes, diagnostics, and result data, and ensure repeated invocations with unchanged workspace state are deterministic.
  - Build the wheel and run the MCP server from outside the repository checkout with `uvx --from <built wheel> doctor-ros-mcp`; complete the stdio handshake, verify exactly the MCP tool surface, and confirm the bundled Dockerfile is readable from the installed package.
  - Test the repository-independent CLI command `uvx --from doctor-ros-mcp doctor-ros` without cloning a repository.
  - Add registration, recording-service dispatch, CLI/MCP isolation, repeatability, credential-free, packaging, installed-resource, exact-tool-surface, and all required `uvx` stdio smoke tests covering Properties 23–25 and all MCP requirements.
  - _Requirements: 6.1–6.6, 5.4, 5.6_

- [x] 14.1 Verify the complete fixture migration flow in a final end-to-end checkpoint.
  - Create a temporary Git repository containing the Python fixture package and required migration configuration, then run `doctor-ros analyze`, `doctor-ros migrate`, and `doctor-ros build` through the CLI using the recorded migration branch and shared services.
  - Verify analysis and migration artifacts, in-place source replacements, exact stage-named outcome commits, and clean `analyze`, `migrate`, and `build` results on the migration branch while protecting the source branch.
  - Verify the Jazzy-container build uses the default image built from the jazzy.Dockerfile bundled as doctor_ros package data, records image/runtime/layout/mount information, logs `apt-get update`, `rosdep update`, build-time `rosdep install --from-paths src --ignore-src -y`, and `colcon build`, and leaves the migration branch clean.
  - Verify that only F0–F3 and F10 behavior is wired and that F4–F9 and AWS behavior remain excluded.
  - _Requirements: 1.1–6.6_

- [ ] 15.1 Validate packaging and document the release process.
  - Status: all items are done except the TestPyPI publication and the post-install smoke test, which need the user's TestPyPI account.
  - Build the sdist and wheel from the authoritative package version, run `twine check` against both artifacts, and add required packaging tests for metadata, package data, entry points, and distribution installation where practical.
  - Publish the release candidate to TestPyPI; TestPyPI requires the user to have a TestPyPI account, and the distribution name `doctor-ros-mcp` may need to be registered there before publication. Install the TestPyPI distribution with `uvx --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ doctor-ros-mcp`, and rerun the installed-package MCP stdio smoke test, including exact tool registration and bundled Dockerfile loading from outside the repository checkout.
  - After the user explicitly approves a real PyPI release of version `0.1.0`, verify `uvx doctor-ros-mcp@0.1.0`; do not run this check now because real PyPI currently has only placeholder releases `0.0.1` and `0.0.2`.
  - Document the release process and specify a GitHub Actions workflow that runs tests and packaging checks, builds the sdist and wheel, verifies the version tag matches the authoritative package version, and publishes to PyPI through trusted publishing when a version tag is pushed.
  - Do not publish to real PyPI as part of this task; require explicit user go-ahead before any real-PyPI publication.
  - _Requirements: 6.1–6.6_

## Notes

- All implementation and test tasks are required; no test sub-task is optional.
- Each task builds on the preceding task and preserves the F0–F3 and F10 scope.
- Packaging, installed-resource, uvx, and release checks must not publish to real PyPI without explicit user go-ahead.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1"] },
    { "id": 2, "tasks": ["3.1"] },
    { "id": 3, "tasks": ["4.1"] },
    { "id": 4, "tasks": ["5.1"] },
    { "id": 5, "tasks": ["6.1", "7.1", "8.1"] },
    { "id": 6, "tasks": ["9.1"] },
    { "id": 7, "tasks": ["10.1"] },
    { "id": 8, "tasks": ["11.1"] },
    { "id": 9, "tasks": ["12.1"] },
    { "id": 10, "tasks": ["13.1"] },
    { "id": 11, "tasks": ["14.1"] },
    { "id": 12, "tasks": ["15.1"] }
  ]
}
```
