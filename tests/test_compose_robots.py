"""Bug condition exploration test for defect C: robots started once per compose service.

Spec: .kiro/specs/9-example-fleet-run-fixes (task 2). Expected to FAIL on unfixed code
(one robot ``robot_1`` whose namespace is the raw text ``$(arg name)``).

**Validates: Requirements 2.15, 2.16**
"""

from __future__ import annotations

from pathlib import Path
import subprocess

from doctor_ros.domain.models import AnalysisRequest
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.analysis import AnalysisService

COMPOSE = """\
x-robot: &service-robot
  image: ros:noetic
  environment:
    - ROS_MASTER_URI=http://roscore:11311
  command: >
    roslaunch my_hospital_fleet robot.launch
    name:=$$ROBOT_NAME

services:
  roscore:
    image: ros:noetic
    command: roscore
  linen_bot:
    <<: *service-robot
    environment:
      - ROBOT_NAME=linen_bot
      - ROS_MASTER_URI=http://roscore:11311
  meal_bot:
    <<: *service-robot
    environment:
      - ROBOT_NAME=meal_bot
      - ROS_MASTER_URI=http://roscore:11311
  waste_bot:
    <<: *service-robot
    environment:
      - ROBOT_NAME=waste_bot
      - ROS_MASTER_URI=http://roscore:11311
"""

LAUNCH = """\
<launch>
  <arg name="name"/>
  <group ns="$(arg name)">
    <node pkg="my_hospital_fleet" type="fleet_monitor.py" name="monitor"/>
  </group>
</launch>
"""

SCRIPT = (
    "import rospy\n"
    "from std_msgs.msg import String\n"
    "rospy.Subscriber('status', String, lambda msg: None)\n"
)


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)
    return done.stdout.strip()


def _fleet_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    _git(root, "branch", "-M", "main")
    return root


def _analyze(root: Path):
    return AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))


def test_compose_services_with_name_substitution_give_three_robots(tmp_path: Path):
    root = _fleet_repo(tmp_path, {
        "docker-compose.yaml": COMPOSE,
        "launch/robot.launch": LAUNCH,
        "scripts/fleet_monitor.py": SCRIPT,
    })

    result = _analyze(root)

    robots = {robot.robot_id: robot for robot in result.fleet_interface.robots}
    assert set(robots) == {"linen_bot", "meal_bot", "waste_bot"}, sorted(robots)
    for name, robot in robots.items():
        assert robot.namespace == f"/{name}", robot.namespace
        assert any("docker-compose" in location.path for location in robot.source_locations)
    assert result.fleet_interface.topology == "shared_ros_master"


def test_no_namespace_ever_contains_a_raw_substitution(tmp_path: Path):
    root = _fleet_repo(tmp_path, {"launch/robot.launch": LAUNCH, "scripts/fleet_monitor.py": SCRIPT})

    result = _analyze(root)

    for robot in result.fleet_interface.robots:
        assert "$(" not in (robot.namespace or ""), robot.namespace


# --- Fixture shaped like example-fleets/my_hospital_fleet (task 4.5) -------------------

HOSPITAL_COMPOSE = """\
name: my_hospital_fleet
x-fleet-image: &fleet-image
  image: my_hospital_fleet:noetic
x-service-robot: &service-robot
  <<: *fleet-image
  command:
    - bash
    - -c
    - >-
      source /root/catkin_ws/devel/setup.bash &&
      roslaunch my_hospital_fleet robot.launch
      name:=$$ROBOT_NAME x:=$$ROBOT_X color:="$$ROBOT_COLOR"
      localization:=$${LOCALIZATION:-amcl}
services:
  ros-master:
    image: ros:noetic-ros-core
    environment:
      - "ROS_MASTER_URI=http://ros-master:11311"
    command: roscore
  linen-bot:
    <<: *service-robot
    environment:
      - "ROS_MASTER_URI=http://ros-master:11311"
      - "ROBOT_NAME=linen_bot"
      - "ROBOT_X=8.85"
      - "ROBOT_COLOR=Blue"
      - "LOCALIZATION"
  meal-bot:
    <<: *service-robot
    environment:
      ROS_MASTER_URI: http://ros-master:11311
      ROBOT_NAME: meal_bot
      ROBOT_X: "-8.35"
      ROBOT_COLOR: Orange
  waste-bot:
    <<: *service-robot
    environment:
      - "ROS_MASTER_URI=http://ros-master:11311"
      - "ROBOT_NAME=waste_bot"
      - "ROBOT_X=-8.70"
      - "ROBOT_COLOR=Red"
"""

HOSPITAL_LAUNCH = """\
<launch>
  <arg name="name"/>
  <arg name="x"/>
  <arg name="mission" default="$(arg name)"/>
  <group ns="$(arg name)">
    <node name="mission_runner" pkg="my_hospital_fleet" type="mission_runner.py"/>
  </group>
</launch>
"""

MISSION_SCRIPT = (
    "import rospy\n"
    "from std_msgs.msg import String\n"
    "pub = rospy.Publisher('mission/status', String, queue_size=10)\n"
)

MONITOR_SCRIPT = (
    "import rospy\n"
    "from std_msgs.msg import String\n"
    "def discover(topic):\n"
    "    rospy.Subscriber(topic, String, print, (1, 2))\n"
    "rospy.Subscriber('/fleet/summary', String, print)\n"
)


def test_hospital_shaped_compose_gives_three_robots_with_endpoints_and_topology(tmp_path: Path):
    root = _fleet_repo(tmp_path, {
        "docker-compose.yaml": HOSPITAL_COMPOSE,
        "src/my_hospital_fleet/robot.launch": HOSPITAL_LAUNCH,
        "src/my_hospital_fleet/scripts/mission_runner.py": MISSION_SCRIPT,
        "src/my_hospital_fleet/scripts/fleet_monitor.py": MONITOR_SCRIPT,
    })

    result = _analyze(root)

    robots = {robot.robot_id: robot for robot in result.fleet_interface.robots}
    assert set(robots) == {"linen_bot", "meal_bot", "waste_bot"}
    for name, robot in robots.items():
        assert robot.namespace == f"/{name}"
        assert robot.source_locations[0].path == "docker-compose.yaml"
        assert [(e.kind, e.name, e.robot_id) for e in robot.endpoints] == [("topic", "mission/status", name)]
    assert [(e.kind, e.name, e.scope) for e in result.fleet_interface.fleet_endpoints] == [("topic", "/fleet/summary", "fleet")]
    assert result.fleet_interface.topology == "shared_ros_master"
    assert not any(robot.namespace and "$(" in robot.namespace for robot in robots.values())


def test_compose_reader_handles_merge_keys_escapes_defaults_and_env_forms():
    import yaml

    from doctor_ros.services.compose_robots import ComposeRobotReader

    launches = ComposeRobotReader().read(yaml.safe_load(HOSPITAL_COMPOSE), "docker-compose.yaml")

    assert [launch.service for launch in launches] == ["linen-bot", "meal-bot", "waste-bot"]
    linen, meal, _ = launches
    assert (linen.package, linen.launch_file) == ("my_hospital_fleet", "robot.launch")
    assert linen.arguments["name"] == "linen_bot" and meal.arguments["name"] == "meal_bot"
    assert linen.arguments["color"] == "Blue"
    # bare "LOCALIZATION" in a list comes from the host: unresolved; absent: default applies
    assert linen.arguments["localization"] is None
    assert meal.arguments["localization"] == "amcl"
    assert meal.ros_master_uri == "http://ros-master:11311"


def test_single_compose_service_and_unresolved_namespace_keep_one_robot_without_raw_text(tmp_path: Path):
    single = HOSPITAL_COMPOSE.split("  meal-bot:")[0]
    root = _fleet_repo(tmp_path, {
        "docker-compose.yaml": single,
        "src/my_hospital_fleet/robot.launch": HOSPITAL_LAUNCH,
        "src/my_hospital_fleet/scripts/mission_runner.py": MISSION_SCRIPT,
    })

    result = _analyze(root)

    assert [robot.robot_id for robot in result.fleet_interface.robots] == ["robot_1"]
    assert all("$(" not in (robot.namespace or "") for robot in result.fleet_interface.robots)
    assert any(item["field"] == "robot namespace" for item in result.data["unresolved"])


# --- Arguments passed through <include> (task 4.5a) -----------------------------------

INCLUDE_ROBOT_LAUNCH = """\
<launch>
  <arg name="name"/>
  <group ns="$(arg name)">
    <node name="mission_runner" pkg="my_hospital_fleet" type="mission_runner.py"/>
    <include file="$(find my_hospital_fleet)/move_base_hospital.launch">
      <arg name="robot_name" value="$(arg name)"/>
    </include>
  </group>
</launch>
"""

MOVE_BASE_LAUNCH = """\
<launch>
  <arg name="robot_name"/>
  <group ns="$(arg robot_name)">
    <param name="odom_frame_id" value="$(arg robot_name)/odom"/>
  </group>
</launch>
"""


def _robot_name_reasons(result) -> list[str]:
    return [item["reason"] for item in result.data["unresolved"] if "robot_name" in item["reason"]]


def _include_files(robot_launch: str = INCLUDE_ROBOT_LAUNCH, compose: str | None = HOSPITAL_COMPOSE) -> dict[str, str]:
    files = {
        "src/my_hospital_fleet/robot.launch": robot_launch,
        "src/my_hospital_fleet/move_base_hospital.launch": MOVE_BASE_LAUNCH,
        "src/my_hospital_fleet/scripts/mission_runner.py": MISSION_SCRIPT,
    }
    if compose is not None:
        files["docker-compose.yaml"] = compose
    return files


def test_include_argument_resolves_per_robot_from_compose_arguments(tmp_path: Path):
    result = _analyze(_fleet_repo(tmp_path, _include_files()))

    assert not _robot_name_reasons(result), _robot_name_reasons(result)
    assert not any("launch argument robot_name is not set" in d.message for d in result.diagnostics)
    assert {robot.robot_id for robot in result.fleet_interface.robots} == {"linen_bot", "meal_bot", "waste_bot"}
    for robot in result.fleet_interface.robots:
        assert "$(" not in (robot.namespace or "")


def test_include_argument_resolves_from_including_launch_default(tmp_path: Path):
    launch = INCLUDE_ROBOT_LAUNCH.replace('<arg name="name"/>', '<arg name="name" default="alpha"/>')
    result = _analyze(_fleet_repo(tmp_path, _include_files(launch, compose=None)))

    assert not _robot_name_reasons(result), _robot_name_reasons(result)
    assert not any("robot_name is not set" in d.message for d in result.diagnostics)


def test_include_argument_nobody_sets_stays_unresolved_and_never_raw(tmp_path: Path):
    result = _analyze(_fleet_repo(tmp_path, _include_files(compose=None)))

    assert any("launch argument" in reason and "is not set" in reason for reason in _robot_name_reasons(result)) or any(
        "launch argument name is not set" in item["reason"] for item in result.data["unresolved"]
    )
    assert any(item["field"] == "robot namespace" and "move_base" in item["source_location"]["path"] for item in result.data["unresolved"])
    for robot in result.fleet_interface.robots:
        assert "$(" not in (robot.namespace or "")


def test_launch_included_by_nobody_keeps_its_diagnostic(tmp_path: Path):
    files = {"src/my_hospital_fleet/move_base_hospital.launch": MOVE_BASE_LAUNCH}
    result = _analyze(_fleet_repo(tmp_path, files))

    assert _robot_name_reasons(result) == ["launch argument robot_name is not set"]
