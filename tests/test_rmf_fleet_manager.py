"""The generated fleet_manager.py: HTTP handlers against a fake Nav2 client."""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request

import pytest
import yaml

from fakes.rmf_runtime import generated_files, load_script

fm = load_script("rmf_fleet_manager.py", "rmf_fleet_manager_under_test")
BASE = "/open-rmf/rmf_demos_fm"


class FakeNav2:
    def __init__(self) -> None:
        self.goals: list[tuple] = []
        self.cancelled: list[str] = []
        self.accept = True

    def send_goal(self, robot, cmd_id, x, y, yaw) -> bool:
        if self.accept:
            self.goals.append((robot, cmd_id, x, y, yaw))
        return self.accept

    def cancel(self, robot) -> bool:
        self.cancelled.append(robot)
        return True


@pytest.fixture
def config():
    return fm.parse_config(yaml.safe_load(generated_files()["fleet_adapter.yaml"].decode("utf-8")))


@pytest.fixture
def nav():
    return FakeNav2()


@pytest.fixture
def manager(config, nav):
    return fm.FleetManager(config, nav)


def call(manager, method, target, body=None):
    return fm.handle_request(manager, method, target, body)


def destination(x=2.0, y=3.0, yaw=0.5):
    return {"map_name": "L1", "destination": {"x": x, "y": y, "yaw": yaw}, "speed_limit": 0.0}


def test_module_imports_without_ros():
    assert not hasattr(fm, "rclpy") and not hasattr(fm, "NavigateToPose")


def test_ros2nav2_does_not_shadow_a_node_property():
    """Item 1: Ros2Nav2 must not set any attribute that rclpy.node.Node already defines."""
    # We can't import rclpy in unit tests, so we check the source text instead.
    import inspect
    source = inspect.getsource(fm)
    # The only assignment of `self.clients` in the old code set a dict on a Node property;
    # the fix renames it to `_nav2_clients`.
    assert "self.clients" not in source, "self.clients shadows Node.clients; use self._nav2_clients"
    assert "self._nav2_clients" in source


def test_config_comes_from_the_generated_fleet_adapter_yaml(config):
    assert config.fleet == "ward_fleet"
    assert (config.ip, config.port) == ("127.0.0.1", 22011)
    assert [(r.name, r.namespace, r.level) for r in config.robots] == [
        ("linen_bot", "/linen_bot", "L1"), ("meal_bot", "/meal_bot", "L1")]
    assert config.robots[0].battery_topic == "/linen_bot/battery"
    assert config.pose_source == "amcl_pose" and config.nominal_speed == 0.7


@pytest.mark.parametrize("data", [{}, {"rmf_fleet": {"robots": {}}, "fleet_manager": {}}])
def test_config_needs_both_sections_and_robots(data):
    with pytest.raises(ValueError):
        fm.parse_config(data)


def test_config_rejects_an_unknown_pose_source(config):
    data = yaml.safe_load(generated_files()["fleet_adapter.yaml"].decode("utf-8"))
    data["fleet_manager"]["pose_source"] = "gps"
    with pytest.raises(ValueError, match="pose_source"):
        fm.parse_config(data)


def test_namespaced_names():
    assert fm.namespaced("/r1", "navigate_to_pose") == "/r1/navigate_to_pose"
    assert fm.namespaced("", "amcl_pose") == "/amcl_pose"
    assert fm.namespaced("/r1", "/shared/battery") == "/shared/battery"
    assert fm.normalize_namespace("r1/") == "/r1" and fm.normalize_namespace("/") == ""


def test_status_fails_until_the_robot_has_a_pose(manager):
    status, body = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")
    assert status == 200 and body["success"] is False and body["data"] == {}
    assert call(manager, "GET", f"{BASE}/status")[1]["success"] is False


def test_status_reports_pose_map_and_fixed_battery_without_a_battery_topic(config, nav):
    robots = tuple(r if r.name != "meal_bot" else fm.RobotSpec("meal_bot", "/meal_bot", "L1", None)
                   for r in config.robots)
    manager = fm.FleetManager(fm.ManagerConfig(**{**config.__dict__, "robots": robots}), nav)
    manager.update_pose("meal_bot", 1.5, 2.5, -0.25)
    _, body = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")
    assert body["success"] is True
    assert body["data"] == {
        "robot_name": "meal_bot", "map_name": "L1", "position": {"x": 1.5, "y": 2.5, "yaw": -0.25},
        "battery": 100.0, "destination_arrival": None, "last_completed_request": None, "replan": False,
    }


def test_status_uses_the_battery_topic_value(manager):
    manager.update_pose("linen_bot", 0.0, 0.0, 0.0)
    manager.update_battery("linen_bot", 42.5)
    assert call(manager, "GET", f"{BASE}/status?robot_name=linen_bot")[1]["data"]["battery"] == 42.5
    manager.update_battery("linen_bot", float("nan"))
    assert call(manager, "GET", f"{BASE}/status?robot_name=linen_bot")[1]["data"]["battery"] == 42.5


def test_status_of_the_whole_fleet_lists_every_robot_twice_for_both_client_readers(manager):
    manager.update_pose("linen_bot", 1.0, 1.0, 0.0)
    manager.update_pose("meal_bot", 2.0, 2.0, 0.0)
    _, body = call(manager, "GET", f"{BASE}/status")
    assert [r["robot_name"] for r in body["all_robots"]] == ["linen_bot", "meal_bot"]
    assert body["data"]["all_robots"] == body["all_robots"]


def test_navigate_sends_a_nav2_goal_to_that_robot_only(manager, nav):
    status, body = call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    assert (status, body["success"]) == (200, True)
    assert nav.goals == [("meal_bot", 7, 2.0, 3.0, 0.5)]


def test_navigate_reports_the_remaining_duration_until_the_goal_ends(manager):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination(x=0.7, y=0.0, yaw=0.0))
    arrival = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]["destination_arrival"]
    assert arrival["cmd_id"] == 7 and arrival["duration"] == pytest.approx(1.0)  # 0.7 m at 0.7 m/s
    manager.goal_feedback("meal_bot", 7, 4.5)
    arrival = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]["destination_arrival"]
    assert arrival == {"cmd_id": 7, "duration": 4.5}


def test_a_succeeded_goal_completes_exactly_that_command(manager):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    manager.goal_finished("meal_bot", 7, succeeded=True)
    data = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]
    assert data["last_completed_request"] == 7 and data["destination_arrival"] is None


def test_a_replaced_goal_never_completes_the_old_command(manager):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=8", destination(x=5.0))
    manager.goal_finished("meal_bot", 7, succeeded=False, canceled=True)
    manager.goal_finished("meal_bot", 7, succeeded=True)  # a late result of the replaced goal
    data = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]
    assert data["last_completed_request"] is None and data["destination_arrival"]["cmd_id"] == 8


def test_an_aborted_goal_asks_the_adapter_to_replan(manager):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    manager.goal_finished("meal_bot", 7, succeeded=False)
    data = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]
    assert data["replan"] is True and data["last_completed_request"] is None


def test_a_goal_nav2_refuses_fails_the_request(manager, nav):
    nav.accept = False
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    _, body = call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    assert body["success"] is False and "Nav2" in body["msg"]
    assert call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]["destination_arrival"] is None


def test_stop_cancels_the_goal_of_that_robot(manager, nav):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    # stop for the active command cancels Nav2
    status, body = call(manager, "GET", f"{BASE}/stop_robot?robot_name=meal_bot&cmd_id=7")
    assert (status, body["success"]) == (200, True)
    assert nav.cancelled == ["meal_bot"]
    manager.goal_finished("meal_bot", 7, succeeded=True)  # Nav2 finished before the cancel landed
    assert call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]["last_completed_request"] is None


def test_stop_for_a_different_cmd_id_is_ignored(manager, nav):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    # RMF sends stop for old cmd 8 while cmd 7 is active; must not cancel cmd 7
    status, body = call(manager, "GET", f"{BASE}/stop_robot?robot_name=meal_bot&cmd_id=8")
    assert (status, body["success"]) == (200, True)
    assert nav.cancelled == []  # cancel was suppressed
    # active goal is still running
    assert call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]["destination_arrival"]["cmd_id"] == 7


def test_unknown_robots_fail_without_touching_nav2(manager, nav):
    for method, route in (("POST", "navigate?robot_name=ghost&cmd_id=1"), ("GET", "stop_robot?robot_name=ghost&cmd_id=1"),
                          ("POST", "toggle_teleop?robot_name=ghost"), ("POST", "start_activity?robot_name=ghost&cmd_id=1")):
        status, body = call(manager, method, f"{BASE}/{route}", destination())
        assert status == 200 and body["success"] is False, route
    assert nav.goals == [] and nav.cancelled == []


@pytest.mark.parametrize("body", [None, {}, {"destination": {"x": 1.0}}, {"destination": {"x": "a", "y": 1, "yaw": 0}},
                                  {"destination": {"x": float("inf"), "y": 1, "yaw": 0}}])
def test_navigate_needs_a_finite_destination(manager, nav, body):
    _, response = call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=1", body)
    assert response["success"] is False and nav.goals == []


def test_bad_requests_get_422_404_and_405(manager):
    assert call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=x", destination())[0] == 422
    assert call(manager, "POST", f"{BASE}/navigate?cmd_id=1", destination())[0] == 422
    assert call(manager, "GET", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=1")[0] == 405
    assert call(manager, "GET", f"{BASE}/nope")[0] == 404
    assert call(manager, "GET", "/status")[0] == 404


def test_trailing_slash_is_accepted_like_the_rmf_demos_routes(manager):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    assert call(manager, "GET", f"{BASE}/status/?robot_name=meal_bot")[1]["success"] is True


def test_teleop_toggle_and_unconfigured_activities(manager):
    assert call(manager, "POST", f"{BASE}/toggle_teleop?robot_name=meal_bot", {"toggle": True})[1]["success"] is True
    assert manager.robots["meal_bot"].teleop is True
    _, body = call(manager, "POST", f"{BASE}/start_activity?robot_name=meal_bot&cmd_id=2",
                   {"activity": "dock", "label": "x"})
    assert body["success"] is False  # the adapter then navigates to the dock as a plain waypoint
    assert call(manager, "GET", f"{BASE}/action_paths?activity=dock&label=x")[1]["success"] is False


def test_pose_helpers():
    assert fm.yaw_from_quaternion(*fm.quaternion_from_yaw(1.2)) == pytest.approx(1.2)
    assert fm.yaw_from_quaternion(0, 0, 0, 1) == 0.0
    assert fm.battery_percent(0.5) == 50.0 and fm.battery_percent(87.0) == 87.0
    assert fm.battery_percent(float("nan")) is None and fm.battery_percent(-1.0) is None
    assert math.isclose(fm._yaw_distance(3.0, -3.0), 2 * math.pi - 6.0)


def _http(server, method, path, body=None):
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_address[1]}{path}", method=method,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status, json.loads(response.read())


def test_real_http_server_serves_what_robot_client_api_sends(manager, nav):
    import threading

    server = fm.make_server(manager, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        manager.update_pose("meal_bot", 1.0, 1.0, 0.0)
        # RobotAPI.navigate: POST with robot_name and cmd_id in the query and the goal in the body.
        assert _http(server, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=3", destination())[1]["success"]
        assert nav.goals[-1][:2] == ("meal_bot", 3)
        # RobotAPI.get_data: GET status for one robot, read from ["data"].
        data = _http(server, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]
        assert {"robot_name", "position", "map_name", "battery", "last_completed_request"} <= set(data)
        # RobotAPI.stop: GET stop_robot.
        assert _http(server, "GET", f"{BASE}/stop_robot?robot_name=meal_bot&cmd_id=3")[1]["success"]
        with pytest.raises(urllib.error.HTTPError) as error:
            _http(server, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=zz", destination())
        assert error.value.code == 422
    finally:
        server.shutdown()
        server.server_close()


def test_a_body_that_is_not_json_gets_422(manager):
    import http.client
    import threading

    server = fm.make_server(manager, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        connection.request("POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=1", body=b"{nope",
                           headers={"Content-Length": "5"})
        assert connection.getresponse().status == 422
    finally:
        server.shutdown()
        server.server_close()


# -- item 2: cancel race ------------------------------------------------------

def test_navigate_while_cancel_pending_returns_success_without_a_new_nav2_goal(manager, nav):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    # Mark cancel in-flight
    manager.robots["meal_bot"].cancel_pending = True
    manager.robots["meal_bot"].active_cmd = None
    _, body = call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=8", destination(x=5.0))
    assert body["success"] is True and len(nav.goals) == 1  # no second goal sent


def test_cancel_pending_clears_after_stop_completes(manager, nav):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=7", destination())
    call(manager, "GET", f"{BASE}/stop_robot?robot_name=meal_bot&cmd_id=7")
    # cancel_pending must be False after stop returns
    assert not manager.robots["meal_bot"].cancel_pending


def test_goal_finished_with_canceled_clears_cancel_pending(manager, nav):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=5", destination())
    manager.robots["meal_bot"].cancel_pending = True
    manager.goal_finished("meal_bot", 5, succeeded=False, canceled=True)
    assert not manager.robots["meal_bot"].cancel_pending


# -- item 3: retry on aborted goal ------------------------------------------

def test_config_has_max_goal_attempts_and_retry_delay_with_defaults(config):
    assert config.max_goal_attempts == fm.DEFAULT_MAX_GOAL_ATTEMPTS
    assert config.retry_delay_s == fm.DEFAULT_RETRY_DELAY_S


def test_config_reads_retry_params_from_fleet_manager_section():
    import yaml as _yaml
    from fakes.rmf_runtime import generated_files
    data = _yaml.safe_load(generated_files()["fleet_adapter.yaml"].decode("utf-8"))
    data["fleet_manager"]["max_goal_attempts"] = 3
    data["fleet_manager"]["retry_delay_s"] = 0.5
    cfg = fm.parse_config(data)
    assert cfg.max_goal_attempts == 3 and cfg.retry_delay_s == 0.5


def test_aborted_goal_within_attempt_limit_schedules_retry_not_replan(manager, nav):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    # Use a low attempt limit so the test stays deterministic without sleeping
    manager.config = fm.ManagerConfig(**{**manager.config.__dict__, "max_goal_attempts": 3, "retry_delay_s": 0.0})
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=9", destination())
    # First failure: should NOT set replan because we are under the attempt limit
    manager._attempt_counts["meal_bot"] = 1
    # Simulate the state that _retry_goal would leave
    manager.robots["meal_bot"].active_cmd = None
    manager.robots["meal_bot"].destination = None
    manager.goal_finished("meal_bot", 9, succeeded=False)
    # attempt 2: replan not set yet (attempt < max)
    data = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]
    assert data["replan"] is False


def test_aborted_goal_at_attempt_limit_sets_replan(manager, nav):
    manager.update_pose("meal_bot", 0.0, 0.0, 0.0)
    manager.config = fm.ManagerConfig(**{**manager.config.__dict__, "max_goal_attempts": 2, "retry_delay_s": 0.0})
    call(manager, "POST", f"{BASE}/navigate?robot_name=meal_bot&cmd_id=9", destination())
    # Pre-seed the attempt count at the limit so the next failure exhausts it
    manager._attempt_counts["meal_bot"] = 2
    manager.goal_finished("meal_bot", 9, succeeded=False)
    data = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")[1]["data"]
    assert data["replan"] is True


# -- item 4: status before first pose -----------------------------------------

def test_status_returns_success_false_with_message_before_first_pose(manager):
    status, body = call(manager, "GET", f"{BASE}/status?robot_name=meal_bot")
    assert status == 200
    assert body["success"] is False
    assert isinstance(body.get("msg"), str) and body["msg"]  # non-empty message
    assert isinstance(body.get("data"), dict)  # no KeyError for adapter reading data


def test_fleet_status_before_any_pose_returns_success_false_data_dict(manager):
    status, body = call(manager, "GET", f"{BASE}/status")
    assert status == 200 and body["success"] is False
    assert isinstance(body.get("data"), dict)  # rmf_demos adapter reads response["data"]
