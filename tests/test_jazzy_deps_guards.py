"""Guard tests for spec 11-jazzy-deps: no Context7 in the deterministic stages, six tools, version unchanged.

Validates: Requirements 2.6, 2.7, 8.1, 8.8, 8.9
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

import pytest

from doctor_ros.mcp_server import TOOL_NAMES, MCPServer

ROOT = Path(__file__).parents[1]
SRC = ROOT / "src"

ENTRY_POINTS = (
    "doctor_ros.services.analysis",
    "doctor_ros.services.migration",
    "doctor_ros.services.build",
    "doctor_ros.cli",
    "doctor_ros.mcp_server",
)

# The dashboard is a separate, user-started local web server (`doctor-ros start`). The CLI imports it lazily
# and it is not part of the analyze/migrate/build stages, so it is excluded from the closure.
EXCLUDED_PREFIXES = ("doctor_ros.dashboard",)

NETWORK_MODULES = ("socket", "ssl", "requests", "httpx", "aiohttp", "urllib.request", "http.client", "http.server",
                   "ftplib", "smtplib", "websockets")


def _module_file(name: str, src: Path) -> Path | None:
    base = src.joinpath(*name.split("."))
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    return None


def _imports_of(name: str, path: Path) -> tuple[set[str], set[str]]:
    """Return (doctor_ros modules imported, all absolute imported names) for one source file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    local: set[str] = set()
    external: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                parts = parts[: len(parts) - node.level + 1]
                module = ".".join(parts + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            targets = [module] + [f"{module}.{alias.name}" for alias in node.names]
        else:
            continue
        for target in targets:
            (local if target.split(".")[0] == "doctor_ros" else external).add(target)
    return local, external


def import_closure(entries, src: Path = SRC, root_package: str = "doctor_ros") -> dict[str, Path]:
    found: dict[str, Path] = {}
    pending = list(entries)
    while pending:
        name = pending.pop()
        if name in found or name.startswith(EXCLUDED_PREFIXES):
            continue
        path = _module_file(name, src)
        if path is None:
            continue
        found[name] = path
        # importing a.b.c also imports the parent packages
        parts = name.split(".")
        pending.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        pending.extend(_imports_of(name, path)[0])
    return found


def modules_mentioning(closure: dict[str, Path], needle: str) -> list[str]:
    return sorted(name for name, path in closure.items()
                  if needle.lower() in path.read_text(encoding="utf-8").lower())


def network_imports(closure: dict[str, Path]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for name, path in closure.items():
        hits = sorted(
            target for target in _imports_of(name, path)[1]
            if any(target == bad or target.startswith(bad + ".") for bad in NETWORK_MODULES)
        )
        if hits:
            result[name] = hits
    return result


def test_closure_covers_the_stage_entry_points():
    closure = import_closure(ENTRY_POINTS)
    for entry in ENTRY_POINTS:
        assert entry in closure
    assert "doctor_ros.services.jazzy_dependencies" in closure or "doctor_ros.services.analysis" in closure
    assert not any(name.startswith(EXCLUDED_PREFIXES) for name in closure)


def test_no_module_reachable_from_analyze_migrate_build_mentions_context7():
    closure = import_closure(ENTRY_POINTS)
    assert modules_mentioning(closure, "context7") == []


def test_context7_detector_finds_a_planted_reference(tmp_path):
    package = tmp_path / "doctor_ros"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "entry.py").write_text("from doctor_ros import planted\n", encoding="utf-8")
    (package / "planted.py").write_text("URL = 'https://mcp.CONTEXT7.com/mcp'\n", encoding="utf-8")
    (package / "clean.py").write_text("X = 1\n", encoding="utf-8")
    closure = import_closure(["doctor_ros.entry"], src=tmp_path)
    assert set(closure) == {"doctor_ros", "doctor_ros.entry", "doctor_ros.planted"}
    assert modules_mentioning(closure, "context7") == ["doctor_ros.planted"]


def test_network_detector_finds_a_planted_import(tmp_path):
    package = tmp_path / "doctor_ros"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "entry.py").write_text("import urllib.request\nimport urllib.parse\n", encoding="utf-8")
    closure = import_closure(["doctor_ros.entry"], src=tmp_path)
    assert network_imports(closure) == {"doctor_ros.entry": ["urllib.request"]}


def test_deterministic_stages_import_no_network_library():
    # Static check rather than blocking sockets at runtime: the build stage needs container tooling that the
    # existing fakes only partly cover, and an import-level guarantee covers every code path, not just one run.
    # `urllib.parse` is string handling and allowed; the dashboard HTTP server is excluded (see EXCLUDED_PREFIXES).
    closure = import_closure(ENTRY_POINTS)
    assert network_imports(closure) == {}


def test_mcp_server_lists_exactly_six_tools():
    expected = ["analyze", "migrate", "build", "verify", "fleet_config", "deploy"]
    assert len(TOOL_NAMES) == 6
    listed = [tool["name"] for tool in MCPServer().list_tools()]
    assert len(listed) == 6
    assert listed == expected == list(TOOL_NAMES)


# --- version unchanged versus the merge-base with origin/main -------------------------------------------------

def _git(*args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _base() -> str | None:
    for ref in ("origin/main", "main"):
        out = _git("merge-base", "HEAD", ref)
        if out and out.strip():
            return out.strip()
    return None


def _front_matter_version(text: str) -> str | None:
    match = re.match(r"---\r?\n(.*?)\r?\n---", text, re.S)
    if not match:
        return None
    found = re.search(r"^version:\s*[\"']?([^\s\"']+)", match.group(1), re.M)
    return found.group(1) if found else None


def _versions(read) -> dict[str, str | None]:
    """Collect every version string using `read(relative_path) -> text | None`."""
    result: dict[str, str | None] = {}
    about = read("src/doctor_ros/__about__.py")
    found = re.search(r"__version__\s*=\s*[\"']([^\"']+)", about or "")
    result["__about__"] = found.group(1) if found else None
    plugin = read("plugin.json")
    result["plugin.json"] = json.loads(plugin).get("version") if plugin else None
    mcp = read("mcp.json")
    found = re.search(r"doctor-ros-mcp==([\w.+-]+)", mcp or "")
    result["mcp.json"] = found.group(1) if found else None
    dashboard = read("skills/open-dashboard/SKILL.md")
    found = re.search(r"uvx --from doctor-ros-mcp==([\w.+-]+)", dashboard or "")
    result["open-dashboard pin"] = found.group(1) if found else None
    for skill in sorted((ROOT / "skills").glob("*/SKILL.md")):
        rel = skill.relative_to(ROOT).as_posix()
        text = read(rel)
        result[f"{rel} front matter"] = _front_matter_version(text) if text else None
    return result


def test_version_strings_are_unchanged_since_the_base():
    base = _base()
    if base is None:
        pytest.skip("git or the merge-base with origin/main (or main) is unavailable")

    def committed(rel: str) -> str | None:
        return _git("show", f"{base}:{rel}")

    def current(rel: str) -> str | None:
        path = ROOT / rel
        return path.read_text(encoding="utf-8") if path.is_file() else None

    before, now = _versions(committed), _versions(current)
    assert before["__about__"] and now["__about__"], "version must be readable in __about__.py"
    changed = {key: (before.get(key), value) for key, value in now.items() if key in before and before[key] != value}
    assert changed == {}, f"version strings changed versus {base[:10]}: {changed}"
