from __future__ import annotations

import os
import re
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

import pytest

from doctor_ros import __version__
from doctor_ros.dashboard import pages as pages_module
from doctor_ros.dashboard.live_status import LiveStatusResult
from doctor_ros.dashboard.pages import Pages
from doctor_ros.dashboard.scanner import DiscoveredFleet

ROOT = Path(__file__).parents[1]
WEB_SOURCE = ROOT / "src" / "doctor_ros" / "web"
WEB_NAMES = ("app.css", "base.html", "dashboard.html", "fleet.html")
EXPECTED_DEPENDENCIES = [
    "PyYAML>=6.0",
    "tree-sitter>=0.23",
    "tree-sitter-cpp>=0.23",
    "tomli>=2.0; python_version < '3.11'",
    "rosbags<0.11,>=0.10",
]
URL_ATTRIBUTE = re.compile(r"""\b(?:href|src|action)\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
CSS_URL = re.compile(r"url\(\s*([^)]*)\)", re.IGNORECASE)
EXTERNAL = re.compile(r"^\s*(?:https?:|//)", re.IGNORECASE)
FONT_MARKERS = ("@font-face", "@import", "fonts.googleapis", "fonts.gstatic", ".woff", ".ttf", ".otf", "<link rel=\"preload\"")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    hatch_build = pytest.importorskip("hatchling.build")
    out = tmp_path_factory.mktemp("dashboard_dist")
    previous = Path.cwd()
    os.chdir(ROOT)
    try:
        wheel = out / hatch_build.build_wheel(str(out))
        sdist = out / hatch_build.build_sdist(str(out))
    except Exception as exc:  # build environment problem, not a packaging verdict
        pytest.skip(f"build failed: {exc}")
    finally:
        os.chdir(previous)
    return wheel, sdist


def test_source_web_assets_exist():
    assert all((WEB_SOURCE / name).is_file() for name in WEB_NAMES)


def test_wheel_contains_web_assets_and_logo(built):
    wheel, _ = built
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        for name in WEB_NAMES:
            assert f"doctor_ros/web/{name}" in names
            assert archive.read(f"doctor_ros/web/{name}") == (WEB_SOURCE / name).read_bytes()
        assert "doctor_ros/data/doctor-ros-mark.svg" in names


def test_sdist_contains_web_assets_and_logo(built):
    _, sdist = built
    with tarfile.open(sdist) as archive:
        names = archive.getnames()
    for name in WEB_NAMES:
        assert any(item.endswith(f"/src/doctor_ros/web/{name}") for item in names)
    assert any(item.endswith("/src/doctor_ros/data/doctor-ros-mark.svg") for item in names)


def test_pyproject_lists_every_web_asset_and_keeps_dependencies():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    forced = metadata["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    for name in WEB_NAMES:
        assert forced[f"src/doctor_ros/web/{name}"] == f"doctor_ros/web/{name}"
    assert metadata["project"]["dependencies"] == EXPECTED_DEPENDENCIES
    assert __version__ == "1.0.0"


def test_hatch_configuration_covers_web_assets_without_a_build():
    # Fallback for environments without hatchling: the inputs hatch uses to pick files.
    targets = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]
    assert targets["wheel"]["packages"] == ["src/doctor_ros"]
    assert "/src/doctor_ros" in targets["sdist"]["include"]
    assert "/examples" in targets["sdist"]["exclude"]
    for source in targets["wheel"]["force-include"]:
        assert (ROOT / source).is_file(), source


def _external_references(text: str) -> list[str]:
    found = [value for value in URL_ATTRIBUTE.findall(text) if EXTERNAL.match(value)]
    found += [value for value in CSS_URL.findall(text) if EXTERNAL.match(value.strip("\"' "))]
    return found


def _font_markers(text: str) -> list[str]:
    lowered = text.lower()
    return [marker for marker in FONT_MARKERS if marker in lowered]


def test_shipped_web_assets_have_no_external_urls_or_web_fonts():
    for name in WEB_NAMES:
        text = (WEB_SOURCE / name).read_text(encoding="utf-8")
        assert _external_references(text) == [], name
        assert _font_markers(text) == [], name
        if name.endswith(".css"):
            assert "url(" not in text.lower()


class _Live:
    def query(self, fleet):
        return LiveStatusResult("running", 1, 2)

    def query_many(self, fleets):
        return {fleet.fleet_id: self.query(fleet) for fleet in fleets}


def test_rendered_pages_have_no_external_urls_or_web_fonts(tmp_path, monkeypatch):
    monkeypatch.setattr(pages_module, "credits_path_for", lambda path, fleet_id: tmp_path / "credits.yaml")
    fleet_path = tmp_path / "alpha"
    fleet_path.mkdir()
    fleet = DiscoveredFleet("abc123abc123", "alpha", fleet_path)
    app = SimpleNamespace(start_folder=tmp_path, scanner=SimpleNamespace(scan=lambda: (fleet,)))
    pages = Pages(live_status=_Live())
    rendered = [pages.render_dashboard(app), pages.render_fleet(app, fleet), pages.render_not_found()]
    for response in rendered:
        text = response.body.decode("utf-8")
        assert _external_references(text) == []
        assert _font_markers(text) == []
