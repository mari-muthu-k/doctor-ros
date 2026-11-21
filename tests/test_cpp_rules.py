"""Deterministic tests for the tree-sitter-cpp migration rules.

Rule behaviour is tested against the real tree-sitter-cpp parser; the small
fake parser below only models parser-unavailable and parse-failure paths.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from doctor_ros.domain.paths import ArtifactPolicyViolation
from doctor_ros.rules.cpp_rules import (
    CPP_RULE_IDS,
    CppRuleEngine,
    CppTreeSitterParser,
    apply_cpp_rules,
)


@dataclass
class Node:
    type: str
    text: str
    start_byte: int = 0
    end_byte: int = 0
    children: list["Node"] = field(default_factory=list)
    fields: dict[str, "Node"] = field(default_factory=dict)

    @property
    def named_children(self):
        return self.children

    def child_by_field_name(self, name: str):
        return self.fields.get(name)


@dataclass
class Tree:
    root_node: Node


class Parser:
    available = True

    def __init__(self, root: Node | None = None, error: Exception | None = None):
        self.root = root or Node("translation_unit", "")
        self.error = "parser unavailable"
        self._error = error

    def parse(self, source: str, *, path: str = ""):
        if self._error:
            raise self._error
        return Tree(self.root)


def test_cpp_fixture_contains_the_constructs_used_by_the_rule_engine():
    source = (Path(__file__).parent / "fixtures/ros1_noetic/cpp_fleet_bot/src/fleet_listener.cpp").read_text()
    assert "ros::NodeHandle" in source
    assert "advertise<cpp_fleet_bot::RobotStatus>" in source
    assert "advertiseService" in source
    assert "tf::TransformListener" in source
    assert "private_nh_.param" in source


FIXTURE = Path(__file__).parent / "fixtures/ros1_noetic/cpp_fleet_bot/src/fleet_listener.cpp"


def _real_engine() -> CppRuleEngine:
    parser = CppTreeSitterParser()
    assert parser.available, parser.error  # tree-sitter-cpp is a required dependency
    return CppRuleEngine(parser)


def test_cpp_fixture_applies_only_safe_renames_with_the_real_parser():
    source = FIXTURE.read_text(encoding="utf-8")
    result = _real_engine().migrate(
        source, source_path="src/fleet_listener.cpp", robot_id="robot_1",
        artifact_paths=("migration/changes.json",),
    )
    output = result.source
    # Headers and interface types are always-correct renames.
    assert "#include <rclcpp/rclcpp.hpp>" in output
    assert "#include <tf2_ros/transform_listener.h>" in output
    assert "#include <geometry_msgs/msg/pose_stamped.hpp>" in output
    assert "#include <std_msgs/msg/string.hpp>" in output
    assert "#include <cpp_fleet_bot/msg/robot_status.hpp>" in output
    assert "#include <cpp_fleet_bot/srv/dispatch.hpp>" in output
    assert "    cpp_fleet_bot::msg::RobotStatus status;" in output
    assert "void goalCallback(const geometry_msgs::msg::PoseStamped::ConstSharedPtr& goal)" in output
    assert "#include <ros/ros.h>" not in output
    assert all(change.output_path == "src/fleet_listener.cpp" for change in result.changes)
    assert all(change.robot_id == "robot_1" for change in result.changes)
    assert set(result.applied_rule_ids) <= set(CPP_RULE_IDS)


def test_cpp_node_structure_is_preserved_byte_for_byte_with_specific_todos():
    source = FIXTURE.read_text(encoding="utf-8")
    result = _real_engine().migrate(source, source_path="src/fleet_listener.cpp", robot_id="robot_1")
    output = result.source
    # Everything that needs the rclcpp::Node structure is left exactly as it was.
    for preserved in (
        'nh_.advertise<cpp_fleet_bot::RobotStatus>("cpp_status", 10, true);',
        'goal_sub_ = nh_.subscribe("navigation_goal", 3, &FleetListener::goalCallback, this);',
        'private_nh_.param<std::string>("robot_id", robot_id_, "robot_1");',
        "  ros::NodeHandle nh_;",
        "  ros::Publisher status_pub_;",
        "    status_pub_.publish(status);",
        'ROS_WARN("Transform unavailable: %s", error.what());',
        "bool dispatchCallback(cpp_fleet_bot::Dispatch::Request& request,",
        'ros::init(argc, argv, "fleet_listener");',
        "  ros::spin();",
    ):
        assert preserved in output
    reasons = [todo.reason for todo in result.todos]
    assert all(reason.startswith("line ") for reason in reasons)
    joined = " | ".join(reasons)
    assert 'create_publisher<cpp_fleet_bot::msg::RobotStatus>("cpp_status", rclcpp::QoS(10).transient_local())' in joined
    assert "std::bind(&FleetListener::goalCallback, this, std::placeholders::_1)" in joined
    assert 'declare_parameter<std::string>("robot_id", "robot_1")' in joined
    assert "RCLCPP_WARN(get_logger(), ...)" in joined
    assert "status_pub_->publish(...)" in joined
    assert "std::shared_ptr<ServiceT::Request>" in joined
    assert "tf2::TransformException" in joined
    assert {todo.rule_id for todo in result.todos} >= {
        "cpp.api.node-handle", "cpp.api.publisher", "cpp.api.subscriber", "cpp.api.service",
        "cpp.api.parameter", "cpp.api.logging", "cpp.api.roscpp", "cpp.api.tf2",
    }


def test_cpp_real_parser_output_is_idempotent():
    source = FIXTURE.read_text(encoding="utf-8")
    engine = _real_engine()
    first = engine.migrate(source, source_path="src/fleet_listener.cpp")
    second = engine.migrate(first.source, source_path="src/fleet_listener.cpp")
    assert second.source == first.source
    assert not second.changed


def test_interface_headers_use_rosidl_snake_case():
    source = "#include <sensor_msgs/Imu.h>\n#include <fleet_msgs/IMUData.h>\nvoid cb(const fleet_msgs::IMUData::ConstPtr& msg, const sensor_msgs::Imu& imu);\n"
    result = _real_engine().migrate(source, source_path="src/imu.cpp")
    assert "#include <sensor_msgs/msg/imu.hpp>" in result.source
    assert "#include <fleet_msgs/msg/imu_data.hpp>" in result.source
    assert "const fleet_msgs::msg::IMUData::ConstSharedPtr& msg" in result.source
    assert "const sensor_msgs::msg::Imu& imu" in result.source


def test_cpp_rule_output_is_repeatable_and_target_source_is_idempotent():
    source = '#include <rclcpp/rclcpp.hpp>\nint main() { return 0; }\n'
    first = apply_cpp_rules(source, source_path="src/node.cpp", parser=Parser())
    second = apply_cpp_rules(source, source_path="src/node.cpp", parser=Parser())
    assert first == second
    assert first.source == source
    assert not any(change.status == "changed" for change in first.changes)
    assert first.changes[0].status == "unchanged"


def test_cpp_parser_unavailable_preserves_source_and_records_todo():
    class Unavailable:
        available = False
        error = "optional tree-sitter-cpp package is not installed"

        def parse(self, source: str, *, path: str = ""):
            return None

    source = '#include <ros/ros.h>\nros::NodeHandle nh;\n'
    result = CppRuleEngine(Unavailable()).migrate(source, source_path="src/node.cpp", robot_id="robot_1")
    assert result.source == source
    assert result.parser_available is False
    assert result.todos[0].rule_id == "cpp.parser"
    assert "unavailable" in result.todos[0].reason
    assert result.changes[0].status == "todo"
    assert result.changes[0].source_path == "src/node.cpp"


def test_cpp_parse_failure_preserves_source_and_records_location():
    source = "ros::NodeHandle nh;"
    result = CppRuleEngine(Parser(error=SyntaxError("bad C++"))).migrate(source, source_path="src/node.cpp")
    assert result.source == source
    assert result.todos[0].rule_id == "cpp.parser"
    assert "parse failed" in result.todos[0].reason
    assert result.diagnostics[0].path == "src/node.cpp"


def test_cpp_unsupported_construct_is_byte_preserved_and_explicit():
    source = "void f() {\n  ros::service::call(\"dispatch\", request);\n  // keep this comment\n}\n"
    result = _real_engine().migrate(source, source_path="src/node.cpp", robot_id="robot_1")
    assert result.source == source
    assert result.todos[0].rule_id == "cpp.unsupported"
    assert "no registered ROS 2 equivalent" in result.todos[0].reason
    assert result.changes[0].status == "todo"


def test_cpp_artifact_policy_rejects_writes_outside_migration():
    with pytest.raises(ArtifactPolicyViolation):
        # The policy itself remains the authoritative rejection boundary.
        from doctor_ros.domain.paths import ArtifactPolicy
        ArtifactPolicy().validate("migrate", "reports/changes.json")

    result = CppRuleEngine(Parser()).migrate(
        "int main() { return 0; }", source_path="src/node.cpp", artifact_paths=("reports/out.json",)
    )
    assert result.source == "int main() { return 0; }"
    assert result.changes[0].status == "todo"
    assert result.diagnostics[0].code == "artifact_policy_violation"


def test_migration_rule_engine_dispatches_cpp_sources_without_bypassing_cpp_parser():
    from doctor_ros.rules.engine import MigrationRuleEngine

    source = "int main() { return 0; }\n"
    engine = MigrationRuleEngine(cpp_rules=CppRuleEngine(Parser()))
    result = engine.migrate(source, source_path="src/node.cpp", robot_id="robot_1")
    assert result.source == source
    assert result.status == "unchanged"
    assert result.source_path == "src/node.cpp"
    assert "cpp.unsupported" in engine.rule_ids
    assert any(spec.parser == "tree-sitter-cpp" and spec.rule_id == "cpp.api.publisher" for spec in engine.all_rules)


def test_cpp_navigation_is_explicit_and_unknown_headers_are_untouched():
    source = (
        "#include <actionlib/client/simple_action_client.h>\n"
        "#include <move_base_msgs/MoveBaseAction.h>\n"
        "#include <fleet/Unknown.h>\n"
        "void navigate(const move_base_msgs::MoveBaseGoal& goal) {\n"
        '  actionlib::SimpleActionClient<move_base_msgs::MoveBaseAction> client("move_base", true);\n'
        "  client.sendGoal(goal);\n"
        "}\n"
    )
    result = _real_engine().migrate(source, source_path="src/navigation.cpp")
    assert "#include <rclcpp_action/rclcpp_action.hpp>" in result.source
    assert "#include <nav2_msgs/action/navigate_to_pose.hpp>" in result.source
    # The client and goal call need the rclcpp_action API, so they are kept.
    assert 'actionlib::SimpleActionClient<move_base_msgs::MoveBaseAction> client("move_base", true);' in result.source
    assert "client.sendGoal(goal);" in result.source
    # A non-ROS header is not guessed to be an interface.
    assert "#include <fleet/Unknown.h>" in result.source
    reasons = " | ".join(todo.reason for todo in result.todos)
    assert "rclcpp_action::Client" in reasons
    assert "async_send_goal" in reasons
