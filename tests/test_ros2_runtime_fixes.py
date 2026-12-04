"""Regression tests from the first ROS 2 run of hospital_fleets on two machines (Dec 2026).

Each test names the runtime failure the migrated code had before the fix.
"""

from __future__ import annotations

import ast

from doctor_ros.rules import PythonAstMigration, migrate_python
from doctor_ros.rules.python_rules import is_latched_topic, latched_publisher_topics, topic_tail

HEADER = "import rospy\nfrom std_msgs.msg import Bool\nfrom geometry_msgs.msg import PoseWithCovarianceStamped\n"


def _migrate(body: str, latched: frozenset[str] = frozenset()) -> str:
    engine = PythonAstMigration()
    engine.latched_topics = latched
    output = engine.migrate(HEADER + body, source_path="scripts/gate.py", robot_id="robot_1").output
    ast.parse(output)
    return output


def _expr(text: str) -> ast.AST:
    return ast.parse(text, mode="eval").body


def test_topic_tail_reads_the_literal_end_of_a_topic_expression():
    assert topic_tail(_expr("'mission/ready'")) == "mission/ready"
    assert topic_tail(_expr("'/%s/amcl_pose' % cart")) == "amcl_pose"
    assert topic_tail(_expr("f'/{cart}/mission/ready'")) == "mission/ready"
    assert topic_tail(_expr("'/{}/map'.format(ns)")) == "map"
    assert topic_tail(_expr("ns + '/map'")) == "map"
    assert topic_tail(_expr("topic_name")) is None


def test_latched_publishers_are_found_by_topic_end():
    tree = ast.parse(
        "a = rospy.Publisher('mission/ready', Bool, queue_size=1, latch=True)\n"
        "b = rospy.Publisher('mission/status', Bool, queue_size=1)\n"
    )
    assert latched_publisher_topics(tree) == frozenset({"mission/ready"})


def test_subscriber_of_a_latched_topic_of_another_script_is_transient_local():
    # start_gate never released: it subscribed VOLATILE to mission/ready, which mission_runner
    # published once, latched, before the gate started.
    output = _migrate(
        "rospy.init_node('gate')\n"
        "def mark(m):\n    pass\n"
        "s = rospy.Subscriber('/%s/mission/ready' % 'linen_bot', Bool, mark)\n",
        latched=frozenset({"mission/ready"}),
    )
    assert "create_subscription(Bool, '/%s/mission/ready' % 'linen_bot', mark, QoSProfile(depth=10, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL))" in output
    assert "from rclpy.qos import QoSProfile, QoSDurabilityPolicy" in output


def test_subscriber_of_amcl_pose_is_transient_local():
    # Nav2 AMCL publishes amcl_pose TRANSIENT_LOCAL and only again when the robot moves.
    output = _migrate(
        "rospy.init_node('gate')\n"
        "def mark(m):\n    pass\n"
        "s = rospy.Subscriber('/%s/amcl_pose' % 'linen_bot', PoseWithCovarianceStamped, mark)\n"
    )
    assert "QoSProfile(depth=10, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)" in output


def test_subscriber_of_an_unlatched_topic_stays_volatile():
    # A TRANSIENT_LOCAL subscription does not match a VOLATILE publisher, so nothing else changes.
    output = _migrate(
        "rospy.init_node('n')\n"
        "def cb(m):\n    pass\n"
        "s = rospy.Subscriber('chat', Bool, cb)\n",
        latched=frozenset({"mission/ready"}),
    )
    assert "create_subscription(Bool, 'chat', cb, QoSProfile(depth=10))" in output
    assert "TRANSIENT_LOCAL" not in output.split("def _doctor_ros", 1)[0]


def test_wait_for_message_on_a_latched_topic_asks_for_the_latched_message():
    output = _migrate(
        "rospy.init_node('runner')\n"
        "go = rospy.wait_for_message('/start_gate/go', Bool)\n",
        latched=frozenset({"start_gate/go"}),
    )
    assert "_doctor_ros_wait_for_message(node, '/start_gate/go', Bool, latched=True)" in output


def test_wait_for_message_does_not_race_a_background_executor():
    # mission_runner never saw /start_gate/go: rclpy.wait_for_message and the background
    # executor of the same node both took from the subscription, the executor won.
    output = migrate_python(
        HEADER + "rospy.init_node('n')\nm = rospy.wait_for_message('chat', Bool, timeout=2.0)\n",
        source_path="scripts/n.py",
    ).output
    helper = output.split("def _doctor_ros_wait_for_message", 1)[1].split("\n\n\n", 1)[0]
    assert "node.executor is None" in helper
    assert "node.create_subscription(msg_type, topic, _on_message, qos)" in helper
    assert "node.destroy_subscription(subscription)" in helper
    assert "QoSDurabilityPolicy.TRANSIENT_LOCAL" in helper
    assert "from rclpy.qos import QoSProfile, QoSDurabilityPolicy" in output
    assert "import threading" in output


def test_move_base_client_waits_for_the_nav2_lifecycle_manager():
    # The first goal was rejected: Nav2 offers navigate_to_pose before it is active.
    output = migrate_python(
        "import rospy\nimport actionlib\nfrom move_base_msgs.msg import MoveBaseAction, MoveBaseGoal\n"
        "rospy.init_node('n')\nc = actionlib.SimpleActionClient('move_base', MoveBaseAction)\nc.wait_for_server()\n",
        source_path="scripts/n.py",
    ).output
    ast.parse(output)
    assert '"lifecycle_manager_navigation/is_active"' in output
    assert "from std_srvs.srv import Trigger" in output
    assert "import time" in output


def test_is_latched_topic_matches_on_whole_segments():
    latched = frozenset({"mission/ready"})
    assert is_latched_topic(_expr("'/linen_bot/mission/ready'"), latched)
    assert not is_latched_topic(_expr("'/linen_bot/mission/not_ready'"), latched)
    assert not is_latched_topic(_expr("'local_map'"), frozenset())
    assert is_latched_topic(_expr("'/map'"), frozenset())


def test_numeric_parameter_defaults_accept_an_int_or_a_float_from_launch():
    # start_gate died: the launch file gave timeout 120 (int) and the node declared 120.0.
    output = _migrate("rospy.init_node('gate')\ntimeout = float(rospy.get_param('~timeout', 120.0))\nn = rospy.get_param('~count', 3)\nname = rospy.get_param('~name', 'x')\n")
    assert "node.declare_parameter('timeout', 120.0, ParameterDescriptor(dynamic_typing=True)).value" in output
    assert "node.declare_parameter('count', 3, ParameterDescriptor(dynamic_typing=True)).value" in output
    assert "node.declare_parameter('name', 'x').value" in output
    assert output.count("from rcl_interfaces.msg import ParameterDescriptor") == 1


def test_move_base_include_turns_off_the_nav2_bond_timeout():
    # Nav2 bringup aborted: "velocity_smoother was unable to be reached after 4.00s by bond".
    import xml.etree.ElementTree as ET

    from doctor_ros.rules.launch_rules import _convert

    source = (
        "<launch>\n  <group ns=\"robot\">\n"
        "    <node pkg=\"move_base\" type=\"move_base\" name=\"move_base\">\n"
        "      <param name=\"controller_frequency\" value=\"5.0\" />\n"
        "    </node>\n  </group>\n</launch>\n"
    )
    result = _convert("pkg/launch/nav.launch", source, "pkg", None)
    root = ET.fromstring(result.content)
    group = root.find("group")
    children = [child for child in group if isinstance(child.tag, str)]
    include = next(i for i, child in enumerate(children) if child.tag == "include")
    assert children[include - 1].tag == "set_parameter"
    assert children[include - 1].attrib == {"name": "bond_timeout", "value": "0.0"}
    assert "TODO(doctor-ros)" not in result.content.split("bond_timeout")[0].rsplit("<!--", 1)[-1]


def test_staged_scripts_are_recorded_executable_even_with_filemode_off(tmp_path):
    # mission_runner.py died with exit 127 on the Mac: the scripts were committed 100644, which a
    # Windows checkout (core.filemode=false) never noticed.
    import subprocess

    from doctor_ros.ports.git import GitRepositoryAdapter

    def git(*args):
        return subprocess.run(("git", *args), cwd=tmp_path, check=True, capture_output=True, text=True).stdout

    git("init", "-q")
    git("config", "core.filemode", "false")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "runner.py").write_text("#!/usr/bin/env python3\nprint('hi')\n")
    (tmp_path / "scripts" / "helper.py").write_text("X = 1\n")
    repo = GitRepositoryAdapter(tmp_path)
    repo.stage(("scripts/runner.py", "scripts/helper.py"))
    modes = {line.split()[-1]: line.split()[0] for line in git("ls-files", "-s").splitlines()}
    assert modes["scripts/runner.py"] == "100755"
    assert modes["scripts/helper.py"] == "100644"


def test_subfolder_commit_keeps_the_executable_bit_and_leaves_outside_files_staged(tmp_path):
    # A pathspec commit (git commit -- .) re-reads the work tree and drops +x with core.filemode=false.
    import subprocess

    from doctor_ros.ports.git import GitRepositoryAdapter

    def git(*args):
        return subprocess.run(("git", *args), cwd=tmp_path, check=True, capture_output=True, text=True).stdout

    git("init", "-q")
    git("config", "core.filemode", "false")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "fleet").mkdir()
    (tmp_path / "keep.txt").write_text("x\n")
    git("add", "keep.txt")
    git("commit", "-qm", "init")
    (tmp_path / "fleet" / "run.py").write_text("#!/usr/bin/env python3\n")
    repo = GitRepositoryAdapter(tmp_path / "fleet")
    repo.stage(("run.py",))
    repo.commit("fleet: script")
    assert git("ls-tree", "HEAD", "fleet/run.py").split()[0] == "100755"
    assert git("status", "--porcelain") == ""

    (tmp_path / "outside.txt").write_text("user work\n")
    git("add", "outside.txt")
    (tmp_path / "fleet" / "two.py").write_text("#!/usr/bin/env python3\n")
    repo.stage(("two.py",))
    repo.commit("fleet: second")
    assert "outside.txt" not in git("show", "--name-only", "--format=", "HEAD")
    assert "A  outside.txt" in git("status", "--porcelain")


def test_rewriting_a_file_keeps_its_mode(tmp_path):
    import os
    import stat

    from doctor_ros.ports.filesystem import FileSystemAdapter

    script = tmp_path / "run.py"
    script.write_text("#!/usr/bin/env python3\n")
    script.chmod(0o755)
    FileSystemAdapter(tmp_path).write_text_atomic("run.py", "#!/usr/bin/env python3\nprint(1)\n")
    assert stat.S_IMODE(os.stat(script).st_mode) == 0o755
    FileSystemAdapter(tmp_path).write_text_atomic("new.txt", "x\n")
    assert stat.S_IMODE(os.stat(tmp_path / "new.txt").st_mode) == 0o644
