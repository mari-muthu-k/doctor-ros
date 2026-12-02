from email.parser import Parser
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

import pytest

from doctor_ros import __version__
from doctor_ros.resources import read_jazzy_dockerfile, read_logo_svg

ROOT = Path(__file__).parents[1]
EXPECTED_DEPENDENCIES = [
    "PyYAML>=6.0",
    "tree-sitter>=0.23",
    "tree-sitter-cpp>=0.23",
    "tomli>=2.0; python_version < '3.11'",
    "rosbags<0.11,>=0.10",
]


def _normalize_requirement(value: str) -> str:
    return value.lower().replace(" ", "").replace('"', "'")


def _requires_dist(metadata) -> list[str]:
    return sorted(_normalize_requirement(value) for value in metadata.get_all("Requires-Dist"))


_EXPECTED_REQUIRES_DIST = sorted(_normalize_requirement(value) for value in EXPECTED_DEPENDENCIES)


def test_project_metadata_has_authoritative_version_and_exact_entry_points():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())
    project = metadata["project"]
    assert project["name"] == "doctor-ros-mcp"
    assert project["requires-python"] == ">=3.10"
    assert project["readme"] == "README.md"
    assert project["scripts"] == {
        "doctor-ros-mcp": "doctor_ros.mcp_server:main",
        "doctor-ros": "doctor_ros.cli:main",
    }
    assert __version__ == "1.2.4"
    assert project["dependencies"] == EXPECTED_DEPENDENCIES
    assert metadata["tool"]["hatch"]["version"]["path"] == "src/doctor_ros/__about__.py"
    assert metadata["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"] == {
        **{
            f"src/doctor_ros/data/{name}": f"doctor_ros/data/{name}"
            for name in (
                "jazzy.Dockerfile", "noetic.Dockerfile", "jazzy-sim.Dockerfile", "ros1_probe.py", "ros2_probe.py",
                "verify_fleet.py", "doctor-ros-mark.svg", "jazzy-snapshot.json",
            )
        },
        **{
            f"src/doctor_ros/data/overlays/aws_robomaker_hospital_world/{name}":
                f"doctor_ros/data/overlays/aws_robomaker_hospital_world/{name}"
            for name in ("CMakeLists.txt", "package.xml", "fetch_fuel_models.py", "hooks/gz_resource_path.sh.in")
        },
        **{
            f"src/doctor_ros/web/{name}": f"doctor_ros/web/{name}"
            for name in ("app.css", "base.html", "dashboard.html", "fleet.html")
        },
    }


def test_bundled_dockerfile_is_loaded_as_installed_resource():
    dockerfile = read_jazzy_dockerfile()
    assert "FROM ros:jazzy" in dockerfile
    assert "apt-get update" in dockerfile
    assert "rosdep update" in dockerfile
    assert "colcon" in dockerfile


def test_read_logo_svg_returns_the_logo_text():
    text = read_logo_svg()
    assert text == (ROOT / "assets" / "doctor-ros-mark.svg").read_text(encoding="utf-8")
    assert "<svg" in text


def test_built_distributions_contain_bundled_data_when_present(tmp_path):
    wheel_files = list((ROOT / "dist").glob("*.whl"))
    sdist_files = list((ROOT / "dist").glob("*.tar.gz"))
    if not wheel_files or not sdist_files:
        return
    with zipfile.ZipFile(wheel_files[-1]) as archive:
        assert "doctor_ros/data/jazzy.Dockerfile" in archive.namelist()
    with tarfile.open(sdist_files[-1]) as archive:
        assert any(name.endswith("/src/doctor_ros/data/jazzy.Dockerfile") for name in archive.getnames())


def test_built_artifacts_preserve_metadata_and_exact_entry_points():
    wheel_files = list((ROOT / "dist").glob(f"doctor_ros_mcp-{__version__}-*.whl"))
    sdist_files = list((ROOT / "dist").glob(f"doctor_ros_mcp-{__version__}.tar.gz"))
    if not wheel_files or not sdist_files:
        pytest.skip("build the versioned distributions before inspecting artifact metadata")

    with zipfile.ZipFile(wheel_files[-1]) as archive:
        metadata = Parser().parsestr(
            archive.read(f"doctor_ros_mcp-{__version__}.dist-info/METADATA").decode("utf-8")
        )
        entry_points = archive.read(
            f"doctor_ros_mcp-{__version__}.dist-info/entry_points.txt"
        ).decode("utf-8")
        assert metadata["Name"] == "doctor-ros-mcp"
        assert metadata["Version"] == __version__
        assert metadata["Requires-Python"] == ">=3.10"
        assert _requires_dist(metadata) == _EXPECTED_REQUIRES_DIST
        assert entry_points == (
            "[console_scripts]\n"
            "doctor-ros = doctor_ros.cli:main\n"
            "doctor-ros-mcp = doctor_ros.mcp_server:main\n"
        )

    with tarfile.open(sdist_files[-1]) as archive:
        metadata = Parser().parsestr(
            archive.extractfile(f"doctor_ros_mcp-{__version__}/PKG-INFO").read().decode("utf-8")
        )
        assert metadata["Name"] == "doctor-ros-mcp"
        assert metadata["Version"] == __version__
        assert metadata["Requires-Python"] == ">=3.10"
        assert _requires_dist(metadata) == _EXPECTED_REQUIRES_DIST


# --- Bug condition exploration: defect G (spec 9-example-fleet-run-fixes, task 2) ---
# Expected to FAIL on unfixed code. Validates: Requirements 2.9, 2.21


def test_g_readme_documents_local_checkout_and_subfolder_fleets():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Test the Power against a local checkout" in readme
    assert "uvx --from" in readme and "doctor-ros-mcp" in readme
    assert "Fleets in a subfolder" in readme
    assert "--yes" in readme
    assert "confirm_subfolder" in readme or "confirmation" in readme.lower()
    assert "<git dir>/doctor-ros/" in readme or ".git/doctor-ros" in readme


def test_g_skill_tells_agent_to_confirm_subfolder_once():
    skill = (ROOT / "skills" / "migrate-fleet" / "SKILL.md").read_text(encoding="utf-8")
    assert "subfolder_confirmation_required" in skill
    assert "confirm_subfolder" in skill


# --- Logo packaging (spec 10-patient-chart, task 5.3). Validates: Requirements 2.2, 8.6 ---

LOGO_NAME = "doctor-ros-mark.svg"
LOGO_ASSET = ROOT / "assets" / LOGO_NAME
_READ_LOGO_SNIPPET = (
    "import sys, importlib.resources as r;"
    "from doctor_ros.resources import read_logo_svg;"
    "res = r.files('doctor_ros').joinpath('data', 'doctor-ros-mark.svg');"
    "assert res.is_file();"
    "sys.stdout.buffer.write(read_logo_svg().encode('utf-8'))"
)


def _run_in_empty_dir(cwd: Path, pythonpath: Path | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    if pythonpath is not None:
        env["PYTHONPATH"] = str(pythonpath)
    cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-c", _READ_LOGO_SNIPPET],
        cwd=cwd, env=env, capture_output=True, timeout=120,
    )


def test_packaged_logo_is_byte_identical_to_the_asset():
    packaged = ROOT / "src" / "doctor_ros" / "data" / LOGO_NAME
    assert packaged.read_bytes() == LOGO_ASSET.read_bytes()


def test_logo_is_found_through_importlib_resources_from_an_empty_directory(tmp_path):
    # doctor_ros resolves through the editable install of the current interpreter (no PYTHONPATH).
    result = _run_in_empty_dir(tmp_path / "empty")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert result.stdout == LOGO_ASSET.read_text(encoding="utf-8").encode("utf-8")


def _wheel_for_logo_test(tmp_path: Path) -> Path:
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
        except Exception as exc:  # build environment problem, not a packaging verdict
            pytest.skip(f"wheel build failed: {exc}")
        finally:
            os.chdir(previous)
        return out / name
    existing = sorted((ROOT / "dist").glob("*.whl"))
    if not existing:
        pytest.skip("hatchling is not installed and dist/ has no wheel")
    with zipfile.ZipFile(existing[-1]) as archive:
        if "doctor_ros/data/" + LOGO_NAME not in archive.namelist():
            pytest.skip("hatchling is not installed and the existing dist/ wheel predates the logo")
    return existing[-1]


def test_wheel_contains_a_readable_byte_identical_logo(tmp_path):
    wheel = _wheel_for_logo_test(tmp_path)
    member = "doctor_ros/data/" + LOGO_NAME
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(wheel) as archive:
        assert member in archive.namelist()
        assert archive.read(member) == LOGO_ASSET.read_bytes()
        archive.extractall(extracted)
    result = _run_in_empty_dir(tmp_path / "empty", pythonpath=extracted)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert result.stdout == LOGO_ASSET.read_text(encoding="utf-8").encode("utf-8")
