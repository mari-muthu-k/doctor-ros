"""Decide whether a fleet is shown as ROS 1 or ROS 2 (read-only Git only)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import yaml

from doctor_ros.dashboard.scanner import DiscoveredFleet, state_path_of
from doctor_ros.domain.branches import InvalidBranchName, validate_branch_name
from doctor_ros.ports.process import ProcessRunner

SUCCESS_SUBJECT = "migrate: success"
GIT_TIMEOUT_SECONDS = 10
STATE_UNREADABLE = "state unreadable"
HISTORY_UNREADABLE = "history unreadable"


@dataclass(frozen=True)
class RosLabel:
    label: str
    note: str | None = None
    branch: str | None = None
    has_state: bool = False


def _read_branch(state_path: Any) -> str | None:
    try:
        with open(state_path, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("migration_branch")
    if not isinstance(value, str):
        return None
    try:
        return validate_branch_name(value)
    except InvalidBranchName:
        return None


def derive_ros_label(fleet: DiscoveredFleet, runner: ProcessRunner | None = None) -> RosLabel:
    runner = runner or ProcessRunner()
    state_path = state_path_of(fleet.path)
    if state_path is None:
        return RosLabel("ROS 1", None, None, False)
    branch = _read_branch(state_path)
    if branch is None:
        return RosLabel("ROS 1", STATE_UNREADABLE, None, True)

    ref = f"refs/heads/{branch}"
    cwd = str(fleet.path)
    exists = runner.run(("git", "rev-parse", "--verify", "--quiet", ref), cwd=cwd, timeout=GIT_TIMEOUT_SECONDS)
    if not exists.succeeded:
        if exists.exit_code == 1 and not exists.timed_out:
            return RosLabel("ROS 1", None, branch, True)
        return RosLabel("ROS 1", HISTORY_UNREADABLE, branch, True)
    log = runner.run(("git", "log", ref, "--format=%s"), cwd=cwd, timeout=GIT_TIMEOUT_SECONDS)
    if not log.succeeded:
        return RosLabel("ROS 1", HISTORY_UNREADABLE, branch, True)
    if any(line.rstrip("\r") == SUCCESS_SUBJECT for line in log.stdout.split("\n")):
        return RosLabel("ROS 2", None, branch, True)
    return RosLabel("ROS 1", None, branch, True)


__all__ = ["RosLabel", "derive_ros_label"]
