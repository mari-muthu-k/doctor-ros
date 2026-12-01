#!/usr/bin/env python3
"""Regenerate ``src/doctor_ros/data/jazzy-snapshot.json`` from official rosdistro data.

Development script only: it is excluded from the wheel and the sdist and is not a
Doctor ROS stage. Standard library plus PyYAML (already a runtime dependency).

Usage:
    python dev/generate_jazzy_snapshot.py [--date YYYY-MM-DD] [--rosdistro-ref REF]
                                          [--output PATH] [--source-dir DIR]

Sources, all read at one resolved commit of ``ros/rosdistro``:
``jazzy/distribution.yaml``, ``rosdep/base.yaml``, ``rosdep/python.yaml``,
``rosdep/ruby.yaml``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

import yaml

SCHEMA_VERSION = 1
TIMEOUT_SECONDS = 60
REPOSITORY = "ros/rosdistro"
DISTRIBUTION_PATH = "jazzy/distribution.yaml"
ROSDEP_PATHS = ("rosdep/base.yaml", "rosdep/python.yaml", "rosdep/ruby.yaml")
DEFAULT_OUTPUT = (
    Path(__file__).resolve().parent.parent / "src" / "doctor_ros" / "data" / "jazzy-snapshot.json"
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# Installer names that may appear directly under ``ubuntu`` (no version level).
_INSTALLERS = frozenset(
    {"apt", "pip", "pip3", "pipx", "source", "gem", "snap", "npm", "cargo", "conda", "port"}
)

ResolveCommit = Callable[[str], "tuple[str, str]"]  # ref -> (sha, committer date ISO 8601)
FetchText = Callable[[str], str]  # url -> text


class SourceError(Exception):
    """A source could not be fetched or parsed; ``url`` names the source."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"jazzy snapshot: could not fetch {url}: {reason}")
        self.url = url
        self.reason = reason


def commit_api_url(ref: str) -> str:
    return f"https://api.github.com/repos/{REPOSITORY}/commits/{ref}"


def raw_url(commit: str, path: str) -> str:
    return f"https://raw.githubusercontent.com/{REPOSITORY}/{commit}/{path}"


def _http_get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "doctor-ros-snapshot"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        if response.status != 200:
            raise OSError(f"HTTP {response.status}")
        return response.read().decode("utf-8")


def network_fetch_text(url: str) -> str:
    return _http_get(url)


def network_resolve_commit(ref: str) -> tuple[str, str]:
    payload = json.loads(_http_get(commit_api_url(ref)))
    return payload["sha"], payload["commit"]["committer"]["date"]


def directory_sources(source_dir: Path) -> tuple[ResolveCommit, FetchText]:
    """Local stand-in for the network: ``commit.json`` plus the four source files."""

    def resolve(ref: str) -> tuple[str, str]:
        data = json.loads((source_dir / "commit.json").read_text(encoding="utf-8"))
        return data["sha"], data["date"]

    def fetch(url: str) -> str:
        path = url.split("/", 6)[-1] if url.startswith("https://raw.") else url
        return (source_dir / path).read_text(encoding="utf-8")

    return resolve, fetch


def commit_date_utc(value: str) -> str:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).date().isoformat()


def _load_yaml(text: str) -> dict[str, Any]:
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("top level is not a mapping")
    return data


def parse_distribution(text: str) -> list[str]:
    """Package names with ``release.version`` and ``release.url``, sorted, unique.

    Real structure: ``repositories`` maps a repository name to a mapping whose
    ``release`` has ``url``, ``version`` and, for multi-package repositories, a
    ``packages`` list. A repository without ``release.packages`` (single-package)
    releases one package named like the repository.
    """
    repositories = _load_yaml(text).get("repositories")
    if not isinstance(repositories, dict):
        raise ValueError("no 'repositories' mapping")
    names: set[str] = set()
    for repo_name, repo in repositories.items():
        release = repo.get("release") if isinstance(repo, dict) else None
        if not isinstance(release, dict) or not release.get("version") or not release.get("url"):
            continue
        listed = release.get("packages")
        if listed is None:
            names.add(str(repo_name))
        elif isinstance(listed, list):
            names.update(str(item) for item in listed)
        else:
            raise ValueError(f"repository {repo_name!r}: release.packages is not a list")
    return sorted(names)


def _resolves_for_ubuntu(rule: Any) -> bool:
    """Whether a rosdep rule resolves for ubuntu noble (rosdep ``get_rule_for_platform``)."""
    if not isinstance(rule, dict):
        return False
    ubuntu = rule["ubuntu"] if "ubuntu" in rule else rule.get("*")
    if ubuntu is None:
        return False
    if not isinstance(ubuntu, dict):
        return True  # bare list or string: the default installer
    if "noble" in ubuntu:
        return ubuntu["noble"] is not None
    if "*" in ubuntu:
        return ubuntu["*"] is not None
    return any(key in _INSTALLERS for key in ubuntu)  # installer dict without a version level


def parse_rosdep_keys(texts: Sequence[str], packages: Sequence[str]) -> list[str]:
    """Keys that resolve for ubuntu in any rosdep file, minus ROS package names."""
    keys: set[str] = set()
    for text in texts:
        for key, rule in _load_yaml(text).items():
            if _resolves_for_ubuntu(rule):
                keys.add(str(key))
    return sorted(keys - set(packages))


def build_snapshot(
    packages: Sequence[str],
    system_keys: Sequence[str],
    sources: Sequence[dict[str, str]],
    date: str,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "snapshot_date": date,
        "sources": [dict(source) for source in sources],
        "packages": sorted(set(packages)),
        "system_keys": sorted(set(system_keys) - set(packages)),
    }


def render(snapshot: dict[str, Any]) -> bytes:
    return (json.dumps(snapshot, indent=2, sort_keys=True) + "\n").encode("utf-8")


def write_atomic(path: Path, data: bytes) -> None:
    """Write via a temp file in the target directory, then ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def generate(
    *,
    ref: str,
    date: str | None,
    resolve_commit: ResolveCommit,
    fetch_text: FetchText,
) -> bytes:
    """Fetch and parse every source; return the snapshot bytes. Raises SourceError."""
    try:
        sha, commit_date = resolve_commit(ref)
        if not _SHA_RE.match(sha):
            raise ValueError(f"not a 40 character commit hash: {sha!r}")
        resolved_date = date or commit_date_utc(commit_date)
    except Exception as exc:  # noqa: BLE001 - reported with the source URL
        raise SourceError(commit_api_url(ref), _reason(exc)) from exc

    texts: dict[str, str] = {}
    sources: list[dict[str, str]] = []
    for path in (DISTRIBUTION_PATH, *ROSDEP_PATHS):
        url = raw_url(sha, path)
        try:
            texts[path] = fetch_text(url)
            if path == DISTRIBUTION_PATH:
                packages = parse_distribution(texts[path])
            else:
                _load_yaml(texts[path])
        except Exception as exc:  # noqa: BLE001 - reported with the source URL
            raise SourceError(url, _reason(exc)) from exc
        sources.append({"url": url, "commit": sha})

    try:
        system_keys = parse_rosdep_keys([texts[p] for p in ROSDEP_PATHS], packages)
    except Exception as exc:  # noqa: BLE001
        raise SourceError(sources[1]["url"], _reason(exc)) from exc
    return render(build_snapshot(packages, system_keys, sources, resolved_date))


def _reason(exc: Exception) -> str:
    return str(exc) or type(exc).__name__


def _date_argument(value: str) -> str:
    if not _DATE_RE.match(value):
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def main(
    argv: Sequence[str] | None = None,
    *,
    resolve_commit: ResolveCommit | None = None,
    fetch_text: FetchText | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="Generate the Jazzy package snapshot.")
    parser.add_argument("--date", type=_date_argument, help="snapshot date; default: UTC date of the commit")
    parser.add_argument("--rosdistro-ref", default="master", help="ros/rosdistro branch, tag or commit")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--source-dir", type=Path, help="read sources from a local directory (tests)")
    args = parser.parse_args(argv)

    if args.source_dir is not None:
        resolve_commit, fetch_text = directory_sources(args.source_dir)
    resolve_commit = resolve_commit or network_resolve_commit
    fetch_text = fetch_text or network_fetch_text

    try:
        data = generate(
            ref=args.rosdistro_ref,
            date=args.date,
            resolve_commit=resolve_commit,
            fetch_text=fetch_text,
        )
        write_atomic(args.output, data)
    except SourceError as exc:
        print(exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"jazzy snapshot: could not write {args.output}: {_reason(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
