"""Analysis and Fleet Interface behavior for the ROS 1 fixture workspace."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from doctor_ros.domain.models import AnalysisRequest
from doctor_ros.ports.git import GitRepositoryAdapter
from doctor_ros.services.analysis import (
    AnalysisService,
    NamespaceAwareXmlParser,
    PythonAstParser,
    SafeYamlParser,
)


FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "ros1_noetic"


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(("git", *args), cwd=root, text=True, capture_output=True, check=True)
    return result.stdout.strip()


def _fixture_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "doctor@example.test")
    _git(root, "config", "user.name", "Doctor ROS")
    shutil.copytree(FIXTURE_ROOT, root / "ros1_noetic")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    _git(root, "branch", "-M", "main")
    return root


def test_parser_adapters_are_deterministic_and_safe():
    python = "import rospy\nvalue = rospy.get_param('~map_frame', 'map')\n"
    assert ast.dump(PythonAstParser().parse(python, path="node.py"), include_attributes=True) == ast.dump(PythonAstParser().parse(python, path="node.py"), include_attributes=True)
    launch = '<launch xmlns="urn:test"><group ns="/robot"><param name="x" value="1"/></group></launch>'
    assert NamespaceAwareXmlParser().parse(launch, path="robot.launch").find("group").tag == "group"
    assert SafeYamlParser().parse("robots:\n  - id: robot_1\n", path="fleet.yaml")["robots"][0]["id"] == "robot_1"


@pytest.mark.parametrize("package", ["python_fleet_bot", "cpp_fleet_bot"])
def test_analysis_inventory_contains_each_fixture_input(tmp_path: Path, package: str):
    root = _fixture_repo(tmp_path)
    result = AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))
    assert result.succeeded
    inventory_paths = {str(item["path"]) for item in result.inventory}
    expected = {
        f"ros1_noetic/{package}/{relative.relative_to(root / 'ros1_noetic' / package).as_posix()}"
        for relative in (root / "ros1_noetic" / package).rglob("*")
        if relative.is_file()
        and relative.suffix.lower() in {".py", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".msg", ".srv", ".action", ".launch", ".yaml", ".yml", ".xml", ".pgm"}
    }
    assert expected <= inventory_paths
    assert result.fleet_interface is not None
    assert result.fleet_interface.is_single_robot
    robot = result.fleet_interface.robots[0]
    assert robot.namespace == "/robot_1"
    assert {"map", "odom", "base_link"} <= set(robot.frames)
    assert any(endpoint.kind == "action" and endpoint.message_type for endpoint in robot.endpoints)
    assert any(endpoint.qos.get("queue_size") == "10" for endpoint in robot.endpoints)
    assert {record.detected_format for record in result.fleet_interface.fleet_configuration} == {"yaml"}


def test_analysis_writes_exact_artifacts_and_protects_source_branch(tmp_path: Path):
    root = _fixture_repo(tmp_path)
    adapter = GitRepositoryAdapter(root)
    source_head = adapter.head_commit("main")
    result = AnalysisService(adapter).analyze(AnalysisRequest(root))
    assert result.succeeded
    assert adapter.active_branch() == "ros2-jazzy"
    assert adapter.is_clean()
    assert _git(root, "log", "-1", "--pretty=%s") == "analyze: success"
    assert {path.relative_to(root).as_posix() for path in (root / "migration").rglob("*") if path.is_file()} == {
        "migration/analysis.md",
        "migration/analysis.json",
        "migration/fleet/fleet-interface.yaml",
        "migration/migration-state.yaml",
    }
    _git(root, "checkout", "-q", "main")
    assert adapter.head_commit() == source_head
    assert not (root / "migration" / "analysis.json").exists()
    assert (root / ".git" / "doctor-ros" / "state.yaml").exists()


def test_partial_analysis_preserves_successes_and_records_unresolved_input(tmp_path: Path):
    root = _fixture_repo(tmp_path)
    broken = root / "ros1_noetic" / "python_fleet_bot" / "config" / "broken_fleet.yaml"
    broken.write_text("fleet: [not: valid", encoding="utf-8")
    _git(root, "add", str(broken.relative_to(root)))
    _git(root, "commit", "-qm", "broken fixture")
    result = AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))
    assert result.outcome == "incomplete"
    assert result.fleet_interface is not None
    assert result.fleet_interface.robots
    records = [record for record in result.fleet_interface.fleet_configuration if record.path.endswith("broken_fleet.yaml")]
    assert len(records) == 1
    assert records[0].detected_format is None
    assert records[0].unresolved_reason
    assert any(item["source_location"]["path"].endswith("broken_fleet.yaml") for item in result.data["unresolved"])
    payload = json.loads((root / "migration" / "analysis.json").read_text(encoding="utf-8"))
    assert payload["outcome"] == "incomplete"
    assert GitRepositoryAdapter(root).is_clean()


# --- Bug condition exploration: defects B and F (spec 9-example-fleet-run-fixes, task 2) ---
# These tests are expected to FAIL on unfixed code.

import re  # noqa: E402


def _repo_with_files(tmp_path: Path, files: dict[str, str]) -> Path:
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


def _run_analysis(root: Path):
    return AnalysisService(GitRepositoryAdapter(root)).analyze(AnalysisRequest(root))


def _artifact_texts(root: Path) -> dict[str, str]:
    names = ("analysis.json", "analysis.md", "fleet/fleet-interface.yaml")
    return {name: (root / "migration" / name).read_text(encoding="utf-8") for name in names}


_B_SOURCE = (
    "import rospy\n"
    "from std_msgs.msg import String\n"
    "\n"
    "class Monitor:\n"
    "    def __init__(self, robot, depth):\n"
    "        topic = '/status/' + robot\n"
    "        rospy.Subscriber(topic, String, self.cb, (self.status, robot))\n"
    "        rospy.Subscriber('/literal', String, self.cb, (self.status, robot))\n"
    "        rospy.Publisher('/pub', String, queue_size=depth)\n"
    "        rospy.Publisher('/ok', String, latch=True, queue_size=10)\n"
)


def test_b_variable_topic_name_is_unresolved_and_creates_no_endpoint(tmp_path: Path):
    root = _repo_with_files(tmp_path, {"fleet_monitor.py": _B_SOURCE})
    result = _run_analysis(root)
    names = {endpoint.name for robot in result.fleet_interface.robots for endpoint in robot.endpoints}
    assert "topic" not in names, names
    assert {"/literal", "/pub", "/ok"} <= names
    assert any(
        item["code"] == "unresolved_field" and "topic name" in item["message"]
        for item in (d.to_dict() for d in result.diagnostics)
    ), [d.to_dict() for d in result.diagnostics]


def test_b_fourth_positional_subscriber_argument_is_not_qos(tmp_path: Path):
    root = _repo_with_files(tmp_path, {"fleet_monitor.py": _B_SOURCE})
    result = _run_analysis(root)
    endpoints = {e.name: e for robot in result.fleet_interface.robots for e in robot.endpoints}
    assert endpoints["/literal"].qos == {}, endpoints["/literal"].qos
    assert endpoints["/ok"].qos == {"latch": "true", "queue_size": "10"}
    assert endpoints["/pub"].qos.get("queue_size") == "unresolved"


def test_b_no_python_object_repr_in_any_artifact(tmp_path: Path):
    root = _repo_with_files(tmp_path, {"fleet_monitor.py": _B_SOURCE})
    _run_analysis(root)
    for name, text in _artifact_texts(root).items():
        assert "<ast." not in text, name
        assert " object at 0x" not in text, name


def _table_rows(markdown: str) -> list[str]:
    section = markdown.split("## Inventory", 1)[1].split("## Fleet Interface", 1)[0]
    return [line for line in section.splitlines() if line.startswith("|") and not line.startswith("| ---")][1:]


_F_LAUNCH = (
    "<launch>\n"
    '  <arg name="alpha" default="1"/>\n'
    '  <arg name="beta" default="2"/>\n'
    '  <param name="p_one" value="1"/>\n'
    '  <param name="p_two" value="2"/>\n'
    '  <param name="p_three" value="3"/>\n'
    '  <remap from="a" to="b"/>\n'
    '  <remap from="c" to="d"/>\n'
    "</launch>\n"
)


def test_f_inventory_rows_in_analysis_md_are_distinguishable(tmp_path: Path):
    root = _repo_with_files(tmp_path, {"launch/robot.launch": _F_LAUNCH})
    _run_analysis(root)
    markdown = (root / "migration" / "analysis.md").read_text(encoding="utf-8")
    rows = _table_rows(markdown)
    assert rows
    assert len(rows) == len(set(rows)), rows
    for name in ("p_one", "p_two", "p_three", "alpha", "beta"):
        assert name in markdown


def test_f_empty_fleet_configuration_section_says_none_found(tmp_path: Path):
    root = _repo_with_files(tmp_path, {"launch/robot.launch": _F_LAUNCH})
    _run_analysis(root)
    markdown = (root / "migration" / "analysis.md").read_text(encoding="utf-8")
    section = markdown.split("## Fleet configuration files", 1)[1].split("## Unresolved", 1)[0]
    assert "No fleet configuration files were found." in section


# --- 12-full-convert, task 2.2: topic templates and outcome accounting ---

import keyword  # noqa: E402
import types  # noqa: E402

from hypothesis import given, settings, strategies as st  # noqa: E402

from doctor_ros.services.analysis import _AnalysisState  # noqa: E402

_VARIABLE = st.from_regex(r"[a-z][a-z0-9_]{0,6}", fullmatch=True).filter(
    lambda name: not keyword.iskeyword(name) and name not in {"rospy", "String", "run", "items", "self"}
)
_SEGMENT = st.from_regex(r"/[a-z][a-z0-9_]{0,6}", fullmatch=True)


def _analyze_source(source: str) -> _AnalysisState:
    service = AnalysisService(types.SimpleNamespace(root=Path(".")))
    state = _AnalysisState([], [], [], [], set(), set(), {})
    service._analyze_python(state, "node.py", source)
    return state


def _topic_expression(style: str, segments: list[str], variables: list[str]) -> tuple[str, str]:
    """Return the Python expression and the template it should produce."""
    pieces = [segments[0]]
    for variable, segment in zip(variables, segments[1:]):
        pieces.append("\0" + variable + "\0")
        pieces.append(segment)
    template = "".join(p.replace("\0" + p.strip("\0") + "\0", "{" + p.strip("\0") + "}") if p.startswith("\0") else p for p in pieces)
    if style == "percent":
        body = "".join("%s" if p.startswith("\0") else p for p in pieces)
        args = ", ".join(variables)
        return f"'{body}' % ({args},)", template
    if style == "format":
        body = "".join("{}" if p.startswith("\0") else p for p in pieces)
        return f"'{body}'.format({', '.join(variables)})", template
    body = "".join("{" + p.strip("\0") + "}" if p.startswith("\0") else p for p in pieces)
    return f"f'{body}'", template


@st.composite
def _template_case(draw):
    variables = draw(st.lists(_VARIABLE, min_size=1, max_size=3, unique=True))
    segments = draw(st.lists(_SEGMENT, min_size=len(variables) + 1, max_size=len(variables) + 1))
    style = draw(st.sampled_from(["percent", "format", "fstring"]))
    scope = draw(st.sampled_from(["parameter", "loop"]))
    return style, segments, variables, scope


def _publisher_source(expression: str, variables: list[str], scope: str, times: int = 1) -> str:
    calls = "".join(f"        rospy.Publisher({expression}, String, queue_size=10)\n" for _ in range(times))
    if scope == "parameter":
        return f"import rospy\nfrom std_msgs.msg import String\n\ndef run({', '.join(variables)}):\n{calls}"
    loops = f"    for {', '.join(variables)}, in items:\n"
    return f"import rospy\nfrom std_msgs.msg import String\n\ndef run(items):\n{loops}{calls}"


@settings(max_examples=100, deadline=None)
@given(_template_case(), st.integers(min_value=1, max_value=3))
def test_property_4_topic_templates(case, repeats):
    # Feature: 12-full-convert, Property 4: Topic templates
    style, segments, variables, scope = case
    expression, template = _topic_expression(style, segments, variables)
    state = _analyze_source(_publisher_source(expression, variables, scope, repeats))
    assert state.unresolved == []
    assert list(state.templates) == [template]
    assert state.templates[template] == {"template": template, "variables": variables}
    assert template.count("{") == len(variables)


@settings(max_examples=100, deadline=None)
@given(_VARIABLE, _SEGMENT, st.sampled_from(["concat", "call", "outside", "attribute"]))
def test_property_4_other_expressions_are_unresolved(variable, segment, kind):
    # Feature: 12-full-convert, Property 4: Topic templates
    expression = {
        "concat": f"'{segment}/' + {variable}",
        "call": f"make_topic({variable})",
        "outside": f"'{segment}/%s' % other_{variable}",
        "attribute": f"'{segment}/{{}}'.format(self.{variable})",
    }[kind]
    state = _analyze_source(_publisher_source(expression, [variable], "parameter"))
    assert state.templates == {}
    assert len(state.unresolved) == 1


def test_topic_templates_are_reported_and_not_unresolved(tmp_path: Path):
    source = (
        "import rospy\nfrom std_msgs.msg import Pose\n\n"
        "def run(carts):\n    for cart in carts:\n"
        "        rospy.Subscriber('/%s/amcl_pose' % cart, Pose, cb)\n"
        "        rospy.Subscriber(f'/{cart}/amcl_pose', Pose, cb)\n"
        "        rospy.Subscriber(get_name(), Pose, cb)\n"
    )
    result = _run_analysis(_repo_with_files(tmp_path, {"nav.py": source}))
    payload = json.loads((tmp_path / "repo" / "migration" / "analysis.json").read_text(encoding="utf-8"))
    assert result.outcome == "incomplete"
    assert payload["unresolved_count"] == 1
    assert payload["topic_templates"] == [{"template": "/{cart}/amcl_pose", "variables": ["cart"]}]
    assert "/{cart}/amcl_pose" in (tmp_path / "repo" / "migration" / "analysis.md").read_text(encoding="utf-8")


def test_analysis_with_no_unresolved_names_is_success(tmp_path: Path):
    source = "import rospy\nfrom std_msgs.msg import String\nrospy.Publisher('/a', String, queue_size=10)\n"
    result = _run_analysis(_repo_with_files(tmp_path, {"a.py": source}))
    assert result.outcome == "success"
