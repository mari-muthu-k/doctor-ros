"""Tests for dev/generate_jazzy_snapshot.py using local fixtures and a blocked network."""

from __future__ import annotations

import importlib.util
import json
import re
import socket
import sys
import tempfile
import urllib.error
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "dev" / "generate_jazzy_snapshot.py"
SHA = "0123456789abcdef0123456789abcdef01234567"

_spec = importlib.util.spec_from_file_location("generate_jazzy_snapshot", SCRIPT)
gen = importlib.util.module_from_spec(_spec)
sys.modules["generate_jazzy_snapshot"] = gen
_spec.loader.exec_module(gen)

DISTRIBUTION = {
    "type": "distribution",
    "version": 2,
    "repositories": {
        # multi-package repository: release.packages lists the packages
        "ros2_control": {
            "release": {
                "packages": ["controller_manager", "hardware_interface"],
                "url": "https://example.test/ros2_control-release.git",
                "version": "4.50.0-1",
            }
        },
        # single-package repository: no packages list, package = repository name
        "zstd_vendor": {
            "release": {"url": "https://example.test/zstd.git", "version": "0.1.0-1"}
        },
        "ackermann_msgs": {
            "release": {"url": "https://example.test/ack.git", "version": "2.0.0-1"}
        },
        # pending release: no version
        "pending_pkg": {"release": {"url": "https://example.test/p.git"}},
        # no url
        "no_url_pkg": {"release": {"version": "1.0.0-1"}},
        # source only, never released
        "source_only": {"source": {"type": "git", "url": "https://example.test/s.git"}},
    },
}
BASE = {
    "acl": {"ubuntu": ["acl", "libacl1-dev"], "debian": ["acl"]},
    "boost": {"ubuntu": {"noble": ["libboost-all-dev"], "jammy": ["libboost-dev"]}},
    "git": {"ubuntu": {"*": ["git"]}},
    "jammy_only": {"ubuntu": {"jammy": ["x"]}},
    "arch_only": {"arch": ["y"]},
    "noble_null": {"ubuntu": {"noble": None}},
    "zstd_vendor": {"ubuntu": ["libzstd-dev"]},  # collides with a ROS package: removed
}
PYTHON = {
    "python3-yaml": {"ubuntu": {"pip": {"packages": ["pyyaml"]}}},
    "python3-numpy": {"ubuntu": ["python3-numpy"]},
}
RUBY = {"ruby-dev": {"ubuntu": {"apt": {"packages": ["ruby-dev"]}}}}


def write_sources(directory: Path, *, date: str = "2026-03-04T23:30:00-05:00") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "jazzy").mkdir(exist_ok=True)
    (directory / "rosdep").mkdir(exist_ok=True)
    (directory / "commit.json").write_text(json.dumps({"sha": SHA, "date": date}), encoding="utf-8")
    for rel, data in (
        ("jazzy/distribution.yaml", DISTRIBUTION),
        ("rosdep/base.yaml", BASE),
        ("rosdep/python.yaml", PYTHON),
        ("rosdep/ruby.yaml", RUBY),
    ):
        (directory / rel).write_text(yaml.safe_dump(data), encoding="utf-8")
    return directory


@pytest.fixture(autouse=True)
def blocked_network(monkeypatch):
    """Any socket connection attempt fails the test."""
    attempts: list[object] = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise AssertionError(f"network connection attempted: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield attempts


def run(source_dir: Path, output: Path, *extra: str) -> int:
    return gen.main(["--source-dir", str(source_dir), "--output", str(output), *extra])


def test_snapshot_content_from_local_fixture(tmp_path):
    src = write_sources(tmp_path / "src")
    out = tmp_path / "out" / "jazzy-snapshot.json"
    assert run(src, out) == 0

    raw = out.read_bytes()
    assert raw.endswith(b"}\n") and not raw.endswith(b"\n\n")
    data = json.loads(raw)
    assert raw == (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
    assert data["schema_version"] == 1
    # commit 2026-03-04T23:30-05:00 is 2026-03-05 in UTC
    assert data["snapshot_date"] == "2026-03-05"
    assert [s["url"] for s in data["sources"]] == [
        f"https://raw.githubusercontent.com/ros/rosdistro/{SHA}/{p}"
        for p in (
            "jazzy/distribution.yaml",
            "rosdep/base.yaml",
            "rosdep/python.yaml",
            "rosdep/ruby.yaml",
        )
    ]
    assert all(re.fullmatch(r"[0-9a-f]{40}", s["commit"]) for s in data["sources"])
    assert data["packages"] == [
        "ackermann_msgs",
        "controller_manager",
        "hardware_interface",
        "zstd_vendor",
    ]
    assert data["system_keys"] == [
        "acl",
        "boost",
        "git",
        "python3-numpy",
        "python3-yaml",
        "ruby-dev",
    ]
    assert list(data) == sorted(data)


def test_explicit_date_overrides_commit_date(tmp_path):
    src = write_sources(tmp_path / "src")
    out = tmp_path / "snap.json"
    assert run(src, out, "--date", "2020-01-02") == 0
    assert json.loads(out.read_text(encoding="utf-8"))["snapshot_date"] == "2020-01-02"


def test_invalid_date_is_rejected(tmp_path):
    src = write_sources(tmp_path / "src")
    with pytest.raises(SystemExit):
        run(src, tmp_path / "snap.json", "--date", "2020-13-45")


def test_two_runs_are_byte_identical_with_network_blocked(tmp_path, blocked_network):
    src = write_sources(tmp_path / "src")
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    assert run(src, first) == 0
    assert run(src, second) == 0
    assert first.read_bytes() == second.read_bytes()
    assert blocked_network == []


def test_default_sources_use_the_network_and_failure_is_clean(tmp_path, capsys):
    out = tmp_path / "snap.json"
    out.write_bytes(b"old\n")
    assert gen.main(["--output", str(out)]) == 1
    err = capsys.readouterr().err
    assert err.startswith(
        "jazzy snapshot: could not fetch https://api.github.com/repos/ros/rosdistro/commits/master: "
    )
    assert out.read_bytes() == b"old\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["snap.json"]


def _failing_fetch(src: Path, bad_path: str, error: Exception):
    resolve, fetch = gen.directory_sources(src)

    def failing(url: str) -> str:
        if url.endswith(bad_path):
            if isinstance(error, str):  # replacement text
                return error
            raise error
        return fetch(url)

    return resolve, failing


@pytest.mark.parametrize("bad_path", [gen.DISTRIBUTION_PATH, *gen.ROSDEP_PATHS])
@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("timed out"),
        urllib.error.HTTPError("u", 404, "Not Found", None, None),
        "key: [unclosed",  # unparsable YAML
        "- just\n- a list\n",  # parses, wrong shape
    ],
    ids=["timeout", "http-404", "bad-yaml", "bad-shape"],
)
def test_failing_source_exits_nonzero_and_changes_nothing(tmp_path, capsys, bad_path, error):
    src = write_sources(tmp_path / "src")
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    out = target_dir / "jazzy-snapshot.json"
    out.write_bytes(b'{"keep": "me"}\n')
    resolve, fetch = _failing_fetch(src, bad_path, error)

    code = gen.main(["--output", str(out)], resolve_commit=resolve, fetch_text=fetch)

    assert code == 1
    err = capsys.readouterr().err
    expected_url = f"https://raw.githubusercontent.com/ros/rosdistro/{SHA}/{bad_path}"
    assert err.startswith(f"jazzy snapshot: could not fetch {expected_url}: ")
    assert out.read_bytes() == b'{"keep": "me"}\n'
    assert [p.name for p in target_dir.iterdir()] == ["jazzy-snapshot.json"]


def test_failed_commit_resolution_names_the_api_url(tmp_path, capsys):
    out = tmp_path / "snap.json"

    def resolve(ref: str):
        raise TimeoutError("timed out")

    code = gen.main(
        ["--output", str(out), "--rosdistro-ref", "jazzy"],
        resolve_commit=resolve,
        fetch_text=lambda url: "",
    )
    assert code == 1
    assert (
        "could not fetch https://api.github.com/repos/ros/rosdistro/commits/jazzy: timed out"
        in capsys.readouterr().err
    )
    assert not out.exists()


def test_failed_write_removes_the_temp_file(tmp_path, monkeypatch):
    out = tmp_path / "snap.json"
    out.write_bytes(b"old\n")

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(gen.os, "replace", boom)
    src = write_sources(tmp_path / "src")
    assert run(src, out) == 1
    assert out.read_bytes() == b"old\n"
    assert [p.name for p in tmp_path.iterdir() if p.name != "src"] == ["snap.json"]


def test_pyproject_dependencies_unchanged_and_dev_excluded():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert config["project"]["dependencies"] == [
        "PyYAML>=6.0",
        "tree-sitter>=0.23",
        "tree-sitter-cpp>=0.23",
        "tomli>=2.0; python_version < '3.11'",
        "rosbags<0.11,>=0.10",
    ]
    targets = config["tool"]["hatch"]["build"]["targets"]
    assert "/dev" in targets["wheel"]["exclude"]
    assert "/dev" in targets["sdist"]["exclude"]
    assert not any("dev" in str(p) for p in targets["wheel"]["packages"])


# --- property test -------------------------------------------------------------------

_names = st.from_regex(r"[a-z][a-z0-9_]{0,7}", fullmatch=True)
_release = st.fixed_dictionaries(
    {
        "url": st.sampled_from(["https://example.test/r.git", ""]),
        "version": st.sampled_from(["1.0.0-1", ""]),
    },
    optional={"packages": st.lists(_names, max_size=4)},
)
_repo = st.one_of(
    st.builds(lambda r: {"release": r}, _release),
    st.just({"source": {"type": "git"}}),
)
_rule = st.one_of(
    st.just({"ubuntu": ["pkg"]}),
    st.just({"ubuntu": {"noble": ["pkg"]}}),
    st.just({"ubuntu": {"*": ["pkg"]}}),
    st.just({"ubuntu": {"jammy": ["pkg"]}}),
    st.just({"ubuntu": {"pip": {"packages": ["pkg"]}}}),
    st.just({"arch": ["pkg"]}),
)


@settings(max_examples=100, deadline=None)
@given(
    repos=st.dictionaries(_names, _repo, max_size=12),
    base=st.dictionaries(_names, _rule, max_size=12),
    python=st.dictionaries(_names, _rule, max_size=12),
    ruby=st.dictionaries(_names, _rule, max_size=6),
)
def test_snapshot_generation_is_deterministic(repos, base, python, ruby):
    """Feature: 11-jazzy-deps, Property 1: Snapshot generation is deterministic

    **Validates: Requirements 3.4, 8.11**
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src"
        (src / "jazzy").mkdir(parents=True)
        (src / "rosdep").mkdir()
        (src / "commit.json").write_text(json.dumps({"sha": SHA, "date": "2026-01-01T00:00:00Z"}))
        for rel, data in (
            ("jazzy/distribution.yaml", {"repositories": repos}),
            ("rosdep/base.yaml", base),
            ("rosdep/python.yaml", python),
            ("rosdep/ruby.yaml", ruby),
        ):
            (src / rel).write_text(yaml.safe_dump(data), encoding="utf-8")

        a, b = root / "a.json", root / "b.json"
        assert run(src, a, "--date", "2026-01-02") == 0
        assert run(src, b, "--date", "2026-01-02") == 0
        assert a.read_bytes() == b.read_bytes()

        data = json.loads(a.read_bytes())
        for field in ("packages", "system_keys"):
            encoded = [name.encode("utf-8") for name in data[field]]
            assert encoded == sorted(set(encoded))
        assert not set(data["packages"]) & set(data["system_keys"])
