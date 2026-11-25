"""Task 15.1: the deploy fixture and the end-to-end checkpoint analyze -> fleet-config -> deploy through the CLI."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import yaml

from doctor_ros.cli import main
from doctor_ros.domain.fleet_profile import dump_profile, provided
from fakes.fleet import FIXTURE as FLEET_FIXTURE, write_fleet_repo

FIXTURE = Path(__file__).parent / "fixtures" / "deploy"
PROFILE = "migration/fleet/fleet-profile.yaml"
DEPLOY = "migration/deploy"
REPORT = "migration/report.html"
FIXED_DATE = "2026-01-05T09:00:00+00:00"


def _digest(directory: Path) -> dict[str, str]:
    return {path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(directory.rglob("*")) if path.is_file()}


def _git(root: Path, *arguments: str, env: dict | None = None) -> str:
    return subprocess.run(("git", *arguments), cwd=root, text=True, capture_output=True, check=True,
                          env=env).stdout.strip()


def _repository(base: Path) -> Path:
    root = base / "ward-fleet"
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    _git(root, "config", "core.autocrlf", "false")
    write_fleet_repo(root, profile=None, analysis=False)
    _git(root, "add", ".")
    # A fixed date gives the same baseline commit in every fresh repository.
    env = {**os.environ, "GIT_AUTHOR_DATE": FIXED_DATE, "GIT_COMMITTER_DATE": FIXED_DATE}
    _git(root, "commit", "-qm", "ROS 1 ward fleet", env=env)
    _git(root, "branch", "-M", "main")
    return root


def _run(root: Path, capsys, *arguments: str) -> tuple[int, dict]:
    code = main([*arguments, "--repository", str(root), "--json"])
    return code, json.loads(capsys.readouterr().out)


def _codes(payload: dict) -> set[str]:
    return {item["code"] for item in payload["diagnostics"]}


def _last(root: Path) -> str:
    return _git(root, "log", "-1", "--pretty=%s")


def _tree(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in (root / DEPLOY).rglob("*") if path.is_file()}


def _report_stage(root: Path) -> str:
    return (root / REPORT).read_text(encoding="utf-8")


def _verified(root: Path, capsys) -> None:
    """analyze, fleet-config (skeleton), the filled profile, fleet-config, then the verify results."""

    assert _run(root, capsys, "analyze")[1]["outcome"] in {"success", "incomplete"}
    assert "Latest stage: <strong>analyze</strong>" in _report_stage(root)
    assert _git(root, "ls-files", REPORT) == REPORT
    code, first = _run(root, capsys, "fleet-config", "--config", "docs/fleet.xlsx")
    assert code == 1 and "fleet_profile_missing" in _codes(first)
    shutil.copyfile(FIXTURE / "profile.yaml", root / PROFILE)
    code, second = _run(root, capsys, "fleet-config", "--config", "docs/fleet.xlsx")
    assert code == 0, second["diagnostics"]
    assert "Latest stage: <strong>fleet_config</strong> (success)" in _report_stage(root)
    # Stand-in for a verify run: its artifacts are committed on the migration branch like verify commits them.
    shutil.copyfile(FIXTURE / "verification.json", root / "migration/verification.json")
    for robot in ("linen_bot", "meal_bot", "tray_bot"):
        (root / "migration/baseline" / robot).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE / "topics" / f"{robot}.yaml", root / "migration/baseline" / robot / "topics.yaml")
    _git(root, "add", "migration")
    _git(root, "commit", "-qm", "verify: incomplete")


def test_analyze_fleet_config_deploy_rerun_and_stale_profile(tmp_path, capsys):
    before = (_digest(FIXTURE), _digest(FLEET_FIXTURE))
    root = _repository(tmp_path / "one")
    source_head = _git(root, "rev-parse", "main")
    _verified(root, capsys)

    # 1. Deploy: tray_bot FAILed verify, so the outcome is incomplete and it keeps its bridge.
    code, deployed = _run(root, capsys, "deploy")
    assert code == 1 and deployed["outcome"] == "incomplete", deployed["diagnostics"]
    assert _last(root) == "deploy: incomplete" and _git(root, "status", "--porcelain") == ""
    summary = deployed["deploy"]
    assert [step["robot_id"] for step in summary["rollout"]] == ["linen_bot"]
    gates = {gate["robot_id"]: gate for gate in summary["gates"]}
    assert gates["tray_bot"]["eligible"] is False and gates["meal_bot"]["stack"] == "ros2_nav2"
    expected = {
        f"{DEPLOY}/deploy-settings.yaml", f"{DEPLOY}/deploy.json", f"{DEPLOY}/rollout.md", f"{DEPLOY}/dds/fleet.env",
        f"{DEPLOY}/bridge/linen_bot.yaml", f"{DEPLOY}/bridge/linen_bot.env", f"{DEPLOY}/bridge/tray_bot.yaml",
        f"{DEPLOY}/bridge/tray_bot.env", f"{DEPLOY}/qos/linen_bot.yaml", f"{DEPLOY}/qos/meal_bot.yaml",
        f"{DEPLOY}/demo/compose.yaml", f"{DEPLOY}/demo/phases.json", f"{DEPLOY}/demo/scripts/demo_robot.py",
        f"{DEPLOY}/demo/scripts/demo_fleet_adapter.py",
    }
    assert _tree(root) == expected
    assert set(_git(root, "ls-files", DEPLOY).splitlines()) == expected
    rollout = (root / f"{DEPLOY}/rollout.md").read_text(encoding="utf-8")
    assert "tray_bot (FAIL)" in rollout and "`ward_msgs`" in rollout and "ros1_bridge_actions_unsupported" in rollout
    bridge = yaml.safe_load((root / f"{DEPLOY}/bridge/linen_bot.yaml").read_text(encoding="utf-8"))
    odom = next(item for item in bridge["topics"] if item["topic"] == "/linen_bot/odom")
    assert odom["qos"]["depth"] == 5  # from the compatible verify QoS pair
    phases = json.loads((root / f"{DEPLOY}/demo/phases.json").read_text(encoding="utf-8"))["phases"]
    assert [phase["switched_robot"] for phase in phases] == [None, "linen_bot"]
    report = _report_stage(root)
    assert "Latest stage: <strong>deploy</strong> (incomplete)" in report and "Rollout plan <span" in report

    # 2. target aws is rejected without a write or a commit.
    head = _git(root, "rev-parse", "HEAD")
    code, rejected = _run(root, capsys, "deploy", "--target", "aws")
    assert code == 1 and _codes(rejected) == {"deploy_target_unsupported"}
    assert _git(root, "rev-parse", "HEAD") == head and _git(root, "status", "--porcelain") == ""

    # 3. linen_bot switched: mark it ros2_nav2, rerun fleet-config and deploy; its bridge is dropped.
    profile = yaml.safe_load((root / PROFILE).read_text(encoding="utf-8"))
    for robot in profile["robots"]:
        if robot["id"] == "linen_bot":
            robot["navigation_stack"] = provided("ros2_nav2", "docs/fleet.xlsx")
    (root / PROFILE).write_text(dump_profile(profile), encoding="utf-8", newline="\n")
    assert _run(root, capsys, "fleet-config", "--config", "docs/fleet.xlsx")[0] == 0
    code, advanced = _run(root, capsys, "deploy")
    assert advanced["outcome"] == "incomplete" and advanced["deploy"]["rollout"] == []
    assert f"{DEPLOY}/bridge/linen_bot.yaml" not in _tree(root)
    assert _git(root, "ls-files", f"{DEPLOY}/bridge/linen_bot.yaml") == ""
    assert f"{DEPLOY}/bridge/tray_bot.yaml" in _tree(root)
    assert _git(root, "status", "--porcelain") == ""

    # 4. A committed profile edit without fleet-config makes deploy fail as stale.
    (root / PROFILE).write_text((root / PROFILE).read_text(encoding="utf-8") + "# edited by hand\n", encoding="utf-8")
    _git(root, "commit", "-qam", "edit the fleet profile")
    code, stale = _run(root, capsys, "deploy")
    assert code == 1 and _codes(stale) == {"fleet_config_stale"} and _last(root) == "deploy: failure"
    assert _tree(root) == {f"{DEPLOY}/deploy-settings.yaml", f"{DEPLOY}/deploy.json"}
    assert "Latest stage: <strong>deploy</strong> (failure)" in _report_stage(root)
    assert _git(root, "status", "--porcelain") == ""

    # The source branch and the fixtures are untouched.
    messages = _git(root, "log", "--pretty=%s", "main..ros2-jazzy").splitlines()
    assert messages.count("deploy: incomplete") == 2 and "deploy: failure" in messages
    assert not any(message.startswith("report:") for message in messages)
    _git(root, "checkout", "-q", "main")
    assert _git(root, "rev-parse", "HEAD") == source_head and not (root / "migration").exists()
    assert (_digest(FIXTURE), _digest(FLEET_FIXTURE)) == before


def test_two_fresh_runs_give_byte_identical_deploy_files_and_report(tmp_path, capsys):
    results = []
    for name in ("one", "two"):
        root = _repository(tmp_path / name)
        _verified(root, capsys)
        assert _run(root, capsys, "deploy")[1]["outcome"] == "incomplete"
        files = {path: (root / path).read_bytes() for path in sorted(_tree(root))}
        files[REPORT] = (root / REPORT).read_bytes()
        results.append(files)
    assert results[0] == results[1]
    for content in results[0].values():
        assert str(tmp_path).encode() not in content and str(tmp_path).replace("\\", "/").encode() not in content
