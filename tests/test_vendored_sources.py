from __future__ import annotations

import importlib.util
import io
import re
import shutil
import subprocess
try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib
import urllib.error
import zipfile
from dataclasses import replace
from importlib.resources import files
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from doctor_ros.data.vendored_sources import (
    SOURCE_TABLE,
    VendoredPackage,
    overlay_destination,
    repos_file_text,
)
from doctor_ros.domain.models import MigrationRequest, StageContext
from doctor_ros.ports.filesystem import FileSystemAdapter
from doctor_ros.resources import load_jazzy_snapshot
from doctor_ros.services.jazzy_dependencies import classify
from doctor_ros.services.migration import MigrationService

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(str(files("doctor_ros").joinpath("data")))
PACKAGE = next(iter(SOURCE_TABLE.values()))
OVERLAY = DATA / "overlays" / PACKAGE.name


def _load_fetcher():
    spec = importlib.util.spec_from_file_location("fetch_fuel_models", OVERLAY / "fetch_fuel_models.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetcher = _load_fetcher()
SNAPSHOT = load_jazzy_snapshot()


class _Git:
    def __init__(self, root: Path):
        self.root = root

    def active_branch(self):
        return "ros2-jazzy"

    def local_branches(self):
        return frozenset({"main", "ros2-jazzy"})

    def dirty_paths(self):
        return ()

    def stage(self, paths):
        pass

    def commit(self, message):
        return "migration-commit"

    def is_clean(self):
        return True


def _package_xml(name: str, dependencies: list[str]) -> str:
    deps = "".join(f"  <depend>{item}</depend>\n" for item in dependencies)
    return (
        f'<?xml version="1.0"?>\n<package format="2">\n  <name>{name}</name>\n  <version>0.1.0</version>\n'
        f"  <description>d</description>\n  <maintainer email=\"a@b.c\">m</maintainer>\n"
        f"  <license>MIT</license>\n{deps}</package>\n"
    )


# Feature: 12-full-convert, Property 12: Source table validity
# **Validates: Requirements 5.1, 5.7, 5.8**
def test_every_table_entry_is_valid():
    assert SOURCE_TABLE
    for name, entry in SOURCE_TABLE.items():
        assert name == entry.name
        assert entry.git_url
        assert re.fullmatch(r"[0-9a-f]{40}", entry.commit)
        for relative in entry.overlay_files:
            assert (DATA / relative).is_file()


# Feature: 12-full-convert, Property 12: Source table validity
# **Validates: Requirements 5.1, 5.8**
@settings(max_examples=100, deadline=None)
@given(
    commit=st.one_of(st.text(max_size=50), st.from_regex(r"[0-9a-fA-F]{0,60}", fullmatch=True)),
    url=st.text(max_size=20),
    missing=st.text(alphabet="abcxyz", min_size=1, max_size=8),
    case=st.sampled_from(["commit", "url", "overlay"]),
)
def test_validator_rejects_bad_entries(commit, url, missing, case):
    if case == "commit":
        if re.fullmatch(r"[0-9a-f]{40}", commit):
            return
        with pytest.raises(ValueError):
            replace(PACKAGE, commit=commit)
    elif case == "url":
        with pytest.raises(ValueError):
            replace(PACKAGE, git_url="")
        replace(PACKAGE, git_url=url or "https://example.test/x")
    else:
        with pytest.raises(ValueError):
            replace(PACKAGE, overlay_files=(f"overlays/{PACKAGE.name}/no_such_{missing}.txt",))


# Feature: 12-full-convert, Property 12: Source table validity
# **Validates: Requirements 5.1, 5.7**
@settings(max_examples=100, deadline=None)
@given(
    others=st.lists(st.sampled_from(["rclcpp", "std_msgs", "nav2_bringup", "gazebo_ros", "tf2_ros"]), max_size=4, unique=True),
    position=st.integers(0, 4),
)
def test_fleet_depending_on_vendored_package_gets_exact_repos_and_class(others, position):
    deps = list(others)
    deps.insert(min(position, len(deps)), PACKAGE.name)
    class _Memory:
        def read_text(self, path):
            return _package_xml("pkg", deps)

    service = MigrationService(_Git(ROOT), _Memory())
    found = service._vendored_dependencies(["pkg/package.xml"])
    repos = repos_file_text(found)
    assert found == (PACKAGE,)
    assert repos == repos_file_text([PACKAGE])
    assert f"url: {PACKAGE.git_url}\n" in repos and f"version: {PACKAGE.commit}\n" in repos
    assert classify(PACKAGE.name, "pkg", SNAPSHOT) == "vendored"


# Feature: 12-full-convert, Property 12: Source table validity
# **Validates: Requirements 5.7**
def test_migrate_writes_fleet_repos_for_vendored_dependency(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "package.xml").write_text(_package_xml("pkg", ["rclcpp", PACKAGE.name]), encoding="utf-8")
    context = StageContext(tmp_path, "main", "ros2-jazzy", "baseline")
    MigrationService(_Git(tmp_path), FileSystemAdapter(tmp_path)).migrate(MigrationRequest(context, robot_id="robot_1"))
    assert (tmp_path / "fleet.repos").read_text(encoding="utf-8") == repos_file_text([PACKAGE])


def test_fleet_without_vendored_dependency_has_no_repos_file(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "package.xml").write_text(_package_xml("pkg", ["rclcpp"]), encoding="utf-8")
    context = StageContext(tmp_path, "main", "ros2-jazzy", "baseline")
    MigrationService(_Git(tmp_path), FileSystemAdapter(tmp_path)).migrate(MigrationRequest(context, robot_id="robot_1"))
    assert not (tmp_path / "fleet.repos").exists()


# --- Fuel download (Requirement 5.4, 5.5) ---------------------------------------------------


class _Response:
    def __init__(self, data: bytes, status: int = 200, length: int | None = None):
        self._data = data
        self.status = status
        self.headers = {} if length is None else {"Content-Length": str(length)}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._data


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("model.config", "<model/>")
    return buffer.getvalue()


def test_fuel_download_extracts_model(tmp_path):
    fetcher.fetch_all(["Chair"], str(tmp_path), opener=lambda url, timeout: _Response(_zip_bytes()))
    assert (tmp_path / "Chair" / "model.config").is_file()


def test_fuel_network_error_names_the_model(tmp_path):
    def opener(url, timeout):
        raise urllib.error.URLError("unreachable")

    with pytest.raises(fetcher.FuelDownloadError, match="Drawer"):
        fetcher.fetch_all(["Drawer"], str(tmp_path), opener=opener)


def test_fuel_bad_status_names_the_model(tmp_path):
    with pytest.raises(fetcher.FuelDownloadError, match="Toilet.*503"):
        fetcher.fetch_all(["Toilet"], str(tmp_path), opener=lambda url, timeout: _Response(b"", status=503))


def test_fuel_http_error_names_the_model(tmp_path):
    def opener(url, timeout):
        raise urllib.error.HTTPError(url, 404, "nf", {}, None)

    with pytest.raises(fetcher.FuelDownloadError, match="Shower.*404"):
        fetcher.fetch_all(["Shower"], str(tmp_path), opener=opener)


def test_fuel_truncated_download_names_the_model(tmp_path):
    data = _zip_bytes()
    with pytest.raises(fetcher.FuelDownloadError, match="Scrubs.*incomplete"):
        fetcher.fetch_all(["Scrubs"], str(tmp_path), opener=lambda url, timeout: _Response(data[:-5], length=len(data)))
    assert not (tmp_path / "Scrubs").exists()


def test_fuel_bad_zip_names_the_model_and_leaves_no_directory(tmp_path):
    with pytest.raises(fetcher.FuelDownloadError, match="Chair"):
        fetcher.fetch_all(["Chair"], str(tmp_path), opener=lambda url, timeout: _Response(b"not a zip"))
    assert list(tmp_path.iterdir()) == []


def test_fuel_main_returns_nonzero_and_names_model(tmp_path, capsys, monkeypatch):
    def failing(models, destination, owner="OpenRobotics"):
        raise fetcher.FuelDownloadError(models[0], "down")

    monkeypatch.setattr(fetcher, "fetch_all", failing)
    assert fetcher.main(["--destination", str(tmp_path), "BedTable"]) == 1
    assert "BedTable" in capsys.readouterr().err


# --- Environment hook (Requirement 5.6) -----------------------------------------------------


def _run_hook(existing: str | None) -> str:
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("no sh available")
    script = f". '{(OVERLAY / 'hooks' / 'gz_resource_path.sh.in').as_posix()}'; printf %s \"$GZ_SIM_RESOURCE_PATH\""
    env = {"AMENT_CURRENT_PREFIX": "/opt/prefix", "PATH": str(Path(sh).parent)}
    if existing is not None:
        env["GZ_SIM_RESOURCE_PATH"] = existing
    try:
        result = subprocess.run([sh, "-c", script], env=env, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("sh could not run the hook")
    return result.stdout


def test_env_hook_keeps_existing_entries_and_appends():
    out = _run_hook("/a:/b")
    base = "/opt/prefix/share/aws_robomaker_hospital_world"
    assert out == f"/a:/b:{base}/models:{base}/fuel_models"


def test_env_hook_sets_path_when_unset_and_does_not_duplicate():
    base = "/opt/prefix/share/aws_robomaker_hospital_world"
    assert _run_hook(None) == f"{base}/models:{base}/fuel_models"
    assert _run_hook(f"{base}/models") == f"{base}/models:{base}/fuel_models"


def test_env_hook_template_text_appends_without_overwriting():
    text = (OVERLAY / "hooks" / "gz_resource_path.sh.in").read_text(encoding="utf-8")
    assert '$GZ_SIM_RESOURCE_PATH:$_doctor_ros_dir' in text


# --- Overlay content (Requirement 5.2, 5.3, 5.8) --------------------------------------------


def test_overlay_cmake_has_no_gazebo_ros_or_pip():
    code = "\n".join(
        line for line in (OVERLAY / "CMakeLists.txt").read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    assert "gazebo_ros" not in code
    assert "pip" not in code.lower()
    assert "fetch_fuel_models.py" in code


def test_overlay_package_xml_drops_non_jazzy_dependencies():
    from doctor_ros.services.jazzy_dependencies import _dependency_names
    import xml.etree.ElementTree as ET

    text = (OVERLAY / "package.xml").read_text(encoding="utf-8")
    snapshot = SNAPSHOT
    names = _dependency_names(text)
    assert not names & {"gazebo_ros", "gazebo", "gazebo_plugins"}
    for name in names:
        assert classify(name, PACKAGE.name, snapshot) != "not on jazzy", name
    assert ET.fromstring(text).find("export/gazebo_ros") is None
    assert "package.xml" in {overlay_destination(PACKAGE, item) for item in PACKAGE.overlay_files}


def test_overlay_files_are_in_pyproject_force_include():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    force = {}
    for target in config["tool"]["hatch"]["build"]["targets"].values():
        force.update(target.get("force-include", {}))
    assert force
    for relative in PACKAGE.overlay_files:
        assert force.get(f"src/doctor_ros/data/{relative}") == f"doctor_ros/data/{relative}"
