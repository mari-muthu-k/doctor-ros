"""Task 2.1: the deploy settings skeleton, merge and validation."""

from __future__ import annotations

import copy

from hypothesis import given, settings as hsettings, strategies as st

from doctor_ros.deploy.settings import SETTINGS_DEFAULTS, merge, skeleton, validate
from doctor_ros.domain.fleet_profile import iter_tagged, provided
from doctor_ros.fleet.emit import dump_yaml

ROBOTS = ("r1", "r2")
SOURCE = "migration/deploy/deploy-settings.yaml"


def _codes(issues) -> dict[str, str]:
    return {issue.path: issue.code for issue in issues}


def _with(data, dotted, node):
    result = copy.deepcopy(data)
    target = result
    parts = dotted.split(".")
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = node
    return result


def test_skeleton_is_valid_and_documents_every_default():
    fresh = skeleton(ROBOTS)
    assert validate(fresh, ROBOTS) == ()
    assert sorted(fresh["robots"]) == list(ROBOTS)
    for _, node in iter_tagged(fresh):
        assert node["provenance"] == "default" and node["basis"] in SETTINGS_DEFAULTS
    assert fresh["robots"]["r1"]["ros_master_uri"]["value"] == "http://localhost:11311"
    assert fresh["discovery_range"]["value"] == "SUBNET" and fresh["ros_domain_id"]["value"] == 0


def test_merge_keeps_existing_values_and_reports_unknown_robots():
    existing = _with(skeleton(("r1", "gone")), "ros_domain_id", provided(7, SOURCE))
    del existing["health_window_s"]
    merged, unknown = merge(existing, skeleton(ROBOTS))
    assert merged["ros_domain_id"] == provided(7, SOURCE)
    assert merged["health_window_s"]["basis"] == "health_window"
    assert set(merged["robots"]) == {"r1", "r2", "gone"} and unknown == ("gone",)


@hsettings(max_examples=120, deadline=None)
@given(
    domain=st.integers(min_value=0, max_value=101),
    drop=st.sets(st.sampled_from(["ros_domain_id", "static_peers", "health_window_s", "rollout_order", "robots"])),
    uri_port=st.integers(min_value=1, max_value=65535),
)
def test_property_4_merge_never_changes_existing_values_and_is_idempotent(domain, drop, uri_port):
    """Feature: deploy-demo-report, Property 4"""

    existing = _with(skeleton(ROBOTS), "ros_domain_id", provided(domain, SOURCE))
    existing = _with(existing, "robots.r1.ros_master_uri", provided(f"http://r1:{uri_port}", SOURCE))
    for name in drop:
        existing.pop(name, None)
    fresh = skeleton(ROBOTS)
    merged, _ = merge(existing, fresh)
    existing_values = dict(iter_tagged(existing))
    merged_values = dict(iter_tagged(merged))
    assert all(merged_values[path] == node for path, node in existing_values.items())
    for path, node in merged_values.items():
        if path not in existing_values:
            assert node["provenance"] == "default" and node["basis"] in SETTINGS_DEFAULTS
    assert merge(merged, fresh)[0] == merged
    assert validate(merged, ROBOTS) == ()


def test_each_invalid_field_gives_its_code_and_path():
    data = skeleton(ROBOTS)
    data = _with(data, "ros_domain_id", provided(102, SOURCE))
    data = _with(data, "discovery_range", provided("WORLD", SOURCE))
    data = _with(data, "static_peers", provided(["10.0.0.4", "bad host!"], SOURCE))
    data = _with(data, "robots.r2.ros_master_uri", provided("ftp://r2", SOURCE))
    data = _with(data, "state_timeout_s", provided(-1, SOURCE))
    data = _with(data, "rmw_implementation", provided("fastdds", SOURCE))
    codes = _codes(validate(data, ROBOTS))
    assert codes == {
        "ros_domain_id": "domain_id_out_of_range",
        "discovery_range": "discovery_range_unknown",
        "static_peers[1]": "peer_invalid",
        "robots.r2.ros_master_uri": "master_uri_invalid",
        "state_timeout_s": "settings_schema_invalid",
        "rmw_implementation": "settings_schema_invalid",
    }


def test_domain_id_bounds_and_schema_header():
    for domain, ok in ((0, True), (101, True), (102, False), (-1, False)):
        data = _with(skeleton(ROBOTS), "ros_domain_id", provided(domain, SOURCE))
        assert (validate(data, ROBOTS) == ()) is ok
    assert _codes(validate(_with(skeleton(ROBOTS), "ros_domain_id", provided(True, SOURCE)), ROBOTS)) == {
        "ros_domain_id": "settings_schema_invalid"}
    broken = skeleton(ROBOTS)
    broken["version"] = 2
    assert _codes(validate(broken, ROBOTS)) == {"schema": "settings_schema_invalid"}


def test_rollout_order_must_be_a_permutation_of_the_eligible_pending_robots():
    good = _with(skeleton(ROBOTS), "rollout_order", provided(["r2", "r1"], SOURCE))
    assert validate(good, ROBOTS) == ()
    for order in (["r1"], ["r1", "r1"], ["r1", "r2", "r3"], "r1,r2"):
        bad = _with(skeleton(ROBOTS), "rollout_order", provided(order, SOURCE))
        assert _codes(validate(bad, ROBOTS)) == {"rollout_order": "rollout_order_invalid"}


def test_edited_defaults_and_inferred_values_are_rejected():
    edited = _with(skeleton(ROBOTS), "ros_domain_id", {"value": 5, "provenance": "default", "basis": "ros2_default_domain"})
    assert _codes(validate(edited, ROBOTS)) == {"ros_domain_id": "default_value_modified"}
    inferred = _with(skeleton(ROBOTS), "ros_domain_id", {"value": 5, "provenance": "inferred", "source": "x"})
    assert _codes(validate(inferred, ROBOTS)) == {"ros_domain_id": "settings_schema_invalid"}


def test_an_unchanged_file_stays_byte_identical():
    text = dump_yaml(skeleton(ROBOTS))
    import yaml

    merged, _ = merge(yaml.safe_load(text), skeleton(ROBOTS))
    assert dump_yaml(merged) == text
