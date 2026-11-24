"""Small deterministic property checks for the pure foundation boundary."""

from pathlib import Path

import pytest

from doctor_ros.domain.models import RepositorySnapshot
from doctor_ros.domain.paths import ArtifactPolicy, PathContainmentError, normalize_repository_relative_path


@pytest.mark.parametrize("paths", [
    (("a",), ("b",), ("c",)),
    (("z", "a"), ("m",), ("a", "q")),
    ((), (), ("untracked",)),
])
def test_dirty_path_union_is_sorted_and_duplicate_free_for_all_snapshot_shapes(paths):
    snapshot = RepositorySnapshot(Path("/repo"), "main", frozenset({"main"}), "head", *paths)
    assert snapshot.dirty_paths == tuple(sorted(set().union(*map(set, paths))))


@pytest.mark.parametrize("relative", ["src/a.py", "migration/analysis.json", ".git/doctor-ros/state.yaml"])
def test_normalized_repository_paths_are_stable_under_repeated_normalization(relative):
    first = normalize_repository_relative_path(Path("/repo"), relative)
    second = normalize_repository_relative_path(Path("/repo"), first)
    assert first == second


@pytest.mark.parametrize("stage,path", [
    ("setup", "migration/migration-state.yaml"),
    ("analyze", "migration/analysis.md"),
    ("analyze", "migration/analysis.json"),
    ("analyze", "migration/fleet/fleet-interface.yaml"),
    ("migrate", "migration/changes.json"),
    ("build", "migration/logs/outcome.json"),
])
def test_artifact_allow_list_accepts_every_declared_stage_artifact(stage, path):
    assert ArtifactPolicy().is_allowed(stage, path)


def test_path_containment_rejects_every_parent_escape_prefix():
    for path in ("..", "../x", "src/../../x", "/outside/x"):
        with pytest.raises(PathContainmentError):
            normalize_repository_relative_path(Path("/repo"), path)
