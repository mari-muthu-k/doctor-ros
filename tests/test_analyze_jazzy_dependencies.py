"""The Jazzy dependencies table in analysis.md and analysis.json."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from doctor_ros.domain.models import AnalysisRequest
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.resources import JazzySnapshotError, load_jazzy_snapshot
from doctor_ros.services import analysis as analysis_module
from doctor_ros.services.analysis import AnalysisService
from doctor_ros.services.jazzy_dependencies import DEPENDENCY_CLASSES

_PACKAGE_XML = """<package format="2">
  <name>{name}</name>
  <version>0.0.1</version>
  <description>x</description>
  <maintainer email="a@b.c">a</maintainer>
  <license>MIT</license>
  {deps}
</package>
"""


def _git(root: Path, *args: str) -> None:
    subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)


def _repo(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    snapshot = load_jazzy_snapshot()
    on_jazzy = sorted(snapshot.packages)[0]
    key = sorted(snapshot.system_keys)[0]
    files = {
        "src/app/package.xml": _PACKAGE_XML.format(
            name="app",
            deps=f"<depend>lib</depend><depend>move_base</depend><depend>{on_jazzy}</depend>"
            f"<depend>{key}</depend><depend>no_such_pkg_zzz</depend>",
        ),
        "src/lib/package.xml": _PACKAGE_XML.format(name="lib", deps="<depend>roscpp</depend>"),
        **(extra or {}),
    }
    for relative, text in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    _git(root, "branch", "-M", "main")
    return root


def _analyze(root: Path):
    return AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))


def test_table_is_in_both_artifacts_with_date_and_five_counts(tmp_path: Path):
    root = _repo(tmp_path)
    result = _analyze(root)
    assert result.succeeded
    data = json.loads((root / "migration/analysis.json").read_text(encoding="utf-8"))
    table = data["jazzy_dependencies"]
    assert table["snapshot_date"] == load_jazzy_snapshot().snapshot_date
    assert set(table["counts"]) == set(DEPENDENCY_CLASSES)
    assert sum(table["counts"].values()) == len(table["rows"])
    classes = {(row["package"], row["dependency"]): row["class"] for row in table["rows"]}
    assert classes[("app", "lib")] == "workspace"
    assert classes[("app", "move_base")] == "renamed"
    assert classes[("app", "no_such_pkg_zzz")] == "not on jazzy"
    markdown = (root / "migration/analysis.md").read_text(encoding="utf-8")
    assert "## Jazzy dependencies" in markdown
    assert f"Snapshot date: {table['snapshot_date']}" in markdown
    assert all(f"{name}: " in markdown for name in DEPENDENCY_CLASSES)
    assert "| Package | Dependency | Class | ROS 2 target | Robots |" in markdown
    assert "| app | move_base | renamed | nav2_bringup |" in markdown or "| app | move_base | renamed |" in markdown


def test_two_runs_give_identical_artifacts(tmp_path: Path):
    # A rerun on the same repository has nothing new to commit, so compare two identical repositories.
    contents = []
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        root = _repo(tmp_path / name)
        assert _analyze(root).succeeded
        contents.append([(root / n).read_bytes() for n in ("migration/analysis.json", "migration/analysis.md")])
    assert contents[0] == contents[1]


def test_missing_snapshot_fails_and_keeps_old_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _repo(tmp_path)
    assert _analyze(root).succeeded
    old = [(root / name).read_bytes() for name in ("migration/analysis.json", "migration/analysis.md")]

    def missing():
        raise JazzySnapshotError("jazzy snapshot jazzy-snapshot.json is missing or unreadable")

    monkeypatch.setattr(analysis_module, "load_jazzy_snapshot", missing)
    result = _analyze(root)
    assert not result.succeeded and result.outcome == "failure"
    assert any("jazzy-snapshot.json" in d.message for d in result.diagnostics)
    assert old == [(root / name).read_bytes() for name in ("migration/analysis.json", "migration/analysis.md")]


def test_unparsable_package_xml_fails_and_names_the_file(tmp_path: Path):
    root = _repo(tmp_path)
    assert _analyze(root).succeeded
    old = [(root / name).read_bytes() for name in ("migration/analysis.json", "migration/analysis.md")]
    (root / "src/lib/package.xml").write_text("<package><name>lib</package", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "break")
    result = _analyze(root)
    assert not result.succeeded and result.outcome == "failure"
    assert any("src/lib/package.xml" in d.message for d in result.diagnostics)
    assert old == [(root / name).read_bytes() for name in ("migration/analysis.json", "migration/analysis.md")]
