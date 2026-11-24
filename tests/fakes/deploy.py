"""Builders for the deploy tests: verification reports, profiles and topics specs."""

from __future__ import annotations

import copy
from typing import Any, Mapping

from doctor_ros.domain.baseline import TopicMapping, TopicsSpec
from doctor_ros.domain.fleet_profile import inferred, provided
from doctor_ros.domain.verification import CHECKS, CheckResult, Criterion, RobotVerification, VerificationReport
from doctor_ros.fleet.defaults import apply_defaults

from .fleet import minimal_profile

CONFIG = "docs/fleet.xlsx"


def robot_verification(robot_id: str, verdict: str, *, pairs: list[dict] | None = None) -> RobotVerification:
    checks = []
    for name in CHECKS:
        criteria: tuple[Criterion, ...] = (Criterion(f"{name}_ok", True, verdict != "UNRESOLVED"),)
        check_verdict = "PASS"
        if verdict == "PARTIAL" and name == "replay":
            criteria += (Criterion("latency_ms", False, False, "200", "350"),)
            check_verdict = "PARTIAL"
        elif verdict in ("FAIL", "UNRESOLVED") and name == "scenario":
            criteria = (Criterion("goal_reached", True, False if verdict == "FAIL" else None),)
            check_verdict = verdict
        details = {"pairs": list(pairs or [])} if name == "qos" else {}
        checks.append(CheckResult(name, robot_id, check_verdict, criteria, details=details))
    deciding = ("scenario",) if verdict in ("FAIL", "UNRESOLVED") else ("replay",) if verdict == "PARTIAL" else ()
    return RobotVerification(robot_id, tuple(checks), verdict, deciding, 1 if verdict == "FAIL" else 0,
                             verdict == "FAIL")


def verification_report(verdicts: Mapping[str, str], pairs: Mapping[str, list[dict]] | None = None) -> VerificationReport:
    pairs = pairs or {}
    robots = tuple(robot_verification(robot_id, verdict, pairs=pairs.get(robot_id)) for robot_id, verdict in verdicts.items())
    order = ("FAIL", "UNRESOLVED", "PARTIAL", "PASS")
    overall = next((item for item in order if item in verdicts.values()), "PASS")
    return VerificationReport("baseline", "ros2-jazzy", {"outcome": "success"}, overall, robots)


def deploy_profile(stacks: Mapping[str, str], *, namespaces: bool = True) -> dict[str, Any]:
    """A valid fleet profile after defaults, with one robot per entry of ``stacks``."""

    profile = minimal_profile(tuple(stacks))
    for robot in profile["robots"]:
        robot_id = robot["id"]
        robot["navigation_stack"] = provided(stacks[robot_id], CONFIG)
        if namespaces:
            robot["namespace"] = inferred(f"/{robot_id}", f"migration/fleet/fleet-interface.yaml#robots/{robot_id}")
        profile["state_tracking"]["robots"][robot_id] = {
            "odometry_topic": inferred(f"/{robot_id}/odom", "config/fleet.yaml"),
            "battery_topic": inferred(f"/{robot_id}/battery", "config/fleet.yaml"),
        }
    profile["access"] = {"manual_mode_topic": provided("/fleet/manual_mode", CONFIG)}
    filled, issues = apply_defaults(profile)
    assert issues == (), issues
    return copy.deepcopy(filled)


def topics_spec(robot_id: str) -> TopicsSpec:
    qos = {"reliability": "RELIABLE", "durability": "VOLATILE", "history": "KEEP_LAST", "depth": "1"}
    return TopicsSpec(
        robot_id,
        topics=(
            TopicMapping(f"/{robot_id}/battery", f"/{robot_id}/battery", "sensor_msgs/BatteryState",
                         "sensor_msgs/msg/BatteryState", "output", expected_qos=qos),
            TopicMapping(f"/{robot_id}/low_battery", f"/{robot_id}/battery_low", "std_msgs/Bool",
                         "std_msgs/msg/Bool", "output"),
            TopicMapping(f"/{robot_id}/scan", f"/{robot_id}/scan", "sensor_msgs/LaserScan", "", "output"),
            TopicMapping(f"/{robot_id}/cmd", f"/{robot_id}/cmd", "fleet_msgs/Command", "", "input"),
            TopicMapping(f"/{robot_id}/move_base", f"/{robot_id}/navigate_to_pose", "move_base_msgs/MoveBaseAction",
                         "nav2_msgs/action/NavigateToPose", "input", kind="action", semantic="target_pose"),
        ),
    )


# -- a repository state after fleet_config and verify ------------------------------

import hashlib  # noqa: E402
import json  # noqa: E402
from pathlib import Path  # noqa: E402

from doctor_ros.domain.fleet_profile import dump_profile  # noqa: E402

PROFILE = "migration/fleet/fleet-profile.yaml"
FLEET_STATUS = "migration/fleet/fleet-config.json"


def refresh_fleet_status(root: Path) -> None:
    """Record a successful fleet_config for the profile that is on disk, as fleet_config would."""

    text = (root / PROFILE).read_bytes()
    status = {"outcome": "success", "profile_sha256": hashlib.sha256(text).hexdigest()}
    (root / FLEET_STATUS).write_text(json.dumps(status, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def set_stack(root: Path, robot_id: str, stack: str) -> None:
    import yaml

    profile = yaml.safe_load((root / PROFILE).read_text(encoding="utf-8"))
    for robot in profile["robots"]:
        if robot["id"] == robot_id:
            robot["navigation_stack"] = provided(stack, CONFIG)
    (root / PROFILE).write_text(dump_profile(profile), encoding="utf-8", newline="\n")


def write_deploy_repo(root: Path, stacks: Mapping[str, str], verdicts: Mapping[str, str], *,
                      fleet_config: bool = True, verification: bool = True, topics: bool = True) -> Path:
    (root / "migration/fleet").mkdir(parents=True, exist_ok=True)
    (root / PROFILE).write_text(dump_profile(deploy_profile(stacks)), encoding="utf-8", newline="\n")
    if fleet_config:
        refresh_fleet_status(root)
    if verification:
        (root / "migration/verification.json").write_text(
            json.dumps(verification_report(verdicts).to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if topics:
        for robot_id in stacks:
            directory = root / "migration/baseline" / robot_id
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "topics.yaml").write_text(topics_spec(robot_id).to_yaml(), encoding="utf-8", newline="\n")
    return root


def write_fleet_deploy_repo(root: Path, verdicts: Mapping[str, str] | None = None) -> Path:
    """The Spec 3 fleet fixture after a successful fleet_config, plus verify results and topics."""

    from doctor_ros.domain.fleet_profile import FleetConfigRequest
    from doctor_ros.domain.models import StageContext
    from doctor_ros.services.fleet_config import FleetConfigService

    from .fleet import write_fleet_repo
    from .verify import FakeGit

    write_fleet_repo(root)
    result = FleetConfigService(FakeGit(root)).fleet_config(
        FleetConfigRequest(StageContext(root, "main", "ros2-jazzy", "baseline"), ("docs/fleet.xlsx",)))
    assert result.outcome == "success", result.diagnostics
    verdicts = dict(verdicts or {"linen_bot": "PASS", "meal_bot": "PASS"})
    (root / "migration/verification.json").write_text(
        json.dumps(verification_report(verdicts).to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for robot_id in verdicts:
        directory = root / "migration/baseline" / robot_id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "topics.yaml").write_text(topics_spec(robot_id).to_yaml(), encoding="utf-8", newline="\n")
    return root
