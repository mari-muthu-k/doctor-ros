"""Task 8.1: assumptions.md and fleet-config.json."""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.domain.fleet_profile import ProfileIssue, ValidationFailure, iter_tagged, provided
from doctor_ros.fleet.defaults import apply_defaults
from doctor_ros.fleet.generate import generate
from doctor_ros.fleet.maps import load_map
from doctor_ros.fleet.render import counts, render_assumptions, render_status
from fakes.fleet import CONFIG, complete_profile, fixture_map, fixture_profile


def _filled():
    profile, issues = apply_defaults(fixture_profile())
    assert issues == ()
    return profile


def test_assumptions_list_counts_inferred_defaults_and_unsupported_rules():
    profile = _filled()
    text = render_assumptions(profile, "success")
    totals = counts(profile)
    for name in ("provided", "inferred", "default"):
        assert f"| {name} | {totals[name]} |" in text
    assert "| `robots[linen_bot].navigation_stack` | `ros1_move_base` | " \
           "`migration/fleet/fleet-interface.yaml#robots/linen_bot` |" in text
    assert "| `charging.recharge_threshold` | `0.2` | Recharge at 20% battery and charge to 100%. " \
           "(`recharge_threshold`) |" in text
    assert "| access | Use the service lift to reach the second floor | `unsupported`: " \
           "`not_in_profile_schema_v1` | provided | `docs/fleet.xlsx` |" in text
    assert "Doctor ROS did not generate, work around or approximate them" in text
    assert text.endswith("None.\n")


def test_unsupported_lift_rule_is_listed_and_absent_from_generated_files():
    profile = _filled()
    text, image = fixture_map()
    files = generate(profile, {"L1": load_map(text, image)}, {"L1": image})
    assert "service lift" in render_assumptions(profile, "success")
    assert all(b"service lift" not in content for content in files.values())


def test_blocking_problems_and_the_no_profile_case():
    text = render_assumptions(None, "failure", [ProfileIssue("fleet_interface_missing", "migration/fleet/fleet-interface.yaml",
                                                             "run analyze first")])
    assert "No fleet profile is available yet" in text
    assert "| provided | 0 |" in text
    assert "- `fleet_interface_missing` at `migration/fleet/fleet-interface.yaml`: run analyze first" in text
    failure = ValidationFailure("lane_crosses_occupied", "lane west->east", "crosses occupied cells", ((14, 50),))
    text = render_assumptions(complete_profile(), "failure", validation=[failure])
    assert "- `lane_crosses_occupied` `lane west->east`: crosses occupied cells. Cells (row, col): [[14, 50]]." in text


def test_rendering_is_byte_identical_on_repeat():
    profile = _filled()
    assert render_assumptions(profile, "success") == render_assumptions(_filled(), "success")
    kwargs = dict(outcome="success", profile_text="x", maps={"maps/ward.yaml": b"m"},
                  generated={"migration/fleet/rmf/a.yaml": b"a"}, validation=(), profile=profile,
                  diagnostics=[ProfileIssue("b", "p", "m"), ProfileIssue("a", "p", "m")],
                  config_inputs=["docs/fleet.xlsx", "config/fleet.yaml", "docs/fleet.xlsx"])
    status = render_status(**kwargs)
    assert status == render_status(**kwargs)
    data = json.loads(status)
    assert data["diagnostics"] == ["a", "b"] and data["config_inputs"] == ["config/fleet.yaml", "docs/fleet.xlsx"]
    assert data["counts"] == counts(profile) and len(data["unsupported"]) == 2
    assert set(data["generated"]) == {"migration/fleet/rmf/a.yaml"}


@settings(max_examples=100)
@given(st.lists(st.sampled_from(["patrol", "delivery"]), unique=True, min_size=1),
       st.lists(st.text("abcdefgh |", min_size=1, max_size=12), unique=True, max_size=4))
def test_counts_match_tags_and_each_value_is_listed_once(types, rules):
    """Feature: fleet-config, Property 10."""
    profile = complete_profile()
    profile["tasks"] = {"task_types": provided(types, CONFIG)}
    profile["unsupported_rules"] = [provided({"area": "tasks", "description": rule, "reason": "not_expressible_in_open_rmf"},
                                             CONFIG) for rule in rules]
    text = render_assumptions(profile, "success")
    tagged = dict(iter_tagged(profile))
    expected = {name: sum(1 for node in tagged.values() if node["provenance"] == name)
                for name in ("provided", "inferred", "default")}
    assert counts(profile) == expected
    for path, node in tagged.items():
        if node["provenance"] in ("inferred", "default") and not path.startswith("unsupported_rules"):
            assert text.count(f"| `{path}` |") == 1, path
    rules_section = text.split("## Unsupported rules", 1)[1].split("## Blocking problems", 1)[0]
    for rule in rules:
        assert rule.replace("|", "\\|") in rules_section
