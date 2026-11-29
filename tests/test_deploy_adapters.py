"""Task 8.1: deploy replaces the last scope stub in the CLI and the MCP server."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from doctor_ros import cli, mcp_server
from doctor_ros.cli import COMMANDS, build_parser, main
from doctor_ros.domain.deploy import DeployResult, QosChoice, RobotGate, RolloutStep, UnsupportedEntry
from doctor_ros.domain.models import SetupState
from doctor_ros.mcp_server import MCPServer, TOOL_NAMES, dispatch_tool
from doctor_ros.services.deploy import DeployService


class RecordingDeploy:
    def __init__(self, outcome: str = "success"):
        self.requests = []
        self.outcome = outcome

    def deploy(self, request):
        self.requests.append(request)
        gate = RobotGate("r1", "PASS", "ros1_move_base", True)
        step = RolloutStep(1, "r1", "PASS", ("p",), ("s",), ("h",), "t", ("r",), {"r1": "ros2_nav2"})
        return DeployResult(self.outcome, migration_branch="ros2-jazzy", committed=True, target=request.target,
                            gates=(gate,), rollout=(step,), generated=("migration/deploy/dds/fleet.env",),
                            unsupported=(UnsupportedEntry("r1", "/r1/move_base", "action", "x"),))


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git/doctor-ros").mkdir(parents=True)
    state = SetupState(1, "main", "ros2-jazzy", "baseline", True, True)
    (root / ".git/doctor-ros/state.yaml").write_text(state.to_yaml(), encoding="utf-8")
    return root


def _cli_services(deploy):
    return cli.ServiceContainer(None, None, None, deploy=deploy)


def _mcp_services(deploy):
    return mcp_server.ServiceContainer(None, None, None, deploy=deploy)


@pytest.mark.parametrize("target", ("site", "aws"))
def test_property_12_cli_and_mcp_send_equal_requests_and_emit_equal_payloads(tmp_path, capsys, target):
    """Feature: deploy-demo-report, Property 12"""

    root = _repo(tmp_path)
    via_cli, via_mcp = RecordingDeploy(), RecordingDeploy()
    code = main(["deploy", "--repository", str(root), "--target", target, "--json"], services=_cli_services(via_cli))
    cli_payload = json.loads(capsys.readouterr().out)
    mcp_payload = dispatch_tool("deploy", {"repository": str(root), "target": target}, _mcp_services(via_mcp))
    assert code == 0
    assert len(via_cli.requests) == len(via_mcp.requests) == 1
    assert via_cli.requests[0] == via_mcp.requests[0]
    assert via_cli.requests[0].target == target
    assert (via_cli.requests[0].context is None) == (target == "aws")
    assert cli_payload["deploy"] == mcp_payload["deploy"]
    for key in ("outcome", "diagnostics", "committed", "migration_branch", "data"):
        assert cli_payload[key] == mcp_payload[key]


def test_aws_rejection_ignores_nonexistent_state_consistently(tmp_path, capsys):
    root = _repo(tmp_path)
    missing_state = root / "missing-state.yaml"
    via_cli, via_mcp = RecordingDeploy(), RecordingDeploy()

    code = main(["deploy", "--repository", str(root), "--target", "aws", "--state", str(missing_state), "--json"],
                services=_cli_services(via_cli))
    cli_payload = json.loads(capsys.readouterr().out)
    mcp_payload = dispatch_tool("deploy", {"repository": str(root), "target": "aws", "state": str(missing_state)},
                                _mcp_services(via_mcp))

    assert code == 0
    assert via_cli.requests == via_mcp.requests == [via_cli.requests[0]]
    assert via_cli.requests[0].context is None
    assert cli_payload["deploy"] == mcp_payload["deploy"]


def test_exit_code_is_zero_only_for_success(tmp_path):
    root = _repo(tmp_path)
    for outcome, code in (("success", 0), ("incomplete", 1), ("failure", 1)):
        assert main(["deploy", "--repository", str(root), "--json"], services=_cli_services(RecordingDeploy(outcome))) == code


def test_surfaces_are_exactly_six_and_deploy_has_a_target_option():
    assert COMMANDS == ("analyze", "migrate", "build", "verify", "fleet-config", "deploy")
    assert TOOL_NAMES == ("analyze", "migrate", "build", "verify", "fleet_config", "deploy")
    assert tuple(build_parser()._subparsers._group_actions[0].choices) == (*COMMANDS, "start")
    assert build_parser().parse_args(["deploy"]).target == "site"
    with pytest.raises(SystemExit):
        build_parser().parse_args(["deploy", "--target", "cloud"])
    tools = {tool["name"]: tool for tool in MCPServer().list_tools()}
    assert tools["deploy"]["inputSchema"]["properties"]["target"]["enum"] == ["site", "aws"]
    with pytest.raises(mcp_server.MCPError):
        dispatch_tool("deploy", {"repository": ".", "target": "cloud"}, _mcp_services(RecordingDeploy()))


def test_no_command_or_tool_returns_a_scope_status(tmp_path, capsys):
    root = _repo(tmp_path)
    for name in COMMANDS:
        assert "scope status" not in (MCPServer().list_tools()[COMMANDS.index(name)]["description"])
    main(["deploy", "--repository", str(root), "--json"], services=_cli_services(RecordingDeploy()))
    assert "scope_status" not in capsys.readouterr().out
    assert "scope_status" not in dispatch_tool("deploy", {"repository": str(root)}, _mcp_services(RecordingDeploy()))


def test_default_containers_include_the_real_deploy_service(tmp_path):
    (tmp_path / ".git").mkdir()
    assert isinstance(cli.create_services(tmp_path).deploy, DeployService)
    assert isinstance(mcp_server.create_services(tmp_path).deploy, DeployService)


def test_deploy_runs_without_network_or_language_model_access(tmp_path, monkeypatch, capsys):
    def refuse(*args, **kwargs):
        raise AssertionError("deploy must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    (tmp_path / ".git").mkdir()
    assert main(["deploy", "--repository", str(tmp_path), "--target", "aws", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["diagnostics"][0]["code"] == "deploy_target_unsupported"
    import doctor_ros.services.deploy as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    for word in ("requests", "urllib", "http.client", "socket", "subprocess"):
        assert f"import {word}" not in source


def test_text_output_lists_gates_steps_and_artifacts(tmp_path, capsys):
    root = _repo(tmp_path)
    main(["deploy", "--repository", str(root)], services=_cli_services(RecordingDeploy()))
    out = capsys.readouterr().out
    assert "target: site" in out and "step 1: switch r1" in out and "artifact: migration/deploy/dds/fleet.env" in out


def test_qos_choice_is_part_of_the_public_models():
    assert QosChoice("reliable", "volatile", "keep_last", 1, "x").policies()["depth"] == 1
