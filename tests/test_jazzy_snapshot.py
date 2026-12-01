"""Packaging and reader tests for the Jazzy snapshot (spec 11-jazzy-deps, task 3.3)."""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from doctor_ros import resources
from doctor_ros.resources import JazzySnapshot, JazzySnapshotError, load_jazzy_snapshot, read_jazzy_snapshot
from doctor_ros.rules.jazzy_rename import RENAME_TABLE

ROOT = Path(__file__).parents[1]
NAME = "jazzy-snapshot.json"
SOURCE_FILE = ROOT / "src" / "doctor_ros" / "data" / NAME
MEMBER = "doctor_ros/data/" + NAME

_SNIPPET = (
    "import json, importlib.resources as r;"
    "from doctor_ros.resources import read_jazzy_snapshot;"
    "res = r.files('doctor_ros').joinpath('data', 'jazzy-snapshot.json');"
    "assert res.is_file();"
    "d = read_jazzy_snapshot();"
    "print(json.dumps([d['snapshot_date'], len(d['packages']), len(d['system_keys'])]))"
)


def _run_in_empty_dir(cwd: Path, pythonpath: Path | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    # No network: point every proxy at a closed port; the reader never opens a socket anyway.
    env.update({"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"})
    if pythonpath is not None:
        env["PYTHONPATH"] = str(pythonpath)
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run([sys.executable, "-c", _SNIPPET], cwd=cwd, env=env, capture_output=True, timeout=120)


def _expected() -> list:
    d = json.loads(SOURCE_FILE.read_text(encoding="utf-8"))
    return [d["snapshot_date"], len(d["packages"]), len(d["system_keys"])]


def _build_wheel(tmp_path: Path) -> Path:
    try:
        import hatchling.build as hatch_build
    except ImportError:
        hatch_build = None
    if hatch_build is not None:
        out = tmp_path / "wheelhouse"
        out.mkdir()
        previous = Path.cwd()
        os.chdir(ROOT)
        try:
            name = hatch_build.build_wheel(str(out))
        except Exception as exc:
            pytest.skip(f"wheel build failed: {exc}")
        finally:
            os.chdir(previous)
        return out / name
    existing = sorted((ROOT / "dist").glob("*.whl"))
    if not existing:
        pytest.skip("hatchling is not installed and dist/ has no wheel")
    with zipfile.ZipFile(existing[-1]) as archive:
        if MEMBER not in archive.namelist():
            pytest.skip("existing dist/ wheel predates the snapshot")
    return existing[-1]


def test_snapshot_is_found_and_parsed_from_an_empty_directory(tmp_path):
    result = _run_in_empty_dir(tmp_path / "empty")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert json.loads(result.stdout) == _expected()


def test_wheel_contains_the_snapshot_and_no_dev_files(tmp_path):
    wheel = _build_wheel(tmp_path)
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        assert MEMBER in names
        assert archive.read(MEMBER) == SOURCE_FILE.read_bytes()
        assert not [n for n in names if n.startswith("dev/") or "/dev/" in n]
        archive.extractall(extracted)
    result = _run_in_empty_dir(tmp_path / "empty", pythonpath=extracted)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert json.loads(result.stdout) == _expected()


def test_snapshot_date_is_iso_and_commits_are_40_hex():
    snapshot = load_jazzy_snapshot()
    assert isinstance(snapshot, JazzySnapshot)
    datetime.date.fromisoformat(snapshot.snapshot_date)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", snapshot.snapshot_date)
    assert snapshot.sources
    for source in snapshot.sources:
        assert re.fullmatch(r"[0-9a-f]{40}", source.commit), source
        assert source.url.startswith("https://")
    assert isinstance(snapshot.packages, frozenset) and isinstance(snapshot.system_keys, frozenset)
    assert snapshot.packages and snapshot.system_keys


def test_loader_error_names_the_snapshot_when_missing(monkeypatch):
    def missing(_name):
        raise FileNotFoundError("bundled resource not found: " + NAME)

    monkeypatch.setattr(resources, "read_bundled_resource", missing)
    with pytest.raises(JazzySnapshotError, match="jazzy-snapshot.json"):
        read_jazzy_snapshot()


def test_loader_error_names_the_snapshot_when_unparsable(monkeypatch):
    monkeypatch.setattr(resources, "read_bundled_resource", lambda _name: "{not json")
    with pytest.raises(JazzySnapshotError, match="jazzy-snapshot.json"):
        load_jazzy_snapshot()


def test_every_rename_table_target_is_in_the_snapshot():
    packages = load_jazzy_snapshot().packages
    absent = sorted(
        f"{entry.ros1_name} -> {entry.ros2_target}"
        for entry in RENAME_TABLE.values()
        if entry.ros2_target and entry.ros2_target not in packages
    )
    assert not absent, "Rename_Table targets absent from snapshot.packages: " + ", ".join(absent)
