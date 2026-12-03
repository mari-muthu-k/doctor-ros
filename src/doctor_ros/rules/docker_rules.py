"""Dockerfile and docker-compose conversion from ROS 1 Noetic to ROS 2 Jazzy.

Both converters edit the text of the file, so comments, blank lines and the layout of the
file survive. ``yaml`` is only used to parse a compose file (to find roscore services and to
validate the result). A file that does not parse is left unchanged and reported as a TODO that
names it.

Dockerfile:

* every ``FROM`` becomes ``JAZZY_BASE_IMAGE``, and ``osrf/ros:*desktop-full`` becomes
  ``JAZZY_DESKTOP_FULL_IMAGE`` (it has Gazebo Harmonic, ``ros_gz``, xacro and robot_state_publisher);
  stage references and ``scratch`` are kept
* ``rosrun``, ``rostopic``, ``rosservice`` and ``rospack find`` become ``ros2 run``, ``ros2 topic``,
  ``ros2 service`` and ``ros2 pkg prefix --share``; the Gazebo Classic spawn service check becomes a
  ``gz service -l | grep /create`` check
* ``ros-noetic-*`` apt packages go through ``RENAME_TABLE`` (the helper ``jazzy_dependencies``
  uses). Packages that exist on Jazzy under the same name follow the packaged Jazzy snapshot.
  Vendored packages and packages without a ROS 2 counterpart are dropped from the apt line with
  a comment. Other packages stay unchanged and become a TODO.
* ``catkin_make``, ``catkin_make_isolated`` and ``catkin build`` become ``colcon build
  --symlink-install`` with Jazzy sourced, ``/opt/ros/noetic`` becomes ``/opt/ros/jazzy`` and
  ``devel/setup.bash`` becomes ``install/setup.bash``
* the Vendored_Package sources are imported with ``vcs import src < fleet.repos`` before colcon
  runs (``fleet.repos`` is written at the fleet root by migrate)
* ``roslaunch`` becomes ``ros2 launch``, ``roscore`` and ``ROS_MASTER_URI`` / ``ROS_HOSTNAME`` go

Compose: roscore services, their ``depends_on`` entries, ``ROS_MASTER_URI`` (and the
``ROS_HOSTNAME`` that only served ROS 1) are removed, ``roslaunch`` becomes ``ros2 launch`` and
``ros:noetic*`` image tags become ``jazzy``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import yaml

from doctor_ros.data.vendored_sources import OVERLAY_SUFFIX, OVERLAYS_DIR, SOURCE_TABLE
from doctor_ros.domain.models import TodoMarker

from .engine import RuleSpec, StructuredRuleResult
from .jazzy_rename import RENAME_TABLE
from .metadata_rules import _ROS2_DEPENDENCIES, _ros2_dependency

DOCKER_RULE_ID = "docker.jazzy"
TODO_TEXT = "TODO(doctor-ros)"
JAZZY_BASE_IMAGE = "ros:jazzy"
JAZZY_SETUP_PATH = "/opt/ros/jazzy/setup.bash"
COLCON_BUILD = "colcon build --symlink-install"
REPOS_FILE = "fleet.repos"
# One ROS 1 apt package that becomes several Jazzy packages. package.xml maps ``navigation`` to the
# first one (``_ROS2_DEPENDENCIES``); the apt line also installs the bringup package.
APT_EXPANSIONS: dict[str, tuple[str, ...]] = {"navigation": ("navigation2", "nav2_bringup")}

_KEYWORDS = frozenset({
    "FROM", "RUN", "CMD", "LABEL", "MAINTAINER", "EXPOSE", "ENV", "ADD", "COPY", "ENTRYPOINT", "VOLUME",
    "USER", "WORKDIR", "ARG", "ONBUILD", "STOPSIGNAL", "HEALTHCHECK", "SHELL",
})
_NAME_BOUNDARY = r"(?<![\w\-./])"
_ROSLAUNCH = re.compile(_NAME_BOUNDARY + r"roslaunch(?![\w\-])")
# ROS 1 command words and their ROS 2 spelling (also as separate list items: ``["rosrun", ...]``).
ROS2_COMMANDS: dict[str, tuple[str, ...]] = {
    "roslaunch": ("ros2", "launch"),
    "rosrun": ("ros2", "run"),
    "rostopic": ("ros2", "topic"),
    "rosservice": ("ros2", "service"),
}
_ROS_TOOLS = re.compile(_NAME_BOUNDARY + r"(?P<tool>rosrun|rostopic|rosservice)(?![\w\-])")
_ROSPACK_FIND = re.compile(_NAME_BOUNDARY + r"rospack\s+find(?![\w\-])")
# ``rosservice list | grep -q /gazebo/spawn_urdf_model`` waits for Gazebo Classic. Harmonic has no ROS
# service for it: ``ros_gz_sim create`` calls the gz service ``/world/<name>/create``.
_SPAWN_SERVICE_CHECK = re.compile(
    _NAME_BOUNDARY + r"(?:rosservice|ros2\s+service)\s+list(?P<redirect>(?:\s+\d?>\S+)*)\s*\|\s*grep\s+(?P<flags>(?:-\w+\s+)*)"
    r"""(?P<q>["']?)/gazebo/spawn_urdf_model(?P=q)"""
)
JAZZY_DESKTOP_FULL_IMAGE = "osrf/ros:jazzy-desktop-full"
_DESKTOP_FULL = re.compile(r"osrf/ros:[\w.\-]*desktop-full[\w.\-]*", re.I)
_ROSCORE = _NAME_BOUNDARY + r"roscore(?![\w\-])"
_ROSCORE_WITH_OPERATOR = re.compile(_ROSCORE + r"[ \t]*(?:&&|;|&(?!&))[ \t]*")
_OPERATOR_WITH_ROSCORE = re.compile(r"[ \t]*(?:&&|;)[ \t]*" + _ROSCORE)
_BARE_ROSCORE = re.compile(r"\s*(?:exec\s+)?roscore\s*")
_CATKIN = re.compile(
    _NAME_BOUNDARY + r"(?:catkin_make_isolated|catkin_make|catkin\s+build)(?![\w\-])"
    r"(?:[ \t]+(?!&&|\|\||[;|&\\])[^\s;&|\\]+)*"
)
_APT_NOETIC = re.compile(_NAME_BOUNDARY + r"ros-noetic-(?P<name>[A-Za-z0-9][A-Za-z0-9+\-]*)")
_BANNED_ENV = re.compile(
    r"(?:[ \t]*\\\n)?[ \t]*(?<![\w])(?:ROS_MASTER_URI|ROS_HOSTNAME)(?![\w])"
    r"""(?:=(?:"[^"]*"|'[^']*'|[^\s\\]*))?"""
)
_GIT_CLONE = re.compile(r"\bgit\s+clone\b")


# --- shared text helpers --------------------------------------------------------------------

def _common(text: str) -> str:
    """Rewrites that hold in every instruction and compose line: paths, distro and launch commands."""
    text = text.replace("/opt/ros/noetic", "/opt/ros/jazzy")
    text = re.sub(r"/devel/setup\.(bash|sh|zsh)\b", r"/install/setup.\1", text)
    text = re.sub(r"""(--rosdistro(?:=|\s+)["']?)noetic\b""", r"\1jazzy", text)
    text = re.sub(r"""(\bROS_DISTRO(?:=|:\s*|\s+)["']?)noetic\b""", r"\1jazzy", text)
    text = _SPAWN_SERVICE_CHECK.sub(
        lambda match: f"gz service -l{match.group('redirect')} | grep {match.group('flags')}/create", text,
    )
    text = _ROSPACK_FIND.sub("ros2 pkg prefix --share", text)
    text = _ROS_TOOLS.sub(lambda match: " ".join(ROS2_COMMANDS[match.group("tool")]), text)
    return _ROSLAUNCH.sub("ros2 launch", text)


def _drop_roscore(text: str) -> str:
    """Remove ``roscore &``, ``roscore &&``, ``roscore;`` and ``&& roscore`` from a shell command."""
    text = _ROSCORE_WITH_OPERATOR.sub("", text)
    return _OPERATOR_WITH_ROSCORE.sub("", text)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _skippable(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def _parse_failure(source_path: str, source: str, cause: object) -> StructuredRuleResult:
    return StructuredRuleResult(
        DOCKER_RULE_ID, source_path, source_path, source, "todo",
        f"{source_path} cannot be parsed ({cause}); the file was left unchanged",
    )


def _unchanged(source_path: str, source: str, reason: str) -> StructuredRuleResult:
    return StructuredRuleResult(DOCKER_RULE_ID, source_path, source_path, source, "unchanged", reason)


def _jazzy_packages() -> frozenset[str]:
    try:
        from doctor_ros.resources import load_jazzy_snapshot

        return load_jazzy_snapshot().packages
    except Exception:
        return frozenset()


def apt_target(ros1_name: str, jazzy_packages: frozenset[str] | None = None) -> tuple[str, str]:
    """Classify the ROS 1 package behind ``ros-noetic-<name>``.

    Returns ``("map", ros2_name)``, ``("drop", reason)`` or ``("unmapped", "")``. The ROS 2 name
    comes from ``_ros2_dependency`` (``RENAME_TABLE`` first), the same helper
    ``jazzy_dependencies`` uses, so the apt names agree with package.xml.
    """
    if ros1_name in SOURCE_TABLE:
        return "drop", f"{ros1_name} is vendored and built from source through {REPOS_FILE}"
    if ros1_name in APT_EXPANSIONS:
        return "map", " ".join(APT_EXPANSIONS[ros1_name])
    if ros1_name in RENAME_TABLE or ros1_name in _ROS2_DEPENDENCIES or ros1_name == "actionlib":
        target = _ros2_dependency(ros1_name, True)
        if target is None:
            return "drop", f"{ros1_name} has no ROS 2 counterpart"
        return "map", target
    packages = jazzy_packages if jazzy_packages is not None else _jazzy_packages()
    if ros1_name in packages:
        return "map", ros1_name
    return "unmapped", ""


# --- Dockerfile -----------------------------------------------------------------------------

@dataclass
class _Item:
    lines: list[str]
    keyword: str = ""  # empty for blank and comment lines


@dataclass
class _State:
    want_vcs: bool
    has_build: bool
    jazzy_packages: frozenset[str]
    vendored_urls: tuple[str, ...]
    # Vendored_Packages with overlay files that migrate copied to OVERLAYS_DIR/<name>/.
    overlay_packages: tuple[str, ...] = ()
    stages: set[str] = field(default_factory=set)
    bash_shell: bool = False
    vcs_inserted: bool = False
    todos: list[str] = field(default_factory=list)
    changed: bool = False


def _split_dockerfile(source: str) -> list[_Item]:
    lines = source.split("\n")
    items: list[_Item] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if _skippable(line):
            items.append(_Item([line]))
            index += 1
            continue
        keyword = line.split(None, 1)[0].upper()
        if keyword not in _KEYWORDS:
            raise ValueError(f"line {index + 1}: unknown instruction {line.split(None, 1)[0]!r}")
        block = [line]
        continued = line.rstrip().endswith("\\")
        while continued and index + 1 < len(lines):
            index += 1
            block.append(lines[index])
            if _skippable(lines[index]):
                continue
            continued = lines[index].rstrip().endswith("\\")
        if keyword in {"RUN", "COPY", "ADD"}:
            heredoc = re.search(r"""<<-?\s*["']?(\w+)["']?""", "\n".join(row for row in block if not _skippable(row)))
            if heredoc:
                while index + 1 < len(lines):
                    index += 1
                    block.append(lines[index])
                    if lines[index].strip() == heredoc.group(1):
                        break
        items.append(_Item(block, keyword))
        index += 1
    if not any(item.keyword == "FROM" for item in items):
        raise ValueError("no FROM instruction")
    return items


def _comment(text: str) -> str:
    return f"# doctor-ros: {text}"


def _convert_from(item: _Item, state: _State) -> list[str]:
    text = "\n".join(item.lines)
    match = re.match(r"(?P<head>\s*FROM\s+(?:--\S+\s+)*)(?P<image>\S+)(?P<tail>.*)", text, re.S | re.I)
    if match is None:
        return item.lines
    alias = re.search(r"\bAS\s+(\S+)", match.group("tail"), re.I)
    image = match.group("image")
    keep = image.lower() == "scratch" or image.lower() in state.stages
    if alias:
        state.stages.add(alias.group(1).lower())
    # ros:jazzy has no Gazebo Harmonic, ros_gz, xacro or robot_state_publisher: keep a desktop-full base.
    target = JAZZY_DESKTOP_FULL_IMAGE if _DESKTOP_FULL.fullmatch(image) else JAZZY_BASE_IMAGE
    if keep or image == target or (target == JAZZY_DESKTOP_FULL_IMAGE and "jazzy" in image.lower()):
        return item.lines
    state.changed = True
    return (match.group("head") + target + match.group("tail")).split("\n")


def _convert_apt(lines: list[str], state: _State) -> tuple[list[str], list[str]]:
    """Rename or drop ros-noetic-* tokens line by line; returns the lines and the comment lines to put above."""
    notes: list[str] = []
    result: list[str] = []
    dropped = False
    for line in lines:
        if line.strip().startswith("#"):
            result.append(line)
            continue
        edits: list[tuple[int, int, str]] = []
        for match in _APT_NOETIC.finditer(line):
            name = match.group("name")
            kind, value = apt_target(name.replace("-", "_"), state.jazzy_packages)
            if kind == "map":
                names = " ".join("ros-jazzy-" + part.replace("_", "-") for part in value.split())
                edits.append((match.start(), match.end(), names))
            elif kind == "drop":
                start = match.start()
                while start > 0 and line[start - 1] in " \t":
                    start -= 1
                edits.append((start, match.end(), ""))
                notes.append(_comment(f"dropped ros-noetic-{name} from the apt line ({value})"))
            else:
                reason = f"ros-noetic-{name} has no entry in the rename table and was left unchanged"
                if reason not in state.todos:
                    state.todos.append(reason)
                notes.append(f"# {TODO_TEXT}: {reason}")
        for start, end, replacement in reversed(edits):
            line = line[:start] + replacement + line[end:]
        if any(not replacement for _, _, replacement in edits):
            dropped = True
            if line.strip() in {"", "\\"}:
                continue
        result.append(line)
    if dropped:
        for position in range(len(result) - 1, -1, -1):
            if result[position].strip().startswith("#"):
                continue
            if result[position].rstrip().endswith("\\"):
                result[position] = result[position].rstrip()[:-1].rstrip()
            break
    return result, list(dict.fromkeys(notes))


def _vcs_block(overlay_packages: tuple[str, ...] = ()) -> list[str]:
    lines = [
        _comment(f"fetch the vendored packages listed in {REPOS_FILE} so that colcon builds them"),
        f"COPY {REPOS_FILE} {REPOS_FILE}",
        "RUN apt-get update \\",
        "    && apt-get install -y --no-install-recommends git python3-vcstool \\",
        "    && rm -rf /var/lib/apt/lists/* \\",
        f"    && vcs import src < {REPOS_FILE}",
    ]
    if overlay_packages:
        # The pinned upstream sources do not build on Jazzy as they are (Gazebo Classic, pip at
        # configure time); the same overlay that doctor-ros build applies is laid over them here.
        lines.append(_comment(f"lay the doctor-ros overlay over the vendored packages (same files as doctor-ros build)"))
        lines.append(f"COPY {OVERLAYS_DIR}/ {OVERLAYS_DIR}/")
        # Overlay files carry OVERLAY_SUFFIX in the fleet; each is copied over the checkout without it.
        copies = [
            f"for f in $(cd {OVERLAYS_DIR}/{name} && find . -type f -name '*{OVERLAY_SUFFIX}'); do "
            f't="src/{name}/${{f%{OVERLAY_SUFFIX}}}"; mkdir -p "$(dirname "$t")" && cp "{OVERLAYS_DIR}/{name}/$f" "$t" || exit 1; done'
            for name in overlay_packages
        ]
        lines.append("RUN " + " \\\n    && ".join(copies))
    return lines


def _convert_run(item: _Item, state: _State) -> list[str]:
    text = "\n".join(item.lines)
    if (
        state.want_vcs and state.has_build and _GIT_CLONE.search(text)
        and any(url in text for url in state.vendored_urls)
    ):
        return [_comment(f"removed the git clone of a vendored package, {REPOS_FILE} provides it (vcs import)")]
    lines, notes = _convert_apt(item.lines, state)
    text = _drop_roscore(_common("\n".join(lines)))
    sourced_shell = "source" if state.bash_shell else "."

    def build(match: re.Match[str]) -> str:
        prefix = "" if JAZZY_SETUP_PATH in match.string[: match.start()] else f"{sourced_shell} {JAZZY_SETUP_PATH} && "
        return prefix + COLCON_BUILD

    converted = _CATKIN.sub(build, text)
    result = notes + converted.split("\n")
    if converted != text and state.want_vcs and not state.vcs_inserted:
        state.vcs_inserted = True
        result = notes + _vcs_block(state.overlay_packages) + converted.split("\n")
    return result


def _convert_command(item: _Item) -> list[str] | None:
    """CMD and ENTRYPOINT. ``None`` means the instruction only started roscore and is dropped."""
    text = "\n".join(item.lines)
    keyword = item.keyword
    rest = re.sub(rf"^\s*{keyword}\s*", "", text, count=1, flags=re.I)
    if rest.startswith("["):
        try:
            values = json.loads(re.sub(r"\\\s*\n\s*", " ", rest))
        except ValueError:
            values = None
        if isinstance(values, list) and all(isinstance(value, str) for value in values):
            if values and PurePosixPath(values[0]).name in {"roscore", "rosmaster"}:
                return None
            new: list[str] = []
            for value in values:
                if value in ROS2_COMMANDS:
                    new.extend(ROS2_COMMANDS[value])
                    continue
                cleaned = _drop_roscore(_common(value))
                if _BARE_ROSCORE.fullmatch(value) or (cleaned != value and not cleaned.strip()):
                    return None
                new.append(cleaned)
            if new == values:
                return item.lines
            return [f"{keyword} {json.dumps(new)}"]
    if _BARE_ROSCORE.fullmatch(rest):
        return None
    converted = _drop_roscore(_common(text))
    if re.search(r"""-c\s+(["'])\s*\1\s*$""", converted):
        return None
    return converted.split("\n")


def _convert_env(item: _Item) -> list[str] | None:
    """ENV and ARG: remove ROS_MASTER_URI and ROS_HOSTNAME. ``None`` drops an instruction that held only those."""
    text = "\n".join(item.lines)
    keyword_match = re.match(r"\s*\w+", text)
    assert keyword_match is not None
    head, payload = text[: keyword_match.end()], text[keyword_match.end():]
    if item.keyword == "ENV" and re.match(r"\s+(?:ROS_MASTER_URI|ROS_HOSTNAME)\s+\S", payload):
        return None
    cleaned = _BANNED_ENV.sub("", payload)
    if cleaned != payload:
        cleaned = re.sub(r"[ \t]*\\\s*$", "", cleaned)
        if not re.search(r"\w", cleaned):
            return None
    return _common(head + cleaned).split("\n")


def convert_dockerfile(
    source_path: str, source: str, package_name: str | None = None, context: object | None = None,
) -> StructuredRuleResult:
    """Convert one Dockerfile; an unparsable one is left unchanged with a parse error TODO."""
    newline = "\r\n" if "\r\n" in source else "\n"
    normalized = source.replace("\r\n", "\n")
    try:
        if "\x00" in normalized:
            raise ValueError("the file contains a null byte")
        items = _split_dockerfile(normalized)
    except ValueError as exc:
        return _parse_failure(source_path, source, exc)

    vendored = getattr(context, "vendored_packages", None)
    state = _State(
        want_vcs=context is None or bool(vendored),
        has_build=bool(_CATKIN.search(normalized)),
        jazzy_packages=_jazzy_packages(),
        vendored_urls=tuple(package.git_url.removesuffix(".git") for package in SOURCE_TABLE.values()),
        overlay_packages=tuple(
            name for name in sorted(SOURCE_TABLE)
            if SOURCE_TABLE[name].overlay_files and (context is None or name in (vendored or ()))
        ),
    )
    state.bash_shell = bool(re.search(r"^\s*SHELL\s*\[\s*[\"'](?:/bin/)?bash\b", normalized, re.M | re.I))
    if "vcs import" in normalized:
        state.vcs_inserted = True
    output: list[str] = []
    for item in items:
        if not item.keyword:
            output.extend(item.lines)
            continue
        if item.keyword == "FROM":
            new = _convert_from(item, state)
        elif item.keyword == "RUN":
            new = _convert_run(item, state)
        elif item.keyword in {"CMD", "ENTRYPOINT"}:
            converted = _convert_command(item)
            new = [_comment(f"removed roscore from {item.keyword}, ROS 2 has no master")] if converted is None else converted
        elif item.keyword in {"ENV", "ARG"}:
            converted = _convert_env(item)
            new = [_comment(f"removed ROS_MASTER_URI and ROS_HOSTNAME from {item.keyword}, ROS 2 has no master")] if converted is None else converted
        elif item.keyword in {"COPY", "ADD"}:
            new = item.lines
        else:
            new = _common("\n".join(item.lines)).split("\n")
        # Notes put above an instruction are not repeated when the same comment is already above it.
        above: set[str] = set()
        for previous in reversed(output):
            if not previous.strip().startswith("#"):
                break
            above.add(previous)
        lead = 0
        while lead < len(new) and new[lead].startswith("# ") and new[lead] in above:
            lead += 1
        output.extend(new[lead:])

    result = "\n".join(output)
    markers = tuple(TodoMarker(DOCKER_RULE_ID, source_path, reason) for reason in state.todos)
    if result == normalized:
        if markers:
            return StructuredRuleResult(
                DOCKER_RULE_ID, source_path, source_path, source, "todo", "; ".join(state.todos),
            )
        return _unchanged(source_path, source, "no ROS 1 content found in this Dockerfile")
    return StructuredRuleResult(
        DOCKER_RULE_ID, source_path, source_path, result.replace("\n", newline) if newline != "\n" else result,
        "changed", extra_todos=markers,
    )


# --- docker-compose -------------------------------------------------------------------------

def _command_text(value: object) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(part) for part in value)
    return value if isinstance(value, str) else ""


def _is_roscore_service(name: str, service: object) -> bool:
    if not isinstance(service, dict):
        return False
    if name.lower() == "roscore":
        return True
    for key in ("command", "entrypoint"):
        text = _command_text(service.get(key)).strip()
        if not text:
            continue
        text = re.sub(r"^(?:/bin/)?(?:ba|z)?sh\s+-l?c\s+", "", text).strip().strip("\"'")
        statements = [part.strip() for part in re.split(r"&&|\|\||;|&|\n", text)]
        statements = [part for part in statements if part and not re.match(r"(?:source|export|sleep|set)\b|\.\s", part)]
        if statements and all(re.match(r"(?:exec\s+)?(?:/\S*/)?(?:roscore|rosmaster)\b", part) for part in statements):
            return True
    return False


def _block_end(lines: list[str | None], start: int, base: int) -> int:
    """Index of the last line of the block under ``start`` (lines indented deeper than ``base``)."""
    end = start
    for position in range(start + 1, len(lines)):
        line = lines[position]
        if line is None or _skippable(line):
            continue
        if _indent(line) <= base:
            break
        end = position
    return end


def _delete(lines: list[str | None], first: int, last: int) -> None:
    for position in range(first, last + 1):
        lines[position] = None


def _live_children(lines: list[str | None], start: int, end: int) -> bool:
    return any(line is not None and not _skippable(line) for line in lines[start + 1:end + 1])


def _entry_name(line: str) -> str | None:
    match = re.match(r"""\s*-\s*["']?([A-Za-z_][\w.\-]*)""", line) or re.match(
        r"""\s*["']?([A-Za-z_][\w.\-]*)["']?\s*:""", line
    )
    return match.group(1) if match else None


def _prune_block(lines: list[str | None], key_index: int, drop: "callable") -> bool:
    """Remove the entries of a block-style ``key:`` for which ``drop(name)`` holds; drop the key when it empties."""
    base = _indent(lines[key_index] or "")
    end = _block_end(lines, key_index, base)
    child_indent = None
    for position in range(key_index + 1, end + 1):
        line = lines[position]
        if line is not None and not _skippable(line):
            child_indent = _indent(line)
            break
    if child_indent is None:
        return False
    changed = False
    position = key_index + 1
    while position <= end:
        line = lines[position]
        if line is None or _skippable(line) or _indent(line) != child_indent:
            position += 1
            continue
        name = _entry_name(line)
        stop = position
        while stop + 1 <= end and (lines[stop + 1] is None or _skippable(lines[stop + 1]) or _indent(lines[stop + 1]) > child_indent):
            stop += 1
        while stop > position and (lines[stop] is None or not lines[stop].strip()):
            stop -= 1
        if name is not None and drop(name):
            _delete(lines, position, stop)
            changed = True
        position = stop + 1
    if changed and not _live_children(lines, key_index, end):
        _delete(lines, key_index, end)
    return changed


def _prune_flow(lines: list[str | None], key_index: int, drop: "callable") -> bool:
    line = lines[key_index] or ""
    match = re.match(r"(?P<head>\s*[\w\-]+\s*:\s*)(?P<value>[\[{].*[\]}])(?P<tail>\s*(?:#.*)?)$", line)
    if match is None:
        return False
    try:
        value = yaml.safe_load(match.group("value"))
    except yaml.YAMLError:
        return False
    if isinstance(value, list):
        kept = [item for item in value if not (isinstance(item, str) and drop(re.split(r"[=:]", item, maxsplit=1)[0].strip()))]
    elif isinstance(value, dict):
        kept = {key: item for key, item in value.items() if not drop(str(key))}
    else:
        return False
    if len(kept) == len(value):
        return False
    lines[key_index] = None if not kept else f"{match.group('head')}{json.dumps(kept)}{match.group('tail')}"
    return True


def _prune_key(lines: list[str | None], key: str, drop: "callable") -> None:
    pattern = re.compile(rf"\s*{key}\s*:(?P<value>.*)$")
    for index in range(len(lines)):
        line = lines[index]
        if line is None or _skippable(line):
            continue
        match = pattern.match(line)
        if match is None:
            continue
        value = match.group("value").strip()
        if value.startswith(("[", "{")):
            _prune_flow(lines, index, drop)
        elif not value or value.startswith(("&", "#")):
            _prune_block(lines, index, drop)


def _remove_services(lines: list[str | None], names: set[str]) -> bool:
    """Delete the service blocks (and the banner comments above them); False when the layout is not editable."""
    start = next((i for i, line in enumerate(lines) if line is not None and re.match(r"services\s*:\s*(?:#.*)?$", line)), None)
    if start is None:
        return False
    end = _block_end(lines, start, 0)
    child_indent = next((_indent(lines[i]) for i in range(start + 1, end + 1) if lines[i] is not None and not _skippable(lines[i])), None)
    if child_indent is None:
        return False
    for name in names:
        key = re.compile(rf"""\s{{{child_indent}}}(["']?){re.escape(name)}\1\s*:""")
        index = next((i for i in range(start + 1, end + 1)
                      if lines[i] is not None and _indent(lines[i]) == child_indent and key.match(lines[i])), None)
        if index is None:
            return False
        last = _block_end(lines, index, child_indent)
        first = index
        while first - 1 > start and lines[first - 1] is not None and lines[first - 1].strip().startswith("#") \
                and _indent(lines[first - 1]) == child_indent:
            first -= 1
        _delete(lines, first, last)
    return True


def convert_compose(
    source_path: str, source: str, package_name: str | None = None, context: object | None = None,
) -> StructuredRuleResult:
    """Convert one docker-compose file; an unparsable one is left unchanged with a parse error TODO."""
    newline = "\r\n" if "\r\n" in source else "\n"
    normalized = source.replace("\r\n", "\n")
    try:
        data = yaml.safe_load(normalized)
    except yaml.YAMLError as exc:
        return _parse_failure(source_path, source, str(exc).replace("\n", " "))
    if not isinstance(data, dict):
        return _parse_failure(source_path, source, "the top level is not a mapping")
    services = data.get("services")
    if not isinstance(services, dict):
        return _unchanged(source_path, source, "the compose file has no services")

    lines: list[str | None] = normalized.split("\n")
    removed = {name for name, service in services.items() if _is_roscore_service(str(name), service)}
    if removed and not _remove_services(lines, {str(name) for name in removed}):
        return _parse_failure(source_path, source, "the services block layout cannot be edited line by line")
    removed_names = {str(name) for name in removed}
    _prune_key(lines, "depends_on", lambda name: name in removed_names)
    _prune_key(lines, "links", lambda name: name.split(":")[0] in removed_names)
    has_master = "ROS_MASTER_URI" in normalized
    banned = {"ROS_MASTER_URI"} | ({"ROS_HOSTNAME"} if has_master else set())
    _prune_key(lines, "environment", lambda name: name in banned)

    output: list[str] = []
    for line in (item for item in lines if item is not None):
        if _skippable(line):
            output.append(line)
            continue
        exact = re.match(
            r"""(?P<head>\s*-\s*)(?P<q>["']?)(?P<tool>roslaunch|rosrun|rostopic|rosservice)(?P=q)(?P<tail>\s*(?:#.*)?)$""", line,
        )
        if exact:
            q = exact.group("q")
            first, second = ROS2_COMMANDS[exact.group("tool")]
            output.append(f"{exact.group('head')}{q}{first}{q}")
            output.append(f"{exact.group('head')}{q}{second}{q}{exact.group('tail')}")
            continue
        line = re.sub(
            r"""([\[,]\s*)(["'])(roslaunch|rosrun|rostopic|rosservice)\2""",
            lambda m: f"{m.group(1)}{m.group(2)}{ROS2_COMMANDS[m.group(3)][0]}{m.group(2)}, "
                      f"{m.group(2)}{ROS2_COMMANDS[m.group(3)][1]}{m.group(2)}",
            line,
        )
        line = _drop_roscore(_common(line))
        line = re.sub(r"""(\bimage\s*:\s*["']?[^\s"'#]*:)noetic(?![\w.])""", r"\1jazzy", line)
        output.append(line)
    result = "\n".join(output)
    if result == normalized:
        return _unchanged(source_path, source, "no ROS 1 content found in this compose file")
    try:
        if not isinstance(yaml.safe_load(result), dict):
            raise ValueError("the result is not a mapping")
    except (yaml.YAMLError, ValueError) as exc:
        return _parse_failure(source_path, source, f"the converted file would not parse: {str(exc)[:200]}".replace("\n", " "))
    return StructuredRuleResult(
        DOCKER_RULE_ID, source_path, source_path, result.replace("\n", newline) if newline != "\n" else result, "changed",
    )


# --- entry point ----------------------------------------------------------------------------

def is_dockerfile(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    return name == "dockerfile" or name.startswith("dockerfile.") or name.endswith(".dockerfile")


def is_compose_file(path: str) -> bool:
    path_ = PurePosixPath(path)
    name = path_.name.lower()
    if path_.suffix.lower() not in {".yaml", ".yml"}:
        return False
    return name.startswith("docker-compose") or name in {"compose.yaml", "compose.yml"}


def convert_docker(
    source_path: str, source: str, package_name: str | None = None, context: object | None = None,
) -> StructuredRuleResult:
    if is_compose_file(source_path):
        return convert_compose(source_path, source, package_name, context)
    return convert_dockerfile(source_path, source, package_name, context)


def _matches(path: str) -> bool:
    return is_dockerfile(path) or is_compose_file(path)


@dataclass(frozen=True)
class DockerJazzyRule:
    spec = RuleSpec(
        DOCKER_RULE_ID,
        "dockerfile-text",
        "Convert Dockerfiles and docker-compose files from ROS 1 Noetic to ROS 2 Jazzy",
        True,
        _matches,
        lambda path, source, package_name=None: convert_docker(path, source, package_name),
    )


__all__ = [
    "DOCKER_RULE_ID", "JAZZY_BASE_IMAGE", "JAZZY_DESKTOP_FULL_IMAGE", "ROS2_COMMANDS", "DockerJazzyRule", "apt_target", "convert_compose", "convert_docker",
    "convert_dockerfile", "is_compose_file", "is_dockerfile",
]
