"""Preservation tests for spec 9-example-fleet-run-fixes (task 3).

Every test here runs on inputs where the bug condition does NOT hold and was
written from outputs observed on the unfixed code. All of them must pass before
and after the fix.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10**
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from hypothesis import HealthCheck, given, settings, strategies as st
import pytest

from doctor_ros import cli
from doctor_ros.domain.branches import InvalidBranchName
from doctor_ros.domain.models import SetupRequest
from doctor_ros.mcp_server import _TOOL_DEFINITIONS, MCPError, dispatch_tool
from doctor_ros.services.setup import SetupService

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "ros1_noetic"
SLOW = settings(max_examples=6, deadline=None, suppress_health_check=list(HealthCheck))

CONFIRMATION = "subfolder_confirmation_required"
SIMPLE_SCRIPT = (
    "import rospy\n"
    "from std_msgs.msg import String\n"
    "rospy.init_node('monitor')\n"
    "rospy.Subscriber('/status', String, queue_size=5)\n"
    "rospy.Publisher('/out', String, queue_size=10, latch=True)\n"
)


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)
    return completed.stdout.strip()


def _init_repo(root: Path, files: dict[str, str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    default = {"README.md": "source\n", "mon.py": SIMPLE_SCRIPT}
    for relative, text in (default if files is None else files).items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "initial")
    _git(root, "branch", "-M", "main")
    return root


def _branches(root: Path) -> str:
    return _git(root, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")


def _expected_state(branch: str, baseline: str) -> str:
    return (
        "schema_version: 1\n"
        "source_branch: main\n"
        f"migration_branch: {branch}\n"
        f"baseline_commit: {baseline}\n"
        "clean_working_tree: true\n"
        "doctor_ros_created_branch: true\n"
        "setup_outcome: success\n"
    )


def _analysis_json(root: Path) -> dict:
    return json.loads((root / "migration" / "analysis.json").read_text(encoding="utf-8"))


# -- 3.1, 3.2: top-level fleet --------------------------------------------------------------

_branch_names = st.from_regex(r"[a-z][a-z0-9]{0,6}(/[a-z0-9]{1,5})?", fullmatch=True).filter(
    lambda name: name not in {"main", "master"}
)


@SLOW
@given(branch=st.one_of(st.none(), _branch_names))
def test_top_level_fleet_setup_keeps_outcome_state_path_and_content(branch):
    """Property 2 (3.1, 3.2): no confirmation, state at .git/doctor-ros/state.yaml, same bytes on re-run."""
    with tempfile.TemporaryDirectory() as tmp:
        root = _init_repo(Path(tmp) / "repo")
        if branch:
            # The requested name is only used when the default branch is taken by the user.
            _git(root, "branch", "ros2-jazzy")
        baseline = _git(root, "rev-parse", "main")
        arguments = {"repository": str(root), **({"branch": branch} if branch else {})}

        first = dispatch_tool("analyze", arguments)
        expected_branch = branch or "ros2-jazzy"
        assert first["outcome"] == "success"
        assert first["completed"] is True
        assert first["committed"] is True
        assert first["migration_branch"] == expected_branch
        assert [item["code"] for item in first["diagnostics"]] == []
        assert _git(root, "branch", "--show-current") == expected_branch
        state_file = root / ".git" / "doctor-ros" / "state.yaml"
        state_text = state_file.read_bytes().decode("utf-8")
        assert state_text == _expected_state(expected_branch, baseline)
        assert not (root / ".git" / "doctor-ros" / "fleets").exists()
        assert _git(root, "status", "--porcelain", "--untracked-files=all") == ""
        assert _git(root, "log", "--format=%s", "main..HEAD").splitlines()[:2] == ["analyze: success", "setup: success"]

        heads = _branches(root)
        second = dispatch_tool("analyze", arguments)
        assert second["migration_branch"] == expected_branch
        assert CONFIRMATION not in [item["code"] for item in second["diagnostics"]]
        assert state_file.read_bytes().decode("utf-8") == state_text
        assert _git(root, "rev-parse", "main") == baseline
        assert _branches(root) == heads
        assert _git(root, "log", "--format=%s", "main..HEAD").splitlines().count("setup: success") == 1


def test_top_level_cli_and_mcp_give_the_same_outcome_and_state(tmp_path, capsys):
    mcp_root = _init_repo(tmp_path / "mcp")
    cli_root = _init_repo(tmp_path / "cli")

    payload = dispatch_tool("analyze", {"repository": str(mcp_root)})
    code = cli.main(["analyze", "--repository", str(cli_root), "--json"])
    printed = json.loads(capsys.readouterr().out)

    assert code == 0
    assert printed["outcome"] == payload["outcome"] == "success"
    assert printed["migration_branch"] == payload["migration_branch"] == "ros2-jazzy"
    assert printed["diagnostics"] == payload["diagnostics"] == []
    for root in (mcp_root, cli_root):
        assert (root / ".git" / "doctor-ros" / "state.yaml").read_text() == _expected_state(
            "ros2-jazzy", _git(root, "rev-parse", "main")
        )
        assert (root / "migration" / "analysis.json").is_file()


def test_existing_state_is_read_without_rerunning_setup(tmp_path):
    root = _init_repo(tmp_path / "repo")
    assert dispatch_tool("analyze", {"repository": str(root)})["outcome"] == "success"
    state_before = (root / ".git" / "doctor-ros" / "state.yaml").read_bytes()

    again = dispatch_tool("analyze", {"repository": str(root)})

    assert again["migration_branch"] == "ros2-jazzy"
    assert CONFIRMATION not in [item["code"] for item in again["diagnostics"]]
    assert "migration_branch_selection_required" not in [item["code"] for item in again["diagnostics"]]
    assert (root / ".git" / "doctor-ros" / "state.yaml").read_bytes() == state_before
    assert _git(root, "log", "--format=%s").splitlines().count("setup: success") == 1


# -- 3.3: nested folder with real Git data ----------------------------------------------------


def test_nested_folder_with_its_own_repo_is_its_own_top_level_and_never_asks(tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    _git(outer, "init", "-q")
    nested = _init_repo(outer / "nested", {"mon.py": SIMPLE_SCRIPT})

    payload = dispatch_tool("analyze", {"repository": str(nested)})

    assert payload["outcome"] == "success"
    assert payload["migration_branch"] == "ros2-jazzy"
    assert _git(nested, "branch", "--show-current") == "ros2-jazzy"
    assert (nested / ".git" / "doctor-ros" / "state.yaml").is_file()
    assert not (nested / ".git" / "doctor-ros" / "fleets").exists()
    assert not (outer / ".git" / "doctor-ros").exists()
    assert (nested / "migration" / "analysis.json").is_file()


# -- 3.4: existing branch not created by doctor-ros -----------------------------------------


@pytest.mark.parametrize("requested", [None, "ros2-jazzy"])
def test_user_created_branch_still_gives_the_conflict_outcome_and_is_untouched(tmp_path, requested):
    root = _init_repo(tmp_path / "repo")
    _git(root, "branch", "ros2-jazzy")
    before = (_branches(root), _git(root, "status", "--porcelain", "--untracked-files=all"))
    arguments = {"repository": str(root), **({"branch": requested} if requested else {})}

    payload = dispatch_tool("analyze", arguments)

    assert payload["outcome"] == "failure"
    assert payload["completed"] is False
    assert payload["committed"] is False
    assert payload["migration_branch"] is None
    assert [item["code"] for item in payload["diagnostics"]] == ["migration_branch_selection_required"]
    assert "not recorded as Doctor ROS-owned" in payload["diagnostics"][0]["message"]
    assert (_branches(root), _git(root, "status", "--porcelain", "--untracked-files=all")) == before
    assert _git(root, "branch", "--show-current") == "main"
    assert not (root / ".git" / "doctor-ros").exists()
    assert not (root / "migration").exists()


def test_alternative_branch_is_used_when_default_is_user_owned(tmp_path):
    root = _init_repo(tmp_path / "repo")
    _git(root, "branch", "ros2-jazzy")
    user_head = _git(root, "rev-parse", "ros2-jazzy")

    payload = dispatch_tool("analyze", {"repository": str(root), "branch": "alt-branch"})

    assert payload["outcome"] == "success"
    assert payload["migration_branch"] == "alt-branch"
    assert _git(root, "rev-parse", "ros2-jazzy") == user_head


# -- 3.5: literal rospy calls ----------------------------------------------------------------

_segment = st.from_regex(r"[a-z][a-z0-9_]{0,7}", fullmatch=True)
_topic = st.builds(
    lambda lead, parts: ("/" if lead else "") + "/".join(parts),
    st.booleans(),
    st.lists(_segment, min_size=1, max_size=3),
)


@SLOW
@given(
    publishers=st.lists(st.tuples(_topic, st.integers(1, 99), st.booleans()), min_size=1, max_size=3, unique_by=lambda item: item[0]),
    subscribers=st.lists(st.tuples(_topic, st.integers(1, 99)), min_size=1, max_size=3, unique_by=lambda item: item[0]),
)
def test_literal_rospy_names_and_keyword_qos_produce_the_same_endpoints(publishers, subscribers):
    """Property 2 (3.5): literal names and literal keyword QoS resolve to the same endpoints."""
    names = [item[0] for item in publishers] + [item[0] for item in subscribers]
    if len(set(names)) != len(names):
        return
    lines = ["import rospy", "from std_msgs.msg import String", "rospy.init_node('n')"]
    expected: dict[tuple[str, str], dict[str, str]] = {}
    for name, size, latch in publishers:
        lines.append(f"rospy.Publisher({name!r}, String, queue_size={size}, latch={latch})")
        expected[("topic", name)] = {"queue_size": str(size), "latch": "true" if latch else "false"}
    for name, size in subscribers:
        lines.append(f"rospy.Subscriber({name!r}, String, queue_size={size})")
        expected[("topic", name)] = {"queue_size": str(size)}
    with tempfile.TemporaryDirectory() as tmp:
        root = _init_repo(Path(tmp) / "repo", {"mon.py": "\n".join(lines) + "\n"})
        payload = dispatch_tool("analyze", {"repository": str(root)})
        assert payload["outcome"] == "success", payload["diagnostics"]
        robots = _analysis_json(root)["fleet_interface"]["robots"]
        assert len(robots) == 1
        found = {(item["kind"], item["name"]): item for item in robots[0]["endpoints"]}
        assert set(found) == set(expected)
        for key, qos in expected.items():
            assert found[key]["message_type"] == "String"
            for qos_key, value in qos.items():
                assert found[key]["qos"][qos_key] == value
        assert "<ast." not in (root / "migration" / "analysis.json").read_text()


def test_service_and_action_literals_still_create_endpoints(tmp_path):
    script = (
        "import rospy\nimport actionlib\nfrom std_msgs.msg import String\n"
        "rospy.init_node('n')\n"
        "rospy.Service('/dispatch', Dispatch, handler)\n"
        "actionlib.SimpleActionClient('move_base', MoveBaseAction)\n"
    )
    root = _init_repo(tmp_path / "repo", {"mon.py": script})

    assert dispatch_tool("analyze", {"repository": str(root)})["outcome"] == "success"

    endpoints = _analysis_json(root)["fleet_interface"]["robots"][0]["endpoints"]
    assert {(e["kind"], e["name"], e["message_type"]) for e in endpoints} == {
        ("service", "/dispatch", "Dispatch"),
        ("action", "move_base", "MoveBaseAction"),
    }


# -- 3.6, 3.7, 3.9: ros1_noetic fixture (single launch, text map) ---------------------------


@pytest.fixture(scope="module")
def fixture_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("noetic") / "repo"
    _init_repo(root, {"README.md": "fixture\n"})
    shutil.copytree(FIXTURE_ROOT, root / "ros1_noetic")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    payload = dispatch_tool("analyze", {"repository": str(root)})
    return root, payload


def test_fixture_single_launch_robot_namespace_and_topology_are_unchanged(fixture_run):
    root, payload = fixture_run
    assert payload["outcome"] == "success"
    fleet = _analysis_json(root)["fleet_interface"]
    assert fleet["topology"] == "shared_ros_master"
    assert [(r["robot_id"], r["namespace"]) for r in fleet["robots"]] == [("robot_1", "/robot_1")]
    robot = fleet["robots"][0]
    assert sorted(robot["frames"]) == ["base_link", "map", "odom"]
    endpoints = {(e["kind"], e["name"], e["message_type"]): e["qos"] for e in robot["endpoints"]}
    assert set(endpoints) == {
        ("action", "move_base", "MoveBaseAction"),
        ("service", "cpp_dispatch", None),
        ("service", "dispatch", "Dispatch"),
        ("topic", "cpp_status", "cpp_fleet_bot::RobotStatus"),
        ("topic", "debug", "std_msgs::String"),
        ("topic", "goal", "PoseStamped"),
        ("topic", "navigation_goal", None),
        ("topic", "status", "DeliveryStatus"),
    }
    literal = {
        key: {k: v for k, v in qos.items() if not v.startswith("<ast.")}
        for key, qos in endpoints.items()
        if key[0] == "topic"
    }
    assert literal[("topic", "cpp_status", "cpp_fleet_bot::RobotStatus")] == {"queue_size": "10"}
    assert literal[("topic", "debug", "std_msgs::String")] == {"queue_size": "5"}
    assert literal[("topic", "navigation_goal", None)] == {"queue_size": "3"}
    assert literal[("topic", "status", "DeliveryStatus")] == {"queue_size": "10", "latch": "true"}
    assert literal[("topic", "goal", "PoseStamped")]["queue_size"] == "3"


def test_fixture_text_maps_stay_in_the_inventory(fixture_run):
    root, _ = fixture_run
    items = _analysis_json(root)["inventory"]
    maps = {item["path"] for item in items if item["category"] == "map"}
    assert maps == {
        f"ros1_noetic/{package}/maps/clinic.{suffix}"
        for package in ("cpp_fleet_bot", "python_fleet_bot")
        for suffix in ("pgm", "yaml")
    }
    assert not any(item.get("category") == "unresolved" for item in items)
    assert _analysis_json(root)["unresolved"] == []


def test_fixture_analysis_json_stays_complete_and_lists_fleet_configuration(fixture_run):
    root, _ = fixture_run
    data = _analysis_json(root)
    assert {"diagnostics", "fleet_interface", "inventory", "migration_branch", "outcome", "schema_version", "unresolved"} <= set(data)
    assert data["schema_version"] == 1
    categories = {item["category"] for item in data["inventory"]}
    assert {"action", "declaration", "fleet_configuration", "launch", "launch_argument", "map", "mission",
            "parameter", "qos", "remap", "service", "source", "topic"} <= categories
    configs = {item["path"]: item["detected_format"] for item in data["fleet_interface"]["fleet_configuration"]}
    assert configs == {
        "ros1_noetic/cpp_fleet_bot/config/fleet.yaml": "yaml",
        "ros1_noetic/python_fleet_bot/config/fleet.yaml": "yaml",
    }
    markdown = (root / "migration" / "analysis.md").read_text(encoding="utf-8")
    assert "## Fleet configuration files" in markdown
    for path in configs:
        assert f"- `{path}`: yaml" in markdown
    assert (root / "migration" / "fleet" / "fleet-interface.yaml").is_file()


def test_single_item_inventory_row_stays_listed_in_analysis_md(fixture_run):
    root, _ = fixture_run
    markdown = (root / "migration" / "analysis.md").read_text(encoding="utf-8")
    rows = [line for line in markdown.splitlines() if "ros1_noetic/python_fleet_bot/package.xml" in line]
    assert len(rows) == 1
    assert "`source`" in rows[0]


# -- 3.8: branch validation and checkout ------------------------------------------------------

_BAD_BRANCHES = ["-f", "--force", "a b", "a..b", "@", "a~b", "a.lock", "a//b", "a\\b"]


@pytest.mark.parametrize("name", _BAD_BRANCHES)
def test_invalid_branch_names_are_rejected_by_mcp_cli_and_setup(tmp_path, name, capsys):
    root = _init_repo(tmp_path / "repo")
    before = (_branches(root), _git(root, "status", "--porcelain"))

    with pytest.raises(MCPError) as error:
        dispatch_tool("analyze", {"repository": str(root), "branch": name})
    assert error.value.data == {"code": "invalid_branch"}

    code = cli.main(["analyze", "--repository", str(root), f"--branch={name}", "--json"])
    assert code != 0
    assert "invalid_branch" in capsys.readouterr().out

    class NoGit:
        root = tmp_path

        def __getattr__(self, attribute):
            raise AssertionError(f"git.{attribute} must not be called")

    result = SetupService(NoGit(), NoGit()).prepare(SetupRequest(tmp_path, name))
    assert result.outcome == "failure"
    assert [item.code for item in result.diagnostics] == ["invalid_branch"]
    assert (_branches(root), _git(root, "status", "--porcelain")) == before


def test_checkout_of_a_valid_branch_works_and_option_like_names_are_refused(tmp_path):
    from doctor_ros.ports.git import GitOperationError, GitRepositoryAdapter

    root = _init_repo(tmp_path / "repo")
    adapter = GitRepositoryAdapter(root)
    adapter.create_branch("feature/ros2", adapter.head_commit())
    adapter.checkout("feature/ros2")
    assert adapter.active_branch() == "feature/ros2"
    adapter.checkout("main")
    assert adapter.active_branch() == "main"
    with pytest.raises((GitOperationError, InvalidBranchName)):
        adapter.checkout("-f")
    assert adapter.active_branch() == "main"


# -- 3.10: tool surfaces and mcp.json pin -----------------------------------------------------


def test_six_tools_exist_and_cli_has_matching_commands():
    assert [tool.name for tool in _TOOL_DEFINITIONS] == ["analyze", "migrate", "build", "verify", "fleet_config", "deploy"]
    assert cli.COMMANDS == ("analyze", "migrate", "build", "verify", "fleet-config", "deploy")


def test_shipped_mcp_json_pins_the_published_server():
    config = json.loads((ROOT / "mcp.json").read_text(encoding="utf-8"))
    server = config["mcpServers"]["doctor-ros"]
    assert server["command"] == "uvx"
    assert server["args"] == ["doctor-ros-mcp==1.2.1"]
    assert re.fullmatch(r"doctor-ros-mcp==1\.2\.1", server["args"][0])
