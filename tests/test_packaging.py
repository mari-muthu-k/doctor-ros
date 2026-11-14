from pathlib import Path
import tarfile
import tomllib
import zipfile

from doctor_ros import __version__
from doctor_ros.resources import read_jazzy_dockerfile

ROOT = Path(__file__).parents[1]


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
    assert __version__ == "0.1.0.dev0"
    assert metadata["tool"]["hatch"]["version"]["path"] == "src/doctor_ros/__about__.py"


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
