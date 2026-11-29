"""Live robot status from ``docker compose ps`` (read-only, injectable runner)."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

import yaml

from doctor_ros.dashboard.scanner import DiscoveredFleet, compose_file_of
from doctor_ros.ports.process import ProcessResult, ProcessRunner
from doctor_ros.services.compose_robots import ComposeRobotReader

COMPOSE_TIMEOUT_SECONDS = 10
MAX_WORKERS = 8

ComposePsRunner = Callable[[Path, Path, float], ProcessResult]


@dataclass(frozen=True)
class LiveStatusResult:
    status: str  # "running" | "stopped" | "partly running" | "unknown"
    running_count: int
    robot_count: int


UNKNOWN = LiveStatusResult("unknown", 0, 0)


def classify(robot_count: int, running_count: int) -> LiveStatusResult:
    if robot_count <= 0:
        return LiveStatusResult("unknown", 0, max(robot_count, 0))
    running = max(0, min(running_count, robot_count))
    if running == robot_count:
        return LiveStatusResult("running", running, robot_count)
    if running == 0:
        return LiveStatusResult("stopped", 0, robot_count)
    return LiveStatusResult("partly running", running, robot_count)


def default_compose_ps_runner(compose_file: Path, cwd: Path, timeout: float) -> ProcessResult:
    return ProcessRunner().run(
        ("docker", "compose", "-f", str(compose_file), "ps", "--format", "json"),
        cwd=str(cwd),
        timeout=timeout,
    )


def _parse_entries(text: str) -> list[dict[str, Any]] | None:
    stripped = text.strip()
    if not stripped:
        return []
    try:
        if stripped.startswith("["):
            parsed = json.loads(stripped)
        else:
            parsed = [json.loads(line) for line in stripped.splitlines() if line.strip()]
    except ValueError:
        return None
    if not isinstance(parsed, list):
        return None
    if not all(isinstance(item, dict) for item in parsed):
        return None
    return parsed


def _robot_services(compose_file: Path) -> set[str]:
    with open(compose_file, "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return {launch.service for launch in ComposeRobotReader().read(data, str(compose_file))}


class LiveStatusGateway:
    def __init__(self, runner: ComposePsRunner = default_compose_ps_runner):
        self.runner = runner

    def query(self, fleet: DiscoveredFleet) -> LiveStatusResult:
        compose_file = compose_file_of(fleet.path)
        if compose_file is None:
            return UNKNOWN
        try:
            robots = _robot_services(compose_file)
            if not robots:
                return UNKNOWN
            result = self.runner(compose_file, fleet.path, COMPOSE_TIMEOUT_SECONDS)
            if not result.succeeded:
                return LiveStatusResult("unknown", 0, len(robots))
            entries = _parse_entries(result.stdout)
        except Exception:
            return UNKNOWN
        if entries is None:
            return LiveStatusResult("unknown", 0, len(robots))
        running = {
            entry.get("Service")
            for entry in entries
            if entry.get("Service") in robots and entry.get("State") == "running"
        }
        return classify(len(robots), len(running))

    def query_many(self, fleets: Sequence[DiscoveredFleet]) -> dict[str, LiveStatusResult]:
        if not fleets:
            return {}
        results: dict[str, LiveStatusResult] = {}
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(fleets))) as pool:
            futures = [(fleet, pool.submit(self.query, fleet)) for fleet in fleets]
            for fleet, future in futures:
                try:
                    results[fleet.fleet_id] = future.result()
                except Exception:
                    results[fleet.fleet_id] = UNKNOWN
        return results


__all__ = ["LiveStatusGateway", "LiveStatusResult", "classify", "default_compose_ps_runner"]
