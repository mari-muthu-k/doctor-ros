from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from doctor_ros.dashboard import scanner as scanner_module
from doctor_ros.dashboard.scanner import FleetScanError, FleetScanner, fleet_id_of
from doctor_ros.ports.git_layout import resolve_git_layout


def make_compose_fleet(folder: Path) -> Path:
    (folder / "src" / "pkg").mkdir(parents=True)
    (folder / "src" / "pkg" / "package.xml").write_text("<package/>", encoding="utf-8")
    (folder / "docker-compose.yaml").write_text("services: {}\n", encoding="utf-8")
    return folder


def make_state_fleet(folder: Path) -> Path:
    folder.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    state = resolve_git_layout(folder).state_path
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("migration_branch: migrate/x\n", encoding="utf-8")
    return folder


def names(start: Path) -> list[str]:
    return [fleet.name for fleet in FleetScanner(start).scan()]


def test_start_folder_itself_can_be_a_fleet(tmp_path):
    make_compose_fleet(tmp_path / "robots")
    assert names(tmp_path / "robots") == ["robots"]


@pytest.mark.parametrize("depth,found", [(1, True), (2, True), (3, False)])
def test_depth_limit_is_two_levels_below_start(tmp_path, depth, found):
    folder = tmp_path
    for level in range(depth - 1):
        folder = folder / f"d{level}"
    make_compose_fleet(folder / "fleet")
    assert (names(tmp_path) == ["fleet"]) is found


@pytest.mark.parametrize("skipped", ["node_modules", "build", "install", "log", ".hidden"])
def test_skipped_folders_are_not_entered(tmp_path, skipped):
    make_compose_fleet(tmp_path / skipped / "fleet")
    make_compose_fleet(tmp_path / "real")
    assert names(tmp_path) == ["real"]


def test_compose_without_ros_package_is_not_a_fleet(tmp_path):
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "compose.yml").write_text("services: {}\n", encoding="utf-8")
    assert names(tmp_path) == []


def test_state_only_fleet_is_found(tmp_path):
    make_state_fleet(tmp_path / "migrated")
    fleets = FleetScanner(tmp_path).scan()
    assert [fleet.name for fleet in fleets] == ["migrated"]


def test_unreadable_folder_is_skipped_but_others_are_found(tmp_path, monkeypatch):
    make_compose_fleet(tmp_path / "good")
    (tmp_path / "locked").mkdir()
    real_scandir = os.scandir

    def scandir(path):
        if Path(path).name == "locked":
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr(scanner_module.os, "scandir", scandir)
    assert names(tmp_path) == ["good"]


def test_missing_start_folder_raises(tmp_path):
    with pytest.raises(FleetScanError):
        FleetScanner(tmp_path / "missing").scan()


def test_nested_fleet_is_reported_once_as_the_outer_fleet(tmp_path):
    outer = make_compose_fleet(tmp_path / "outer")
    make_compose_fleet(outer / "inner")
    assert names(tmp_path) == ["outer"]


def test_ids_are_stable_across_scans_and_distinct(tmp_path):
    make_compose_fleet(tmp_path / "a")
    make_compose_fleet(tmp_path / "b")
    first = FleetScanner(tmp_path).scan()
    second = FleetScanner(tmp_path).scan()
    assert [f.fleet_id for f in first] == [f.fleet_id for f in second]
    assert len({f.fleet_id for f in first}) == 2
    assert first[0].fleet_id == fleet_id_of(tmp_path / "a")
    assert len(first[0].fleet_id) == 12


def test_rescan_sees_added_and_removed_folders(tmp_path):
    scanner = FleetScanner(tmp_path)
    make_compose_fleet(tmp_path / "a")
    assert [f.name for f in scanner.scan()] == ["a"]
    make_compose_fleet(tmp_path / "b")
    assert [f.name for f in scanner.scan()] == ["a", "b"]
    import shutil

    shutil.rmtree(tmp_path / "a")
    assert [f.name for f in scanner.scan()] == ["b"]
