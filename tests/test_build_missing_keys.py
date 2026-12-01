"""BuildService: the Missing_Keys_List stops colcon and is reported (task 5.3)."""

from __future__ import annotations

import json
from pathlib import Path

from doctor_ros.domain.models import BuildConfiguration, BuildRequest, StageContext
from doctor_ros.ports.containers import BuildRun
from doctor_ros.ports.process import ProcessResult
from doctor_ros.services.build import BuildService

from test_build import FakeGit, FakeRuntime


def _workspace(root: Path) -> None:
    for name, deps in (("pkg_a", ("move_base", "amcl")), ("pkg_b", ("move_base", "ghost_lib"))):
        folder = root / "src" / name
        folder.mkdir(parents=True)
        tags = "".join(f"<depend>{dep}</depend>" for dep in deps)
        (folder / "package.xml").write_text(
            f'<package format="2"><name>{name}</name>{tags}</package>\n', encoding="utf-8"
        )


def _resolve(*missing: str, exit_code: int = 1, stdout: str | None = None) -> ProcessResult:
    errors = "".join(f"ERROR: no rosdep rule for '{key}'\n" for key in missing)
    return ProcessResult(
        "docker", ("exec", "resolve"), 0,
        stdout=stdout if stdout is not None else f"rosdep_resolve_exit={exit_code}\n",
        stderr=errors,
    )


class GatedRuntime(FakeRuntime):
    """Honors ``resolve_gate`` like the real runtime and records which steps ran."""

    def __init__(self, resolves, colcon_results=((0, ""),)):
        super().__init__()
        self.resolves = list(resolves)
        self.colcon_results = list(colcon_results)
        self.calls = 0
        self.rosdep_installs = 0
        self.colcon_runs = 0

    def run_build(self, image, layout, env, resolve_gate=None, **kwargs):
        index = self.calls
        self.calls += 1
        resolve = self.resolves[min(index, len(self.resolves) - 1)]
        if resolve is not None and resolve_gate is not None and not resolve_gate(resolve):
            skipped = ProcessResult("docker", (), None)
            return BuildRun(skipped, skipped, resolve)
        self.rosdep_installs += 1
        self.colcon_runs += 1
        code, stderr = self.colcon_results[min(index, len(self.colcon_results) - 1)]
        return BuildRun(
            ProcessResult("docker", ("run", "rosdep"), 0),
            ProcessResult("docker", ("run", "colcon"), code, stderr=stderr),
            resolve,
        )


def _build(root: Path, runtime):
    git = FakeGit(root)
    result = BuildService(git, container_runtime=runtime).build(
        BuildRequest(
            StageContext(root, "main", "ros2-jazzy", "baseline"),
            BuildConfiguration("docker", "custom:jazzy", root),
        )
    )
    return result, json.loads((root / "migration/logs/build.json").read_text(encoding="utf-8"))


def test_missing_keys_skip_colcon_and_are_reported_in_log_and_result(tmp_path):
    _workspace(tmp_path)
    runtime = GatedRuntime([_resolve("move_base", "ghost_lib")])
    result, payload = _build(tmp_path, runtime)

    assert result.outcome == "failure"
    assert runtime.colcon_runs == 0 and runtime.rosdep_installs == 0
    assert result.fix_attempts == 0
    assert [(i["package"], i["rosdep_key"]) for i in payload["missing_keys"]] == [
        ("pkg_a", "move_base"), ("pkg_b", "ghost_lib"), ("pkg_b", "move_base"),
    ]
    assert payload["missing_keys"][1] == {"package": "pkg_b", "rosdep_key": "ghost_lib"}
    assert payload["missing_keys"][0]["ros2_target"] == "nav2_bringup"
    assert result.data["missing_keys"] == payload["missing_keys"]
    assert "missing_keys_unavailable" not in payload
    assert "colcon" not in payload


def test_unparsable_resolve_falls_back_to_existing_path_and_records_reason(tmp_path):
    _workspace(tmp_path)
    bad = ProcessResult("docker", ("exec", "resolve"), 0, stdout="rosdep_resolve_exit=1\n", stderr="boom")
    runtime = GatedRuntime([bad], colcon_results=[(1, "compiler error")])
    result, payload = _build(tmp_path, runtime)

    assert runtime.colcon_runs == 1
    assert payload["missing_keys_unavailable"] is True
    assert payload["reason"] and result.data["missing_keys_unavailable"] is True
    assert result.data["reason"] == payload["reason"]
    assert "missing_keys" not in payload
    assert any(d.code == "unsupported_build_failure" for d in result.diagnostics)
    assert result.outcome == "failure"


def test_runtime_without_resolve_step_uses_existing_path(tmp_path):
    _workspace(tmp_path)
    runtime = GatedRuntime([None])
    result, payload = _build(tmp_path, runtime)
    assert runtime.colcon_runs == 1 and result.outcome == "success"
    assert payload["missing_keys_unavailable"] is True and payload["reason"]


def test_empty_list_runs_colcon_and_existing_automatic_fixes(tmp_path):
    # One package, so the dependency fix has a single permitted source file.
    (tmp_path / "package.xml").write_text(
        '<package format="2"><name>robot</name></package>\n', encoding="utf-8"
    )
    ok = _resolve(exit_code=0)
    failure = (1, 'Could not find a package configuration file provided by "extra_dep"')
    runtime = GatedRuntime([ok], colcon_results=[failure, (0, "")])
    result, payload = _build(tmp_path, runtime)

    assert runtime.colcon_runs == 2
    assert result.outcome == "success" and result.fix_attempts == 1
    assert "missing_keys" not in payload and "missing_keys_unavailable" not in payload
    assert "extra_dep" in (tmp_path / "package.xml").read_text(encoding="utf-8")


def test_resolve_step_needs_no_network():
    from doctor_ros.ports.containers import ROSDEP_RESOLVE_COMMAND

    assert "rosdep update" not in ROSDEP_RESOLVE_COMMAND
    assert "curl" not in ROSDEP_RESOLVE_COMMAND and "wget" not in ROSDEP_RESOLVE_COMMAND
