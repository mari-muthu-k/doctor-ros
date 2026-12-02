from __future__ import annotations

import ast
from pathlib import Path

from doctor_ros.domain.models import StageContext
from doctor_ros.domain.paths import ArtifactPolicy
from doctor_ros.rules import PythonAstMigration, migrate_python


FIXTURE = Path(__file__).parent / "fixtures" / "ros1_noetic" / "python_fleet_bot" / "scripts" / "fleet_navigation.py"


def test_fixture_python_rules_convert_supported_constructs_and_preserve_comments():
    source = FIXTURE.read_text(encoding="utf-8")
    result = migrate_python(source, source_path="scripts/fleet_navigation.py", robot_id="robot_1")
    output = result.output

    assert result.changed
    ast.parse(output)
    assert "import rclpy" in output
    assert "from rclpy.node import Node" in output
    assert output.count("from rclpy.action import ActionClient") == 1
    assert "from rclpy.qos import QoSProfile, QoSDurabilityPolicy" in output
    # The class becomes a real rclpy Node named after rospy.init_node.
    assert "class FleetNavigation(Node):" in output
    assert "        super().__init__('fleet_navigation')\n        self.robot_id" in output
    assert "self.declare_parameter('map_frame', \"map\").value" in output
    assert "QoSProfile(depth=10, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)" in output
    assert "QoSProfile(depth=5)" in output
    assert "self.create_subscription(PoseStamped, \"goal\", self.goal_callback, QoSProfile(depth=3))" in output
    # The move_base client keeps its actionlib methods on a NavigateToPose ActionClient.
    assert "self.move_base = _DoctorRosMoveBaseClient(self)" in output
    assert "ActionClient(node, NavigateToPose, action_name)" in output
    assert "self.move_base.send_goal(goal)" in output
    assert "NavigateToPose.Goal()" in output
    # MoveBaseGoal.target_pose is NavigateToPose.Goal.pose.
    assert "goal.pose.header.frame_id = self.map_frame" in output
    assert "target_pose" not in output
    assert "tf2_ros.TransformListener(tf2_ros.Buffer(), self)" in output
    assert 'self.get_logger().info("Dispatching %s for %s" % (request.mission_id, self.robot_id))' in output
    assert "rclpy.init()\n" in output and "rclpy.spin(node)" in output
    assert "# These parameter names and frames are analysis inputs, not inferred defaults." in output
    assert all(change.robot_id == "robot_1" for change in result.changes)
    assert all(application.source_location.line is not None for application in result.applications)


def test_fixture_constructs_without_a_safe_conversion_are_preserved_as_todos():
    source = FIXTURE.read_text(encoding="utf-8")
    result = migrate_python(source, source_path="scripts/fleet_navigation.py", robot_id="robot_1")
    reasons = " | ".join(todo.reason for todo in result.todos)

    # ROS 2 has no DispatchResponse; callbacks take (request, response).
    assert "return DispatchResponse(True, \"accepted\")" in result.output
    assert "DispatchResponse" in reasons and "(request, response)" in reasons
    # declare_parameter outside __init__ would raise on the second call.
    assert 'rospy.get_param("~mission_id", "deliver_lab_samples")' in result.output
    assert "read outside __init__" in reasons
    # rclpy publishers need a message instance; rospy built it from the plain value.
    assert 'self.debug_pub.publish(_doctor_ros_message(String, "frame=" + status_pub_frame))' in result.output
    assert "self.status_pub.publish(status)" in result.output
    assert {todo.rule_id for todo in result.todos} == {
        "python.rospy.parameter", "python.rospy.service",
    }


def test_python_rule_output_is_deterministic_and_idempotent():
    source = FIXTURE.read_text(encoding="utf-8")
    engine = PythonAstMigration()
    first = engine.migrate(source, source_path="fixture.py", robot_id="r1")
    repeated = engine.migrate(source, source_path="fixture.py", robot_id="r1")
    second = engine.migrate(first.output, source_path="fixture.py", robot_id="r1")

    assert first.to_dict() == repeated.to_dict()
    assert second.output == first.output
    assert not second.changed
    assert not any(change.status == "changed" for change in second.changes)
    # The preserved constructs are still reported on a second pass.
    assert second.todos
    assert set(second.applied_rule_ids) <= {"python.rospy.parameter", "python.rospy.service"}


def test_script_style_node_is_created_with_the_init_node_name():
    source = (
        "import rospy\n"
        "rospy.init_node('talker')\n"
        "pub = rospy.Publisher('chatter', String, queue_size=10)\n"
        "rospy.loginfo('ready')\n"
        "rospy.spin()\n"
    )
    result = migrate_python(source, source_path="talker.py")
    assert result.output == (
        "import rclpy\n"
        "from rclpy.qos import QoSProfile\n"
        "rclpy.init()\n"
        "node = rclpy.create_node('talker')\n"
        "pub = node.create_publisher(String, 'chatter', QoSProfile(depth=10))\n"
        "node.get_logger().info('ready')\n"
        "rclpy.spin(node)\n"
    )
    assert not result.todos


def test_node_api_without_a_node_in_scope_is_a_todo_not_an_undefined_name():
    source = "import rospy\nvalue = rospy.get_param('~name', 'robot')\n"
    result = migrate_python(source, source_path="node.py")
    assert "rospy.get_param('~name', 'robot')" in result.output
    assert any("no rclpy node is in scope" in todo.reason for todo in result.todos)


def test_global_parameters_and_classes_with_bases_need_a_decision():
    source = (
        "import rospy\n"
        "class Robot(Base):\n"
        "    def __init__(self):\n"
        "        self.rate = rospy.get_param('/global_rate', 10)\n"
        "rospy.init_node('robot')\n"
    )
    result = migrate_python(source, source_path="robot.py")
    reasons = " | ".join(todo.reason for todo in result.todos)
    assert "class Robot(Base):" in result.output
    assert "already has base classes" in reasons
    assert "rospy.get_param('/global_rate', 10)" in result.output
    assert "no global or namespace parameters" in reasons


def test_dynamic_and_unsupported_constructs_are_byte_preserved_and_todo_marked():
    source = (
        "import rospy\n"
        "value = rospy.get_param(name_from_config)\n"
        "rospy.set_param('x', value)\n"
        "rospy.Publisher('status', Message, queue_size=queue)\n"
    )
    result = migrate_python(source, source_path="src/dynamic.py", robot_id="r1")

    assert result.output != source
    assert "import rclpy" in result.output
    assert "rospy.get_param(name_from_config)" in result.output
    assert "rospy.set_param('x', value)" in result.output
    assert "rospy.Publisher('status', Message, queue_size=queue)" in result.output
    assert result.changed
    assert {todo.rule_id for todo in result.todos} >= {"python.rospy.parameter", "python.rospy.lifecycle", "python.rospy.publisher"}
    assert all(todo.source_path == "src/dynamic.py" and todo.robot_id == "r1" for todo in result.todos)
    assert all(application.source_location.path == "src/dynamic.py" for application in result.applications)


def test_non_ros_python_is_an_explicit_unchanged_outcome():
    result = migrate_python("value = 1\n", source_path="src/plain.py")
    assert result.output == "value = 1\n"
    assert not result.changed
    assert result.applications[0].status == "unchanged"
    assert result.applications[0].rule_id == "python.noop"


def test_rule_registry_and_artifact_boundary_are_allow_listed():
    from doctor_ros.rules import MigrationRuleEngine

    engine = MigrationRuleEngine()
    assert any(spec.rule_id == "python.rospy.parameter" for spec in engine.rules)
    assert any(spec.rule_id == "python.qos" for spec in engine.rules)
    policy = ArtifactPolicy()
    assert policy.validate("migrate", "src/node.py", source_path=True) == "src/node.py"
    assert policy.validate("migrate", "migration/changes.json") == "migration/changes.json"
    assert not policy.is_allowed("migrate", "reports/changes.json")


def test_source_location_is_one_based_and_stable():
    result = migrate_python("\nimport rospy\nrospy.init_node('node')\n", source_path="node.py")
    locations = [(item.source_location.line, item.source_location.column) for item in result.applications]
    assert locations == sorted(locations)
    assert locations[0][0] == 2
