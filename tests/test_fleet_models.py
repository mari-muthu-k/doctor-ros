"""Task 1.1: fleet profile models, the deterministic emitter and the fleet_config stage boundary."""

from __future__ import annotations

import random

from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.domain.fleet_profile import (
    FleetConfigRequest,
    FleetConfigResult,
    FleetProfile,
    ProfileIssue,
    Tagged,
    UnsupportedRule,
    ValidationFailure,
    default,
    dump_profile,
    inferred,
    iter_tagged,
    load_profile,
    provided,
)
from doctor_ros.domain.models import StageContext
from doctor_ros.domain.paths import ArtifactPolicy
from doctor_ros.fleet.emit import dump_json, dump_yaml
from doctor_ros.services.staging import StageCommitter
from fakes.verify import FakeGit

PROFILE = {
    "schema": "doctor-ros/fleet-profile",
    "version": 1,
    "fleet": {"name": provided("ward_fleet", "config/fleet.yaml")},
    "robots": [{"id": "r1", "namespace": inferred("/r1", "migration/fleet/fleet-interface.yaml#robots/r1/namespace")}],
    "traffic": {
        "waypoints": [inferred({"name": "a", "level": "L1", "x": 1.0, "y": 2.0}, "missions/a.yaml")],
        "lanes": [default({"from": "a", "to": "b", "bidirectional": True}, "two_way_lanes")],
    },
    "unsupported_rules": [provided({"area": "access", "description": "lift", "reason": "not_in_profile_schema_v1"},
                                   "config/fleet.yaml")],
}


def test_tagged_round_trip_and_helpers():
    item = Tagged.from_dict(default(0.2, "recharge_threshold"))
    assert item == Tagged(0.2, "default", None, "recharge_threshold")
    assert Tagged.from_dict(item.to_dict()) == item
    assert "source" not in item.to_dict()


def test_iter_tagged_uses_list_keys_in_field_paths():
    paths = [path for path, _ in iter_tagged(PROFILE)]
    assert paths == [
        "fleet.name",
        "robots[r1].namespace",
        "traffic.lanes[a->b]",
        "traffic.waypoints[a]",
        "unsupported_rules[access:lift]",
    ]


def test_fleet_profile_accessors():
    profile = FleetProfile(PROFILE)
    assert profile.value("fleet.name") == "ward_fleet"
    assert profile.robot_ids() == ["r1"]
    assert profile.robot_value("r1", "namespace") == "/r1"
    assert profile.waypoints()[0]["name"] == "a"
    assert profile.lanes()[0]["to"] == "b"
    assert profile.unsupported() == (
        UnsupportedRule("access", "lift", "not_in_profile_schema_v1", "provided", "config/fleet.yaml"),)
    assert profile.to_dict() == PROFILE


def test_profile_dump_is_stable_through_load():
    text = dump_profile(PROFILE)
    assert load_profile(text) == PROFILE
    assert dump_profile(load_profile(text)) == text
    assert text.endswith("\n") and "\r" not in text and "&id" not in text


def test_result_and_failure_models_serialize():
    failure = ValidationFailure("lane_crosses_occupied", "a->b", "blocked", ((3, 4),))
    assert failure.to_dict()["cells"] == [[3, 4]]
    assert ProfileIssue("x", "fleet.name", "m").to_dict() == {"code": "x", "path": "fleet.name", "message": "m"}
    request = FleetConfigRequest(StageContext("repo", "main", "ros2-jazzy", "baseline"), ["config/a.yaml"])
    assert request.config_paths == ("config/a.yaml",)
    result = FleetConfigResult("failure")
    assert result.artifact_paths[0] == "migration/fleet/fleet-profile.yaml"


_scalars = st.one_of(st.integers(-1000, 1000), st.floats(-1e6, 1e6, allow_nan=False), st.booleans(),
                     st.text(max_size=8), st.none())
_data = st.recursive(
    _scalars,
    lambda inner: st.one_of(st.lists(inner, max_size=4), st.dictionaries(st.text(max_size=6), inner, max_size=4)),
    max_leaves=20,
)


def _shuffle_keys(value, rng):
    if isinstance(value, dict):
        items = list(value.items())
        rng.shuffle(items)
        return {key: _shuffle_keys(item, rng) for key, item in items}
    if isinstance(value, list):
        return [_shuffle_keys(item, rng) for item in value]
    return value


@settings(max_examples=150)
@given(_data, st.integers(0, 10_000))
def test_emitter_is_byte_stable_across_key_order(data, seed):
    """Feature: fleet-config, Property 5 (emitter part)."""
    shuffled = _shuffle_keys(data, random.Random(seed))
    assert dump_yaml(data) == dump_yaml(shuffled)
    assert dump_json(data) == dump_json(shuffled)


def test_emitter_rounds_floats_and_normalizes_negative_zero():
    assert dump_yaml({"a": 0.1234567891, "b": -0.0}) == "a: 0.123457\nb: 0.0\n"


def test_artifact_policy_fleet_config_boundary():
    policy = ArtifactPolicy()
    for path in ("migration/fleet/fleet-profile.yaml", "migration/fleet/assumptions.md",
                 "migration/fleet/fleet-config.json", "migration/fleet/rmf/fleet_adapter.yaml",
                 "migration/fleet/rmf/nav_graphs/f.yaml"):
        assert policy.is_allowed("fleet_config", path), path
    for path in ("migration/fleet/fleet-interface.yaml", "migration/fleet/rmf", "migration/analysis.json",
                 "src/robot.py", "migration/verification.json", "../escape.yaml"):
        assert not policy.is_allowed("fleet_config", path), path
    assert not policy.is_allowed("fleet_config", "migration/fleet/rmf/a.yaml", source_path=True)
    assert not policy.is_allowed("analyze", "migration/fleet/fleet-profile.yaml")


def _context(root):
    return StageContext(root, "main", "ros2-jazzy", "baseline")


def test_fleet_config_commit_stages_a_deleted_generated_file(tmp_path):
    git = FakeGit(tmp_path)
    git.dirty = {"migration/fleet/rmf/old.building.yaml"}
    result = StageCommitter(git).commit(_context(tmp_path), "fleet_config", "failure",
                                        ["migration/fleet/assumptions.md"])
    assert result.committed and git.messages == ["fleet_config: failure"]
    assert git.staged[0] == ("migration/fleet/assumptions.md", "migration/fleet/rmf/old.building.yaml")


def test_fleet_config_commit_rejects_pending_paths_outside_its_boundary(tmp_path):
    git = FakeGit(tmp_path)
    git.dirty = {"src/robot.py"}
    result = StageCommitter(git).commit(_context(tmp_path), "fleet_config", "success", ())
    assert not result.committed and result.diagnostics[0].code == "artifact_policy_violation"
    assert not git.messages


def test_filesystem_remove_deletes_files_and_prunes_empty_directories(tmp_path):
    from doctor_ros.ports.filesystem import FileSystemAdapter

    fs = FileSystemAdapter(tmp_path)
    fs.write_text_atomic("migration/fleet/rmf/maps/L1.pgm", "x")
    fs.write_text_atomic("migration/fleet/assumptions.md", "y")
    fs.remove("migration/fleet/rmf/maps/L1.pgm")
    fs.remove("migration/fleet/rmf/missing.yaml")
    assert not (tmp_path / "migration/fleet/rmf").exists()
    assert (tmp_path / "migration/fleet/assumptions.md").is_file()
