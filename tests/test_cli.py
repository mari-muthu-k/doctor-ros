from __future__ import annotations

from argparse import Namespace
from pathlib import Path
import os
import subprocess
import sys

import pytest

from doctor_ros.cli import COMMANDS, ServiceContainer, build_parser, dispatch, main
from doctor_ros.domain.models import Diagnostic, ScopeStatus, ServiceResult


class RecordingService:
    def __init__(self, result: ServiceResult):
        self.result = result
        self.calls = []

    def analyze(self, request):
        self.calls.append(request)
        return self.result

    def migrate(self, request):
        self.calls.append(request)
        return self.result

    def build(self, request):
        self.calls.append(request)
        return self.result


class RecordingScope:
    def __init__(self):
        self.calls = []

    def status(self, command):
        self.calls.append(command)
        return ScopeStatus()


def _services(result: ServiceResult | None = None):
    result = result or ServiceResult("success", data={"stable": True})
    analysis = RecordingService(result)
    migration = RecordingService(result)
    build = RecordingService(result)
    scope = RecordingScope()
    return ServiceContainer(analysis, migration, build, scope), analysis, migration, build, scope


def test_parser_exposes_exactly_six_commands_and_stable_options():
    parser = build_parser()
    assert tuple(parser._subparsers._group_actions[0].choices) == (*COMMANDS, "start")
    parsed = parser.parse_args([
        "analyze", "--repository", "repo", "--branch", "alternate",
        "--state", "state.yaml", "--json", "--robot-id", "robot-1",
    ])
    assert parsed.command == "analyze"
    assert parsed.repository == "repo"
    assert parsed.branch == "alternate"
    assert parsed.state == "state.yaml"
    assert parsed.json_output is True
    assert parsed.robot_id == "robot-1"


def test_unknown_top_level_command_fails_before_dispatch():
    with pytest.raises(SystemExit) as error:
        build_parser().parse_args(["not-a-command"])
    assert error.value.code == 2


def test_dispatch_calls_only_the_matching_service():
    services, analysis, migration, build, scope = _services()
    arguments = build_parser().parse_args(["analyze", "--repository", "."])
    result = dispatch(arguments, services)
    assert result.exit_code == 0
    assert len(analysis.calls) == 1
    assert not migration.calls
    assert not build.calls
    assert not scope.calls


def test_deploy_is_a_real_command_and_aws_is_rejected_repeatably(capsys):
    from doctor_ros.services.deploy import DeployService
    from fakes.verify import FakeGit

    services, analysis, migration, build, scope = _services()
    git = FakeGit(Path("."))
    services.deploy = DeployService(git)
    first = main(["deploy", "--repository", ".", "--target", "aws", "--json"], services=services)
    second = main(["deploy", "--repository", ".", "--target", "aws", "--json"], services=services)
    assert first == second == 1
    assert '"code": "deploy_target_unsupported"' in capsys.readouterr().out
    assert not scope.calls and git.messages == [] and git.staged == []
    assert not analysis.calls and not migration.calls and not build.calls


def test_service_failure_is_non_success_and_not_completed(capsys):
    failure = ServiceResult(
        "failure",
        diagnostics=(Diagnostic("build_failed", "build failed"),),
    )
    services, analysis, _, _, _ = _services(failure)
    code = main(["analyze", "--repository", ".", "--json"], services=services)
    captured = capsys.readouterr()
    assert code == 1
    assert '"completed": false' in captured.out
    assert '"outcome": "failure"' in captured.out
    assert "build failed" in captured.err
    assert len(analysis.calls) == 1


def test_parser_failure_returns_nonzero_without_traceback(capsys):
    code = main(["build", "--runtime", "not-a-runtime"])
    captured = capsys.readouterr()
    assert code == 2
    assert "invalid choice" in captured.err
    assert "Traceback" not in captured.err
    assert not captured.out


def test_default_service_factory_is_fresh_for_each_invocation(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    calls = []

    def factory(root):
        calls.append(root)
        return _services()[0]

    first = main(["analyze", "--repository", str(tmp_path)], service_factory=factory)
    second = main(["analyze", "--repository", str(tmp_path)], service_factory=factory)
    assert first == second == 0
    assert len(calls) == 2


def test_dispatch_converts_unexpected_service_exception_to_diagnostic():
    class Broken:
        def analyze(self, request):
            raise RuntimeError("internal detail")

    services = ServiceContainer(Broken(), Broken(), Broken(), RecordingScope())
    arguments = Namespace(command="analyze", repository=".", branch=None, state=None, output="json", json_output=True, robot_id=None)
    result = dispatch(arguments, services)
    assert result.exit_code == 1
    assert result.payload["completed"] is False
    assert result.payload["diagnostics"][0]["code"] == "unexpected_error"
    assert "internal detail" in result.payload["diagnostics"][0]["cause"]


def test_module_entrypoint_rejects_deploy_to_aws_without_mcp_or_credentials(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    completed = subprocess.run(
        [sys.executable, "-m", "doctor_ros.cli", "deploy", "--repository", str(tmp_path), "--target", "aws", "--json"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert '"code": "deploy_target_unsupported"' in completed.stdout
    assert "scope_status" not in completed.stdout
    assert "Traceback" not in completed.stderr
    assert sorted(path.name for path in tmp_path.iterdir()) == [".git"]


def test_deploy_needs_a_repository_like_the_other_stages(tmp_path: Path, capsys):
    assert not (tmp_path / ".git").exists()
    code = main(["deploy", "--repository", str(tmp_path), "--json"])
    captured = capsys.readouterr()
    assert code == 1
    assert '"code": "missing_repository"' in captured.out
    assert "scope_status" not in captured.out
