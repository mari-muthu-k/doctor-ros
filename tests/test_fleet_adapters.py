"""Task 10.1: the real fleet_config in the CLI and MCP server."""

from __future__ import annotations

import ast
import socket
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros import cli, mcp_server
from doctor_ros.cli import COMMANDS, build_parser, dispatch, main
from doctor_ros.domain.fleet_profile import FleetConfigRequest, FleetConfigResult, UnsupportedRule, ValidationFailure
from doctor_ros.domain.models import Diagnostic, SetupState, StageContext
from doctor_ros.mcp_server import TOOL_NAMES, MCPServer, dispatch_tool

SRC = Path(__file__).parents[1] / "src" / "doctor_ros"


class RecordingFleetConfig:
    def __init__(self, outcome: str = "success"):
        self.requests: list[FleetConfigRequest] = []
        self.outcome = outcome

    def fleet_config(self, request: FleetConfigRequest) -> FleetConfigResult:
        self.requests.append(request)
        failed = self.outcome != "success"
        return FleetConfigResult(
            self.outcome,
            (Diagnostic("fleet_validation_failed", "fleet validation failed", stage="fleet_config"),) if failed else (),
            "ros2-jazzy", True, {"counts": {"provided": 1, "inferred": 2, "default": 3}},
            generated=() if failed else ("migration/fleet/rmf/fleet_adapter.yaml",),
            validation=(ValidationFailure("disconnected", "level L1: d", "split"),) if failed else (),
            counts={"provided": 1, "inferred": 2, "default": 3},
            unsupported=(UnsupportedRule("access", "lift", "not_in_profile_schema_v1", "provided", "docs/f.xlsx"),),
        )


class Unused:
    def __getattr__(self, name):
        raise AssertionError(f"fleet-config must not call {name}")


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git" / "doctor-ros").mkdir(parents=True)
    (root / ".git/doctor-ros/state.yaml").write_text(
        SetupState(1, "main", "ros2-jazzy", "baseline", True, True).to_yaml(), encoding="utf-8")
    return root


def _cli(service):
    return cli.ServiceContainer(Unused(), Unused(), Unused(), Unused(), Unused(), service)


def _mcp(service):
    return mcp_server.ServiceContainer(Unused(), Unused(), Unused(), Unused(), Unused(), service)


_paths = st.lists(st.sampled_from(["docs/fleet.xlsx", "config/fleet.yaml", "docs/wards.docx", "notes.md"]),
                  unique=True, max_size=3)


@settings(max_examples=40, deadline=None)
@given(_paths, st.sampled_from(["success", "failure"]))
def test_cli_and_mcp_build_equal_requests_and_payloads(tmp_path_factory, paths, outcome):
    """Feature: fleet-config, Property 12."""
    root = _repo(tmp_path_factory.mktemp("parity"))
    cli_service, mcp_service = RecordingFleetConfig(outcome), RecordingFleetConfig(outcome)
    argv = ["fleet-config", "--repository", str(root), "--json"]
    for path in paths:
        argv += ["--config", path]
    cli_result = dispatch(build_parser().parse_args(argv), _cli(cli_service))
    mcp_payload = dispatch_tool("fleet_config", {"repository": str(root), "config_paths": paths}, _mcp(mcp_service))
    expected = FleetConfigRequest(StageContext(root.resolve(), "main", "ros2-jazzy", "baseline"), tuple(paths))
    assert cli_service.requests == mcp_service.requests == [expected]
    cli_payload = dict(cli_result.payload)
    assert cli_payload.pop("command") == "fleet-config"
    assert mcp_payload.pop("tool") == "fleet_config"
    assert cli_payload == mcp_payload
    summary = cli_payload["fleet_config"]
    assert summary["profile_path"] == "migration/fleet/fleet-profile.yaml"
    assert summary["counts"] == {"provided": 1, "inferred": 2, "default": 3}
    assert summary["unsupported"][0]["reason"] == "not_in_profile_schema_v1"
    assert cli_result.exit_code == (0 if outcome == "success" else 1)


@pytest.mark.parametrize("outcome,code", (("success", 0), ("failure", 1), ("incomplete", 1)))
def test_exit_code_and_text_output(tmp_path, capsys, outcome, code):
    root = _repo(tmp_path)
    assert main(["fleet-config", "--repository", str(root)], services=_cli(RecordingFleetConfig(outcome))) == code
    out = capsys.readouterr().out
    assert "profile: migration/fleet/fleet-profile.yaml (provided=1, inferred=2, default=3)" in out
    assert "unsupported: access: lift" in out
    assert ("validation: disconnected level L1: d: split" in out) is (outcome != "success")
    result = MCPServer(services=_mcp(RecordingFleetConfig(outcome))).call_tool("fleet_config", {"repository": str(root)})
    assert result["isError"] is (outcome == "failure")


def test_invalid_mcp_arguments_and_branch_mismatch_are_rejected(tmp_path):
    root = _repo(tmp_path)
    for arguments in ({"config_paths": "docs/fleet.xlsx"}, {"config_paths": [""]}, {"config_paths": [3]},
                      {"configs": []}):
        with pytest.raises(mcp_server.MCPError):
            dispatch_tool("fleet_config", {"repository": str(root), **arguments}, _mcp(RecordingFleetConfig()))
    with pytest.raises(mcp_server.MCPError):
        dispatch_tool("fleet_config", {"repository": str(root), "branch": "other"}, _mcp(RecordingFleetConfig()))
    result = dispatch(build_parser().parse_args(["fleet-config", "--repository", str(root), "--branch", "other"]),
                      _cli(RecordingFleetConfig()))
    assert result.exit_code == 1 and result.payload["diagnostics"][0]["code"] == "invalid_branch"


def test_surfaces_are_unchanged_and_no_command_keeps_a_scope_status(tmp_path):
    assert COMMANDS == ("analyze", "migrate", "build", "verify", "fleet-config", "deploy")
    assert TOOL_NAMES == ("analyze", "migrate", "build", "verify", "fleet_config", "deploy")
    assert not hasattr(cli, "SCOPE_COMMANDS") and not hasattr(mcp_server, "_SCOPE_TO_CLI")
    tools = {tool["name"]: tool for tool in MCPServer().list_tools()}
    assert list(tools) == list(TOOL_NAMES)
    assert "config_paths" in tools["fleet_config"]["inputSchema"]["properties"]
    assert "scope status" not in tools["fleet_config"]["description"]
    assert "scope status" not in tools["deploy"]["description"]
    (tmp_path / ".git").mkdir()
    assert "scope_status" not in dispatch_tool("deploy", {"repository": str(tmp_path), "target": "aws"})
    assert main(["deploy", "--repository", str(tmp_path), "--target", "aws", "--json"]) == 1


def test_default_service_containers_include_the_real_fleet_config_service(tmp_path):
    from doctor_ros.services.fleet_config import FleetConfigService

    (tmp_path / ".git").mkdir()
    assert isinstance(cli.create_services(tmp_path).fleet_config, FleetConfigService)
    assert isinstance(mcp_server.create_services(tmp_path).fleet_config, FleetConfigService)


def test_fleet_config_runs_without_network_or_language_model_access(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("fleet-config must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    root = _repo(tmp_path)
    assert main(["fleet-config", "--repository", str(root), "--json"], services=_cli(RecordingFleetConfig())) == 0
    forbidden = {"urllib", "http", "requests", "httpx", "socket", "aiohttp", "subprocess"}
    for path in [SRC / "services/fleet_config.py", SRC / "domain/fleet_profile.py", *sorted((SRC / "fleet").glob("*.py"))]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [(node.module or "").split(".")[0]]
            else:
                continue
            assert not forbidden & set(names), (path.name, names)
