from email.parser import Parser
from pathlib import Path
import tarfile
import zipfile

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

import pytest

from doctor_ros import __version__
from doctor_ros.resources import read_jazzy_dockerfile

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
    assert __version__ == "0.1.0"
    assert project["dependencies"] == EXPECTED_DEPENDENCIES
    assert metadata["tool"]["hatch"]["version"]["path"] == "src/doctor_ros/__about__.py"
    assert metadata["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"] == {
        f"src/doctor_ros/data/{name}": f"doctor_ros/data/{name}"
        for name in (
            "jazzy.Dockerfile", "noetic.Dockerfile", "jazzy-sim.Dockerfile", "ros1_probe.py", "ros2_probe.py",
        )
    }


def test_bundled_dockerfile_is_loaded_as_installed_resource():
    dockerfile = read_jazzy_dockerfile()
    assert "FROM ros:jazzy" in dockerfile
    assert "apt-get update" in dockerfile
    assert "rosdep update" in dockerfile
    assert "colcon" in dockerfile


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
