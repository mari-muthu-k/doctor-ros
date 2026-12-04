<p align="center">
  <img src="https://raw.githubusercontent.com/mari-muthu-k/doctor-ros/757f913b2aad34b8cdd1e54e95cc0de870915642/assets/doctor-ros-mark.svg" alt="Doctor ROS logo" width="96" height="96">
</p>


# Doctor ROS

A Kiro Power that moves ROS 1 robot fleets to ROS 2 Jazzy and Open-RMF, one robot at a time, while the rest of the fleet keeps working.

[Demo video](https://www.youtube.com/watch?v=IxATtixeNKM) · [doctor-ros-mcp on PyPI](https://pypi.org/project/doctor-ros-mcp/) · [Example fleets](https://github.com/mari-muthu-k/example-fleets) · Apache-2.0 · Built for Kiroween 2026

| Before: ROS 1 | After: ROS 2 with Open-RMF |
|:---:|:---:|
| <img src="assets/ros1-collision.gif" alt="Two ROS 1 carts deadlock in a narrow hospital corridor in Gazebo" width="400"> | <img src="assets/ros2-after-compressed.gif" alt="Two carts on ROS 2 with Open-RMF take turns through the hospital corridor in Gazebo" width="400"> |
| Two ROS 1 carts meet head-on in a one-lane corridor and deadlock. | Open-RMF's traffic schedule sends one cart through while the other waits. |

## Why

ROS 1's last release, Noetic, reached end of life in May 2025, yet warehouses, hospitals and factories still run robot fleets on it, with no security fixes, no new drivers and no path to modern tooling. Moving to ROS 2 is slow, specialist work, and a live fleet can't go offline while you do it. ROS 1 also has no fleet layer: each robot plans alone, so robots sharing a corridor can deadlock. Open-RMF's traffic schedule solves that, and it runs on ROS 2.

## What it does

Install the Power in Kiro, open a ROS 1 workspace and ask Kiro to migrate the fleet. Six stages run through the Power's MCP server. Rules do the mechanical conversion, and Kiro handles the judgment calls.

1. **Analyze**: scans packages, launch files and compose robots, and checks dependencies against ROS 2 Jazzy.
2. **Migrate**: converts rospy, launch files, Gazebo, catkin and Docker. Unsafe spots become TODOs for Kiro.
3. **Build**: compiles in a Jazzy container and fails if any ROS 1 is left.
4. **Verify**: runs each robot on ROS 1 and ROS 2 in Gazebo and compares the node graph and goals. A hook lets Kiro repair failures, up to 3 attempts.
5. **Fleet config**: turns the fleet's rules, including corridor traffic rules, into Open-RMF config and a nav graph.
6. **Deploy**: writes bridge and DDS/QoS settings and a one-robot-at-a-time rollout plan.

Each stage writes a **patient chart** (`migration/patient-chart.html`): diagnosis per package, open TODOs, build result and a verdict per robot. Say "open the doctor ros dashboard" and Kiro starts a local dashboard with every fleet, its ROS status, live robots, the chart and Kiro credits spent.

Everything lands on a migration branch, so your ROS 1 code stays untouched. Deterministic code does the conversion, and Kiro never writes Open-RMF files by hand: it fills in a fleet profile and a generator produces the config.

<img src="assets/doctor-ros-architecture.png" alt="Doctor ROS architecture diagram" width="640">

## Quick start

The fastest test is `warehouse_fleet`: two small ROS 1 robots sharing one doorway. It runs headless with no GPU and no display. You need Kiro, git, Docker with Compose v2 and [uv](https://docs.astral.sh/uv/) (the Power starts its MCP server with `uvx`).

**1. Get the fleet and run the ROS 1 baseline** (read the logs from a second terminal).

```bash
# install uv, then restart Kiro (Windows: powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex")
curl -LsSf https://astral.sh/uv/install.sh | sh

git clone https://github.com/mari-muthu-k/example-fleets.git
cd example-fleets/warehouse_fleet
GUI=false docker compose up --build         # PowerShell: $env:GUI="false"; docker compose up --build
docker logs -f warehouse_fleet_picker_bot   # "goal reached" or "goal FAILED" per leg
docker compose down
```

**2. Install the Power.** Open the `example-fleets` folder in Kiro, then Powers, Add Custom Power, Import power from GitHub, paste `https://github.com/mari-muthu-k/doctor-ros` and press Try power.

**3. Ask Kiro**, one at a time:

- "Migrate warehouse_fleet to ROS 2"
- "Fill the fleet profile and generate the Open-RMF config"
- "Verify and roll out the fleet"
- "Open the doctor ros dashboard"

Results land on the `ros2-jazzy` branch: the patient chart in `migration/patient-chart.html` and the Open-RMF files in `migration/fleet/rmf/`.

**No Kiro?** The mechanical steps run from the terminal:

```bash
cd warehouse_fleet
for s in analyze migrate build; do uvx --from doctor-ros-mcp==2.0.0 doctor-ros $s --yes; done
```

`hospital_fleets`, the fleet in the demo video, is the complex one: a big world, an NVIDIA GPU for Gazebo in Docker, and slow simulation. See [Example fleets](#example-fleets).

## How Kiro is used

Doctor ROS was built with Kiro and is used through Kiro.

- **Specs**: 13 specs in `.kiro/specs`, 8 feature and 5 bugfix. The bugfix specs came from Kiro's PR reviews, with regression tests written first.
- **Steering**: `requirement-spec-preparation.md` (manual, with stop points so Kiro waits for review after requirements, design and tasks), `release.md` (manual, ships a version on `#release release X`) and `dev.kiro/steering/doctor-ros-rules.md` (ships with the Power).
- **Power**: 4 skills (`migrate-fleet`, `fill-fleet-profile`, `roll-out-fleet`, `open-dashboard`), steering, a hook and an `mcp.json` pinned to the PyPI release.
- **Hook**: `verify-self-repair` runs after each `verify` call and sends Kiro back to repair failing robots, up to 3 attempts each.
- **MCP**: `doctor-ros-mcp` (6 offline tools, on PyPI) does the conversion. Context7 gives Kiro current ROS 2, Nav2 and Gazebo docs.
- **Property-based testing**: 80 Hypothesis properties inside a suite of over 1,500 tests.
- **Sub-agents and background jobs** ran spec tasks, servers and tests.

## Install as a Kiro Power

This repository is the Power. It follows the Agent Plugins format that Kiro Powers use:

- `plugin.json`: the manifest and activation keywords
- `mcp.json`: starts the MCP server with `uvx doctor-ros-mcp==<version>`
- `skills/`: `migrate-fleet`, `fill-fleet-profile`, `roll-out-fleet` and `open-dashboard`
- `dev.kiro/steering/doctor-ros-rules.md`: the Doctor ROS rules
- `dev.kiro/hooks/verify-self-repair.json`: the bounded verify self-repair hook
- `assets/doctor-ros-mark.svg`: the Doctor ROS logo

In Kiro, open the Powers panel, choose **Add Custom Power**, then **Import power from GitHub** with the repository URL (or **Import power from a folder** with a local clone). `uv` must be installed for `uvx`.

The Kiro docs do not yet describe how a Power ships steering files or hooks. If the Agent Hooks panel does not list "Doctor ROS verify self-repair" after you install the Power, copy `dev.kiro/hooks/verify-self-repair.json` into your workspace's `.kiro/hooks/` folder. If the rules are not applied, copy `dev.kiro/steering/doctor-ros-rules.md` into `.kiro/steering/`. The same rules are also in the `migrate-fleet` skill.

With this Power, Kiro keeps its messages short: results in one line plus a few bullets, and one precise question when it needs a decision.
The rule is in the steering file, in every skill and in the MCP server's `initialize` instructions.

## Updating the power

After you update the power to a new release, the MCP server can fail to connect for up to about 10 minutes, because `uvx` still uses its cached PyPI index, which does not list the new version. If the server shows an error after an update, run this once:

```
uvx --refresh --from doctor-ros-mcp==<version> doctor-ros --help
```

Then click **Retry** on the server in the MCP servers panel.

## Example fleets

Example ROS 1 fleets for trying the Power live in a separate repository, [mari-muthu-k/example-fleets](https://github.com/mari-muthu-k/example-fleets). They are separate on purpose: if they sat inside this repository, Kiro would be migrating the Power's own code while using it. This repository includes the fleets as a git submodule at `examples/` for development only.

- **`warehouse_fleet`** (start here): `picker_bot` and `packer_bot` share one 0.8 m doorway in a 10 x 6 m room. Each plans on its own with `move_base`. It runs headless with no GPU and takes a few minutes to try.
- **`hospital_fleets`** (the demo video): `linen_bot` and `meal_bot` share one narrow corridor in the AWS RoboMaker hospital world, where only one robot fits at a time. On plain ROS 1 with no traffic control they deadlock, and a `corridor_watch` node logs deadlocks, collisions and aborted goals. It is the "before" for the Open-RMF traffic demo. It needs an NVIDIA GPU with the NVIDIA container toolkit for Gazebo in Docker, and its simulation is slow.

The dashboard tests read fleets from `examples/` or from the folder in `DOCTOR_ROS_EXAMPLE_FLEETS`, and skip when neither is there.

Clone with the submodule, or fetch it into an existing checkout:

```text
git clone --recurse-submodules https://github.com/mari-muthu-k/doctor-ros.git
git submodule update --init examples
```

To test the Power, open the example-fleets repository as its own workspace in Kiro and install the Power there. `examples/` is not shipped: the wheel and source archive contain only `src/doctor_ros` (plus tests and metadata in the source archive), `.kiroignore` excludes it from the Power, and the release workflow checks out without submodules.

## Reference

The sections below document the Power in detail.

## Test the Power against a local checkout

To try unreleased code, point your own workspace MCP settings (not this repository's `mcp.json`) at a local checkout. The server command is `uvx --from <local doctor-ros path> doctor-ros-mcp`, which in MCP settings looks like this:

```json
{
  "mcpServers": {
    "doctor-ros": {
      "command": "uvx",
      "args": ["--from", "<local doctor-ros path>", "doctor-ros-mcp"]
    }
  }
}
```

For the CLI, run it from the checkout with `uv run doctor-ros analyze <fleet folder>` (and `migrate`, `build`, `verify`, `fleet-config`, `deploy` the same way).

The `mcp.json` shipped with the Power pins `doctor-ros-mcp==2.0.0` and is not changed by this. Installing the Power still starts the released server.

## Dashboard

The dashboard is a local web page that lists your fleets with their live status, shows each fleet's report and patient chart, and shows Kiro credits per fleet.

In Kiro, say "open the doctor ros dashboard". The `open-dashboard` skill starts it in the background and gives you the link. To start it yourself, run this in the fleet folder:

```text
uvx --from doctor-ros-mcp doctor-ros start
```

Or install it once with `uv tool install doctor-ros-mcp` and then run `doctor-ros start`.

- `-r <folder>` serves another folder. Fleets are found up to two levels down.
- `--port <port>` changes the port (default 8765).
- It listens only on `127.0.0.1` and is read-only: it changes nothing in your repository.
- It needs a release of `doctor-ros-mcp` that includes the dashboard. With an older release, `start` is an invalid choice.

What it shows:

- **Fleets:** every fleet under the folder, with its stack (ROS 2 once the migration branch has a `migrate: success` commit, otherwise ROS 1), its live status, and the robots running according to `docker compose ps` (unknown when Docker is not reachable).
- **Fleet page tabs:**
  - Report and Patient chart: read from the migration branch with git (no checkout) and shown in a sandboxed frame.
  - Kiro credits: see below.
  - Open-RMF: the live map, goals and robot edits come in the next phase.
- **Kiro credits:** kept per fleet in `.git/doctor-ros/fleets/<fleet>-<id>/credits.yaml` (`.git/doctor-ros/credits.yaml` when the fleet is the repository root). The file is outside the working tree, so it is never committed. The first time you open the fleet page, Doctor ROS creates it with a commented template. Add one entry per stage:

```yaml
entries:
  - date: "2024-01-15"
    stage: "analyze"
    credits: 12.50
    note: "initial scan"
```

## Context7 documentation lookups

Kiro reads current ROS 2, Nav2, Gazebo with `ros_gz`, and `ros2_control` documentation through the `context7` MCP server in `mcp.json`. It does this before it resolves a migration TODO marker or replaces a package. Only Kiro uses Context7. `analyze`, `migrate` and `build` never call it.

Context7 works without an account or a key. If Context7 reports a rate limit, add your own API key as described below.

To add an API key:

1. Get a key at https://context7.com.
2. Open your own MCP settings in Kiro (not this repository's `mcp.json`).
3. Add a `headers` entry to the `context7` server: `"Authorization": "Bearer <your key>"`.
4. Save the settings and reconnect the server.

The key is never stored in this repository.

## Jazzy dependency snapshot

Doctor ROS ships a Jazzy snapshot: the list of packages in the `ros/rosdistro` jazzy release file and the noble rosdep keys. It is package data in `src/doctor_ros/data/jazzy-snapshot.json`, so it works without a network. The Snapshot Date is 2026-11-30.

To refresh it, run this in a checkout (it needs a network):

```text
uv run python dev/generate_jazzy_snapshot.py
```

What uses it:

- **analyze** adds a "jazzy dependencies" table to `migration/analysis.md` and `migration/analysis.json`. Each dependency is `workspace`, `renamed`, `on jazzy`, `system key`, `vendored` or `not on jazzy`, with the Snapshot Date and a count per class.
- **migrate** renames dependencies in `package.xml` and `CMakeLists.txt` with a rename table (for example `move_base` to `nav2_bringup`). Renames that need configuration work get a TODO marker with a link to the documentation.
- **build** lists all missing rosdep keys at once, instead of stopping at the first one.

`analyze`, `migrate` and `build` stay deterministic and offline: they never call Context7, and they read the snapshot, not the network.

## Conversion

`analyze` and `migrate` report `success` only when nothing is left to resolve, and `incomplete` otherwise. `analyze` counts unresolved names and lists each one. `migrate` counts open TODO markers. TODO markers are rescanned at the start of each stage, so a resolved marker is not reported open. Topics built with `%`, `.format` or f-strings over loop variables and parameters are reported as templates such as `/{cart}/amcl_pose` and are not counted as unresolved.

`migrate` converts:

- **Python:** `rospy` to `rclpy` for time and duration, sleep (on the node clock), `Rate`, shutdown calls, `wait_for_message`, service clients, `ROSInterruptException` and `ServiceException`, and `anonymous` `init_node`. The default `queue_size` becomes depth 10, with a note. Blocking nodes spin in a `MultiThreadedExecutor` on a background thread. The `move_base` `SimpleActionClient` becomes a `NavigateToPose` `ActionClient`. `gazebo_msgs` model states map to `ros_gz` equivalents, otherwise a TODO names both. Unsupported constructs stay in place with a TODO.
- **Launch:** each `.launch` becomes a `.launch.xml` in the same package, and references to the old name are rewritten. This covers includes, `rosparam`, `use_sim_time` (`set_parameter`), `robot_state_publisher`, the `gazebo_ros` world to a `ros_gz_sim` `gz_sim` include, `spawn_model` to `ros_gz_sim create`, and `map_server`, `amcl` and `move_base` to Nav2 with a generated Nav2 params file. `move_base` keys with no Nav2 mapping are reported and omitted. A file that fails to convert stays unchanged with a TODO.
- **Gazebo Harmonic:** URDF, xacro and world files lose Gazebo Classic plugins, and one `ros_gz_bridge` YAML (`cmd_vel`, `odom`, `tf`, `scan`, `clock`) is generated per robot. A file that cannot be parsed stays unchanged and is reported.
- **Dockerfile and compose:** Jazzy base image, `ros-noetic-*` to `ros-jazzy-*`, `catkin` to `colcon`. Compose files lose `roscore` and `ROS_MASTER_URI`, and `roslaunch` becomes `ros2 launch`.

### Vendored dependencies

Some packages have no Jazzy release and are carried by Doctor ROS from a source table in `src/doctor_ros/data/vendored_sources.py`. The first entry is `aws_robomaker_hospital_world`, pinned to a commit with an overlay that removes the Gazebo Classic and pip requirements, fetches the Fuel models and sets `GZ_SIM_RESOURCE_PATH`. `migrate` writes `fleet.repos` from the table when the fleet depends on a vendored package, and `analyze` and `migrate` show those packages as `vendored`, not `not on jazzy`. An entry can also carry a ROS 1 source (`ros1_branch`, `ros1_commit`, same repository). `verify` clones it into the Noetic baseline workspace before `rosdep` and `catkin_make`, and clones and overlays the Jazzy source into the verify workspace the same way `build` does.

## Build

`build` runs `rosdep install` and `colcon build` in one Jazzy container. Before colcon it clones each vendored package at its pinned commit and applies the overlay; a failure stops the build and names the package and the step. After colcon succeeds, `build` checks the fleet in the same container: `py_compile` on its Python files, a scan for leftover `rospy`, `actionlib` and `tf` (not `tf2`) in Python, `package.xml`, `CMakeLists.txt` and launch files, a parse of every launch file, and `rosdep` for build and exec keys with vendored packages counted as workspace packages. All failures are listed with path and line. `build` reports `success` only when colcon exits 0 and all four checks pass, so success means the fleet is converted. The scan also flags ROS 1 commands (`roscore`, `rosrun`, `roslaunch`, `rosservice`, `rostopic`, `rospack`, `rosparam`) left in a Dockerfile or compose file under the fleet source. Because the container only compiles, `rosdep install` installs build-time dependencies only (`build`, `buildtool`, `build_export`, `buildtool_export` and `test`). Runtime `exec_depend` packages are not installed, and the resolve step still reports missing runtime keys.

Each step has a 1800-second limit. To change it, set `DOCTOR_ROS_BUILD_TIMEOUT` (seconds) in the environment of the MCP server or CLI, for example `DOCTOR_ROS_BUILD_TIMEOUT=3600`. A value that is not a positive number is ignored. A timeout is reported as a `process_timeout` diagnostic that names the step and the limit.

## Verify: per-robot launch and scenario

`verify` starts each robot from its compose service (`package`, launch file and `key:=value` arguments, for example `robot.launch name:=linen_bot x:=-5.00`). The launch files and arguments are recorded in `migration/baseline/<robot_id>/topics.yaml` under `launch` (`ros1`, `ros2`, `ros1_args`, `ros2_args`), and `launch.ros2` follows the launch renames in `migration/changes.json`. A robot without a compose service falls back to the first launch file by name. Edit `topics.yaml` to override.

`inputs.yaml` `scenario` takes two optional fields for a robot launch that spawns the cart and runs its own localization and navigation:

```yaml
scenario:
  world_launch:                 # launch that brings up the world and the map
    ros1: launch/hospital_sim.launch
    ros2: launch/hospital_sim.launch.xml
  robot_spawns_itself: true     # skip the harness spawn and Nav2 bringup
```

With them, the harness starts `world_launch` instead of the bare world, does not spawn the robot or start `nav2_bringup`, and waits for the robot's own `move_base` (ROS 1) or `navigate_to_pose` (ROS 2). `world_launch` replaces the `classic_world`, `harmonic_world` and `map` files, and `robot_spawns_itself` replaces `robot_model`. Without the fields nothing changes.

Gazebo Harmonic renders headless with software rendering (Xvfb and Mesa llvmpipe in the jazzy-sim image). If the lidar topic does not appear within 60 s, the scenario is UNRESOLVED with a `gazebo` reason. Rebuild the `doctor-ros-noetic` and `doctor-ros-jazzy-sim` images after updating, since their Dockerfiles changed.

## Open-RMF mode

`fleet_config` also writes what Open-RMF needs to drive the fleet, into `migration/fleet/rmf/` next to `fleet_adapter.yaml`:

- `fleet_manager.py`: the HTTP fleet manager that `rmf_demos_fleet_adapter` calls. It sends each robot's trip to that robot's Nav2 `navigate_to_pose` action, cancels it on stop, and reads the pose from `amcl_pose` (or from TF with `fleet_manager.pose_source: tf`). With no battery topic it reports `fleet_manager.default_battery` (100).
- `dispatch.py`: sends go_to_place tasks.
- `docker-compose.rmf.yml`: a compose override with the traffic schedule, the task dispatcher, the fleet manager and the `rmf_demos` fleet adapter.
- a `fleet_manager` section in `fleet_adapter.yaml` that the manager and the adapter share.

Start RMF mode by adding the override to the fleet's own compose project. Run it from the repository root, with your base compose file first:

```
docker compose -f docker-compose.yaml -f migration/fleet/rmf/docker-compose.rmf.yml up
```

The services use `doctor-ros-rmf-demo:latest` (set `DOCTOR_ROS_RMF_IMAGE` to use another image) and pass `RMW_IMPLEMENTATION` and the Zenoh variables through from your shell or `.env`, plus `migration/deploy/dds/fleet.env` when `deploy` has written it. Doctor ROS sets no RMW. Set `DOCTOR_ROS_MIGRATION_DIR` if `migration/` is not under the compose project directory. The `required: false` form of `env_file` needs Docker Compose 2.24 or newer.

In RMF mode Open-RMF decides where the robots go, so the fleet's own mission and task runners must stay idle. `fleet_config` finds the compose services whose launch file starts a mission, task, trip, job, patrol or route runner node. The override sets `DOCTOR_ROS_RMF_MODE=1` and `DOCTOR_ROS_RMF_DISABLE_NODES=<node names>` on those services and removes nothing. `migrate` already adds `unless="$(env DOCTOR_ROS_RMF_MODE 0)"` to every runner `<node>` of the ROS 2 XML launch files, so without the variable the runners start as before and in RMF mode they stay off. A runner in a Python launch file, or one with its own `if`/`unless`, is reported as `rmf_runner_not_gated` and needs the condition by hand.

Send a task with one `robot=waypoint` argument per trip. All trips are published together with the same start time, and the waypoint names are checked against the nav graph first:

```
docker compose -f docker-compose.yaml -f migration/fleet/rmf/docker-compose.rmf.yml exec rmf-fleet-manager \
  python3 /rmf/dispatch.py <robot>=<waypoint> <robot>=<waypoint>
```

A bare `<waypoint>` lets Open-RMF choose the robot. `--dry-run` prints the task requests without sending them.

## Fleets in a subfolder

A fleet can live in a subfolder of a larger Git repository, for example `example-fleets/hospital_fleets`. Doctor ROS then asks for confirmation before it changes anything:

- **MCP:** the tool returns the outcome `subfolder_confirmation_required` with the Git top level, the fleet prefix and the migration branch. Confirm with the user, then call the same tool again with `confirm_subfolder: true`.
- **CLI:** the command asks a `y/N` question on a terminal. Pass `--yes` (or `-y`) to confirm in advance. When the CLI is not interactive and `--yes` is missing, it prints the same outcome and exits with code 1 without changing anything.

Details:

- State is stored under `<git dir>/doctor-ros/`, keyed by the fleet folder, so it is never written inside the fleet folder.
- Version 0.1.0 could leave a stray `.git` folder in the fleet subfolder. You can delete it yourself. Doctor ROS never reads it for state and never deletes it.
- There is one migration branch per fleet folder, and only one branch is checked out per repository. Fleets in the same repository are migrated one after another.
- Commits include only paths under the fleet folder.
- Paths passed to `fleet_config` (`--config` on the CLI) must stay inside the fleet folder.

## Release process

The authoritative version is `src/doctor_ros/__about__.py` (`__version__`). Hatchling reads that value for both distributions. Update it before a release. `plugin.json` (`version`), the `doctor-ros-mcp==<version>` pin in `mcp.json` and the `uvx --from doctor-ros-mcp==<version>` command in `skills/open-dashboard/SKILL.md` must carry the same version, and `tests/test_power_package.py` fails if any of them differs from `__about__.py`. The `version` in each skill's front matter is not checked, so update it by hand. Run the checks below, and create a tag whose name is `v<version>`.

Run the release checks from a clean checkout:

```text
uv run pytest
uv build
uv run --with twine twine check dist/doctor_ros_mcp-<version>.tar.gz dist/doctor_ros_mcp-<version>-py3-none-any.whl
```

Inspect both artifacts before uploading them. Confirm that the metadata contains the expected version, `Requires-Python: >=3.10`, the `PyYAML`, `tree-sitter` and `tree-sitter-cpp` runtime dependencies, exactly the `doctor-ros` and `doctor-ros-mcp` console scripts, and `doctor_ros/data/jazzy.Dockerfile`. The package-data check must cover both the wheel and source archive.

A release candidate can be uploaded to TestPyPI after a TestPyPI account and upload credentials are available. The distribution name may need to be registered there first:

```text
uv publish --publish-url https://test.pypi.org/legacy/ dist/doctor_ros_mcp-<version>.tar.gz dist/doctor_ros_mcp-<version>-py3-none-any.whl
```

From a directory outside this checkout, install and exercise the candidate with the TestPyPI index and the public index as a dependency fallback:

```text
uvx --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ --from doctor-ros-mcp==<version> doctor-ros-mcp
uvx --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ --from doctor-ros-mcp==<version> doctor-ros verify --json
```

Send an MCP `initialize` request followed by `tools/list` to the first command and verify the six tools `analyze`, `migrate`, `build`, `verify`, `fleet_config`, and `deploy`. In the same outside-checkout environment, verify that `from doctor_ros.resources import read_jazzy_dockerfile` returns content containing `FROM ros:jazzy`, `rosdep update`, and `colcon`. These checks prove that stdio startup and installed package resources do not depend on a repository checkout.

`.github/workflows/release.yml` runs the test suite, builds both artifacts, checks them with Twine, and verifies the pushed `v<version>` tag against `__about__.py`. A separate `publish` job, which runs only on a manual `workflow_dispatch` run (a tag push runs the checks but does not publish) and is the only job allowed to request an OIDC identity token, publishes to PyPI with the trusted-publishing action; no PyPI token is stored. Configure the trusted publisher on PyPI with the workflow `release.yml` and the GitHub environment `pypi`, and create that environment in the repository settings, before starting the publish run. This repository does not claim any additional hosted deployment service.

Do not publish to real PyPI as part of ordinary development or TestPyPI validation. A real PyPI release requires explicit approval after the TestPyPI smoke checks pass. The `0.1.0` real-PyPI `uvx` check is intentionally a separate post-approval step.