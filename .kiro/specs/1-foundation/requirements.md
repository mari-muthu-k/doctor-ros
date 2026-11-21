# Requirements Document

## Introduction

Doctor ROS shall provide the mechanical foundation for migrating a ROS 1 robot fleet to ROS 2 Jazzy. The scope covers repository setup, ROS 1 analysis, rule-based migration, containerized ROS 2 builds, the six-command CLI foundation, and a local stdio MCP wrapper for the same mechanical services. A single robot shall use the same fleet migration flow as a fleet containing multiple robots; a single robot is represented as a fleet of one. All generated migration reports, logs, metadata, and similar migration artifacts shall be written under `migration/` on the recorded migration branch, while migrated ROS 1 source files shall remain at their original workspace paths on that branch. This document does not specify F4–F9 implementation behavior, AWS behavior, design, or implementation tasks.

## Glossary

- **Doctor ROS CLI**: The local command-line interface that exposes the six plain commands `analyze`, `migrate`, `build`, `verify`, `fleet-config`, and `deploy`.
- **MCP Server**: The local Doctor ROS Model Context Protocol server that communicates over stdio and exposes the migration services as tools.
- **MCP Tool**: A callable operation exposed by the MCP Server. MCP tool names use `fleet_config` with an underscore.
- **Setup Service**: The Doctor ROS component that validates a Git repository and prepares the migration branch.
- **Analysis Service**: The Doctor ROS component that inventories ROS 1 code and records migration inputs.
- **Migration Service**: The Doctor ROS component that applies deterministic ROS 1 to ROS 2 conversion rules.
- **Build Service**: The Doctor ROS component that builds migrated ROS 2 code in a Jazzy Container.
- **Migration Workspace**: The Git repository containing the ROS 1 robot or fleet source being migrated.
- **Source Branch**: The Git branch containing the ROS 1 source before migration outputs are generated.
- **Migration Branch**: The Git branch recorded by the Setup Service for migration outputs. The default requested name is `ros2-jazzy`.
- **Migration State File**: The authoritative local file at `.git/doctor-ros/state.yaml`, which is never committed, is readable from any branch, and records the source branch, selected Migration Branch, baseline commit, clean-working-tree result, and whether Doctor ROS created the selected branch.
- **Committed Migration State Copy**: The copy at `migration/migration-state.yaml` on the Migration Branch that records the same setup state as the committed migration record and is committed on the Migration Branch.
- **Clean Working Tree**: A Git working tree with no uncommitted tracked changes and no untracked files.
- **Fleet Interface**: The persisted description of robot and fleet communication contracts, capabilities, namespaces, ROS 1 master topology, frames, and configuration inputs needed by later fleet configuration and deployment specifications.
- **Rule ID**: A stable identifier for one deterministic migration rule.
- **TODO Marker**: A persisted marker that identifies a construct requiring a human decision or manual migration work.
- **Build Configuration**: Configuration containing a Container Runtime, a Jazzy container image, a workspace mount, and build environment values.
- **Container Runtime**: Docker or Podman, selected by Build Configuration.
- **Jazzy Container**: A container image that provides a ROS 2 Jazzy build environment.
- **ROS 1**: The source robot software platform targeted by this migration.
- **ROS 2 Jazzy**: The target ROS 2 distribution for migrated software.
- **colcon**: The ROS build tool used to build the migrated workspace.
- **Language Model Service**: A remote or local service that generates or interprets natural-language content; the CLI and MCP Server do not call this service.
- **Scope Status**: A deterministic CLI or MCP result that identifies whether a command or tool is implemented in this specification without claiming completion for an unavailable feature.
- **Thin Wrapper**: A CLI or MCP adapter that parses or translates an invocation and calls a shared Doctor ROS service directly without calling the other adapter.
- **uvx**: The command used to start the local MCP Server in an isolated Python execution environment.
- **stdio**: The standard-input and standard-output transport used by the local MCP Server.
- **ast**: The Python abstract syntax tree parser used for deterministic Python source analysis.
- **tree-sitter-cpp**: The C++ parser used for deterministic C++ source analysis.
- **ament_cmake**: The ROS 2 build system package used for CMake-based packages.
- **ament_python**: The ROS 2 build system convention used for Python packages.
- **rclpy**: The ROS 2 Python client library.
- **rclcpp**: The ROS 2 C++ client library.
- **Nav2**: The ROS 2 navigation stack.
- **NavigateToPose**: The Nav2 action used for navigation to a target pose.
- **tf2_ros**: The ROS 2 transform library used to publish and consume coordinate-frame transforms.
- **QoS**: Quality-of-service settings for ROS communication.
- **Depth**: The QoS queue capacity corresponding to a ROS 1 `queue_size` value.
- **Transient Local**: The QoS durability setting corresponding to a ROS 1 latched publisher.
- **Shared ROS Master**: One ROS 1 master used by multiple robots.
- **Multiple ROS Masters**: Separate ROS 1 masters used by different robots or robot groups.

## Requirements

### Requirement 1: Prepare a safe migration branch

**User Story:** As a migration operator, I want repository setup to protect existing work, so that migration changes begin from a known Git state.

#### Acceptance Criteria

1. THE Setup Service SHALL persist successful setup state in the authoritative local Migration State File at `.git/doctor-ros/state.yaml`, which SHALL remain uncommitted and readable from any branch, including the Source Branch, and SHALL include the Source Branch name, selected Migration Branch name, baseline commit identifier, Clean Working Tree result, and whether Doctor ROS created the selected Migration Branch; SHALL write and commit a Committed Migration State Copy at `migration/migration-state.yaml` on the Migration Branch; and all later stages SHALL use the recorded Migration Branch name.
2. WHEN the Setup Service starts for a Migration Workspace, THE Setup Service SHALL inspect the Git repository root, active branch name, local branch names, working-tree status including staged and unstaged changes to tracked paths and untracked paths, and the commit identifier at the active branch's HEAD before performing any branch operation.
3. IF the inspected working-tree status identifies at least one staged or unstaged change to a tracked path or at least one untracked path, THEN the Setup Service SHALL reject setup, report every affected path, and leave all Git branch references and workspace files unchanged.
4. WHEN the Migration Workspace has a Clean Working Tree, no local `ros2-jazzy` branch exists, and branch operations succeed, THE Setup Service SHALL create the local `ros2-jazzy` Migration Branch at the inspected HEAD commit, select `ros2-jazzy` as the Migration Branch, and record that Doctor ROS created the branch.
5. WHEN the Migration Workspace has a Clean Working Tree and a local `ros2-jazzy` branch exists, THE Setup Service SHALL reuse `ros2-jazzy` only when the Migration State File records that Doctor ROS created the branch; otherwise, THE Setup Service SHALL ask the migration operator for an alternative branch name, proceed only after verifying that no local branch has that name, select the alternative as the Migration Branch, and record the selected name.
6. IF a required branch operation fails after setup has passed the working-tree check, THEN the Setup Service SHALL reject setup, report that the Migration Branch could not be selected, and restore all Git branch references and workspace files to the values observed before the branch operation.

### Requirement 2: Analyze the source as a fleet interface

**User Story:** As a migration operator, I want analysis to capture the robot and fleet interface, so that later fleet configuration and deployment specifications use recorded migration facts.

#### Acceptance Criteria

1. WHEN the Analysis Service receives a Migration Workspace, THE Analysis Service SHALL inventory every detected ROS 1 source file, launch file, parameter file, QoS declaration, topic, service, action, frame name, map, mission file, and fleet configuration file, and SHALL record each item's source path or declaring location and category in analysis output.
2. WHEN the Analysis Service identifies a robot communication interface, capability, or ROS 1 setup, THE Analysis Service SHALL record each topic, service, and action name with its message type, each declared QoS setting name and value, each frame name, each robot namespace, each declared capability association, whether the robots use a Shared ROS Master or Multiple ROS Masters, and the associated robot or fleet scope in the Fleet Interface.
3. WHEN the Analysis Service identifies exactly one robot, THE Analysis Service SHALL represent the analysis as a Fleet Interface containing exactly one robot entry and SHALL include any interface data declared at fleet scope.
4. IF the Analysis Service cannot read a source item or cannot determine a field required by the inventory or Fleet Interface records from the Migration Workspace, THEN THE Analysis Service SHALL record the input path or declaring location, failure reason, and unresolved field in analysis output, SHALL preserve all successfully analyzed results, and SHALL record that the analysis is incomplete.
5. WHEN the Analysis Service finishes processing an analysis request, THE Analysis Service SHALL leave all Source Branch source files and branch references unchanged, SHALL select the recorded Migration Branch for generated artifacts, SHALL persist exactly `migration/analysis.md`, `migration/analysis.json`, and `migration/fleet/fleet-interface.yaml` as the analysis artifacts without writing generated analysis artifacts outside `migration/`, SHALL commit exactly those analysis artifacts and any pending changes already on the Migration Branch since the previous stage, including Kiro's TODO fixes, on the recorded Migration Branch regardless of whether the analysis succeeds, fails, or is incomplete, SHALL name the `analyze` stage and the analysis outcome in the commit message, SHALL not commit to the Source Branch or any other branch, and SHALL leave the Migration Branch working tree clean so a rerun passes the Clean Working Tree check.
6. WHEN the Analysis Service detects one or more fleet configuration files, THE Analysis Service SHALL record each file's path and either its detected format or an unresolved format together with the reason the format could not be determined in analysis output.

### Requirement 3: Apply traceable rule-based migration

**User Story:** As a migration operator, I want every automatic source change to be traceable and unresolved work to be visible, so that migration decisions can be reviewed and completed safely.

#### Acceptance Criteria

1. WHEN the Migration Service accepts ROS 1 source for automatic analysis, THE Migration Service SHALL apply only deterministic rules in these categories: Python parsed with `ast`; C++ parsed with `tree-sitter-cpp`; `package.xml` to format 3; `CMakeLists.txt` catkin to `ament_cmake`; a ROS 1 catkin `setup.py` preserved with a TODO Marker, because the package becomes `ament_cmake` and an `ament_python` rewrite would give it two build types; `msg` and `srv` kept at their workspace paths and generated by the package's `rosidl_generate_interfaces`; `rospy` to `rclpy`; `roscpp` to `rclcpp`; parameter server to declared parameters; ROS 1 launch XML to ROS 2 launch XML while preserving args, remaps, namespaces, and params; actionlib `move_base` to Nav2 `NavigateToPose`; `tf` to `tf2_ros`; and QoS mapping of `queue_size` to Depth and `latch` to Transient Local, and SHALL identify every applied rule with its Rule ID.
2. WHEN a deterministic migration rule changes a source file, THE Migration Service SHALL record one migration change entry for that rule's change containing the Rule ID, original source path, output path on the Migration Branch, and the status value `changed`; SHALL replace the migrated source file at the original workspace path on the Migration Branch; and SHALL write reports, logs, generated metadata, and similar migration artifacts only under `migration/`.
3. IF no deterministic migration rule can transform a construct, THEN THE Migration Service SHALL preserve that construct's content unchanged and write a TODO Marker containing the applicable Rule ID, source path, and a reason that identifies the unchanged construct.
4. IF a migration rule requires a human decision for a construct, THEN THE Migration Service SHALL preserve that construct's content unchanged and write a TODO Marker containing the Rule ID, source path, and a reason that identifies the decision required, and SHALL not infer behavior for that construct.
5. WHEN the Migration Service processes one robot, THE Migration Service SHALL retain the source robot's Fleet Interface association for every migration output generated from that robot's source and SHALL not associate any such output with another robot's Fleet Interface.
6. WHEN the Migration Service completes processing a migration request on the recorded Migration Branch, THE Migration Service SHALL persist `migration/changes.md` and `migration/changes.json`; SHALL list in both outputs every converted source path on the Migration Branch, every unchanged source path on the Migration Branch, every TODO Marker, and every Rule ID applied during that migration; SHALL commit the changes reports, in-place source replacements, and any pending changes already on the Migration Branch since the previous stage, including Kiro's TODO fixes, on the recorded Migration Branch regardless of whether the migration succeeds, fails, or is incomplete; SHALL name the `migrate` stage and the migration outcome in the commit message; SHALL not commit to the Source Branch or any other branch; SHALL leave the Migration Branch working tree clean so a rerun passes the Clean Working Tree check; and SHALL not write reports, logs, generated metadata, or similar migration artifacts outside `migration/`.

### Requirement 4: Build in a configurable Jazzy container

**User Story:** As a migration operator, I want migrated code to build in a reproducible ROS 2 Jazzy environment, so that build results do not depend on the host ROS installation.

#### Acceptance Criteria

1. WHEN the Build Service receives a Build Configuration, THE Build Service SHALL use the recorded Migration Branch to invoke `colcon build` for the migrated ROS 2 workspace inside the configured ROS 2 Jazzy container, using the selected Container Runtime and configured workspace mount, and SHALL ensure that `colcon` writes its `build/`, `install/`, and `log/` directories either to a container volume located outside the Migration Workspace repository or to paths covered by `.gitignore` on the Migration Branch.
2. WHERE the Build Configuration selects Docker, THE Build Service SHALL execute every container operation through Docker and SHALL record Docker as the selected Container Runtime together with the configured container image.
3. WHERE the Build Configuration selects Podman, THE Build Service SHALL execute every container operation through Podman and SHALL record Podman as the selected Container Runtime together with the configured container image.
4. IF a `colcon build` invocation fails, THEN THE Build Service SHALL apply an automatic fix only when the fix adds a missing dependency to `package.xml` or `CMakeLists.txt`, SHALL make no other automatic source changes, SHALL attempt no more than three automatic fixes for the build request, SHALL record each fix attempt before rerunning `colcon build`, and SHALL report every failure that is not eligible for such a fix, or remains after three attempts, for Kiro to fix.
5. IF the selected Container Runtime cannot be used, the configured container image cannot be obtained, or the configured workspace mount cannot be established, THEN THE Build Service SHALL return a diagnostic identifying the failing condition and its configured value, SHALL persist the diagnostic under `migration/logs/`, and SHALL leave all migrated source files unchanged.
6. WHEN the Build Service finishes processing a build request, THE Build Service SHALL persist a success, failure, or incomplete outcome under `migration/logs/` with the configured container image, selected Container Runtime, recorded Migration Branch, `colcon build` command, a record stating whether `colcon` wrote `build/`, `install/`, and `log/` to a container volume outside the Migration Workspace repository or to paths covered by `.gitignore` on the Migration Branch, a total automatic-fix attempt count from zero through three, every fix attempt, and all diagnostics, SHALL commit the build outputs under `migration/logs/`, any allowed dependency fixes, and any pending changes already on the Migration Branch since the previous stage, including Kiro's TODO fixes, on the recorded Migration Branch regardless of whether the build succeeds, fails, or is incomplete, SHALL name the `build` stage and the build outcome in the commit message, SHALL not commit to the Source Branch or any other branch, and SHALL leave the Migration Branch working tree clean so a rerun passes the Clean Working Tree check.

### Requirement 5: Expose the mechanical CLI foundation

**User Story:** As a migration operator, I want one plain CLI for the migration workflow, so that mechanical migration checks can run locally or in automation without language-model access.

#### Acceptance Criteria

1. THE Doctor ROS CLI SHALL expose exactly six top-level subcommands: `analyze`, `migrate`, `build`, `verify`, `fleet-config`, and `deploy`, and SHALL reject any other top-level subcommand as a command-parsing failure.
2. WHEN a migration operator invokes one of the six exposed subcommands with syntactically valid command-line arguments and shared options accepted by the CLI, THE Doctor ROS CLI SHALL parse the subcommand and options without accessing a Language Model Service or invoking an MCP Tool.
3. WHEN a migration operator invokes `analyze`, `migrate`, or `build` with syntactically valid command-line arguments and accepted shared options, THE Doctor ROS CLI SHALL call the corresponding Analysis Service, Migration Service, or Build Service directly, map a service-reported success to a success process result, and map a service-reported failure to a non-success process result.
4. WHEN a migration operator invokes `verify`, `fleet-config`, or `deploy` with syntactically valid command-line arguments and accepted shared options, THE Doctor ROS CLI SHALL return the Scope Status that feature behavior outside F0–F3 and F10 is not claimed as complete, SHALL return a success process result when the command completes without failure, and SHALL return the same Scope Status and process-result outcome for repeated invocations with identical arguments and environment conditions.
5. IF command parsing fails, THEN the Doctor ROS CLI SHALL return a non-success process result, provide an error indication identifying the parsing failure, and SHALL NOT report the command as completed.
6. IF an in-scope operation fails, THEN the Doctor ROS CLI SHALL return a non-success process result, provide an error indication identifying the failed operation, and SHALL NOT report the operation as completed, without requiring Language Model Service credentials or invoking an MCP Tool.

### Requirement 6: Provide a local stdio MCP wrapper

**User Story:** As a migration operator, I want local MCP tools for the mechanical migration services, so that an MCP client can run the same operations as the CLI without language-model access.

#### Acceptance Criteria

1. WHEN a migration operator starts the MCP Server with `uvx`, THE MCP Server SHALL run locally over stdio and expose the tools `analyze`, `migrate`, `build`, `verify`, `fleet_config`, and `deploy`.
2. WHEN an MCP client invokes `analyze`, `migrate`, or `build` with accepted arguments, THE MCP Server SHALL call the corresponding shared Analysis Service, Migration Service, or Build Service directly as a Thin Wrapper and SHALL map the service-reported success or failure to the corresponding MCP result without calling the Doctor ROS CLI.
3. WHEN an MCP client invokes `verify`, `fleet_config`, or `deploy` with accepted arguments, THE MCP Server SHALL return the same deterministic Scope Status and process-result outcome as the equivalent Doctor ROS CLI command, with `fleet_config` corresponding to the CLI command `fleet-config`, without calling the Doctor ROS CLI.
4. WHEN a migration operator invokes an accepted Doctor ROS CLI command for `analyze`, `migrate`, `build`, `verify`, `fleet-config`, or `deploy`, THE Doctor ROS CLI SHALL call the corresponding shared service or Scope Status provider directly as a Thin Wrapper and SHALL not call the MCP Server.
5. WHEN an MCP client repeats an accepted tool invocation with identical arguments and unchanged workspace state, THE MCP Server SHALL return the same Scope Status and service-result outcome.
6. THE MCP Server and the Doctor ROS CLI SHALL execute wrapper logic and shared-service operations without accessing a Language Model Service or requiring Language Model Service credentials, and neither interface SHALL call the other interface.

## Requirement-to-Feature Mapping

| Requirement | Feature ID |
| --- | --- |
| Requirement 1: Prepare a safe migration branch | F0 |
| Requirement 2: Analyze the source as a fleet interface | F1 |
| Requirement 3: Apply traceable rule-based migration | F2 |
| Requirement 4: Build in a configurable Jazzy container | F3 |
| Requirement 5: Expose the mechanical CLI foundation | F10 |
| Requirement 6: Provide a local stdio MCP wrapper | F10 |
