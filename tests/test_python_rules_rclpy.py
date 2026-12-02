from __future__ import annotations
import ast
import builtins
import re
from hypothesis import given, settings, strategies as st
from doctor_ros.rules import migrate_python

HEADER = """import rospy
import actionlib
from std_msgs.msg import String
from std_srvs.srv import Empty
from move_base_msgs.msg import MoveBaseAction, MoveBaseGoal
from actionlib_msgs.msg import GoalStatus
"""


def _migrate(body: str, header: str = HEADER) -> str:
    if header is HEADER and "SimpleActionClient" not in body:
        # An unused actionlib import is itself reported as unsupported, so only import it when used.
        header = "".join(line for line in HEADER.splitlines(True) if not line.startswith(("import actionlib", "from move_base_msgs", "from actionlib_msgs")))
    return migrate_python(header + body, source_path="scripts/node.py", robot_id="robot_1").output


def _bound_names(tree: ast.AST) -> set[str]:
    names = set(dir(builtins)) | {"__file__", "__name__", "__doc__"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
    return names


def undefined_names(source: str) -> set[str]:
    """Pyflakes-style check: names loaded but never bound or imported anywhere in the module."""
    tree = ast.parse(source)
    bound = _bound_names(tree)
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in bound}


def test_undefined_names_helper_detects_missing_import():
    assert undefined_names("x = foo(1)\n") == {"foo"}
    assert undefined_names("import rclpy\nx = rclpy.ok()\n") == set()


# Each snippet takes a unique index so generated variable names never collide.
SUPPORTED = {
    "time_now": lambda i: f"t{i} = rospy.Time.now()\ns{i} = rospy.Time.now().to_sec()\n",
    "time_ctor": lambda i: f"t{i} = rospy.Time(5, 0)\nd{i} = rospy.Duration(2.5)\nz{i} = d{i}.is_zero()\n",
    "sleep": lambda i: f"rospy.sleep(0.5)\n",
    "rate": lambda i: f"r{i} = rospy.Rate(10)\nr{i}.sleep()\n",
    "shutdown": lambda i: f"rospy.on_shutdown(lambda: None)\nrospy.signal_shutdown('done')\nwhile not rospy.is_shutdown():\n    pass\n",
    "namespace": lambda i: f"ns{i} = rospy.get_namespace()\ntopics{i} = rospy.get_published_topics()\n",
    "wait_for_message": lambda i: f"m{i} = rospy.wait_for_message('chat', String, timeout=3.0)\n",
    "service": lambda i: (
        f"rospy.wait_for_service('/clear{i}')\nproxy{i} = rospy.ServiceProxy('/clear{i}', Empty)\n"
        f"try:\n    proxy{i}()\nexcept rospy.ServiceException as e{i}:\n    print(e{i})\n"
    ),
    "interrupt": lambda i: "try:\n    pass\nexcept rospy.ROSInterruptException:\n    pass\n",
    "pub_no_queue": lambda i: f"pub{i} = rospy.Publisher('out{i}', String)\n",
    "sub_no_queue": lambda i: f"rospy.Subscriber('in{i}', String, lambda msg: None)\n",
    "pub_queue": lambda i: f"pub{i} = rospy.Publisher('out{i}', String, queue_size=3)\n",
    "move_base": lambda i: (
        f"c{i} = actionlib.SimpleActionClient('move_base', MoveBaseAction)\n"
        f"c{i}.wait_for_server(rospy.Duration(5))\ng{i} = MoveBaseGoal()\ng{i}.target_pose.header.frame_id = 'map'\n"
        f"c{i}.send_goal(g{i})\nok{i} = c{i}.wait_for_result(rospy.Duration(30))\n"
        f"if c{i}.get_state() == GoalStatus.SUCCEEDED:\n    print(c{i}.get_goal_status_text())\nc{i}.cancel_goal()\n"
    ),
}
BLOCKING = ("sleep", "rate", "wait_for_message", "service", "move_base")
NON_BLOCKING = tuple(k for k in SUPPORTED if k not in BLOCKING)
BLOCKING_CALL = re.compile(
    r"node\.get_clock\(\)\.sleep_for|\.sleep\(\)|_doctor_ros_wait_for_message\(|_doctor_ros_call_service\(|_doctor_ros_wait_for_service\(|\.wait_for_result\(|\.wait_for_server\("
)


def _script(kinds: list[str], anonymous: bool, tail: str = "") -> str:
    init = f"rospy.init_node('worker', anonymous={anonymous})\n"
    return init + "".join(SUPPORTED[k](i) for i, k in enumerate(kinds)) + tail


def _todo_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if "TODO" in line]


# Feature: 12-full-convert, Property 1: Python migration is complete and valid
# **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.7, 1.8, 1.9**
@settings(max_examples=100, deadline=None)
@given(st.lists(st.sampled_from(sorted(SUPPORTED)), min_size=1, max_size=6), st.booleans())
def test_property_1_python_migration_is_complete_and_valid(kinds, anonymous):
    output = _migrate(_script(kinds, anonymous, "rospy.spin()\n"))
    ast.parse(output)
    assert _todo_lines(output) == []
    assert undefined_names(output) == set()
    assert "rospy" not in output and "actionlib" not in output


# Feature: 12-full-convert, Property 2: Unsupported constructs are preserved and marked
# **Validates: Requirements 1.10**
UNSUPPORTED = ("rospy.Timer(rospy.Duration(1), lambda event: None)", "rospy.Timer(rospy.Duration(2), print, oneshot=True)")


@settings(max_examples=100, deadline=None)
@given(
    st.lists(st.sampled_from(sorted(SUPPORTED)), max_size=5),
    st.sampled_from(UNSUPPORTED),
    st.integers(min_value=0, max_value=5),
)
def test_property_2_unsupported_constructs_are_preserved_and_marked(kinds, unsupported, position):
    position = min(position, len(kinds))
    blocks = [SUPPORTED[k](i) for i, k in enumerate(kinds)]
    blocks.insert(position, unsupported + "\n")
    output = _migrate("rospy.init_node('worker')\n" + "".join(blocks))
    ast.parse(output)
    lines = output.splitlines()
    timer_lines = [n for n, line in enumerate(lines) if line.strip().startswith("rospy.Timer(")]
    assert len(timer_lines) == 1
    assert "TODO(doctor-ros)" in lines[timer_lines[0] - 1]
    # Supported constructs elsewhere in the file are still converted.
    assert all("rospy." not in line for n, line in enumerate(lines) if n != timer_lines[0] and not line.lstrip().startswith("#"))
    assert "import rospy" in output


# Feature: 12-full-convert, Property 3: Blocking nodes get a background executor
# **Validates: Requirements 1.5, 1.6**
@settings(max_examples=100, deadline=None)
@given(
    st.lists(st.sampled_from(BLOCKING), min_size=1, max_size=3),
    st.lists(st.sampled_from(NON_BLOCKING), max_size=3),
)
def test_property_3_blocking_nodes_get_background_executor(blocking, others):
    kinds = others + blocking
    output = _migrate(_script(kinds, False))
    lines = output.splitlines()
    start = next(n for n, line in enumerate(lines) if line.strip() == "_doctor_ros_spin_in_background(node)")
    main_start = next(n for n, line in enumerate(lines) if "rclpy.init()" in line)
    first_blocking = next(n for n, line in enumerate(lines) if n > main_start and BLOCKING_CALL.search(line))
    assert start < first_blocking
    assert "MultiThreadedExecutor" in output and "daemon=True" in output


@settings(max_examples=100, deadline=None)
@given(st.lists(st.sampled_from(NON_BLOCKING), min_size=1, max_size=4))
def test_property_3_non_blocking_nodes_get_no_executor(kinds):
    output = _migrate(_script(kinds, False, "rospy.spin()\n"))
    assert "MultiThreadedExecutor" not in output
    assert "threading.Thread" not in output
    assert "_doctor_ros_spin_in_background" not in output


# Feature: 12-full-convert, Property 11: gazebo_msgs mapping or TODO
# **Validates: Requirements 4.6, 4.7**
GAZEBO_USES = {
    "model_states": ("from gazebo_msgs.msg import ModelStates\n", "rospy.Subscriber('/gazebo/model_states', ModelStates, lambda m: None)\n", "/gazebo/model_states"),
    "set_model_state": ("from gazebo_msgs.srv import SetModelState\n", "proxy = rospy.ServiceProxy('/gazebo/set_model_state', SetModelState)\n", "/gazebo/set_model_state"),
    "world_properties": ("from gazebo_msgs.srv import GetWorldProperties\n", "proxy = rospy.ServiceProxy('/gazebo/get_world_properties', GetWorldProperties)\n", "/gazebo/get_world_properties"),
    "link_states": ("from gazebo_msgs.msg import LinkStates\n", "rospy.Subscriber('/gazebo/link_states', LinkStates, lambda m: None)\n", "/gazebo/link_states"),
}


@settings(max_examples=100, deadline=None)
@given(st.lists(st.sampled_from(sorted(GAZEBO_USES)), min_size=1, max_size=3, unique=True))
def test_property_11_gazebo_msgs_mapping_or_todo(keys):
    imports = "".join(GAZEBO_USES[k][0] for k in keys)
    uses = "".join(GAZEBO_USES[k][1] for k in keys)
    output = _migrate("rospy.init_node('sim')\n" + uses, header="import rospy\n" + imports)
    ast.parse(output)
    lines = output.splitlines()
    for key in keys:
        topic = GAZEBO_USES[key][2]
        used = [n for n, line in enumerate(lines) if topic in line and "TODO" not in line]
        if not used:
            continue  # replaced by a ros_gz mapping
        for n in used:
            todo = lines[n - 1]
            assert "TODO(doctor-ros)" in todo
            assert topic in todo and "gazebo_msgs" in todo and "ros_gz_bridge" in todo
    if "gazebo_msgs" in output:
        assert all("TODO(doctor-ros)" in lines[n - 1] for n, line in enumerate(lines) if re.match(r"\s*from gazebo_msgs", line))


# Example tests, one per new rule.
def test_time_and_duration_rules():
    output = _migrate("rospy.init_node('n')\nt = rospy.Time.now()\ns = rospy.Time.now().to_sec()\nd = rospy.Duration(2.5)\nz = d.is_zero()\nu = rospy.Time(5, 0)\n")
    assert "node.get_clock().now()" in output
    assert "Duration(seconds=2.5)" in output
    assert "Time(seconds=5, nanoseconds=0" in output
    assert "_doctor_ros_to_sec(node.get_clock().now())" in output
    assert "_doctor_ros_is_zero(d)" in output
    assert _todo_lines(output) == []


def test_sleep_follows_node_clock():
    output = _migrate("rospy.init_node('n')\nrospy.sleep(1.5)\nrospy.sleep(rospy.Duration(2))\n")
    assert "node.get_clock().sleep_for(Duration(seconds=1.5))" in output
    assert "node.get_clock().sleep_for(Duration(seconds=2))" in output
    assert "time.sleep" not in output


def test_rate_is_driven_by_node_clock():
    output = _migrate("rospy.init_node('n')\nrate = rospy.Rate(5)\nrate.sleep()\n")
    assert "rate = _DoctorRosRate(node, 5)" in output
    assert "self._clock = node.get_clock()" in output
    assert "rate.sleep()" in output


def test_shutdown_calls():
    output = _migrate("rospy.init_node('n')\nrospy.on_shutdown(lambda: None)\nrospy.signal_shutdown('x')\nwhile not rospy.is_shutdown():\n    pass\n")
    assert "rclpy.get_default_context().on_shutdown(lambda: None)" in output
    assert "rclpy.try_shutdown()" in output
    assert "while rclpy.ok():" in output


def test_namespace_and_published_topics():
    output = _migrate("rospy.init_node('n')\nns = rospy.get_namespace()\ntp = rospy.get_published_topics()\n")
    assert "ns = node.get_namespace()" in output
    assert "tp = node.get_topic_names_and_types()" in output


def test_wait_for_message():
    output = _migrate("rospy.init_node('n')\nm = rospy.wait_for_message('chat', String, timeout=3.0)\n")
    assert "m = _doctor_ros_wait_for_message(node, 'chat', String, timeout=3.0)" in output
    assert "def _doctor_ros_wait_for_message(" in output


def test_service_proxy_client_wait_and_call():
    output = _migrate("rospy.init_node('n')\nrospy.wait_for_service('/clear')\nsrv = rospy.ServiceProxy('/clear', Empty)\nsrv()\n")
    assert "srv = node.create_client(Empty, '/clear')" in output
    assert "_doctor_ros_wait_for_service(node, '/clear')" in output
    assert "_doctor_ros_call_service(srv, Empty.Request())" in output


def test_exception_types():
    body = "rospy.init_node('n')\ntry:\n    pass\nexcept rospy.ServiceException:\n    pass\nexcept rospy.ROSInterruptException:\n    pass\n"
    output = _migrate(body)
    assert "except _DoctorRosServiceException:" in output
    assert "except ExternalShutdownException:" in output
    assert "from rclpy.executors import ExternalShutdownException" in output
    assert _todo_lines(output) == []


def test_anonymous_init_node_gets_runtime_suffix():
    output = _migrate("rospy.init_node('worker', anonymous=True)\n")
    assert "rclpy.create_node('worker' + '_' + uuid.uuid4().hex[:8])" in output
    assert "import uuid" in output
    assert "worker_" not in output.replace("'worker' + '_'", "")


def test_queue_size_default_note():
    output = _migrate("rospy.init_node('n')\npub = rospy.Publisher('out', String)\nrospy.Subscriber('in', String, lambda m: None)\nq = rospy.Publisher('q', String, queue_size=4)\n")
    assert output.count("# NOTE(doctor-ros): no queue_size was given") == 2
    assert output.count("QoSProfile(depth=10)") == 2
    assert "QoSProfile(depth=4)" in output
    assert _todo_lines(output) == []


def test_move_base_client_becomes_navigate_to_pose_action_client():
    body = SUPPORTED["move_base"](0).replace("c0", "client").replace("g0", "goal").replace("ok0", "ok")
    output = _migrate("rospy.init_node('n')\n" + body)
    assert "NavigateToPose.Goal()" in output
    assert "ActionClient(node, NavigateToPose, action_name)" in output
    assert "client.wait_for_server(Duration(seconds=5))" in output
    assert "client.wait_for_result(Duration(seconds=30))" in output
    assert "GoalStatus.STATUS_SUCCEEDED" in output
    assert "target_pose" not in output
    assert "rospy" not in output and "actionlib" not in output


def test_gazebo_msgs_without_mapping_keeps_code_and_names_both_sides():
    output = _migrate(
        "rospy.init_node('n')\nrospy.Subscriber('/gazebo/model_states', ModelStates, lambda m: None)\n",
        header="import rospy\nfrom gazebo_msgs.msg import ModelStates\n",
    )
    lines = output.splitlines()
    use = next(n for n, line in enumerate(lines) if "'/gazebo/model_states'" in line or '"/gazebo/model_states"' in line)
    assert "TODO(doctor-ros)" in lines[use - 1]
    assert "/gazebo/model_states" in lines[use - 1] and "gazebo_msgs" in lines[use - 1] and "ros_gz_bridge" in lines[use - 1]
