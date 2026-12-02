"""Structured metadata and interface migration rules.

These rules intentionally operate only on constructs with an unambiguous ROS 2
representation.  They return proposals and never write to the repository.
"""

from __future__ import annotations

import ast
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Callable

from doctor_ros.domain.models import MigrationChange, TodoMarker

from .engine import RuleSpec, StructuredRuleResult
from .jazzy_rename import RENAME_TABLE, RenameEntry


_PACKAGE_ID = "metadata.package_format_3"
_CMAKE_ID = "metadata.ament_cmake"
_PYTHON_ID = "metadata.ament_python"
_INTERFACE_ID = "interfaces.rosidl"
_BUILD_PACKAGE_DEPENDENCY_ID = "build.dependency.package_xml"
_BUILD_CMAKE_DEPENDENCY_ID = "build.dependency.cmake"
_RENAME_PACKAGE_XML_ID = "metadata.dependency_rename.package_xml"
_RENAME_CMAKE_ID = "metadata.dependency_rename.cmake_find_package"


def _result(rule_id: str, path: str, content: str, converted: str, reason: str | None = None, *, output_path: str | None = None, package_name: str | None = None, extra_changes: tuple[MigrationChange, ...] = (), extra_todos: tuple[TodoMarker, ...] = ()) -> StructuredRuleResult:
    if reason:
        return StructuredRuleResult(rule_id, path, output_path or path, content, "todo", reason)
    target = output_path or path
    if converted == content and target == path:
        return StructuredRuleResult(rule_id, path, target, content, "unchanged", "input already uses the ROS 2 representation")
    return StructuredRuleResult(rule_id, path, target, converted, "changed", extra_changes=extra_changes, extra_todos=extra_todos)


def _rename_changes(rule_id: str, path: str, names: list[str]) -> tuple[MigrationChange, ...]:
    """One change per replaced occurrence of a Rename_Table name."""
    return tuple(MigrationChange(rule_id, path, path, "changed") for name in names if name in RENAME_TABLE)



def _rename_todo_text(entry: RenameEntry) -> str:
    # One sentence, no period before the URL; the URL ends the text.
    if entry.ros1_name == "gazebo_plugins":
        return (
            f"{entry.ros2_target} replaces gazebo_plugins; port libgazebo_ros_*.so plugins in URDF/SDF "
            f"to gz-sim system plugins manually, see {entry.doc_url}"
        )
    return f"{entry.ros2_target} replaces {entry.ros1_name}; port its config manually, see {entry.doc_url}"


def _dependency_todos(rename_rule_id: str, path: str, names: list[str]) -> tuple[TodoMarker, ...]:
    """One TODO per distinct (rule id, path, ROS 1 name) for Config_Renames.

    TODOs are only reported here, where the file is converted. A file that
    already is format 3 / ament_cmake returns early and gets no TODO, like it
    gets no renames.
    """
    markers: list[TodoMarker] = []
    seen: set[tuple[str, str, str]] = set()
    for name in names:
        entry = RENAME_TABLE.get(name)
        if entry is not None and entry.config_rename:
            key = (rename_rule_id, path, name)
            if key in seen or not entry.ros2_target or not entry.doc_url:
                continue
            seen.add(key)
            markers.append(TodoMarker(
                rename_rule_id, path, _rename_todo_text(entry),
                ros1_name=name, ros2_target=entry.ros2_target, doc_url=entry.doc_url,
            ))
    return tuple(markers)


def _xml_text(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode", short_empty_elements=True) + "\n"


# ROS 1 package -> ROS 2 package.  ``None`` means the package has no ROS 2
# counterpart because its role moved elsewhere (catkin, message generation,
# the parameter server).  ``actionlib`` depends on the client language.
_ROS2_DEPENDENCIES: dict[str, str | None] = {
    "catkin": None,
    "message_generation": None,
    "message_runtime": None,
    "rosparam": None,
    "roscpp": "rclcpp",
    "rospy": "rclpy",
    "tf": "tf2_ros",
    "roslaunch": "ros2launch",
    "actionlib_msgs": "action_msgs",
    "move_base_msgs": "nav2_msgs",
    "navigation": "navigation2",
}
_DEPENDENCY_TAGS = frozenset({"build_depend", "build_export_depend", "exec_depend", "depend", "test_depend"})
_PACKAGE_HEAD_TAGS = ("name", "version", "description", "maintainer", "license", "url", "author")


def _ros2_dependency(name: str, uses_cpp: bool) -> str | None:
    if name == "actionlib":
        # rclpy ships action clients; rclcpp needs rclcpp_action.
        return "rclcpp_action" if uses_cpp else None
    if name in RENAME_TABLE:
        return RENAME_TABLE[name].ros2_target
    return _ROS2_DEPENDENCIES.get(name, name)


def _package_transform(source_path: str, source: str, package_name: str | None = None) -> StructuredRuleResult:
    try:
        root = ET.fromstring(source)
    except ET.ParseError as exc:
        return _result(_PACKAGE_ID, source_path, source, source, f"package.xml parser failure: {exc}")
    if root.tag.rsplit("}", 1)[-1] != "package":
        return _result(_PACKAGE_ID, source_path, source, source, "package metadata root is not <package>")
    known = {*_PACKAGE_HEAD_TAGS, "buildtool_depend", *_DEPENDENCY_TAGS, "member_of_group", "export"}
    unknown = [child.tag.rsplit("}", 1)[-1] for child in root if child.tag.rsplit("}", 1)[-1] not in known]
    if unknown:
        return _result(_PACKAGE_ID, source_path, source, source, f"unsupported package.xml elements: {', '.join(sorted(set(unknown)))}")
    old_format = root.attrib.get("format")
    has_ros1_buildtool = any(child.tag.rsplit("}", 1)[-1] == "buildtool_depend" and (child.text or "").strip() == "catkin" for child in root)
    if old_format == "3" and not has_ros1_buildtool:
        return _result(_PACKAGE_ID, source_path, source, source)

    children = list(root)
    exports = [child for child in children if child.tag.rsplit("}", 1)[-1] == "export"]
    if any(item.tag.rsplit("}", 1)[-1] == "build_type" for export in exports for item in export):
        return _result(_PACKAGE_ID, source_path, source, source, "package.xml already declares an export build_type; choose the ROS 2 build type manually")
    tagged_dependencies = [
        (child.tag.rsplit("}", 1)[-1], (child.text or "").strip())
        for child in children
        if child.tag.rsplit("}", 1)[-1] in _DEPENDENCY_TAGS and (child.text or "").strip()
    ]
    ros1_dependencies = [name for _, name in tagged_dependencies]
    test_dependencies = {name for tag, name in tagged_dependencies if tag == "test_depend"}
    uses_cpp = "roscpp" in ros1_dependencies
    generates_interfaces = "message_generation" in ros1_dependencies or "message_runtime" in ros1_dependencies
    # Each dependency keeps its ROS 1 tag kind (exec_depend stays exec_depend).
    dependencies: list[tuple[str, str]] = []
    for tag, name in tagged_dependencies:
        if tag == "test_depend" or name in test_dependencies:
            continue
        mapped = _ros2_dependency(name, uses_cpp)
        if mapped is not None and (tag, mapped) not in dependencies:
            dependencies.append((tag, mapped))
    # <depend> already covers build, build_export and exec; drop narrower duplicates.
    full = {name for tag, name in dependencies if tag == "depend"}
    dependencies = [(tag, name) for tag, name in dependencies if tag == "depend" or name not in full]

    def element(tag: str, text: str | None = None) -> ET.Element:
        node = ET.Element(tag)
        node.text = text
        return node

    rebuilt: list[ET.Element] = [child for child in children if child.tag.rsplit("}", 1)[-1] in _PACKAGE_HEAD_TAGS]
    rebuilt.append(element("buildtool_depend", "ament_cmake"))
    if generates_interfaces:
        rebuilt.append(element("buildtool_depend", "rosidl_default_generators"))
    rebuilt.extend(element(tag, name) for tag, name in dependencies)
    for name in sorted(test_dependencies):
        mapped = _ros2_dependency(name, uses_cpp)
        if mapped is not None:
            rebuilt.append(element("test_depend", mapped))
    if generates_interfaces:
        rebuilt.append(element("exec_depend", "rosidl_default_runtime"))
        rebuilt.append(element("member_of_group", "rosidl_interface_packages"))
    export = exports[0] if exports else element("export")
    export.append(element("build_type", "ament_cmake"))
    rebuilt.append(export)
    root[:] = rebuilt
    root.attrib["format"] = "3"
    return _result(
        _PACKAGE_ID, source_path, source, '<?xml version="1.0"?>\n' + _xml_text(root),
        extra_changes=_rename_changes(_RENAME_PACKAGE_XML_ID, source_path, ros1_dependencies),
        extra_todos=_dependency_todos(_RENAME_PACKAGE_XML_ID, source_path, ros1_dependencies),
    )


def _balanced_command(text: str, name: str) -> tuple[str, list[str]] | None:
    """Read one known CMake command using balanced parentheses and whitespace tokens."""
    match = re.search(rf"(?m)^\s*{re.escape(name)}\s*\(", text)
    if not match:
        return None
    start = match.start()
    open_index = text.find("(", match.start())
    depth = 0
    end = None
    for index in range(open_index, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                end = index + 1
                break
    if end is None:
        return None
    body = text[open_index + 1 : end - 1]
    tokens = re.findall(r'"[^"\\]*(?:\\.[^"\\]*)*"|\S+', body)
    return text[start:end], [token.strip('"') for token in tokens]


_CATKIN_DESTINATIONS = {
    "${CATKIN_PACKAGE_BIN_DESTINATION}": "lib/${PROJECT_NAME}",
    "${CATKIN_PACKAGE_LIB_DESTINATION}": "lib",
    "${CATKIN_PACKAGE_SHARE_DESTINATION}": "share/${PROJECT_NAME}",
    "${CATKIN_PACKAGE_INCLUDE_DESTINATION}": "include/${PROJECT_NAME}",
    "${CATKIN_GLOBAL_BIN_DESTINATION}": "bin",
    "${CATKIN_GLOBAL_LIB_DESTINATION}": "lib",
    "${CATKIN_GLOBAL_INCLUDE_DESTINATION}": "include",
    "${CATKIN_GLOBAL_SHARE_DESTINATION}": "share",
}
_CATKIN_TARGET_VARIABLES = frozenset({"${catkin_LIBRARIES}", "${catkin_EXPORTED_TARGETS}", "${${PROJECT_NAME}_EXPORTED_TARGETS}", "${PROJECT_NAME}_generate_messages_cpp"})
_INTERFACE_COMMANDS = {"add_message_files": "msg", "add_service_files": "srv", "add_action_files": "action"}


def _replace_command(text: str, command: str, replacement: str) -> str:
    """Replace one command; an empty replacement also removes its line break."""
    start = text.find(command)
    end = start + len(command)
    if not replacement and text[end:end + 1] == "\n":
        end += 1
    return text[:start] + replacement + text[end:]


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split(".") if part.isdigit())


def _cmake_code(text: str) -> str:
    """CMake text with ``#`` line comments removed; ``#`` inside quoted strings is kept."""
    return re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|#[^\n]*', lambda m: m.group(0) if m.group(0).startswith('"') else "", text)


def _cmake_transform(source_path: str, source: str, package_name: str | None = None) -> StructuredRuleResult:
    if "ament_cmake" in source and re.search(r"(?m)^\s*ament_package\s*\(", source):
        return _result(_CMAKE_ID, source_path, source, source)
    if "catkin" not in source:
        return _result(_CMAKE_ID, source_path, source, source, "no supported catkin metadata was found")
    output = source
    minimum = re.search(r"(?m)^\s*cmake_minimum_required\s*\(\s*VERSION\s+([0-9][0-9.]*)[^)]*\)", output)
    if minimum and _version_tuple(minimum.group(1)) < (3, 8):
        output = output[:minimum.start()] + "cmake_minimum_required(VERSION 3.8)" + output[minimum.end():]
    find = _balanced_command(output, "find_package")
    if not find or not find[1] or find[1][0] != "catkin":
        return _result(_CMAKE_ID, source_path, source, source, "catkin metadata could not be parsed structurally")
    if _balanced_command(output, "catkin_python_setup") is not None:
        return _result(_CMAKE_ID, source_path, source, source, "catkin_python_setup() needs a decision: install the module with ament_python_install_package (it can collide with generated interfaces) or split an ament_python package")

    _, tokens = find
    components = tokens[tokens.index("COMPONENTS") + 1 :] if "COMPONENTS" in tokens else []
    uses_cpp = "roscpp" in components
    renamed_names: list[str] = list(components)
    dependencies: list[str] = []
    for component in components:
        mapped = _ros2_dependency(component, uses_cpp)
        if mapped is not None and mapped not in dependencies:
            dependencies.append(mapped)

    # Interface generation: add_*_files + generate_messages -> one
    # rosidl_generate_interfaces call at the first add_*_files position.
    interface_files: list[str] = []
    first_interface_command: str | None = None
    for command_name, directory in _INTERFACE_COMMANDS.items():
        while (command := _balanced_command(output, command_name)) is not None:
            command_text, command_tokens = command
            if "DIRECTORY" in command_tokens or "FILES" not in command_tokens:
                return _result(_CMAKE_ID, source_path, source, source, f"{command_name} uses a custom DIRECTORY or no FILES list")
            interface_files.extend(f"{directory}/{name}" for name in command_tokens[command_tokens.index("FILES") + 1 :])
            if first_interface_command is None:
                first_interface_command = "\x00ROSIDL\x00"
                output = _replace_command(output, command_text, first_interface_command)
            else:
                output = _replace_command(output, command_text, "")
    interface_dependencies: list[str] = []
    generate = _balanced_command(output, "generate_messages")
    if generate is not None:
        generate_tokens = generate[1]
        if "DEPENDENCIES" in generate_tokens:
            for name in generate_tokens[generate_tokens.index("DEPENDENCIES") + 1 :]:
                renamed_names.append(name)
                mapped = _ros2_dependency(name, uses_cpp)
                if mapped is not None and mapped not in interface_dependencies:
                    interface_dependencies.append(mapped)
        output = _replace_command(output, generate[0], "")
    has_interfaces = bool(interface_files)

    find_lines = ["find_package(ament_cmake REQUIRED)"]
    find_lines.extend(f"find_package({name} REQUIRED)" for name in dependencies)
    if has_interfaces:
        find_lines.append("find_package(rosidl_default_generators REQUIRED)")
    output = _replace_command(output, find[0], "\n".join(find_lines))

    targets: list[str] = []
    for command_name in ("add_executable", "add_library"):
        search_from = 0
        while True:
            match = re.compile(rf"(?m)^\s*{command_name}\s*\(\s*([A-Za-z0-9_${{}}.-]+)").search(output, search_from)
            if match is None:
                break
            targets.append(match.group(1))
            search_from = match.end()
    if has_interfaces:
        block = ["rosidl_generate_interfaces(${PROJECT_NAME}"]
        block.extend(f'  "{name}"' for name in interface_files)
        if interface_dependencies:
            block.append("  DEPENDENCIES " + " ".join(interface_dependencies))
        block.append(")")
        if uses_cpp and targets:
            block.append("rosidl_get_typesupport_target(cpp_typesupport_target ${PROJECT_NAME} rosidl_typesupport_cpp)")
        output = output.replace("\x00ROSIDL\x00", "\n".join(block), 1)

    catkin_package = _balanced_command(output, "catkin_package")
    if catkin_package:
        package_tokens = catkin_package[1]
        if "LIBRARIES" in package_tokens or "INCLUDE_DIRS" in package_tokens or "DEPENDS" in package_tokens:
            return _result(_CMAKE_ID, source_path, source, source, "catkin_package exports libraries, include directories or system dependencies; choose ament_export_targets/ament_export_include_directories manually")
        exported: list[str] = []
        if "CATKIN_DEPENDS" in package_tokens:
            for name in package_tokens[package_tokens.index("CATKIN_DEPENDS") + 1 :]:
                renamed_names.append(name)
                mapped = "rosidl_default_runtime" if name == "message_runtime" else _ros2_dependency(name, uses_cpp)
                if mapped is not None and mapped not in exported:
                    exported.append(mapped)
        replacement = f"ament_export_dependencies({' '.join(exported)})" if exported else ""
        output = _replace_command(output, catkin_package[0], replacement)

    include = _balanced_command(output, "include_directories")
    if include is not None and "${catkin_INCLUDE_DIRS}" in include[0]:
        kept = [token for token in include[1] if token != "${catkin_INCLUDE_DIRS}"]
        output = _replace_command(output, include[0], f"include_directories({' '.join(kept)})" if kept else "")

    cpp_dependencies = [name for name in dependencies if name not in {"rclpy", "rosidl_default_generators"}]
    for target in targets:
        add_dependencies = _balanced_command(output, "add_dependencies")
        while add_dependencies is not None and add_dependencies[1][:1] == [target]:
            kept = [token for token in add_dependencies[1][1:] if token not in _CATKIN_TARGET_VARIABLES]
            output = _replace_command(output, add_dependencies[0], f"add_dependencies({target} {' '.join(kept)})" if kept else "")
            add_dependencies = None
        link = _balanced_command(output, "target_link_libraries")
        while link is not None and link[1][:1] == [target] and any(token in _CATKIN_TARGET_VARIABLES for token in link[1]):
            kept = [token for token in link[1][1:] if token not in _CATKIN_TARGET_VARIABLES]
            lines = []
            if kept:
                lines.append(f"target_link_libraries({target} {' '.join(kept)})")
            if cpp_dependencies:
                lines.append(f"ament_target_dependencies({target} {' '.join(cpp_dependencies)})")
            if has_interfaces and uses_cpp:
                lines.append(f'target_link_libraries({target} "${{cpp_typesupport_target}}")')
            output = _replace_command(output, link[0], "\n".join(lines))
            link = None

    install_python = _balanced_command(output, "catkin_install_python")
    if install_python is not None:
        python_tokens = install_python[1]
        if "PROGRAMS" in python_tokens and "DESTINATION" in python_tokens:
            programs = " ".join(python_tokens[python_tokens.index("PROGRAMS") + 1 : python_tokens.index("DESTINATION")])
            output = _replace_command(output, install_python[0], f"install(PROGRAMS {programs} DESTINATION lib/${{PROJECT_NAME}})")
    for variable, destination in _CATKIN_DESTINATIONS.items():
        output = output.replace(variable, destination)

    if "ament_package(" not in output:
        output = output.rstrip() + "\n\nament_package()\n"
    if "catkin" in _cmake_code(output).lower() or "\x00" in output:
        return _result(_CMAKE_ID, source_path, source, source, "unsupported catkin construct remains after deterministic conversion")
    return _result(_CMAKE_ID, source_path, source, output, extra_changes=_rename_changes(_RENAME_CMAKE_ID, source_path, renamed_names), extra_todos=_dependency_todos(_RENAME_CMAKE_ID, source_path, renamed_names))


def _setup_transform(source_path: str, source: str, package_name: str | None = None) -> StructuredRuleResult:
    try:
        tree = ast.parse(source, filename=source_path)
    except SyntaxError as exc:
        return _result(_PYTHON_ID, source_path, source, source, f"setup.py parser failure: {exc.msg}")
    has_generator = any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "generate_distutils_setup"
        for node in ast.walk(tree)
    )
    has_setup = any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "setup"
        for node in ast.walk(tree)
    )
    if "ament_python" in source or ("from setuptools import setup" in source and "package_name" in source):
        return _result(_PYTHON_ID, source_path, source, source)
    if not has_generator or not has_setup:
        return _result(_PYTHON_ID, source_path, source, source, "setup.py uses an unsupported packaging shape")
    # A catkin setup.py always sits next to a catkin CMakeLists.txt, which this
    # migration converts to ament_cmake.  An ament_cmake package does not run
    # setup.py, and rewriting it as ament_python would give the package two
    # conflicting build types.  Installing the module is a human decision.
    return _result(
        _PYTHON_ID, source_path, source, source,
        "catkin_pkg setup.py is not used by the ament_cmake package produced from CMakeLists.txt; "
        "delete it, or install the Python module with ament_python_install_package "
        "(it must not share the name of the package's generated interfaces)",
    )


# ROS 1 builtin field types renamed in ROS 2 interface definitions.
_ROS2_FIELD_TYPES = {
    "Header": "std_msgs/Header",
    "time": "builtin_interfaces/Time",
    "duration": "builtin_interfaces/Duration",
}


def _interface_transform(source_path: str, source: str, package_name: str | None = None) -> StructuredRuleResult:
    suffix = PurePosixPath(source_path).suffix.lower()
    if suffix not in {".msg", ".srv", ".action"}:
        return _result(_INTERFACE_ID, source_path, source, source, "unsupported interface extension")
    lines = source.splitlines(keepends=True)
    if suffix in {".srv", ".action"}:
        separators = [line for line in lines if line.strip() in {"---", "---\n", "---\r\n"}]
        expected = 1 if suffix == ".srv" else 2
        if len(separators) != expected:
            return _result(_INTERFACE_ID, source_path, source, source, f"{suffix} requires exactly {expected} separator declarations")
    converted_lines: list[str] = []
    for number, line in enumerate(lines, 1):
        stripped = line.split("#", 1)[0].strip()
        if not stripped or stripped == "---":
            converted_lines.append(line)
            continue
        fields = stripped.split("=", 1)[0].split()
        type_name = fields[0] if fields else ""
        valid_type = bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(/[A-Za-z][A-Za-z0-9_]*)?(\[[0-9]*\])?", type_name))
        if "=" in stripped:
            # ROS 2 requires upper-case constant names.
            if len(fields) != 2 or not valid_type or not re.fullmatch(r"[A-Z][A-Z0-9_]*", fields[1]):
                return _result(_INTERFACE_ID, source_path, source, source, f"line {number}: ROS 2 constants need an upper-case NAME; rename it manually")
            converted_lines.append(line)
            continue
        if len(fields) != 2 or not valid_type:
            return _result(_INTERFACE_ID, source_path, source, source, f"unsupported interface declaration at line {number}")
        # ROS 2 field names are lower snake_case with no double or trailing underscore.
        if not re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)*", fields[1]):
            return _result(_INTERFACE_ID, source_path, source, source, f"line {number}: field `{fields[1]}` is not lower snake_case as ROS 2 requires; renaming it changes the generated API")
        base_type, bracket, array = type_name.partition("[")
        if base_type in _ROS2_FIELD_TYPES:
            start = line.find(type_name)
            line = line[:start] + _ROS2_FIELD_TYPES[base_type] + bracket + array + line[start + len(type_name):]
        converted_lines.append(line)
    converted = "".join(converted_lines)
    if converted == source:
        # Interfaces stay at their workspace path; the package's converted
        # CMakeLists.txt generates them with rosidl_generate_interfaces.
        return StructuredRuleResult(
            _INTERFACE_ID, source_path, source_path, source, "unchanged",
            "definition is valid ROS 2 interface syntax; kept in place and generated by rosidl_generate_interfaces",
        )
    return _result(_INTERFACE_ID, source_path, source, converted)


def _dependency_name_is_safe(dependency: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", dependency))


def _line_location(source: str, offset: int) -> tuple[int, int]:
    line_start = source.rfind("\n", 0, offset) + 1
    return source.count("\n", 0, offset) + 1, offset - line_start + 1


def _package_dependency_transform(source_path: str, source: str, dependency: str) -> StructuredRuleResult:
    if not _dependency_name_is_safe(dependency):
        return _result(_BUILD_PACKAGE_DEPENDENCY_ID, source_path, source, source, "dependency name is not a safe package identifier")
    try:
        root = ET.fromstring(source)
    except ET.ParseError as exc:
        return _result(_BUILD_PACKAGE_DEPENDENCY_ID, source_path, source, source, f"package.xml parser failure: {exc}")
    if root.tag.rsplit("}", 1)[-1] != "package":
        return _result(_BUILD_PACKAGE_DEPENDENCY_ID, source_path, source, source, "package metadata root is not <package>")
    declared = {
        (child.text or "").strip()
        for child in root
        if child.tag.rsplit("}", 1)[-1] in {"depend", "build_depend", "build_export_depend", "exec_depend"}
    }
    if dependency in declared:
        return _result(_BUILD_PACKAGE_DEPENDENCY_ID, source_path, source, source, "dependency is already declared")
    closing = source.rfind("</package>")
    if closing < 0:
        return _result(_BUILD_PACKAGE_DEPENDENCY_ID, source_path, source, source, "package.xml has no closing </package> element")
    line_start = source.rfind("\n", 0, closing) + 1
    closing_indent = source[line_start:closing]
    inline = bool(closing_indent.strip())
    if inline:
        closing_indent = ""
    newline = "\r\n" if "\r\n" in source else "\n"
    insertion = f"{closing_indent}<depend>{dependency}</depend>{newline}"
    if inline:
        converted = source[:closing] + newline + insertion + source[closing:]
    else:
        converted = source[:line_start] + insertion + source[line_start:]
    return _result(_BUILD_PACKAGE_DEPENDENCY_ID, source_path, source, converted)


def _cmake_dependency_transform(source_path: str, source: str, dependency: str) -> StructuredRuleResult:
    if not _dependency_name_is_safe(dependency):
        return _result(_BUILD_CMAKE_DEPENDENCY_ID, source_path, source, source, "dependency name is not a safe package identifier")
    existing = re.search(rf"(?im)^\s*find_package\s*\(\s*{re.escape(dependency)}(?:\s|\))", source)
    if existing:
        return _result(_BUILD_CMAKE_DEPENDENCY_ID, source_path, source, source, "dependency is already declared")
    project = _balanced_command(source, "project")
    if project is None:
        return _result(_BUILD_CMAKE_DEPENDENCY_ID, source_path, source, source, "CMake project declaration could not be parsed structurally")
    newline = "\r\n" if "\r\n" in source else "\n"
    insertion = f"{newline}find_package({dependency} REQUIRED){newline}"
    start = source.find(project[0])
    converted = source[:start + len(project[0])] + insertion + source[start + len(project[0]):]
    return _result(_BUILD_CMAKE_DEPENDENCY_ID, source_path, source, converted)


def apply_dependency_fix(source: str, *, source_path: str, dependency: str) -> StructuredRuleResult:
    """Apply one narrow, source-preserving dependency declaration patch."""
    name = PurePosixPath(source_path).name
    if name == "package.xml":
        return _package_dependency_transform(source_path, source, dependency)
    if name == "CMakeLists.txt":
        return _cmake_dependency_transform(source_path, source, dependency)
    return _result(
        _BUILD_PACKAGE_DEPENDENCY_ID,
        source_path,
        source,
        source,
        "dependency fixes are permitted only in package.xml or CMakeLists.txt",
    )


def convert_package_xml(source: str, *, source_path: str = "package.xml") -> StructuredRuleResult:
    return _package_transform(source_path, source)


def convert_cmake(source: str, *, source_path: str = "CMakeLists.txt", package_name: str | None = None) -> StructuredRuleResult:
    return _cmake_transform(source_path, source, package_name)


def convert_setup_py(source: str, *, source_path: str = "setup.py", package_name: str | None = None) -> StructuredRuleResult:
    return _setup_transform(source_path, source, package_name)


def convert_interface(source: str, *, source_path: str, package_name: str | None = None) -> StructuredRuleResult:
    return _interface_transform(source_path, source, package_name)


@dataclass(frozen=True)
class PackageFormatRule:
    spec = RuleSpec(_PACKAGE_ID, "namespace-aware-xml", "Convert package metadata to format 3", True, lambda path: PurePosixPath(path).name.lower() == "package.xml", _package_transform)


@dataclass(frozen=True)
class CMakeAmentRule:
    spec = RuleSpec(_CMAKE_ID, "cmake-structured", "Convert catkin metadata to ament_cmake", True, lambda path: PurePosixPath(path).name == "CMakeLists.txt", _cmake_transform)


@dataclass(frozen=True)
class PythonPackagingRule:
    spec = RuleSpec(_PYTHON_ID, "ast", "Convert setup.py to ament_python conventions", True, lambda path: PurePosixPath(path).name == "setup.py", _setup_transform)


@dataclass(frozen=True)
class InterfaceRule:
    spec = RuleSpec(_INTERFACE_ID, "rosidl-interface-model", "Validate interfaces in place for rosidl_generate_interfaces", True, lambda path: PurePosixPath(path).suffix.lower() in {".msg", ".srv", ".action"}, _interface_transform)


__all__ = [
    "CMakeAmentRule", "InterfaceRule", "PackageFormatRule", "PythonPackagingRule",
    "apply_dependency_fix", "convert_cmake", "convert_interface", "convert_package_xml", "convert_setup_py",
]
