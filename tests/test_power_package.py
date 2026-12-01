"""Task 14.1: the Kiro Power package and the bounded verify self-repair contract."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from doctor_ros import __version__
from doctor_ros.domain.models import SetupState
from doctor_ros.domain.verification import MAX_REPAIR_ATTEMPTS
from doctor_ros.mcp_server import TOOL_NAMES, ServiceContainer, dispatch_tool
from doctor_ros.services.verify import VerifyService
from fakes.verify import FakeBagConverter, FakeBagReader, FakeGit, FakeMigratedRunner, RecordingRuntime
from fakes.workspace import LEVELS, observed_graph, passing_observation, samples, write_workspace

ROOT = Path(__file__).parents[1]
SCHEMAS = Path(__file__).parent / "fixtures" / "power"
SKILLS = ("migrate-fleet", "fill-fleet-profile", "roll-out-fleet", "open-dashboard")
HOOK = ROOT / "dev.kiro/hooks/verify-self-repair.json"
STEERING = ROOT / "dev.kiro/steering/doctor-ros-rules.md"
CLI_SENTENCE = "The CLI runs the mechanical steps and checks anywhere. The full migration needs Kiro."
TRIGGERS = {"PreToolUse", "PostToolUse", "SessionStart", "Stop", "UserPromptSubmit", "PreTaskExec", "PostTaskExec",
            "PostFileCreate", "PostFileSave", "PostFileDelete"}


# -- a small offline JSON Schema subset validator --------------------------------------

def _resolve(schema: dict, root: dict) -> dict:
    while "$ref" in schema:
        node: Any = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        schema = node
    return schema


def _errors(value: Any, schema: dict, root: dict, path: str = "$") -> list[str]:
    schema = _resolve(schema, root)
    errors: list[str] = []
    if "oneOf" in schema:
        matches = [option for option in schema["oneOf"] if not _errors(value, option, root, path)]
        return [] if len(matches) == 1 else [f"{path}: matches {len(matches)} oneOf options"]
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected {schema['const']!r}")
    kind = schema.get("type")
    types = {"object": dict, "string": str, "array": list}
    if kind and not isinstance(value, types[kind]):
        return errors + [f"{path}: expected {kind}"]
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 10**9):
            errors.append(f"{path}: length")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: pattern")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            errors += _errors(item, schema["items"], root, f"{path}[{index}]")
    if isinstance(value, dict):
        for key in schema.get("required", ()):
            if key not in value:
                errors.append(f"{path}: missing {key}")
        properties = schema.get("properties", {})
        for key, item in value.items():
            not_enum = schema.get("propertyNames", {}).get("not", {}).get("enum", ())
            if key in not_enum:
                errors.append(f"{path}: forbidden key {key}")
            if key in properties:
                errors += _errors(item, properties[key], root, f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unknown key {key}")
            elif isinstance(schema.get("additionalProperties"), dict):
                errors += _errors(item, schema["additionalProperties"], root, f"{path}.{key}")
    return errors


def _validate(document: Path, schema_name: str) -> list[str]:
    schema = json.loads((SCHEMAS / schema_name).read_text(encoding="utf-8"))
    return _errors(json.loads(document.read_text(encoding="utf-8")), schema, schema)


def _front_matter(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    header, body = text[4:].split("\n---\n", 1)
    return yaml.safe_load(header), body


# -- manifest and MCP configuration ------------------------------------------------------

def test_validator_rejects_bad_documents():
    schema = json.loads((SCHEMAS / "plugin.schema.json").read_text(encoding="utf-8"))
    assert _errors({"$schema": schema["properties"]["$schema"]["const"], "name": "Bad--Name"}, schema, schema)
    assert _errors({"$schema": schema["properties"]["$schema"]["const"], "name": "ok", "extra": 1}, schema, schema)


def test_plugin_json_conforms_to_agent_plugins_1_0_0():
    assert _validate(ROOT / "plugin.json", "plugin.schema.json") == []
    manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "doctor-ros" and manifest["version"] == __version__
    assert manifest["description"] and manifest["license"] == "Apache-2.0"
    assert 5 <= len(manifest["keywords"]) <= 7 and not {"test", "api", "data"} & set(manifest["keywords"])
    assert not (ROOT / "POWER.md").exists()


def test_mcp_json_runs_the_pinned_server_with_uvx():
    assert _validate(ROOT / "mcp.json", "mcp.schema.json") == []
    config = json.loads((ROOT / "mcp.json").read_text(encoding="utf-8"))
    server = config["mcpServers"]["doctor-ros"]
    assert server == {"type": "stdio", "command": "uvx", "args": [f"doctor-ros-mcp=={__version__}"]}
    assert " " not in server["command"]
    for field in ("env", "disabled", "autoApprove", "disabledTools"):
        assert field not in server


def test_mcp_json_declares_exactly_doctor_ros_and_context7():
    config = json.loads((ROOT / "mcp.json").read_text(encoding="utf-8"))
    assert set(config["mcpServers"]) == {"doctor-ros", "context7"}
    assert len(config["mcpServers"]) == 2


def test_readme_documents_snapshot_and_offline_guarantee():
    from doctor_ros.resources import load_jazzy_snapshot

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "\n## Jazzy dependency snapshot\n" in readme
    assert "`ros/rosdistro` jazzy release file and the noble rosdep keys" in readme
    date = load_jazzy_snapshot().snapshot_date
    assert f"The Snapshot Date is {date}." in readme
    assert "uv run python dev/generate_jazzy_snapshot.py" in readme
    assert 'a "jazzy dependencies" table' in readme
    assert "rename table" in readme and "TODO marker" in readme
    assert "lists all missing rosdep keys at once" in readme
    assert "`analyze`, `migrate` and `build` stay deterministic and offline" in readme
    assert "they never call Context7" in readme
    assert "\n## Context7 documentation lookups\n" in readme


def test_readme_has_context7_section_with_key_steps_and_rate_limit_pointer():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "\n## Context7 documentation lookups\n" in readme
    assert readme.index("\n## Dashboard\n") < readme.index("\n## Context7 documentation lookups\n")
    assert "If Context7 reports a rate limit, add your own API key as described below." in readme
    assert "To add an API key:" in readme
    assert '"Authorization": "Bearer <your key>"' in readme
    assert "The key is never stored in this repository." in readme


def test_context7_entry_is_keyless_streamable_http():
    config = json.loads((ROOT / "mcp.json").read_text(encoding="utf-8"))
    assert config["mcpServers"]["context7"] == {
        "type": "streamable-http",
        "url": "https://mcp.context7.com/mcp",
    }
    assert "headers" not in config["mcpServers"]["context7"]
    assert _validate(ROOT / "mcp.json", "mcp.schema.json") == []


# -- skills, steering and hook -----------------------------------------------------------------

def test_skills_have_valid_front_matter_and_document_all_tools():
    bodies = []
    for name in SKILLS:
        meta, body = _front_matter(ROOT / "skills" / name / "SKILL.md")
        assert meta["name"] == name
        description = meta["description"]
        assert len(description) <= 1024 and description.split()[0][0].isupper()
        assert description.split()[0] in {"Migrate", "Fill", "Plan", "Open"} and "Use when" in description
        bodies.append(body)
    text = "\n".join(bodies)
    for tool in TOOL_NAMES:
        assert f"`{tool}`" in text, tool
    assert CLI_SENTENCE in text and CLI_SENTENCE in (ROOT / "README.md").read_text(encoding="utf-8")
    assert sorted(path.name for path in (ROOT / "skills").iterdir()) == sorted(SKILLS)


def test_open_dashboard_skill_runs_the_pinned_dashboard_command():
    _, body = _front_matter(ROOT / "skills" / "open-dashboard" / "SKILL.md")
    assert f"uvx --from doctor-ros-mcp=={__version__} doctor-ros start" in body
    config = json.loads((ROOT / "mcp.json").read_text(encoding="utf-8"))
    server = config["mcpServers"]["doctor-ros"]
    assert f"doctor-ros-mcp=={__version__}" in server["args"]


def test_docs_name_the_patient_chart_and_keep_the_report():
    _, skill = _front_matter(ROOT / "skills" / "migrate-fleet" / "SKILL.md")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "`migration/patient-chart.html`" in skill
    assert "regenerated with every stage commit" in skill
    assert "`migration/report.html` is regenerated with each stage commit" in skill
    assert "`migration/patient-chart.html`" in readme
    assert "`migration/report.html` is unchanged" in readme


def test_every_skill_and_the_steering_file_have_the_talking_section():
    assert "\n## Talking to the user\n" in STEERING.read_text(encoding="utf-8")
    for name in SKILLS:
        _, body = _front_matter(ROOT / "skills" / name / "SKILL.md")
        assert "\n## Talking to the user\n" in body, name
        assert "doctor-ros-rules.md" in body, name


CONTEXT7_HEADING = "\n## Documentation lookups (Context7)\n"
LIBRARY_IDS = ("/ros2/ros2_documentation", "/ros-navigation/docs.nav2.org", "/gazebosim/docs",
               "/ros-controls/ros2_control")
CONTEXT7_FILES = {"steering": STEERING,
                  **{name: ROOT / "skills" / name / "SKILL.md"
                     for name in ("migrate-fleet", "fill-fleet-profile", "roll-out-fleet")}}
AGENT_ONLY = "Only the Agent uses Context7, never `analyze`, `migrate` or `build`, in the CLI or the MCP server."
NOT_ON_CONTEXT7 = "Docs for Open-RMF and `ros1_bridge` are not on Context7 (no library ID is listed)."


def _context7_section(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    assert CONTEXT7_HEADING in text, path
    section = text.split(CONTEXT7_HEADING, 1)[1]
    return section.split("\n## ", 1)[0]


@pytest.mark.parametrize("name", CONTEXT7_FILES)
def test_context7_section_has_ids_jazzy_and_the_unavailable_rules(name):
    section = _context7_section(CONTEXT7_FILES[name])
    for library_id in LIBRARY_IDS:
        assert f"`{library_id}`" in section, library_id
    assert "jazzy" in section
    assert "If there is no result or Context7 is unreachable, make no edit, leave the TODO marker, " \
           "and say so in one line naming the item." in section


@pytest.mark.parametrize("name", CONTEXT7_FILES)
def test_context7_section_follows_the_reporting_limits(name):
    section = _context7_section(CONTEXT7_FILES[name])
    assert "Report each result in one line, at most 5 bullets" in section
    assert "no raw tool JSON" in section
    bullets = [line for line in section.splitlines() if re.match(r"\s*[-*] ", line)]
    assert len(bullets) <= 5
    assert "```" not in section and not re.search(r'^\s*[{\[]', section, re.MULTILINE)


def test_open_dashboard_skill_has_no_context7_text():
    body = (ROOT / "skills" / "open-dashboard" / "SKILL.md").read_text(encoding="utf-8")
    assert "context7" not in body.lower()


def test_agent_only_sentence_is_in_migrate_fleet():
    assert AGENT_ONLY in _context7_section(CONTEXT7_FILES["migrate-fleet"])


@pytest.mark.parametrize("name", ("fill-fleet-profile", "roll-out-fleet"))
def test_open_rmf_and_ros1_bridge_are_marked_as_not_on_context7(name):
    assert NOT_ON_CONTEXT7 in _context7_section(CONTEXT7_FILES[name])


def test_no_library_id_exists_for_open_rmf_or_ros1_bridge():
    files = [STEERING, ROOT / "mcp.json", *[ROOT / "skills" / n / "SKILL.md" for n in SKILLS]]
    for path in files:
        text = path.read_text(encoding="utf-8")
        ids = re.findall(r"`?(/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)`?", _context7_ids_text(text))
        for library_id in ids:
            assert not re.search(r"rmf|bridge", library_id, re.IGNORECASE), (path, library_id)


def _context7_ids_text(text: str) -> str:
    """Only the library ID table cells, so that other paths in the files are not matched."""
    return "\n".join(line for line in text.splitlines() if re.match(r"\|\s*[^|]+\|\s*`/[^`]+`\s*\|", line))


def test_steering_rules_are_included_and_cover_the_key_rules():
    meta, body = _front_matter(STEERING)
    assert meta == {"inclusion": "always"}
    for phrase in ("migration/fleet/rmf/", "migration/deploy/", "migration/report.html",
                   "Switch exactly one robot", "Robot control stays on the robots"):
        assert phrase in body, phrase


def _hook() -> dict:
    data = json.loads(HOOK.read_text(encoding="utf-8"))
    assert data["version"] == "v1" and len(data["hooks"]) == 1
    return data["hooks"][0]


def test_hook_is_a_valid_post_tool_use_agent_hook():
    hook = _hook()
    assert hook["trigger"] in TRIGGERS and hook["trigger"] == "PostToolUse"
    assert hook["action"]["type"] == "agent" and hook["action"]["prompt"]
    assert set(hook) <= {"name", "description", "trigger", "matcher", "action", "timeout", "enabled"}


@pytest.mark.parametrize("tool_id", ("verify", "mcp_doctor_ros_verify", "mcp_power_doctor_ros_doctor_ros_verify",
                                     "mcp_power-doctor-ros-doctor-ros_verify"))
def test_hook_matcher_matches_verify_tool_ids(tool_id):
    assert re.search(_hook()["matcher"], tool_id)


@pytest.mark.parametrize("tool_id", [name for name in TOOL_NAMES if name != "verify"]
                         + ["mcp_power_doctor_ros_doctor_ros_fleet_config", "mcp_other_reverify", "verify_baseline"])
def test_hook_matcher_ignores_the_other_tools(tool_id):
    assert not re.search(_hook()["matcher"], tool_id)


def test_hook_prompt_names_the_repair_protocol_and_the_limit():
    prompt = _hook()["action"]["prompt"]
    for word in ("repair_allowed", "repair_cycle", "robots", "repair_attempts_exhausted", "migration/verification.json"):
        assert word in prompt, word
    assert re.findall(r"\b(\d+) repair attempts", prompt) == [str(MAX_REPAIR_ATTEMPTS)] * 2


def test_no_package_file_contains_an_absolute_path_or_a_secret():
    files = [ROOT / "plugin.json", ROOT / "mcp.json", HOOK, STEERING,
             *[ROOT / "skills" / name / "SKILL.md" for name in SKILLS]]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(^|[\s\"'(])(/home/|/Users/|[A-Za-z]:\\)", text), path
        assert not re.search(r"(?i)(api[_-]?key|secret|password|token)\s*[:=]", text), path


# -- property 11: the bounded self-repair contract --------------------------------------------

def _verify_repo(tmp_path: Path) -> Path:
    root = write_workspace(tmp_path / "repo", ("robot_1", "robot_2"))
    (root / ".git/doctor-ros").mkdir(parents=True, exist_ok=True)
    state = SetupState(1, "main", "ros2-jazzy", "baseline", True, True)
    (root / ".git/doctor-ros/state.yaml").write_text(state.to_yaml(), encoding="utf-8")
    return root


def test_property_11_a_driver_following_the_hook_runs_at_most_three_repairs_per_robot(tmp_path):
    """Feature: deploy-demo-report, Property 11"""

    root = _verify_repo(tmp_path)
    failing = lambda plan: passing_observation(plan, graph=observed_graph(drop_node=True))  # noqa: E731
    runner = FakeMigratedRunner(failing)
    service = VerifyService(
        FakeGit(root), runner=runner, converter=FakeBagConverter(),
        reader=FakeBagReader({"baseline.bag": samples(LEVELS), "output": samples(LEVELS)}),
        container_runtime=RecordingRuntime(),
    )
    container = ServiceContainer(None, None, None, verify=service)
    payload = dispatch_tool("verify", {"repository": str(root)}, container)
    repairs: dict[str, int] = {}
    for _ in range(10):  # the hook protocol: repair only robots with repair_allowed
        robots = payload["verification"]["robots"]
        todo = sorted(robot for robot, data in robots.items()
                      if data["overall"] in ("FAIL", "UNRESOLVED") and data["repair_allowed"])
        if not todo:
            break
        for robot in todo:
            repairs[robot] = repairs.get(robot, 0) + 1
        payload = dispatch_tool("verify", {"repository": str(root), "repair_cycle": True, "robots": todo}, container)
    assert repairs == {"robot_1": MAX_REPAIR_ATTEMPTS, "robot_2": MAX_REPAIR_ATTEMPTS}
    assert {data["attempt"] for data in payload["verification"]["robots"].values()} == {MAX_REPAIR_ATTEMPTS}

    calls = len(runner.plans)
    forced = dispatch_tool("verify", {"repository": str(root), "repair_cycle": True, "robots": ["robot_1"]}, container)
    assert len(runner.plans) == calls
    assert "repair_attempts_exhausted" in {item["code"] for item in forced["diagnostics"]}
