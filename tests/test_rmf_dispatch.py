"""The generated dispatch.py: argument parsing, waypoint validation and the task payloads."""

from __future__ import annotations

import json

import pytest

from fakes.rmf_runtime import load_script, write_generated

dp = load_script("rmf_dispatch.py", "rmf_dispatch_under_test")


@pytest.fixture
def out(tmp_path):
    return write_generated(tmp_path / "rmf")


@pytest.fixture
def context(out):
    return dp.load_context(out / "fleet_adapter.yaml")


def test_context_comes_from_the_generated_files(context):
    assert context.fleet == "ward_fleet"
    assert context.robots == ("linen_bot", "meal_bot")
    assert context.waypoints == ("east", "hall", "linen_bot_charger", "meal_bot_charger", "west")


def test_parse_trips_takes_robot_equals_waypoint_and_bare_waypoints():
    assert dp.parse_trips(["linen_bot=hall", "meal_bot=west", "east"]) == [
        ("linen_bot", "hall"), ("meal_bot", "west"), (None, "east")]


@pytest.mark.parametrize("items", [[], ["=hall"], ["meal_bot="], [" = "]])
def test_parse_trips_rejects_malformed_arguments(items):
    with pytest.raises(dp.DispatchError):
        dp.parse_trips(items)


def test_validation_accepts_known_robots_and_waypoints(context):
    dp.validate_trips([("linen_bot", "hall"), (None, "west")], context)


def test_unknown_waypoint_is_reported_with_the_valid_names(context):
    with pytest.raises(dp.DispatchError) as error:
        dp.validate_trips([("meal_bot", "lobby")], context)
    message = str(error.value)
    assert "unknown waypoint 'lobby'" in message and "hall" in message and "west" in message


def test_every_problem_is_listed_once(context):
    with pytest.raises(dp.DispatchError) as error:
        dp.validate_trips([("ghost", "lobby"), ("ghost", "lobby"), ("meal_bot", "attic")], context)
    lines = str(error.value).splitlines()
    assert len(lines) == 3
    assert "unknown robot 'ghost'" in lines[0] and "linen_bot, meal_bot" in lines[0]


def test_payloads_follow_the_dispatch_go_to_place_shape():
    requests = dp.build_requests([("meal_bot", "hall"), (None, "west")], "ward_fleet", 1_700_000_000_000)
    (id_a, robot_task), (id_b, any_task) = requests
    assert id_a != id_b and id_a.startswith("direct_")
    assert robot_task["type"] == "robot_task_request"
    assert (robot_task["robot"], robot_task["fleet"]) == ("meal_bot", "ward_fleet")
    assert robot_task["request"]["fleet_name"] == "ward_fleet"
    assert any_task["type"] == "dispatch_task_request" and "robot" not in any_task
    assert "fleet_name" not in any_task["request"]
    description = robot_task["request"]["description"]
    assert robot_task["request"]["category"] == "compose" and description["category"] == "go_to_place"
    activity = description["phases"][0]["activity"]
    assert activity == {"category": "go_to_place", "description": {"one_of": [{"waypoint": "hall"}]}}
    json.dumps(robot_task)  # the message body is plain JSON


def test_every_trip_has_the_same_start_moment():
    requests = dp.build_requests([("a", "x"), ("b", "y"), (None, "z")], "f", 1234)
    times = {(p["request"]["unix_millis_request_time"], p["request"]["unix_millis_earliest_start_time"])
             for _, p in requests}
    assert times == {(1234, 1234)}


def test_summary_counts_missing_and_rejected_answers():
    requests = dp.build_requests([("a", "x"), ("b", "y"), (None, "z")], "f", 1)
    ids = [request_id for request_id, _ in requests]
    lines, failed = dp.summarize(requests, {ids[0]: {"success": True, "state": {"booking": {"id": "t1"}}},
                                            ids[1]: {"success": False, "errors": ["no"]}})
    assert failed == 2
    assert lines[0] == "a -> x: accepted as t1"
    assert "rejected" in lines[1] and "no response" in lines[2]


def test_dry_run_prints_every_request_and_sends_nothing(out, capsys, monkeypatch):
    monkeypatch.setattr(dp, "send", lambda *a, **k: pytest.fail("a dry run must not send"))
    code = dp.main(["--config", str(out / "fleet_adapter.yaml"), "--dry-run", "meal_bot=hall", "linen_bot=west"])
    assert code == 0
    text = capsys.readouterr().out
    assert text.count('"type": "robot_task_request"') == 2 and '"waypoint": "west"' in text


def test_a_bad_waypoint_exits_2_before_anything_is_sent(out, capsys, monkeypatch):
    monkeypatch.setattr(dp, "send", lambda *a, **k: pytest.fail("nothing may be sent"))
    code = dp.main(["--config", str(out / "fleet_adapter.yaml"), "meal_bot=lobby", "linen_bot=hall"])
    captured = capsys.readouterr()
    assert code == 2 and "unknown waypoint 'lobby'" in captured.err and captured.out == ""


def test_without_trips_the_usage_error_is_clear(out, capsys):
    assert dp.main(["--config", str(out / "fleet_adapter.yaml")]) == 2
    assert "give at least one trip" in capsys.readouterr().err


def test_send_gets_every_trip_and_the_fleet(out, monkeypatch):
    seen = {}
    monkeypatch.setattr(dp, "send", lambda trips, fleet, sim, timeout: seen.update(
        trips=trips, fleet=fleet, sim=sim, timeout=timeout) or 0)
    assert dp.main(["--config", str(out / "fleet_adapter.yaml"), "--use_sim_time", "--timeout", "2",
                    "meal_bot=hall", "linen_bot=west"]) == 0
    assert seen == {"trips": [("meal_bot", "hall"), ("linen_bot", "west")], "fleet": "ward_fleet",
                    "sim": True, "timeout": 2.0}


def test_a_missing_nav_graph_is_a_clear_error(out, capsys):
    (out / "nav_graphs" / "ward_fleet.yaml").unlink()
    assert dp.main(["--config", str(out / "fleet_adapter.yaml"), "meal_bot=hall"]) == 2
    assert "cannot read" in capsys.readouterr().err
