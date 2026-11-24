   # Doctor ROS

   A Kiro Power that moves ROS 1 robot fleets to ROS 2 Jazzy and Open-RMF,
   one robot at a time, while the rest of the fleet keeps working.

   **Status:** pre-alpha, under active development for the Kiroween 2026 hackathon.
   The local MCP server and the `doctor-ros` CLI expose `analyze`, `migrate` and `build`
   for ROS 1 Noetic packages. Migration converts what it can deterministically and reports
   every remaining change as a TODO; `verify`, `fleet-config` and `deploy` are not implemented yet.

   ## Planned
   - Analyze ROS 1 code and the fleet interface
   - Rule-based migration to ROS 2 Jazzy on a separate branch
   - Build and verify in Docker or Podman
   - Open-RMF fleet configuration and a robot-by-robot rollout plan

   Repository: https://github.com/mari-muthu-k/doctor-ros
   License: Apache-2.0

## Release process

The authoritative version is `src/doctor_ros/__about__.py` (`__version__`). Hatchling reads that value for both distributions. Update it before a release, run the checks below, and create a tag whose name is `v<version>`.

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

`.github/workflows/release.yml` runs the test suite, builds both artifacts, checks them with Twine, and verifies the pushed `v<version>` tag against `__about__.py`. A separate `publish` job, which runs only for tags and is the only job allowed to request an OIDC identity token, publishes to PyPI with the trusted-publishing action; no PyPI token is stored. Configure the trusted publisher on PyPI with the workflow `release.yml` and the GitHub environment `pypi`, and create that environment in the repository settings, before pushing a release tag. This repository does not claim any additional hosted deployment service.

Do not publish to real PyPI as part of ordinary development or TestPyPI validation. A real PyPI release requires explicit approval after the TestPyPI smoke checks pass. The `0.1.0` real-PyPI `uvx` check is intentionally a separate post-approval step.
