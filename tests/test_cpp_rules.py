"""Deterministic tests for the optional tree-sitter-cpp migration rules."""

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


def _node(source: str, type_: str, text: str, *, children=(), fields=None, start=None):
    position = source.find(text) if start is None else start
    assert position >= 0, text
    return Node(type_, text, position, position + len(text), list(children), fields or {})


def _call(source: str, text: str, name: str, *, template_type: str | None = None, args=()):
    function_text = name + (f"<{template_type}>" if template_type else "")
    function = _node(source, "template_function" if template_type else "field_expression", function_text)
    arguments = _node(source, "argument_list", "(" + ", ".join(args) + ")", children=[
        _node(source, "argument", arg) for arg in args
    ])
    return _node(source, "call_expression", text, children=[function, arguments], fields={
        "function": function,
        "arguments": arguments,
    })


def _cpp_tree(source: str) -> Node:
    includes = [
        _node(source, "preproc_include", '#include <ros/ros.h>'),
        _node(source, "preproc_include", '#include <tf/transform_listener.h>'),
        _node(source, "preproc_include", '#include <cpp_fleet_bot/RobotStatus.h>'),
        _node(source, "preproc_include", '#include <cpp_fleet_bot/Dispatch.h>'),
    ]
    node_type = _node(source, "qualified_identifier", "ros::NodeHandle")
    tf_type = _node(source, "qualified_identifier", "tf::TransformListener")
    service_type = _node(source, "qualified_identifier", "cpp_fleet_bot::Dispatch::Request")
    calls = [
        _call(source, 'ros::init(argc, argv, "fleet_listener")', "ros::init", args=("argc", "argv", '"fleet_listener"')),
        _call(source, 'nh_.advertise<cpp_fleet_bot::RobotStatus>("cpp_status", 10, true)', "nh_.advertise", template_type="cpp_fleet_bot::RobotStatus", args=('"cpp_status"', "10", "true")),
        _call(source, 'nh_.subscribe("navigation_goal", 3, callback, this)', "nh_.subscribe", args=('"navigation_goal"', "3", "callback", "this")),
        _call(source, 'nh_.advertiseService("cpp_dispatch", callback, this)', "nh_.advertiseService", args=('"cpp_dispatch"', "callback", "this")),
        _call(source, 'private_nh_.param<std::string>("robot_id", robot_id_, "robot_1")', "private_nh_.param", template_type="std::string", args=('"robot_id"', "robot_id_", '"robot_1"')),
    ]
    return Node("translation_unit", source, children=[*includes, node_type, tf_type, service_type, *calls])


def test_cpp_fixture_contains_the_constructs_used_by_the_rule_engine():
    source = (Path(__file__).parent / "fixtures/ros1_noetic/cpp_fleet_bot/src/fleet_listener.cpp").read_text()
    assert "ros::NodeHandle" in source
    assert "advertise<cpp_fleet_bot::RobotStatus>" in source
    assert "advertiseService" in source
    assert "tf::TransformListener" in source
    assert "private_nh_.param" in source


def test_cpp_rules_convert_supported_constructs_and_keep_in_place_path():
    source = '''#include <ros/ros.h>\n#include <tf/transform_listener.h>\n#include <cpp_fleet_bot/RobotStatus.h>\n#include <cpp_fleet_bot/Dispatch.h>\nros::NodeHandle nh_; tf::TransformListener listener_;\nros::init(argc, argv, "fleet_listener");\nnh_.advertise<cpp_fleet_bot::RobotStatus>("cpp_status", 10, true);\nnh_.subscribe("navigation_goal", 3, callback, this);\nnh_.advertiseService("cpp_dispatch", callback, this);\nprivate_nh_.param<std::string>("robot_id", robot_id_, "robot_1");\ncpp_fleet_bot::Dispatch::Request request;'''
    result = CppRuleEngine(Parser(_cpp_tree(source))).migrate(
        source, source_path="src/fleet_listener.cpp", robot_id="robot_1",
        artifact_paths=("migration/changes.json",),
    )
    assert result.source != source
    assert "rclcpp/rclcpp.hpp" in result.source
    assert "tf2_ros/transform_listener.h" in result.source
    assert "cpp_fleet_bot/msg/robot_status.hpp" in result.source
    assert "cpp_fleet_bot/srv/dispatch.hpp" in result.source
    assert "rclcpp::Node" in result.source
    assert "rclcpp::QoS(10).transient_local()" in result.source
    assert "rclcpp::QoS(3)" in result.source
    assert "create_service" in result.source
    assert "declare_parameter<std::string>" in result.source
    assert result.applied_rule_ids
    assert all(change.output_path == "src/fleet_listener.cpp" for change in result.changes)
    assert all(change.robot_id == "robot_1" for change in result.changes)
    assert {change.status for change in result.changes} == {"changed"}
    assert set(result.applied_rule_ids) <= set(CPP_RULE_IDS)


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
    source = "ros::service::call(\"dispatch\", request);\n// keep this comment\n"
    unsupported = _node(source, "call_expression", 'ros::service::call("dispatch", request)')
    result = CppRuleEngine(Parser(Node("translation_unit", source, children=[unsupported]))).migrate(
        source, source_path="src/node.cpp", robot_id="robot_1"
    )
    assert result.source == source
    assert result.todos[0].rule_id == "cpp.unsupported"
    assert "no registered deterministic" in result.todos[0].reason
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


def test_real_optional_parser_never_falls_back_to_source_guessing():
    parser = CppTreeSitterParser()
    if parser.available:
        pytest.skip("fallback behavior is only applicable when the optional parser is absent")
    source = "ros::NodeHandle nh;"
    result = CppRuleEngine(parser).migrate(source, source_path="src/node.cpp")
    assert result.source == source
    assert result.todos[0].rule_id == "cpp.parser"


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


def test_cpp_navigation_and_unresolved_interface_decisions_are_explicit():
    source = '#include <actionlib/client/simple_action_client.h>\n#include <move_base_msgs/MoveBaseAction.h>\n#include <fleet/Unknown.h>\nactionlib::SimpleActionClient<move_base_msgs::MoveBaseAction> client("move_base", true);\nclient.sendGoal(goal);\n'
    action_type = _node(
        source,
        "template_type",
        "actionlib::SimpleActionClient<move_base_msgs::MoveBaseAction>",
    )
    send_goal = _call(source, "client.sendGoal(goal)", "client.sendGoal", args=("goal",))
    unknown_include = _node(source, "preproc_include", "#include <fleet/Unknown.h>")
    parser = Parser(Node("translation_unit", source, children=[
        _node(source, "preproc_include", "#include <actionlib/client/simple_action_client.h>"),
        _node(source, "preproc_include", "#include <move_base_msgs/MoveBaseAction.h>"),
        unknown_include,
        action_type,
        send_goal,
    ]))
    result = CppRuleEngine(parser).migrate(source, source_path="src/navigation.cpp")
    assert "rclcpp_action/rclcpp_action.hpp" in result.source
    assert "nav2_msgs/action/navigate_to_pose.hpp" in result.source
    assert "rclcpp_action::Client<nav2_msgs::action::NavigateToPose>" in result.source
    assert "async_send_goal" in result.source
    assert result.source.count("fleet/Unknown.h") == 1
    assert any(todo.rule_id == "cpp.include.custom-interface" for todo in result.todos)
