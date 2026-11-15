from __future__ import annotations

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
    assert "import rclpy" in output
    assert "from rclpy.qos import QoSProfile, QoSDurabilityPolicy" in output
    assert "self.declare_parameter('map_frame', \"map\").value" in output
    assert "QoSProfile(depth=10, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)" in output
    assert "QoSProfile(depth=5)" in output
    assert "self.create_subscription(PoseStamped, \"goal\", self.goal_callback, QoSProfile(depth=3))" in output
    assert "ActionClient(self, NavigateToPose, 'navigate_to_pose')" in output
    assert "self.move_base.send_goal_async(goal)" in output
    assert "NavigateToPose.Goal()" in output
    assert "tf2_ros.TransformListener()" in output
    assert "# These parameter names and frames are analysis inputs, not inferred defaults." in output
    assert all(change.robot_id == "robot_1" for change in result.changes)
    assert all(application.source_location.line is not None for application in result.applications)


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
    assert second.todos
    assert second.applied_rule_ids == ("python.rospy.lifecycle",)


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
