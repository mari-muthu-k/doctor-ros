"""Bug condition exploration test for defect D: binary PGM map images.

Spec: .kiro/specs/9-example-fleet-run-fixes (task 2). Expected to FAIL on unfixed code
(``'utf-8' codec can't decode byte 0xfe``).

**Validates: Requirements 2.17**
"""

from __future__ import annotations

from pathlib import Path
import subprocess

from doctor_ros.domain.models import AnalysisRequest
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.analysis import AnalysisService

MAP_YAML = "image: hospital.pgm\nresolution: 0.05\norigin: [-1.5, -2.0, 0.0]\nnegate: 0\n"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)
    return done.stdout.strip()


def _repo_with_pgm(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    (root / "maps").mkdir()
    (root / "maps" / "hospital.pgm").write_bytes(b"P5\n# created by map_saver\n4 3\n255\n" + bytes([0xfe, 0x00, 0xcd] * 4))
    (root / "maps" / "hospital.yaml").write_text(MAP_YAML, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    _git(root, "branch", "-M", "main")
    return root


def test_binary_pgm_is_analyzed_without_utf8_error_and_records_header(tmp_path: Path):
    root = _repo_with_pgm(tmp_path)

    result = _analyze(root)

    messages = " ".join(f"{d.code} {d.message} {d.cause}" for d in result.diagnostics)
    assert "utf-8" not in messages.lower(), messages
    assert not any(d.code == "unreadable_input" for d in result.diagnostics)
    items = [item for item in result.inventory if str(item["path"]).endswith("hospital.pgm")]
    assert items, "the map image is missing from the inventory"
    item = items[0]
    assert (item.get("width"), item.get("height"), item.get("max_value")) == (4, 3, 255), item
    assert item.get("resolution") == 0.05 and item.get("origin") == [-1.5, -2.0, 0.0], item


def _analyze(root: Path):
    return AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))
