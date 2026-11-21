# Design Document: ROS 1 to ROS 2 Migration

## Overview

This design covers only F0–F3 and F10:

- **F0**: repository setup and safe migration-branch handling.
- **F1**: ROS 1 analysis and Fleet Interface recording.
- **F2**: deterministic, traceable ROS 1 to ROS 2 migration.
- **F3**: isolated ROS 2 Jazzy builds using Docker or Podman.
- **F10**: the six-command local CLI and the local stdio MCP wrapper.

F4–F9 and all AWS behavior are out of scope. No service in this design calls a Language Model Service. The design uses Python for the core library, CLI, and MCP server. The repository currently contains no application package, so the module names below define the intended structure rather than existing paths.

The design uses one shared service layer. The CLI and MCP server are adapters over that layer, not peers and not callers of one another. A single robot uses the same models and execution path as a multi-robot migration; its Fleet Interface contains one robot entry.

The implementation is distributed as the publishable Python distribution `doctor-ros-mcp`, which provides the import package `doctor_ros`. Packaging is part of the initial foundation, not a repository-only convenience. The distribution contains the local MCP server, the six-command CLI, all service code, and bundled container assets required at runtime. F0–F3 and F10 behavior remains unchanged when loaded from an installed wheel or sdist.

## Architecture

```text
                         +----------------------+
                         |   doctor-ros CLI     |
                         |  argparse adapter    |
                         +----------+-----------+
                                    |
                         +----------v-----------+
                         |  Shared service API  |
                         | setup / analysis /   |
                         | migration / build   |
                         +----+------+-----+----+
                              |      |     |
                 +------------+      |     +----------------+
                 |                   |                      |
        +--------v---------+ +-------v--------+ +-----------v----------+
        | Repository/Git   | | Parser + rule  | | Runtime/container    |
        | state adapter    | | engine         | | adapter              |
        +------------------+ +----------------+ +----------------------+

                         +----------------------+
                         | Local MCP server    |
                         | uvx + stdio adapter |
                         +----------+-----------+
                                    |
                         +----------v-----------+
                         |  Shared service API  |
                         +----------------------+
```

### Layer responsibilities

1. **Domain models** contain repository snapshots, stage outcomes, analysis records, migration changes, build diagnostics, and scope status. They do not run commands or access the filesystem.
2. **Ports** define Git, filesystem, parser, process, and container-runtime interfaces. Tests can replace each port with a recording or failure-injecting implementation.
3. **Services** implement setup, analysis, migration, and build workflows. They accept domain requests and ports through dependency injection.
4. **Adapters** implement the CLI and MCP protocol. They parse or translate input, call one shared service or scope-status provider directly, and translate the result. They never call the other adapter.
5. **Persistence** writes only the state and artifact paths defined in this document. Atomic writes use a temporary file in the same directory followed by replacement.

The service layer returns structured results rather than printing. Adapters own user-facing formatting and process-result mapping.

## Python package structure

A future implementation should keep the public boundaries small and explicit:

```text
src/doctor_ros/
  data/
    jazzy.Dockerfile    # wheel/sdist package data loaded with importlib.resources
  domain/
    models.py          # dataclasses/enums and validation
    results.py         # success, failure, incomplete, scope status
  ports/
    git.py             # GitRepository protocol
    filesystem.py      # FileSystem protocol
    parsers.py         # source parser protocols
    process.py         # argv-based process execution
    containers.py      # Docker/Podman runtime protocol
  services/
    setup.py           # SetupService
    analysis.py        # AnalysisService
    migration.py       # MigrationService
    build.py           # BuildService
    scope.py           # deterministic F10 scope provider
  rules/
    engine.py          # ordered deterministic rule dispatch
    python_rules.py    # ast-based rules
    cpp_rules.py       # tree-sitter-cpp rules
    launch_rules.py    # ROS launch XML rules
    metadata_rules.py  # package/CMake/setup/interface rules
  cli.py              # exactly six top-level commands
  mcp_server.py        # uvx stdio entry point
```

The implementation may choose a different package layout, but it must preserve these boundaries and dependency directions.

## Distribution and package metadata

The initial foundation is a publishable Python distribution named `doctor-ros-mcp` with import package `doctor_ros`. It uses Hatchling through the standard PEP 517 build interface and requires Python `>=3.10`. The distribution metadata declares the Apache-2.0 license, uses the repository `README.md` as the long description, and includes project URLs for the repository, documentation, issue tracker, and release history. The exact project URL values are configuration values in `pyproject.toml`; they do not change service behavior.

The proposed `pyproject.toml` layout is:

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "doctor-ros-mcp"
dynamic = ["version"]
description = "Local ROS 1 to ROS 2 migration services and MCP wrapper"
readme = "README.md"
requires-python = ">=3.10"
license = { file = "LICENSE" }
classifiers = ["License :: OSI Approved :: Apache Software License"]
# Safe YAML parsing (analysis) and the C++ parser are required at runtime;
# tomli backports tomllib for TOML fleet configuration on Python 3.10.
dependencies = [
  "PyYAML>=6.0",
  "tree-sitter>=0.23",
  "tree-sitter-cpp>=0.23",
  "tomli>=2.0; python_version < '3.11'",
]

[project.urls]
Repository = "<repository URL>"
Documentation = "<documentation URL>"
Issues = "<issue tracker URL>"
Changelog = "<release history URL>"

[project.scripts]
doctor-ros-mcp = "doctor_ros.mcp_server:main"
doctor-ros = "doctor_ros.cli:main"

[tool.hatch.version]
path = "src/doctor_ros/__about__.py"

[tool.hatch.build.targets.wheel]
packages = ["src/doctor_ros"]

[tool.hatch.build.targets.wheel.force-include]
"src/doctor_ros/data" = "doctor_ros/data"

[tool.hatch.build.targets.sdist]
include = ["/src/doctor_ros", "/tests", "/README.md", "/LICENSE", "/pyproject.toml"]
```

The only authoritative version location is `src/doctor_ros/__about__.py`, containing `__version__ = "<release version>"`. Hatchling reads that value for both the wheel and sdist metadata; no second version in the CLI, MCP server, repository, or release workflow is authoritative. The implementation must replace placeholder project URL values with the repository's actual URLs and choose a concrete release version before publishing.

The two console scripts are the complete public executable surface of the distribution: `doctor-ros-mcp` starts the local stdio MCP server and `doctor-ros` starts the six-command CLI. No additional console script is defined.

### Package data and installed-resource loading

`jazzy.Dockerfile` and future Dockerfiles are package data under the installed `doctor_ros` package, for example `src/doctor_ros/data/jazzy.Dockerfile`. Hatchling includes these files in the wheel and sdist. Runtime code loads them with `importlib.resources` from the installed package, such as `importlib.resources.files("doctor_ros").joinpath("data", "jazzy.Dockerfile")`, and reads or materializes the resource through the `importlib.resources` API when a filesystem path is required. It never constructs a Dockerfile path relative to the repository, current working directory, source checkout, or `__file__` parent directories.

The running MCP server therefore resolves bundled Dockerfiles from the installed `doctor_ros` package even when started by `uvx` without a checkout. Docker and Podman selection, image verification, default-image build behavior, workspace layout detection, and build command sequencing remain the Build Service behavior specified below; only the source of the bundled Dockerfile changes to installed package resources.

## Components and Interfaces

The following are structured-Python interfaces. They describe the contract, not a required exact spelling.

```python
class SetupService(Protocol):
    def prepare(self, request: SetupRequest) -> SetupResult: ...

class AnalysisService(Protocol):
    def analyze(self, request: AnalysisRequest) -> AnalysisResult: ...

class MigrationService(Protocol):
    def migrate(self, request: MigrationRequest) -> MigrationResult: ...

class BuildService(Protocol):
    def build(self, request: BuildRequest) -> BuildResult: ...
```

Each service receives a repository root and explicit dependencies. The `analyze` operation is the setup entry point: when `.git/doctor-ros/state.yaml` does not exist, `AnalysisService` invokes `SetupService` before analysis. Later stages use the recorded `StageContext.migration_branch` as authoritative and never infer a migration branch from the current branch.

```python
@dataclass(frozen=True)
class StageContext:
    repository_root: Path
    source_branch: str
    migration_branch: str
    baseline_commit: str

@dataclass(frozen=True)
class ServiceResult:
    outcome: Literal["success", "failure", "incomplete"]
    diagnostics: tuple[Diagnostic, ...]
    migration_branch: str | None
    committed: bool
```

Before every later-stage operation, branch validation compares the active branch with `StageContext.migration_branch`. If they differ and the working tree is clean, the service automatically checks out the recorded Migration Branch. If the working tree is dirty, it fails before changing branches and reports every dirty path. A clean-tree check and the recorded branch check are repeated before generated artifacts or commits are written.

### Repository and Git ports

`GitRepository` exposes read operations for repository root, active branch, local branch names, status, and commit identifiers, plus operations for branch creation, checkout, commit, and restoration. The port returns a complete `RepositorySnapshot` before any mutation:

```python
@dataclass(frozen=True)
class RepositorySnapshot:
    root: Path
    active_branch: str
    local_branches: frozenset[str]
    head_commit: str
    staged_paths: tuple[str, ...]
    unstaged_paths: tuple[str, ...]
    untracked_paths: tuple[str, ...]
    tracked_file_hashes: Mapping[str, str]
    branch_heads: Mapping[str, str]
```

The Git adapter invokes the Git executable with an argument list, never a shell-built command string. It must report command, exit code, and stderr in diagnostics without exposing credentials or unrelated environment values.

`FileSystem` provides normalized repository-relative paths, atomic text/bytes writes, directory creation, existence checks, reads, and a snapshot/restore mechanism for rollback. Paths are rejected if they escape the repository root, except for explicitly allowed Git-internal state and build volumes.

All external operations use a platform-neutral `ProcessRunner.run(argv, cwd, env, timeout)` port. Arguments remain separate values, which prevents quoting differences between supported operating systems. `pathlib.Path` and `os.fspath` are used for paths; no shell-built command string is assumed. Git, Docker, Podman, and `colcon` are invoked directly as argv-based processes on every supported OS. The process runner records executable, argument-safe display command, exit code, stdout/stderr, and duration without echoing secrets. A missing executable, timeout, nonzero exit code, and canceled process are distinct diagnostic kinds.

## Data Models

The principal data models are `RepositorySnapshot`, `StageContext`, `FleetInterface`, `MigrationChange`, `TodoMarker`, `WorkspaceLayout`, `BuildConfiguration`, `BuildRequest`, `Diagnostic`, and `ServiceResult`. Their invariants are described in the component sections below.

## Repository setup and branch state handling (F0)

### State records

The authoritative local state is `.git/doctor-ros/state.yaml`. It is created only after the initial repository inspection succeeds and is never added to a Git commit. It is read by absolute path from the repository root, so it remains available after switching branches.

```yaml
schema_version: 1
source_branch: main
migration_branch: ros2-jazzy
baseline_commit: 0123456...
clean_working_tree: true
doctor_ros_created_branch: true
setup_outcome: success
```

The committed copy is `migration/migration-state.yaml` on the selected migration branch. It contains the same setup facts and is committed by the setup stage. The implementation must use the recorded `migration_branch` for all later stages, even if the operator starts a later command from another branch. Before a later stage runs, it automatically checks out the recorded branch when the current working tree is clean. If the current working tree is dirty, the stage fails without switching and reports every dirty path. A service must never silently write artifacts to another branch.

### Automatic setup during analyze

There is no separate setup command. When `analyze` starts and `.git/doctor-ros/state.yaml` does not exist, the Analysis Service invokes the setup workflow before inspecting ROS 1 inputs. If the state file exists, `analyze` validates and uses its recorded branch. The CLI and MCP both dispatch `analyze` directly to the Analysis Service; neither exposes setup as a command or tool.

### Setup algorithm

1. Resolve and validate the repository root.
2. Capture `RepositorySnapshot`, including active branch, all local branches, staged and unstaged tracked changes, untracked paths, and active HEAD.
3. If any affected path exists, return failure with the complete sorted path list. Do not write state, create branches, checkout, or modify files.
4. Select `ros2-jazzy` when it is absent. Create it at the captured HEAD and record `doctor_ros_created_branch: true`.
5. If `ros2-jazzy` exists, reuse it only when the local state file says Doctor ROS created it. Otherwise obtain an alternative branch name. The terminal CLI asks the operator interactively, or accepts `--branch <name>`. The Kiro agent asks the user in chat and passes the answer as a branch argument to the MCP tool; the MCP server never prompts. If no branch name is available and the CLI is not running in a terminal, return a diagnostic asking for `--branch` instead of waiting for input. Verify that the alternative is absent, then select and record it.
6. On any branch-operation failure, restore branch heads, active checkout, and workspace files to the captured snapshot. Return a selection failure and do not claim setup completed.
7. Write the local state file atomically, checkout the selected branch, write `migration/migration-state.yaml`, and commit the committed copy as a setup-stage commit. The commit must target only the selected migration branch.

The setup transaction uses a pre-mutation snapshot and a compensating rollback. A rollback failure is reported separately and is never hidden behind the original error.

## Analysis Service and Fleet Interface (F1)

### Analysis pipeline

The Analysis Service runs against the recorded migration branch but does not alter ROS 1 source files. It walks the workspace with deterministic path ordering and classifies detected files and declarations:

- source files, launch files, parameter files, and fleet configuration files;
- topics, services, actions, message types, QoS declarations, frame names, namespaces, and capabilities;
- maps and mission files;
- ROS 1 master topology declarations.

Python files are inspected with `ast`. C++ files are inspected with `tree-sitter-cpp`. XML launch and package files use a namespace-aware XML parser. YAML files use a safe YAML parser. An input that cannot be parsed is recorded as an unresolved analysis item; it does not discard previously successful records.

### Fleet Interface model

```python
@dataclass(frozen=True)
class InterfaceEndpoint:
    kind: Literal["topic", "service", "action"]
    name: str
    message_type: str | None
    qos: Mapping[str, str]
    robot_id: str | None
    scope: Literal["robot", "fleet"]
    source_location: SourceLocation

@dataclass(frozen=True)
class RobotInterface:
    robot_id: str
    namespace: str | None
    frames: tuple[str, ...]
    capabilities: Mapping[str, tuple[str, ...]]
    endpoints: tuple[InterfaceEndpoint, ...]
    source_locations: tuple[SourceLocation, ...]

@dataclass(frozen=True)
class FleetInterface:
    topology: Literal["shared_ros_master", "multiple_ros_masters", "unresolved"]
    robots: tuple[RobotInterface, ...]
    fleet_endpoints: tuple[InterfaceEndpoint, ...]
    fleet_configuration: tuple[FleetConfigRecord, ...]
```

Every endpoint records its message type when available, each declared QoS name and value, frame names, namespace, capability association, source location, and robot/fleet scope. A single robot is normalized to exactly one `RobotInterface`; fleet-scope records remain in `fleet_endpoints` and are not dropped.

A failure record has the input path or declaring location, failure reason, and unresolved field when a required field cannot be determined. The result is marked `incomplete` if any required item failed.

### Analysis artifacts and commit

The service writes exactly these generated analysis artifacts:

- `migration/analysis.md`: human-readable inventory, Fleet Interface summary, unresolved records, and outcome.
- `migration/analysis.json`: versioned machine-readable inventory and result.
- `migration/fleet/fleet-interface.yaml`: the normalized Fleet Interface.

No generated analysis report, log, or metadata is written outside `migration/`. The stage commit includes exactly these analysis artifacts plus pending changes already present on the migration branch, including Kiro TODO fixes. It commits on success, failure, or incomplete analysis, names the `analyze` stage and outcome, and leaves the migration branch clean. A failed analysis still preserves successful records and writes the failure details.

## Migration Service and deterministic rule engine (F2)

### Rule engine

The rule engine is an ordered registry of immutable rules. Each rule declares a stable Rule ID, input matcher, parser requirement, transformation function, and whether it can run automatically. The engine records the Rule ID every time a rule matches, including a TODO outcome.

Only these rule families are registered:

| Rule family | Parser/operation | Required behavior |
| --- | --- | --- |
| Python source | Python `ast` | Convert supported `rospy` usage to `rclpy`: a class whose methods use the node API becomes an `rclpy.node.Node` subclass named by the literal `rospy.init_node` name (script-style files get `rclpy.create_node`); private `~name` parameters read in `__init__` become declared ROS 2 parameters; `rospy.log*` calls use the node logger. Preserve unsupported constructs, including global parameters, parameters first read outside `__init__`, `<Srv>Response` classes, and calls with no node in scope. |
| C++ source | `tree-sitter-cpp` | Apply only renames that are correct in isolation: ROS 1 headers and `pkg::Msg` interface types (`pkg::msg::Msg`, `ConstPtr` → `ConstSharedPtr`). Constructs that depend on the ROS 2 node structure (`ros::NodeHandle`, publishers, subscriptions, services, parameters, logging macros, `tf`, `actionlib`, `ros::init`/`ros::spin`) are preserved byte-for-byte as TODO Markers whose reason names the ROS 2 replacement. No regex-based source interpretation. |
| Package metadata | XML model | Convert `package.xml` to format 3 with an `ament_cmake` build type, mapping ROS 1 dependencies to their ROS 2 packages (for example `rospy` → `rclpy`, `tf` → `tf2_ros`, `move_base_msgs` → `nav2_msgs`) and adding the `rosidl` generator, runtime, and group entries when the package generates interfaces. |
| CMake | structured line/token model | Convert catkin configuration to `ament_cmake`: mapped `find_package` calls, one `rosidl_generate_interfaces` call replacing `add_*_files`/`generate_messages`, `ament_target_dependencies` and type-support linking for C++ targets, ROS 2 install destinations, and `ament_package()`. |
| Python packaging | Python syntax/model | A ROS 1 catkin `setup.py` is preserved as a TODO: the package is converted to `ament_cmake` from its `CMakeLists.txt`, so rewriting `setup.py` as `ament_python` would give it two build types. |
| Interfaces | `.msg`/`.srv`/`.action` model | Keep definitions at their workspace path, generated by the package's `rosidl_generate_interfaces`; rename ROS 1 builtin types (`Header`, `time`, `duration`); report names ROS 2 rejects as TODOs. Unchanged definitions are reported `unchanged`. |
| Launch | namespace-aware XML model | Convert ROS 1 launch XML to ROS 2 launch XML while preserving args, remaps, namespaces, and params. A `<param name value>` outside `<node>` becomes `<set_parameter>`; a `<rosparam>` or file-loading `<param>` outside `<node>` is preserved as a TODO, because ROS 2 has no parameter server. |
| Navigation | action/API matcher | Convert supported actionlib `move_base` usage to Nav2 `NavigateToPose`. |
| Transforms | API matcher | Convert supported `tf` usage to `tf2_ros`. |
| QoS | declaration matcher | Map `queue_size` to Depth and `latch` to Transient Local. |

Parser failures are not permission to guess. The source is preserved, a TODO Marker is created, and the failure is reported. Rules do not use an LLM, network lookup, or fuzzy rewrite.

A rule reports `changed` only when it changed the file's bytes. A conversion that would produce source that does not run or compile in ROS 2 is not applied; the construct is preserved and reported as a TODO instead. Interfaces are not moved into a separate interfaces package because migration writes only in-place source replacements and files under `migration/`; a ROS 2 `ament_cmake` package can generate its own interfaces.

### Rule outcomes

```python
@dataclass(frozen=True)
class MigrationChange:
    rule_id: str
    source_path: str
    output_path: str
    status: Literal["changed", "unchanged", "todo"]
    reason: str | None
    robot_id: str | None

@dataclass(frozen=True)
class TodoMarker:
    rule_id: str
    source_path: str
    reason: str
    robot_id: str | None
```

A supported deterministic conversion writes the migrated source back to the original workspace path on the migration branch. `output_path` is that original source path. It does not write generated source into `migration/`. Reports, logs, metadata, and TODO records are stored only under `migration/`.

An unsupported or human-decision construct is copied byte-for-byte in the source file. The engine emits a TODO Marker with Rule ID, source path, and a reason identifying either the unchanged construct or the decision required. It never infers behavior for the construct. Unsupported and human-decision outcomes share the same preservation mechanism, with distinct reason values.

Every migration output retains the source robot's `robot_id` association from the Fleet Interface. A rule cannot attach an output to another robot because the rule context contains one immutable source association.

### Migration artifacts and commit

The service writes exactly:

- `migration/changes.md`: ordered human-readable changes, unchanged files, TODOs, Rule IDs, and outcome.
- `migration/changes.json`: the same information in a versioned schema.

Both reports list every converted source path, every unchanged source path, every TODO Marker, and every Rule ID applied during the request. The stage commit includes reports, in-place source replacements, allowed migration metadata, and pending migration-branch changes including Kiro TODO fixes. It commits on success, failure, or incomplete migration, names the `migrate` stage and outcome, never commits to the source or another branch, and leaves the migration branch clean.

## Build Service and Jazzy isolation (F3)

### Build configuration

```python
@dataclass(frozen=True)
class WorkspaceLayout:
    kind: Literal["catkin_workspace", "single_package"]
    package_name: str | None
    source_root: Path
    container_source_path: str

@dataclass(frozen=True)
class BuildConfiguration:
    runtime: Literal["docker", "podman"]
    image: str
    workspace_mount: Path
    environment: Mapping[str, str]
    output_mode: Literal["external_volume", "gitignored_paths"]
    workspace_layout: Literal["auto", "catkin_workspace", "single_package"]
    package_name: str | None

@dataclass(frozen=True)
class BuildRequest:
    context: StageContext
    configuration: BuildConfiguration
```

The default Jazzy image is prepared from the bundled `doctor_ros/data/jazzy.Dockerfile` resource when it is not already available locally. The Build Service obtains that resource through `importlib.resources`, materializes it only for the selected Docker or Podman build operation, and records the image-preparation operation. It does not use a repository-relative Dockerfile path. The Dockerfile remains based on `ros:jazzy`, includes `colcon`, and performs the required `apt-get update` and `rosdep update` preparation. A configured custom image is pulled or verified using the existing runtime adapter behavior.

The Build Service first validates the recorded migration branch, runtime selection, image value, workspace mount, output mode, and workspace layout settings. With `workspace_layout: "auto"`, it detects a catkin workspace when the repository contains a `src/` workspace directory and detects a single package from its package manifest. A catkin workspace's `src/` directory is mounted read-only at `/ws/src`. A single package is mounted read-only at `/ws/src/<package-name>` so `colcon` builds it from the standard workspace source location. The writable `build/`, `install/`, and `log/` outputs are mounted beside the source at `/ws/build`, `/ws/install`, and `/ws/log`, never inside the read-only mount, so the runtime can create their mount points. The detected `WorkspaceLayout`, package name, and container mount path are included in diagnostics and the build log. An explicit layout must agree with the detected repository structure.

It chooses one runtime adapter:

```python
class ContainerRuntime(Protocol):
    name: Literal["docker", "podman"]
    def pull_or_verify(self, image: str) -> None: ...
    def build_image(self, dockerfile: Path, image: str) -> None: ...
    def run_build(self, image: str, layout: WorkspaceLayout, env: Mapping[str, str]) -> tuple[ProcessResult, ProcessResult]: ...
```

The Docker adapter invokes only Docker for image preparation and builds. The Podman adapter invokes only Podman for image preparation and builds. Each records the selected runtime and configured image. When the configured default image is absent, `build_image` receives the materialized installed package resource and builds it with the selected runtime; custom images use `pull_or_verify` as before. The default output mode is an external container volume outside the repository. A gitignored mode is accepted only after verifying that `build/`, `install/`, and `log/` are ignored on the migration branch.

The container mounts the detected layout, sources the ROS 2 Jazzy environment, and first runs `rosdep install --from-paths src --ignore-src -y` inside the container. Only after rosdep succeeds does it run `colcon build`. Both steps run in the same long-lived container (started detached, each step run with `exec`, the container always removed afterwards), because the packages rosdep installs must still exist when colcon runs. A container that cannot start is an infrastructure failure, not a rosdep failure. The bundled Dockerfile keeps the apt package lists from `apt-get update` so the build-time `rosdep install` can resolve apt packages. The host does not need a ROS installation. Container paths and host paths are kept separate in the command model so a host path cannot leak into the Linux container command.

### Build-fix policy

The build service records the rosdep process result before deciding whether to invoke colcon. A rosdep nonzero result is a dependency diagnostic and is not classified as a code/build failure: the request is recorded as `incomplete`, colcon is skipped, and no automatic source or dependency fix is attempted for that request. The diagnostic is reported for dependency resolution. A colcon failure is handled separately by parsing diagnostics into a candidate dependency fix. An automatic fix is eligible only when it adds a missing dependency to `package.xml` or `CMakeLists.txt`. It records the fix before rerunning the rosdep-then-colcon sequence. It performs at most three automatic fix attempts for one request. It makes no other automatic source changes. Ineligible colcon failures and failures remaining after the third attempt are reported for Kiro to fix.

If runtime selection, image acquisition, workspace layout detection, or workspace mount setup fails, the service writes a diagnostic identifying the failing condition, configured value, and detected layout or package path when available, leaves migrated source files unchanged, and does not attempt a source rewrite. Dependency fixes are not attempted before the container and workspace layout are usable.

### Build log and commit

Each build request writes a versioned outcome under `migration/logs/` containing:

- success, failure, or incomplete outcome;
- configured image and selected runtime;
- recorded migration branch;
- detected workspace layout, package name when applicable, and container source path;
- rosdep install command and process result;
- the `colcon build` command and process result when rosdep succeeds;
- whether `build/`, `install/`, and `log/` were written to an external volume or verified gitignored paths;
- automatic-fix count from zero through three;
- every fix attempt in order, including the diagnostic that triggered it;
- all diagnostics and process results.

The build commit includes the outcome log, allowed dependency fixes, and pending changes already on the migration branch, including Kiro TODO fixes. It commits on every outcome, names the `build` stage and outcome, targets only the recorded migration branch, and leaves the branch clean. Container-generated build directories are not committed when they are in an external volume; if gitignored paths are used, only the committed log and allowed source/configuration fixes are staged.

## CLI adapter (F10)

The CLI uses `argparse` or an equivalent local parser with exactly these top-level commands:

```text
analyze
migrate
build
verify
fleet-config
deploy
```

Shared options include repository path, optional `--branch <name>` for selecting an alternative migration branch when setup runs automatically during `analyze`, migration branch/state selection where applicable, and machine-readable output selection. The parser rejects every other top-level command before service dispatch. Valid parsing does not import or initialize the MCP server and does not access language-model configuration.

Dispatch is direct:

- `analyze` calls `AnalysisService`, which invokes setup automatically when the local state file is absent.
- `migrate` calls `MigrationService`.
- `build` calls `BuildService`.
- `verify`, `fleet-config`, and `deploy` call the shared deterministic `ScopeStatusProvider`.

The last three commands do not claim implementation behavior beyond F0–F3 and F10. They return a stable Scope Status such as `out_of_scope_for_current_spec`, a success process result when the status provider completes, and the same output for repeated invocations with identical arguments and environment conditions.

CLI result mapping is explicit:

| Service/parser result | Process result | CLI output |
| --- | --- | --- |
| successful service outcome | zero | completed success and result data |
| incomplete service outcome | nonzero | incomplete outcome and diagnostics |
| service failure | nonzero | failed operation and diagnostics |
| parser failure | nonzero | parsing failure; not completed |
| scope-status success | zero | scope status; completed for the status query |

CLI error output goes to stderr; machine-readable result output goes to stdout. The CLI never invokes an MCP tool and never requires language-model credentials.

## Local uvx stdio MCP server (F10)

The `doctor-ros-mcp` distribution's `doctor-ros-mcp` console script starts the MCP server. It communicates over stdio using the MCP protocol and registers exactly these tool names:

```text
analyze, migrate, build, verify, fleet_config, deploy
```

The Power's `mcp.json` starts the installed server without cloning the repository:

```json
{
  "command": "uvx",
  "args": ["doctor-ros-mcp@<pinned-version>"]
}
```

`<pinned-version>` is a concrete release version in the checked-in Power configuration, not a floating latest selector. `uvx` installs the `doctor-ros-mcp` Python distribution into an isolated environment and executes its console script. The MCP server does not depend on a checkout, repository-relative imports, or repository-relative Dockerfile paths. The running server resolves `jazzy.Dockerfile` and future Dockerfiles through `importlib.resources` from the installed `doctor_ros` package.

The CLI is also available without repository cloning:

```text
uvx --from doctor-ros-mcp doctor-ros <command> [options]
```

`fleet_config` maps to the same scope-status provider as the CLI command `fleet-config`. The server translates tool arguments, including an optional branch argument for `analyze`, into the corresponding request model and calls the shared service directly. It does not prompt for a branch, spawn the CLI, import the CLI dispatch path, or call another adapter. When setup needs an alternative branch, the MCP caller supplies the branch argument; the Kiro agent obtains that value from the user in chat before invoking the tool. The CLI and MCP adapters can share request/result serializers and the scope-status provider, but not adapter control flow.

MCP tool results include a stable outcome, diagnostics, and serialized result data. Service success and failure map to corresponding MCP results. Scope tools return the same deterministic status and process-result outcome as the CLI for equivalent arguments. Missing language-model credentials are normal; no credential lookup is performed.

The packaging smoke test builds a wheel, starts the server with `uvx --from <built wheel> doctor-ros-mcp`, completes the stdio handshake, verifies the exact tool registration, and confirms that the running installed package can read the bundled Dockerfile through `importlib.resources`. The smoke test runs from outside the repository checkout so repository-relative resource access would fail. Tool registration and direct dispatch are unit-tested through a recording service container.

## Release design

A release candidate is built from the authoritative version in `src/doctor_ros/__about__.py` with Hatchling into both an sdist and a wheel. The release checks run in this order:

1. build the sdist and wheel;
2. run `twine check` against both artifacts;
3. publish the artifacts to TestPyPI;
4. install the TestPyPI distribution with `uvx`, using `uvx --from doctor-ros-mcp==<version> doctor-ros-mcp` and `uvx --from doctor-ros-mcp==<version> doctor-ros` as applicable;
5. rerun the installed-package stdio smoke test, including the bundled Dockerfile read check.

The project documents a GitHub Actions release workflow that runs tests and packaging checks, builds the sdist and wheel, and publishes to PyPI with trusted publishing when a version tag is pushed. The workflow verifies that the tag matches the authoritative package version and does not store a PyPI token. Real PyPI publication requires a separate explicit user go-ahead and is not performed by the implementation or by ordinary tests, builds, or TestPyPI validation.

## Artifact, path, and commit policy

The following path policy is enforced by a single `ArtifactPolicy` component:

| Stage | Generated artifacts |
| --- | --- |
| Setup | `migration/migration-state.yaml` plus local `.git/doctor-ros/state.yaml` outside commits |
| Analyze | exactly `migration/analysis.md`, `migration/analysis.json`, `migration/fleet/fleet-interface.yaml` |
| Migrate | exactly `migration/changes.md`, `migration/changes.json` |
| Build | outcome files under `migration/logs/` |

The policy rejects generated reports, logs, metadata, and similar files outside `migration/`. In-place migrated source files are the only stage-generated files allowed outside that directory. Git-internal state is the only allowed non-commit local state.

Every stage uses a common `StageCommitter`:

1. validate `StageContext.migration_branch`; if another branch is active and the working tree is clean, automatically checkout the recorded Migration Branch; if it is dirty, fail and report all dirty paths;
2. stage the stage artifacts and permitted source/configuration changes;
3. include pending changes already on that migration branch as required by the stage contract;
4. commit an outcome message containing the stage name and `success`, `failure`, or `incomplete`;
5. verify the working tree is clean;
6. return commit identifier and diagnostics.

The committer refuses to target the source branch or any branch other than the recorded migration branch. It does not amend or force-reset commits. If commit or clean-tree verification fails, it reports the failure and preserves the failure artifacts for diagnosis.

## Error Handling

### Recovery rules

Errors use structured diagnostics:

```python
@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    path: str | None = None
    configured_value: str | None = None
    stage: str | None = None
    cause: str | None = None
```

Error categories include dirty workspace, missing repository, branch mismatch, branch-operation failure, parser failure, unreadable input, unresolved field, artifact-policy violation, runtime unavailable, image unavailable, mount failure, build failure, dependency-fix rejection, commit failure, and process failure.

The services follow these rules:

- Automatically checkout the recorded Migration Branch before later-stage work when the current working tree is clean; when it is dirty, fail with the complete dirty-path list and do not switch branches.
- Never overwrite a source file after an unhandled parse or infrastructure error.
- Preserve successful analysis results when another input fails.
- Preserve unsupported migration constructs and emit TODOs instead of guessing.
- Write an outcome artifact and commit it for every analysis, migration, and build outcome when the migration branch is available.
- Use compensating rollback only for setup branch operations; do not reset user commits or discard unrelated pending migration-branch changes.
- Include affected paths and configured values in diagnostics where the requirement calls for them.
- Map failure to non-success process/MCP outcomes and never label a failed operation completed.

## Testing strategy

Use both example/integration tests and property-based tests. Property tests use at least 100 generated cases per property and carry a test tag in the form:

```text
Feature: ros1-to-ros2-migration, Property N: <property text>
```

Unit tests cover pure models, path policy, parser dispatch, rule outcomes, result mapping, package metadata, installed package-data loading, and adapter isolation. Git-related property tests use the fake `GitRepository` port with recording and failure-injecting implementations, so branch safety and rollback properties run without depending on host Git behavior. A small number of integration tests cover the real Git adapter, including repository snapshots, branch creation/checkout, commits, and clean-tree verification. Temporary repositories cover exact artifacts and stage commits where adapter integration is required. Runtime smoke/integration tests cover one Docker and one Podman execution where available. The packaging smoke test builds a wheel, runs `uvx --from <built wheel> doctor-ros-mcp` from outside the repository checkout, completes the stdio handshake, and confirms that the installed package reads the bundled Dockerfile through `importlib.resources`; the same test is rerun after TestPyPI installation. This is a single smoke test per packaging environment because it validates distribution and process wiring rather than a variable algorithm.

## Correctness Properties

*A correctness property is a behavior that must hold for every valid generated input. The properties below are the unique universal guarantees identified from the acceptance criteria; integration and smoke-only criteria are covered by the testing strategy rather than represented as property-based tests.*

### Property 1: Setup state preserves required facts

For all valid repository snapshots and selected migration branch names, serializing and reloading the authoritative state and committed state models preserves the source branch, selected migration branch, baseline commit, clean-working-tree result, and `doctor_ros_created_branch` flag, and both records identify the same migration branch.

**Validates: Requirements 1.1**

### Property 2: Dirty setup is non-mutating and complete

For any repository snapshot with at least one staged, unstaged, or untracked path, setup returns failure, reports every affected path, and leaves branch references and workspace files equal to the pre-setup snapshot.

**Validates: Requirements 1.3**

### Property 3: Branch selection honors ownership

For all clean repository branch inventories and local state records, setup reuses `ros2-jazzy` only when the state records that Doctor ROS created it; otherwise, a selected alternative is accepted only when no local branch has that name and the selected name is recorded.

**Validates: Requirements 1.5**

### Property 4: Branch-operation rollback restores the snapshot

For any clean repository snapshot and any injected failure point during branch selection, the setup service either completes the transaction or restores branch references and workspace files to the captured pre-operation snapshot and returns a selection failure.

**Validates: Requirements 1.6**

### Property 5: Analysis inventory is complete for detected items

For any source tree whose detectable items are known, the analysis result contains one record for every detected source file, launch file, parameter file, QoS declaration, topic, service, action, frame, map, mission file, and fleet configuration file, with its source path or declaring location and category.

**Validates: Requirements 2.1**

### Property 6: Fleet Interface preserves normalized communication data

For all generated robot and fleet declarations, Fleet Interface normalization preserves endpoint names and message types, QoS names and values, frame names, namespaces, capability associations, ROS 1 master topology, and robot/fleet scope without dropping fleet-level data.

**Validates: Requirements 2.2**

### Property 7: A single robot normalizes to a fleet of one

For any valid analysis containing exactly one robot and any fleet-scope interface data, the resulting Fleet Interface contains exactly one robot entry and retains every fleet-scope record.

**Validates: Requirements 2.3**

### Property 8: Partial analysis preserves successes and explains failures

For any mixture of readable/unreadable inputs and resolved/unresolved fields, analysis preserves every successful record, records each failure with location, reason, and unresolved field when applicable, and marks the result incomplete whenever a required item failed.

**Validates: Requirements 2.4**

### Property 9: Fleet configuration records are total

For any detected set of fleet configuration files, each file has exactly one analysis record containing either its detected format or an unresolved format with the reason detection failed.

**Validates: Requirements 2.6**

### Property 10: The rule engine is deterministic and allow-listed

For any supported or unsupported source construct, repeated execution with the same source and rule registry produces the same output, applies only the listed deterministic rule families, uses `ast` for Python and `tree-sitter-cpp` for C++, and records a stable Rule ID for every applied rule.

**Validates: Requirements 3.1**

### Property 11: Migration is idempotent

For any source tree that has already been migrated by the deterministic rule registry, running migration again produces no source changes, no `changed` entries, and no new inferred behavior beyond stable unchanged or previously recorded TODO outcomes.

**Validates: Requirements 3.1**

### Property 12: Launch migration preserves interface declarations

For any valid ROS 1 launch input, migration preserves the set of declared argument names and values, remaps, namespaces, and parameter assignments in the ROS 2 launch output, even when their serialized ordering changes.

**Validates: Requirements 3.1**

### Property 13: Migration changes use in-place source paths and safe artifacts

For all deterministic rule changes, every `changed` entry contains a Rule ID, original source path, and that same workspace path as output path, while every generated report, log, metadata, and similar artifact passes the `migration/` path policy.

**Validates: Requirements 3.2**

### Property 14: Unsupported and decision-required constructs remain unchanged

For any construct that no deterministic rule can transform or that requires a human decision, migration preserves the original content byte-for-byte, emits a TODO Marker containing Rule ID, source path, and a reason, and produces no inferred replacement.

**Validates: Requirements 3.3, 3.4**

### Property 15: Migration output keeps its source robot association

For any Fleet Interface containing multiple robots and any source output generated from one robot, every resulting migration change and TODO retains exactly that source robot's association and cannot be associated with another robot.

**Validates: Requirements 3.5**

### Property 16: Build fixes are eligible, ordered, and bounded

For any generated sequence of build failures and candidate fixes, the Build Service applies only dependency additions to `package.xml` or `CMakeLists.txt`, records each eligible fix before retrying, and performs no more than three automatic fix attempts for the request.

**Validates: Requirements 4.4**

### Property 17: Infrastructure failures preserve migrated source

For any configured runtime, image, and workspace mount where runtime use, image acquisition, or mount setup fails, the Build Service returns a diagnostic naming the failing condition and configured value and leaves the migrated source snapshot unchanged.

**Validates: Requirements 4.5**

### Property 18: CLI command surface is exact

For any candidate top-level command name, the CLI accepts it if and only if it is one of `analyze`, `migrate`, `build`, `verify`, `fleet-config`, or `deploy`; every other name produces a parsing failure.

**Validates: Requirements 5.1**

### Property 19: CLI parsing is locally isolated

For all syntactically valid CLI argument combinations, parsing succeeds without accessing a Language Model Service or invoking an MCP Tool.

**Validates: Requirements 5.2**

### Property 20: CLI service dispatch maps outcomes directly

For any valid `analyze`, `migrate`, or `build` invocation and any service success or failure result, the CLI calls only the corresponding shared service and maps success to a success process result and failure to a non-success process result.

**Validates: Requirements 5.3**

### Property 21: Scope commands are deterministic

For any valid `verify`, `fleet-config`, or `deploy` invocation, repeating the invocation with identical arguments and unchanged environment conditions returns the same Scope Status and process-result outcome.

**Validates: Requirements 5.4**

### Property 22: CLI errors are not completion

For any malformed CLI input or in-scope service failure, the CLI returns a non-success process result, identifies the parsing or failed operation, and does not report the operation as completed or access a Language Model Service or MCP Tool.

**Validates: Requirements 5.5, 5.6**

### Property 23: MCP tool registration is exact and direct

For all MCP server constructions, the registered tool set is exactly `analyze`, `migrate`, `build`, `verify`, `fleet_config`, and `deploy`, and each in-scope tool invocation calls its shared service or scope provider directly without calling the CLI.

**Validates: Requirements 6.1, 6.2, 6.3**

### Property 24: CLI and MCP wrappers are independent

For any of the six operations and any valid invocation, the selected adapter calls the shared service or Scope Status provider directly and never calls the other adapter.

**Validates: Requirements 6.4**

### Property 25: MCP results are repeatable and credential-free

For any accepted MCP tool invocation against unchanged workspace state, repeating the invocation produces the same Scope Status or service-result outcome, without reading Language Model Service credentials or accessing a Language Model Service.

**Validates: Requirements 6.5, 6.6**

## Requirement mapping

| Requirements | Design sections |
| --- | --- |
| 1.1–1.6 | Repository setup and branch state handling; Artifact, path, and commit policy; Properties 1–4 |
| 2.1–2.6 | Analysis Service and Fleet Interface; Analysis artifacts and commit; Properties 5–9 |
| 3.1–3.6 | Migration Service and deterministic rule engine; Migration artifacts and commit; Properties 10–12 and 14–15; Property 13 for artifact paths; integration tests for stage commits |
| 4.1–4.6 | Build Service and Jazzy isolation, including workspace layout and rosdep sequencing; Build-fix policy; Build log and commit; Properties 16–17; integration tests for 4.1–4.3 and 4.6 |
| 5.1–5.6 | CLI adapter; Error handling and recovery; Properties 18–22 |
| 6.1–6.6 | Local uvx stdio MCP server; CLI/MCP boundary rules; Properties 23–25 |

No design element claims behavior for F4–F9 or AWS services.
