"""Task 12.1: the real verify in the CLI and MCP server."""

from __future__ import annotations

import ast
import socket
from pathlib import Path

import pytest

from doctor_ros import cli, mcp_server
from doctor_ros.cli import COMMANDS, build_parser, dispatch, main
from doctor_ros.domain.models import Diagnostic, ScopeStatus, SetupState, StageContext
from doctor_ros.domain.verification import (
    CHECKS,
    Criterion,
    RobotVerification,
    VerificationReport,
    VerifyRequest,
    VerifyResult,
)
from doctor_ros.mcp_server import TOOL_NAMES, MCPServer, dispatch_tool
from doctor_ros.verification.verdicts import make_check

SRC = Path(__file__).parents[1] / "src" / "doctor_ros"


def _report(verdict: str = "PASS") -> VerificationReport:
    checks = tuple(
        make_check(name, "robot_1", (Criterion("c", True, verdict == "PASS", "e", "o", f"migration/verification/robot_1/{name}.json"),),
                   default_evidence=f"migration/verification/robot_1/{name}.json")
        for name in CHECKS
    )
    robot = RobotVerification("robot_1", checks, verdict, CHECKS if verdict != "PASS" else (), 1 if verdict != "PASS" else 0,
                              verdict != "PASS")
    return VerificationReport("baseline", "ros2-jazzy", {"path": "migration/logs/build.json", "outcome": "success"},
                              verdict, (robot,), ("robot_1",))


class RecordingVerify:
    def __init__(self, outcome: str = "success", verdict: str = "PASS"):
        self.requests: list[VerifyRequest] = []
        self.outcome = outcome
        self.verdict = verdict

    def verify(self, request: VerifyRequest) -> VerifyResult:
        self.requests.append(request)
        report = _report(self.verdict)
        diagnostics = () if self.outcome == "success" else (Diagnostic("check_failed", "a check failed"),)
        return VerifyResult(self.outcome, diagnostics, "ros2-jazzy", True, data=report.to_dict(), report=report)


class Unused:
    def __getattr__(self, name):
        raise AssertionError(f"verify must not call {name}")


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git" / "doctor-ros").mkdir(parents=True)
    (root / ".git/doctor-ros/state.yaml").write_text(
        SetupState(1, "main", "ros2-jazzy", "baseline", True, True).to_yaml(), encoding="utf-8")
    return root


def _cli_container(verify):
    return cli.ServiceContainer(Unused(), Unused(), Unused(), Unused(), verify)


def _mcp_container(verify):
    return mcp_server.ServiceContainer(Unused(), Unused(), Unused(), Unused(), verify)


# Feature: verify, Property 13: adapter parity
def test_property_cli_and_mcp_build_equal_requests_and_payloads(tmp_path):
    root = _repo(tmp_path)
    bag = tmp_path / "user.bag"
    bag.write_bytes(b"bag")
    cli_verify, mcp_verify = RecordingVerify(), RecordingVerify()
    arguments = build_parser().parse_args([
        "verify", "--repository", str(root), "--robot", "robot_1", "--record-baseline",
        "--import-bag", str(bag), "--repair-cycle", "--runtime", "podman", "--json",
    ])
    cli_result = dispatch(arguments, _cli_container(cli_verify))
    mcp_payload = dispatch_tool("verify", {
        "repository": str(root), "robots": ["robot_1"], "record_baseline": True,
        "import_bag": str(bag), "repair_cycle": True, "runtime": "podman",
    }, _mcp_container(mcp_verify))
    assert len(cli_verify.requests) == len(mcp_verify.requests) == 1
    expected = VerifyRequest(StageContext(root.resolve(), "main", "ros2-jazzy", "baseline"), ("robot_1",), True,
                             bag.resolve(), True, "podman")
    assert cli_verify.requests[0] == mcp_verify.requests[0] == expected
    cli_payload = dict(cli_result.payload)
    assert cli_payload.pop("command") == "verify"
    assert mcp_payload.pop("tool") == "verify"
    assert cli_payload == mcp_payload
    summary = cli_payload["verification"]
    assert summary["overall"] == "PASS"
    assert summary["artifact_paths"] == ["migration/verification.md", "migration/verification.json"]
    robot = summary["robots"]["robot_1"]
    assert robot["checks"] == {name: "PASS" for name in CHECKS}
    assert robot["attempt"] == 0 and robot["repair_allowed"] is False and robot["failures"] == []


def test_defaults_verify_every_robot_without_baseline_recording(tmp_path):
    root = _repo(tmp_path)
    verify = RecordingVerify()
    assert main(["verify", "--repository", str(root), "--json"], services=_cli_container(verify)) == 0
    request = verify.requests[0]
    assert request.robot_ids == () and not request.record_baseline and not request.repair_cycle
    assert request.import_bag is None and request.runtime == "docker"
    mcp = RecordingVerify()
    dispatch_tool("verify", {"repository": str(root)}, _mcp_container(mcp))
    assert mcp.requests[0] == request


@pytest.mark.parametrize("outcome,verdict,code", (("success", "PASS", 0), ("incomplete", "UNRESOLVED", 1), ("failure", "FAIL", 1)))
def test_exit_code_and_failure_details(tmp_path, capsys, outcome, verdict, code):
    root = _repo(tmp_path)
    assert main(["verify", "--repository", str(root)], services=_cli_container(RecordingVerify(outcome, verdict))) == code
    out = capsys.readouterr().out
    assert f"overall: {verdict}" in out
    assert "robot_1:" in out and "artifact: migration/verification.json" in out
    result = MCPServer(services=_mcp_container(RecordingVerify(outcome, verdict))).call_tool("verify", {"repository": str(root)})
    structured = result["structuredContent"]
    assert result["isError"] is (outcome == "failure")
    failures = structured["verification"]["robots"]["robot_1"]["failures"]
    assert bool(failures) is (verdict != "PASS")
    if failures:
        assert {"check", "robot_id", "expected", "observed", "severity", "evidence_path"} <= set(failures[0])
        assert structured["verification"]["robots"]["robot_1"]["attempt"] == 1


def test_no_separate_baseline_command_or_tool_and_surfaces_are_unchanged():
    assert COMMANDS == ("analyze", "migrate", "build", "verify", "fleet-config", "deploy")
    assert TOOL_NAMES == ("analyze", "migrate", "build", "verify", "fleet_config", "deploy")
    assert tuple(build_parser()._subparsers._group_actions[0].choices) == (*COMMANDS, "start")
    tools = {tool["name"]: tool for tool in MCPServer().list_tools()}
    assert list(tools) == list(TOOL_NAMES)
    properties = tools["verify"]["inputSchema"]["properties"]
    assert {"robots", "record_baseline", "import_bag", "repair_cycle", "runtime"} <= set(properties)
    assert "scope status" not in tools["verify"]["description"]
    with pytest.raises(SystemExit):
        build_parser().parse_args(["record-baseline"])


def test_deploy_no_longer_returns_the_scope_status(tmp_path):
    (tmp_path / ".git").mkdir()
    payload = dispatch_tool("deploy", {"repository": str(tmp_path), "target": "aws"})
    assert "scope_status" not in payload and payload["diagnostics"][0]["code"] == "deploy_target_unsupported"
    assert main(["deploy", "--repository", str(tmp_path), "--target", "aws", "--json"]) == 1


def test_invalid_mcp_arguments_are_rejected(tmp_path):
    root = _repo(tmp_path)
    for arguments in ({"robots": "robot_1"}, {"record_baseline": "yes"}, {"runtime": "lxc"}):
        with pytest.raises(mcp_server.MCPError):
            dispatch_tool("verify", {"repository": str(root), **arguments}, _mcp_container(RecordingVerify()))


def test_verify_runs_without_network_or_language_model_access(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("verify must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    root = _repo(tmp_path)
    assert main(["verify", "--repository", str(root), "--json"], services=_cli_container(RecordingVerify())) == 0
    forbidden = {"urllib", "http", "requests", "httpx", "socket", "aiohttp"}
    for path in [SRC / "services/verify.py", SRC / "services/baseline.py", *sorted((SRC / "verification").glob("*.py")),
                 SRC / "ports/ros.py", SRC / "ports/ros_containers.py", SRC / "ports/bags.py"]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [(node.module or "").split(".")[0]]
            else:
                continue
            assert not forbidden & set(names), (path.name, names)


def test_default_service_containers_include_the_real_verify_service(tmp_path):
    from doctor_ros.services.verify import VerifyService

    (tmp_path / ".git").mkdir()
    assert isinstance(cli.create_services(tmp_path).verify, VerifyService)
    assert isinstance(mcp_server.create_services(tmp_path).verify, VerifyService)
    assert ScopeStatus().status == "out_of_scope_for_current_spec"
