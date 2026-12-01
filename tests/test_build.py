from __future__ import annotations

import json
from pathlib import Path

import pytest

from doctor_ros.domain.models import BuildConfiguration, BuildRequest, StageContext
from doctor_ros.ports.containers import BuildRun
from doctor_ros.ports.process import ProcessResult
from doctor_ros.services.build import (
    BuildService,
    DEFAULT_JAZZY_IMAGE,
    WorkspaceLayoutDetector,
)


class FakeGit:
    def __init__(self, root: Path):
        self.root = root
        self.branch = "ros2-jazzy"
        self.branches = {"main", "ros2-jazzy"}
        self.staged = []
        self.messages = []

    def active_branch(self):
        return self.branch

    def local_branches(self):
        return frozenset(self.branches)

    def dirty_paths(self):
        return ()

    def stage(self, paths):
        self.staged.append(tuple(paths))

    def commit(self, message):
        self.messages.append(message)
        return "build-commit"

    def is_clean(self):
        return True


class FakeRuntime:
    name = "docker"

    def __init__(self, *, image_present=True, rosdep=0, colcon=0):
        self.image_present_result = ProcessResult("docker", ("image", "inspect"), 0 if image_present else 1)
        self.rosdep = rosdep
        self.colcon = colcon
        self.resolve_stderr = ""
        self.image_builds = []
        self.build_calls = []

    def image_present(self, image):
        return self.image_present_result

    def pull_or_verify(self, image):
        return self.image_present_result

    def build_image(self, dockerfile, image):
        self.image_builds.append((Path(dockerfile), image))
        return ProcessResult("docker", ("build", image), 0)

    def run_build(self, image, layout, env, **kwargs):
        self.build_calls.append((image, layout, dict(env), kwargs))
        return BuildRun(
            ProcessResult("docker", ("run", "rosdep"), self.rosdep, stdout="rosdep out", duration_seconds=0.1),
            ProcessResult("docker", ("run", "colcon"), self.colcon, stdout="colcon out", duration_seconds=0.2),
            ProcessResult("docker", ("run", "resolve"), 0, stdout="rosdep_resolve_exit=0\n", stderr=self.resolve_stderr),
        )


def context(root: Path) -> StageContext:
    return StageContext(root, "main", "ros2-jazzy", "baseline")


def package(root: Path, name: str = "robot") -> None:
    (root / "package.xml").write_text(
        f'<package format="2"><name>{name}</name></package>\n', encoding="utf-8"
    )


def test_layout_detector_handles_single_package_and_catkin_workspace(tmp_path):
    package(tmp_path)
    single = WorkspaceLayoutDetector(tmp_path).detect(tmp_path)
    assert single.kind == "single_package"
    assert single.package_name == "robot"
    assert single.container_source_path == "/ws/src/robot"

    workspace = tmp_path / "workspace"
    (workspace / "src" / "robot").mkdir(parents=True)
    (workspace / "src" / "robot" / "package.xml").write_text(
        '<package><name>robot</name></package>\n', encoding="utf-8"
    )
    catkin = WorkspaceLayoutDetector(workspace).detect(workspace)
    assert catkin.kind == "catkin_workspace"
    assert catkin.container_source_path == "/ws/src"


def test_build_uses_installed_resource_for_missing_default_image_and_commits_log(tmp_path):
    package(tmp_path)
    runtime = FakeRuntime(image_present=False)
    git = FakeGit(tmp_path)
    service = BuildService(git, container_runtime=runtime)
    result = service.build(
        BuildRequest(
            context(tmp_path),
            BuildConfiguration("docker", DEFAULT_JAZZY_IMAGE, tmp_path, {"CI": "1"}),
        )
    )
    assert result.outcome == "success"
    assert result.committed
    assert runtime.image_builds
    assert runtime.image_builds[0][0].name == "jazzy.Dockerfile"
    assert "FROM ros:jazzy" in runtime.image_builds[0][0].read_text(encoding="utf-8")
    assert git.messages == ["build: success"]
    assert (tmp_path / "migration/logs/build.json").is_file()
    assert runtime.build_calls[0][2] == {"CI": "1"}


def test_build_records_nonzero_colcon_and_preserves_source(tmp_path):
    package(tmp_path)
    source = tmp_path / "node.py"
    source.write_text("original\n", encoding="utf-8")
    runtime = FakeRuntime(colcon=23)
    git = FakeGit(tmp_path)
    result = BuildService(git, container_runtime=runtime).build(
        BuildRequest(context(tmp_path), BuildConfiguration("docker", "custom:jazzy", tmp_path))
    )
    assert result.outcome == "failure"
    assert result.committed
    assert source.read_text(encoding="utf-8") == "original\n"
    assert any(item.code == "build_process_failed" for item in result.diagnostics)
    assert git.messages == ["build: failure"]


def test_rosdep_failure_is_incomplete_and_skips_colcon_semantically(tmp_path):
    package(tmp_path)
    runtime = FakeRuntime(rosdep=7)
    git = FakeGit(tmp_path)
    result = BuildService(git, container_runtime=runtime).build(
        BuildRequest(context(tmp_path), BuildConfiguration("docker", "custom:jazzy", tmp_path))
    )
    assert result.outcome == "incomplete"
    assert result.committed
    assert any(item.code == "dependency_resolution_failed" for item in result.diagnostics)
    assert git.messages == ["build: incomplete"]


def test_gitignored_output_mode_requires_all_three_output_paths(tmp_path):
    package(tmp_path)
    (tmp_path / ".gitignore").write_text("build/\ninstall/\nlog/\n", encoding="utf-8")
    runtime = FakeRuntime()
    result = BuildService(FakeGit(tmp_path), container_runtime=runtime).build(
        BuildRequest(
            context(tmp_path),
            BuildConfiguration("docker", "custom:jazzy", tmp_path, output_mode="gitignored_paths"),
        )
    )
    assert result.outcome == "success"
    assert runtime.build_calls[0][3]["output_mode"] == "gitignored_paths"


def test_default_resource_is_read_without_repository_relative_lookup():
    from doctor_ros.resources import read_jazzy_dockerfile

    assert "rosdep update" in read_jazzy_dockerfile()


class ContainerRecordingRunner:
    """Process fake for the real Docker/Podman adapters.

    ``run --detach`` prints a container id like the real CLIs; every other
    command succeeds unless its bash command contains ``fail_on``.
    """

    def __init__(self, *, start_exit: int = 0, fail_on: str | None = None):
        self.calls = []
        self.start_exit = start_exit
        self.fail_on = fail_on

    def run(self, argv, **kwargs):
        argv = tuple(argv)
        self.calls.append((argv, kwargs))
        if argv[1] == "run":
            stdout = "c0ffee\n" if self.start_exit == 0 else ""
            return ProcessResult(argv[0], argv[1:], self.start_exit, stdout=stdout, stderr="" if self.start_exit == 0 else "mount failed")
        exit_code = 1 if self.fail_on and self.fail_on in argv[-1] else 0
        return ProcessResult(argv[0], argv[1:], exit_code, duration_seconds=0.01)


def test_docker_runtime_runs_rosdep_and_colcon_in_one_container(tmp_path):
    from doctor_ros.ports.containers import DockerRuntime

    package(tmp_path)
    runner = ContainerRecordingRunner()
    runtime = DockerRuntime(runner)
    layout = WorkspaceLayoutDetector(tmp_path).detect(tmp_path)
    runtime_result = runtime.run_build(
        "custom:jazzy", layout, {"BUILD_PROFILE": "test"},
        workspace_mount=tmp_path, output_mode="external_volume", timeout=12,
    )
    rosdep, colcon = runtime_result
    assert rosdep.succeeded and colcon.succeeded
    commands = [call[0] for call in runner.calls]
    # One long-lived container: start, rosdep, colcon, then always remove it,
    # so packages installed by rosdep still exist when colcon runs.
    assert [command[1] for command in commands] == ["run", "exec", "exec", "exec", "rm"]
    assert runtime_result.resolve is not None and runtime_result.resolve.succeeded
    start = commands[0]
    assert start[0:4] == ("docker", "run", "--detach", "--rm")
    assert start[-3:] == ("custom:jazzy", "sleep", "infinity")
    assert any("readonly" in value and str(tmp_path) in value for value in start)
    assert "BUILD_PROFILE=test" in start
    assert commands[1][:5] == ("docker", "exec", "c0ffee", "bash", "-lc")
    assert "rosdep keys --from-paths src --ignore-src" in commands[1][-1]
    assert "rosdep install" not in commands[1][-1]  # the resolve exec precedes the install exec
    assert "rosdep_resolve_exit=$resolve_rc" in commands[1][-1]
    assert "rosdep install --from-paths src --ignore-src -y" in commands[2][-1]
    assert "colcon build" in commands[3][-1]
    assert commands[4] == ("docker", "rm", "--force", "c0ffee")
    assert all(str(tmp_path) not in command[-1] for command in commands[1:4])


def test_rosdep_install_only_installs_build_time_dependency_types(tmp_path):
    from doctor_ros.ports.containers import DockerRuntime

    package(tmp_path)
    runner = ContainerRecordingRunner()
    DockerRuntime(runner).run_build(
        "custom:jazzy", WorkspaceLayoutDetector(tmp_path).detect(tmp_path), {}, workspace_mount=tmp_path,
    )
    install = next(argv[-1] for argv, _ in runner.calls if "rosdep install" in argv[-1])
    for kind in ("build", "buildtool", "build_export", "buildtool_export", "test"):
        assert f"--dependency-types {kind} " in install + " "
    assert "--dependency-types exec" not in install


def test_rosdep_failure_skips_colcon_and_still_removes_the_container(tmp_path):
    from doctor_ros.ports.containers import DockerRuntime

    package(tmp_path)
    runner = ContainerRecordingRunner(fail_on="rosdep install")
    rosdep, colcon = DockerRuntime(runner).run_build(
        "custom:jazzy", WorkspaceLayoutDetector(tmp_path).detect(tmp_path), {}, workspace_mount=tmp_path,
    )
    assert not rosdep.succeeded
    assert colcon.exit_code is None and "skipped" in colcon.stderr
    assert [call[0][1] for call in runner.calls] == ["run", "exec", "exec", "rm"]
    assert [call[0][-1] for call in runner.calls[1:3]][0].count("rosdep resolve") == 1


def test_resolve_script_keeps_hostile_keys_out_of_the_shell(tmp_path):
    """Keys come from `rosdep keys` output; they must reach rosdep only as argv."""
    import shutil
    import subprocess

    from doctor_ros.ports.containers import ROSDEP_RESOLVE_BODY

    bash = shutil.which("bash")
    if bash is None or subprocess.run([bash, "-c", "xargs --version"], capture_output=True).returncode != 0:
        pytest.skip("needs bash with GNU xargs")
    # Relative paths only: the script runs with cwd=tmp_path so this also works
    # under Git-for-Windows bash, which cannot take drive-letter PATH entries.
    marker = tmp_path / "pwned"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    keys = tmp_path / "keys.txt"
    log = tmp_path / "argv.txt"
    hostile = ["x; touch pwned", "$(touch pwned)", "`touch pwned`", "a b'c\"d", "-h"]
    keys.write_text("\n".join(hostile) + "\n", encoding="utf-8", newline="\n")
    fake = bindir / "rosdep"
    fake.write_text(
        '#!/bin/bash\n'
        'if [ "$1" = keys ]; then cat keys.txt; exit 0; fi\n'
        'printf "%s\\n" "$@" > argv.txt\n'
        "echo \"ERROR: no rosdep rule for 'a'\" >&2; exit 1\n",
        encoding="utf-8", newline="\n",
    )
    fake.chmod(0o755)
    completed = subprocess.run(
        [bash, "-c", 'export PATH="$PWD/bin:$PATH"; ' + ROSDEP_RESOLVE_BODY],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert not marker.exists()
    assert log.read_text(encoding="utf-8").splitlines() == ["resolve", "--", *hostile]
    assert "no rosdep rule for 'a'" in completed.stderr
    assert completed.stdout.strip().endswith("rosdep_resolve_exit=123")


def test_resolve_script_does_not_call_resolve_for_an_empty_key_list(tmp_path):
    import shutil
    import subprocess

    from doctor_ros.ports.containers import ROSDEP_RESOLVE_BODY

    bash = shutil.which("bash")
    if bash is None or subprocess.run([bash, "-c", "xargs --version"], capture_output=True).returncode != 0:
        pytest.skip("needs bash with GNU xargs")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "rosdep"
    fake.write_text('#!/bin/bash\n[ "$1" = keys ] && exit 0\necho resolve-called >&2\nexit 9\n', encoding="utf-8", newline="\n")
    fake.chmod(0o755)
    completed = subprocess.run(
        [bash, "-c", 'export PATH="$PWD/bin:$PATH"; ' + ROSDEP_RESOLVE_BODY],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert "resolve-called" not in completed.stderr
    assert completed.stdout.strip() == "rosdep_resolve_exit=0"


def test_container_that_cannot_start_is_an_infrastructure_error(tmp_path):
    from doctor_ros.ports.containers import DockerRuntime

    package(tmp_path)
    runner = ContainerRecordingRunner(start_exit=125)
    with pytest.raises(RuntimeError, match="could not be started: mount failed"):
        DockerRuntime(runner).run_build(
            "custom:jazzy", WorkspaceLayoutDetector(tmp_path).detect(tmp_path), {}, workspace_mount=tmp_path,
        )
    assert [call[0][1] for call in runner.calls] == ["run"]


def test_podman_runtime_uses_podman_for_all_container_argv(tmp_path):
    from doctor_ros.ports.containers import PodmanRuntime

    package(tmp_path)
    runner = ContainerRecordingRunner()
    runtime = PodmanRuntime(runner)
    layout = WorkspaceLayoutDetector(tmp_path).detect(tmp_path)
    assert runtime.pull_or_verify("custom:jazzy").succeeded
    runtime.run_build("custom:jazzy", layout, {}, workspace_mount=tmp_path)

    assert runner.calls
    assert all(call[0][0] == "podman" for call in runner.calls)
    assert all("docker" not in call[0] for call in runner.calls)


def test_single_package_mount_targets_standard_container_source_and_gitignored_outputs(tmp_path):
    from doctor_ros.ports.containers import DockerRuntime

    package(tmp_path, "medical_bot")
    runner = ContainerRecordingRunner()
    runtime = DockerRuntime(runner)
    layout = WorkspaceLayoutDetector(tmp_path).detect(tmp_path)
    runtime.run_build(
        "custom:jazzy",
        layout,
        {},
        workspace_mount=tmp_path,
        output_mode="gitignored_paths",
    )

    argv = runner.calls[0][0]
    mounts = [argv[index + 1] for index, value in enumerate(argv[:-1]) if value == "--mount"]
    assert any("dst=/ws/src/medical_bot" in mount and "readonly" in mount for mount in mounts)
    assert any(f"src={tmp_path / 'build'}" in mount and "dst=/ws/build" in mount for mount in mounts)
    assert any(f"src={tmp_path / 'install'}" in mount and "dst=/ws/install" in mount for mount in mounts)
    assert any(f"src={tmp_path / 'log'}" in mount and "dst=/ws/log" in mount for mount in mounts)
    # Bind-mount sources must exist before the runtime is asked to mount them.
    assert all((tmp_path / output).is_dir() for output in ("build", "install", "log"))


def test_catkin_workspace_source_is_mounted_beside_the_writable_outputs(tmp_path):
    from doctor_ros.ports.containers import DockerRuntime

    (tmp_path / "src" / "robot_a").mkdir(parents=True)
    package(tmp_path / "src" / "robot_a", "robot_a")
    runner = ContainerRecordingRunner()
    layout = WorkspaceLayoutDetector(tmp_path).detect(tmp_path)
    DockerRuntime(runner).run_build("custom:jazzy", layout, {}, workspace_mount=tmp_path)

    argv = runner.calls[0][0]
    mounts = [argv[index + 1] for index, value in enumerate(argv[:-1]) if value == "--mount"]
    # The read-only source must not be /ws itself: the writable /ws/build,
    # /ws/install and /ws/log mount points cannot be created inside it.
    assert f"type=bind,src={tmp_path / 'src'},dst=/ws/src,readonly" in mounts
    assert not any("dst=/ws," in mount or mount.endswith("dst=/ws") for mount in mounts)
    assert any("dst=/ws/build" in mount for mount in mounts)


def test_default_image_inspection_timeout_is_diagnostic_and_does_not_build(tmp_path):
    package(tmp_path)

    class TimeoutRuntime(FakeRuntime):
        def __init__(self):
            super().__init__()
            self.image_present_result = ProcessResult(
                "docker", ("image", "inspect"), None, timed_out=True, stderr="deadline"
            )

    runtime = TimeoutRuntime()
    result = BuildService(FakeGit(tmp_path), container_runtime=runtime).build(
        BuildRequest(context(tmp_path), BuildConfiguration("docker", DEFAULT_JAZZY_IMAGE, tmp_path))
    )

    assert result.outcome == "failure"
    assert any(item.code == "process_timeout" for item in result.diagnostics)
    assert not runtime.image_builds
    payload = json.loads((tmp_path / "migration/logs/build.json").read_text(encoding="utf-8"))
    assert payload["image_operations"][0]["result"]["timed_out"] is True


class RosdepTimeoutRuntime(FakeRuntime):
    def run_build(self, image, layout, env, **kwargs):
        self.build_calls.append((image, layout, dict(env), kwargs))
        return BuildRun(
            ProcessResult("docker", ("exec", "rosdep"), None, timed_out=True, stderr="deadline"),
            ProcessResult("docker", ("run", "colcon"), None, stderr="colcon skipped"),
            ProcessResult("docker", ("run", "resolve"), 0, stdout="rosdep_resolve_exit=0\n"),
        )


def _build_with(tmp_path, runtime, **service_args):
    package(tmp_path)
    return BuildService(FakeGit(tmp_path), container_runtime=runtime, **service_args).build(
        BuildRequest(context(tmp_path), BuildConfiguration("docker", "custom:jazzy", tmp_path))
    )


def test_build_timeout_defaults_to_1800_and_reads_the_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("DOCTOR_ROS_BUILD_TIMEOUT", raising=False)
    runtime = FakeRuntime()
    _build_with(tmp_path, runtime)
    assert runtime.build_calls[0][3]["timeout"] == 1800.0

    monkeypatch.setenv("DOCTOR_ROS_BUILD_TIMEOUT", "5400")
    runtime = FakeRuntime()
    _build_with(tmp_path, runtime)
    assert runtime.build_calls[0][3]["timeout"] == 5400.0


def test_invalid_build_timeout_environment_falls_back_to_default(tmp_path, monkeypatch):
    for value in ("soon", "0", "-5", ""):
        monkeypatch.setenv("DOCTOR_ROS_BUILD_TIMEOUT", value)
        runtime = FakeRuntime()
        _build_with(tmp_path, runtime)
        assert runtime.build_calls[0][3]["timeout"] == 1800.0


def test_rosdep_timeout_reports_only_process_timeout_with_step_and_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCTOR_ROS_BUILD_TIMEOUT", "90")
    result = _build_with(tmp_path, RosdepTimeoutRuntime())

    codes = [item.code for item in result.diagnostics]
    assert "dependency_resolution_failed" not in codes
    timeout = next(item for item in result.diagnostics if item.code == "process_timeout")
    assert "rosdep install" in timeout.message and "90" in timeout.message
    payload = json.loads((tmp_path / "migration/logs/build.json").read_text(encoding="utf-8"))
    assert "dependency_resolution_failed" not in json.dumps(payload["diagnostics"])
    assert "process_timeout" in json.dumps(payload["diagnostics"])


def test_colcon_timeout_diagnostic_names_step_and_limit(tmp_path, monkeypatch):
    monkeypatch.delenv("DOCTOR_ROS_BUILD_TIMEOUT", raising=False)
    result = _build_with(tmp_path, ScriptedRuntime([(None, "deadline")]))
    timeout = next(item for item in result.diagnostics if item.code == "process_timeout")
    assert "colcon build" in timeout.message and "1800" in timeout.message


class ScriptedRuntime(FakeRuntime):
    def __init__(self, colcon_results, *, rosdep_results=None):
        super().__init__()
        self.colcon_results = list(colcon_results)
        self.rosdep_results = list(rosdep_results or [0] * len(self.colcon_results))
        self.calls = 0

    def run_build(self, image, layout, env, **kwargs):
        index = self.calls
        self.calls += 1
        rosdep = self.rosdep_results[min(index, len(self.rosdep_results) - 1)]
        colcon = self.colcon_results[min(index, len(self.colcon_results) - 1)]
        self.build_calls.append((image, layout, dict(env), kwargs))
        return BuildRun(
            ProcessResult("docker", ("run", "rosdep"), rosdep),
            ProcessResult(
                "docker",
                ("run", "colcon"),
                colcon[0],
                stderr=colcon[1],
                timed_out=colcon[0] is None and colcon[1] == "deadline",
            ),
            ProcessResult("docker", ("run", "resolve"), 0, stdout="rosdep_resolve_exit=0\n"),
        )


def missing_package(name):
    return (1, f'Could not find a package configuration file provided by "{name}"')


@pytest.mark.parametrize("fix_count", [0, 1, 2, 3])
def test_bounded_dependency_fix_loop_records_order_and_cap(tmp_path, fix_count):
    package(tmp_path)
    dependency_names = ["dep_one", "dep_two", "dep_three", "dep_four"]
    failures = [missing_package(name) for name in dependency_names]
    # A successful final run follows exactly fix_count eligible failures.
    runtime = ScriptedRuntime(failures[:fix_count] + [(0, "")])
    result = BuildService(FakeGit(tmp_path), container_runtime=runtime).build(
        BuildRequest(context(tmp_path), BuildConfiguration("docker", "custom:jazzy", tmp_path))
    )
    assert result.outcome == "success"
    assert result.fix_attempts == fix_count
    assert runtime.calls == fix_count + 1
    payload = json.loads((tmp_path / "migration/logs/build.json").read_text(encoding="utf-8"))
    assert [item["attempt"] for item in payload["fix_attempts"]] == list(range(1, fix_count + 1))
    assert payload["automatic_fix_attempts"] == fix_count
    source = (tmp_path / "package.xml").read_text(encoding="utf-8")
    assert all(name in source for name in dependency_names[:fix_count])


def test_three_attempt_bound_stops_without_a_fourth_fix(tmp_path):
    package(tmp_path)
    runtime = ScriptedRuntime([missing_package(name) for name in ("a_dep", "b_dep", "c_dep", "d_dep")])
    git = FakeGit(tmp_path)
    result = BuildService(git, container_runtime=runtime).build(
        BuildRequest(context(tmp_path), BuildConfiguration("docker", "custom:jazzy", tmp_path))
    )
    assert result.outcome == "failure"
    assert result.fix_attempts == 3
    assert runtime.calls == 4
    assert any(item.code == "automatic_fix_limit_reached" for item in result.diagnostics)
    assert git.messages == ["build: failure"]


def test_unsupported_ambiguous_and_infrastructure_failures_never_retry(tmp_path):
    package(tmp_path)
    cases = [
        ([(1, "compiler error")], "unsupported_build_failure"),
        ([(1, "Package first_dep not found; Package second_dep not found")], "ambiguous_build_failure"),
        ([(None, "deadline")], "process_timeout"),
    ]
    for colcon_results, diagnostic_code in cases:
        runtime = ScriptedRuntime(colcon_results)
        if diagnostic_code == "process_timeout":
            runtime.colcon_results = [(None, "deadline")]
        result = BuildService(FakeGit(tmp_path), container_runtime=runtime).build(
            BuildRequest(context(tmp_path), BuildConfiguration("docker", "custom:jazzy", tmp_path))
        )
        assert runtime.calls == 1
        assert result.fix_attempts == 0
        assert any(item.code == diagnostic_code for item in result.diagnostics)


def test_rosdep_failure_is_not_classified_as_a_build_fix(tmp_path):
    package(tmp_path)
    runtime = ScriptedRuntime([missing_package("unused")], rosdep_results=[7])
    result = BuildService(FakeGit(tmp_path), container_runtime=runtime).build(
        BuildRequest(context(tmp_path), BuildConfiguration("docker", "custom:jazzy", tmp_path))
    )
    assert result.outcome == "incomplete"
    assert result.fix_attempts == 0
    assert runtime.calls == 1
    assert "unused" not in (tmp_path / "package.xml").read_text(encoding="utf-8")


def test_fix_commit_includes_only_log_and_permitted_dependency_source(tmp_path):
    package(tmp_path)
    runtime = ScriptedRuntime([missing_package("nav2_msgs"), (0, "")])
    git = FakeGit(tmp_path)
    result = BuildService(git, container_runtime=runtime).build(
        BuildRequest(context(tmp_path), BuildConfiguration("docker", "custom:jazzy", tmp_path))
    )
    assert result.committed
    staged = set(git.staged[-1])
    assert staged == {"migration/logs/build.json", "package.xml"}
    assert result.data["permitted_changed_source_paths"] == ["package.xml"]
    attempt = result.data["fix_attempts"][0]
    assert attempt["rule_id"] == "build.dependency.package_xml"
    assert attempt["source_path"] == "package.xml"
    assert attempt["source_location"]["line"] >= 1
    assert attempt["before_sha256"] != attempt["after_sha256"]
    assert attempt["diff_identity"]
