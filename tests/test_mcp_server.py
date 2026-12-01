from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from doctor_ros.domain.models import Diagnostic, ScopeStatus, ServiceResult
from doctor_ros.mcp_server import MCPServer, ServiceContainer, TOOL_NAMES, dispatch_tool


class RecordingService:
    def __init__(self):
        self.calls = []

    def analyze(self, request):
        self.calls.append(("analyze", request))
        return ServiceResult("success", data={"operation": "analyze"})

    def migrate(self, request):
        self.calls.append(("migrate", request))
        return ServiceResult("success", data={"operation": "migrate"})

    def build(self, request):
        self.calls.append(("build", request))
        return ServiceResult("success", data={"operation": "build"})


class RecordingScope:
    def __init__(self):
        self.calls = []

    def status(self, command):
        self.calls.append(command)
        return ScopeStatus()


def services():
    analysis = RecordingService()
    migration = RecordingService()
    build = RecordingService()
    scope = RecordingScope()
    return ServiceContainer(analysis, migration, build, scope), analysis, migration, build, scope


def test_registration_is_exact_and_stable():
    server = MCPServer()
    assert server.tool_names == TOOL_NAMES
    listed = server.list_tools()
    assert [tool["name"] for tool in listed] == list(TOOL_NAMES)
    assert all(tool["description"] and tool["inputSchema"]["type"] == "object" for tool in listed)


def test_dispatch_calls_only_the_matching_service_without_cli():
    container, analysis, migration, build, scope = services()
    payload = dispatch_tool("analyze", {"repository": ".", "branch": "alternate"}, container)
    assert payload["outcome"] == "success"
    assert [name for name, _ in analysis.calls] == ["analyze"]
    assert not migration.calls and not build.calls and not scope.calls


def test_deploy_maps_to_the_shared_deploy_service_and_aws_is_rejected_repeatably():
    from doctor_ros.services.deploy import DeployService
    from fakes.verify import FakeGit

    container, _, _, _, scope = services()
    git = FakeGit(Path("."))
    container.deploy = DeployService(git)
    first = dispatch_tool("deploy", {"target": "aws"}, container)
    second = dispatch_tool("deploy", {"target": "aws"}, container)
    assert first == second and first["outcome"] == "failure" and first["tool"] == "deploy"
    assert first["diagnostics"][0]["code"] == "deploy_target_unsupported" and "scope_status" not in first
    assert not scope.calls and git.messages == []


def test_default_dispatch_creates_fresh_service_graph_per_request(tmp_path: Path):
    created = []

    def factory(root):
        created.append(root)
        return services()[0]

    server = MCPServer(service_factory=factory)
    assert server.call_tool("analyze", {"repository": str(tmp_path)})["isError"] is False
    assert server.call_tool("analyze", {"repository": str(tmp_path)})["isError"] is False
    assert created == [tmp_path.resolve(), tmp_path.resolve()]


def test_service_failure_is_a_structured_mcp_error_result():
    class Failing:
        def analyze(self, request):
            return ServiceResult("failure", diagnostics=(Diagnostic("failed", "service failed"),))

    result = MCPServer(services=ServiceContainer(Failing(), Failing(), Failing(), RecordingScope())).call_tool(
        "analyze", {"repository": "."}
    )
    assert result["isError"] is True
    payload = json.loads(result["content"][0]["text"])
    assert payload["outcome"] == "failure"
    assert payload["completed"] is False
    assert payload["diagnostics"][0]["code"] == "failed"


def test_incomplete_outcome_is_not_an_mcp_error():
    class Incomplete:
        def analyze(self, request):
            return ServiceResult("incomplete", diagnostics=(Diagnostic("partial", "partly done"),))

    result = MCPServer(services=ServiceContainer(Incomplete(), Incomplete(), Incomplete(), RecordingScope())).call_tool(
        "analyze", {"repository": "."}
    )
    assert result["isError"] is False
    assert result["structuredContent"]["outcome"] == "incomplete"


def test_malformed_and_unknown_requests_are_protocol_errors():
    server = MCPServer()
    malformed = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": []})
    assert malformed["error"]["code"] == -32602
    unknown = server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nope"}})
    assert unknown["error"]["code"] == -32602
    not_found = server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "unknown"})
    assert not_found["error"]["code"] == -32601


def test_stdio_handshake_and_tool_listing_have_no_stdout_logs(tmp_path: Path):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    messages = "\n".join(
        json.dumps(item)
        for item in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
    ) + "\n"
    completed = subprocess.run(
        [sys.executable, "-m", "doctor_ros.mcp_server"],
        cwd=tmp_path,
        env=env,
        input=messages,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stderr == ""
    responses = [json.loads(line) for line in completed.stdout.splitlines()]
    assert responses[0]["result"]["capabilities"] == {"tools": {}}
    assert [tool["name"] for tool in responses[1]["result"]["tools"]] == list(TOOL_NAMES)
    instructions = responses[0]["result"]["instructions"]
    assert "short and precise" in instructions and "one question at a time" in instructions


@pytest.mark.skipif(shutil.which("uvx") is None, reason="uvx is required for installed-package smoke test")
def test_installed_wheel_stdio_smoke_from_outside_checkout(tmp_path: Path):
    wheels = sorted((Path(__file__).parents[1] / "dist").glob("*.whl"))
    if not wheels:
        pytest.skip("no built wheel available")
    wheel = wheels[-1]
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n"
    completed = subprocess.run(
        ["uvx", "--from", str(wheel), "doctor-ros-mcp"],
        cwd=tmp_path,
        input=request,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    response = json.loads(completed.stdout)
    assert [tool["name"] for tool in response["result"]["tools"]] == list(TOOL_NAMES)


def test_installed_wheel_resource_and_repository_independent_cli(tmp_path: Path):
    wheels = sorted((Path(__file__).parents[1] / "dist").glob("*.whl"))
    if not wheels or shutil.which("uvx") is None:
        pytest.skip("built wheel and uvx are required")
    wheel = wheels[-1]
    resource = subprocess.run(
        [
            "uvx", "--from", str(wheel), "python", "-c",
            "from doctor_ros.resources import read_jazzy_dockerfile; t=read_jazzy_dockerfile(); assert 'FROM ros:jazzy' in t and 'rosdep update' in t and 'colcon' in t",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert resource.returncode == 0, resource.stderr
    (tmp_path / ".git").mkdir()
    cli = subprocess.run(
        ["uvx", "--from", str(wheel), "doctor-ros", "deploy", "--target", "aws", "--json"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli.returncode == 1, cli.stderr
    assert '"code": "deploy_target_unsupported"' in cli.stdout
