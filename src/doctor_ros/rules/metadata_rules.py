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

from .engine import RuleSpec, StructuredRuleResult


_PACKAGE_ID = "metadata.package_format_3"
_CMAKE_ID = "metadata.ament_cmake"
_PYTHON_ID = "metadata.ament_python"
_INTERFACE_ID = "interfaces.rosidl"
_BUILD_PACKAGE_DEPENDENCY_ID = "build.dependency.package_xml"
_BUILD_CMAKE_DEPENDENCY_ID = "build.dependency.cmake"


def _result(rule_id: str, path: str, content: str, converted: str, reason: str | None = None, *, output_path: str | None = None, package_name: str | None = None) -> StructuredRuleResult:
    if reason:
        return StructuredRuleResult(rule_id, path, output_path or path, content, "todo", reason)
    target = output_path or path
    if converted == content and target == path:
        return StructuredRuleResult(rule_id, path, target, content, "unchanged", "input already uses the ROS 2 representation")
    return StructuredRuleResult(rule_id, path, target, converted, "changed")


def _xml_text(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode", short_empty_elements=True) + "\n"


def _package_transform(source_path: str, source: str, package_name: str | None = None) -> StructuredRuleResult:
    try:
        root = ET.fromstring(source)
    except ET.ParseError as exc:
        return _result(_PACKAGE_ID, source_path, source, source, f"package.xml parser failure: {exc}")
    if root.tag.rsplit("}", 1)[-1] != "package":
        return _result(_PACKAGE_ID, source_path, source, source, "package metadata root is not <package>")
    known = {
        "name", "version", "description", "maintainer", "license", "url", "author",
        "buildtool_depend", "build_depend", "build_export_depend", "exec_depend", "depend",
        "export",
    }
    unknown = [child.tag.rsplit("}", 1)[-1] for child in root if child.tag.rsplit("}", 1)[-1] not in known]
    if unknown:
        return _result(_PACKAGE_ID, source_path, source, source, f"unsupported package.xml elements: {', '.join(sorted(set(unknown)))}")
    old_format = root.attrib.get("format")
    has_ros1_buildtool = any(child.tag.rsplit("}", 1)[-1] == "buildtool_depend" and (child.text or "").strip() == "catkin" for child in root)
    if old_format == "3" and not has_ros1_buildtool:
        return _result(_PACKAGE_ID, source_path, source, source)

    root.attrib["format"] = "3"
    children = list(root)
    dependencies: list[str] = []
    seen: set[str] = set()
    first_dependency_index: int | None = None
    for index, child in enumerate(children):
        tag = child.tag.rsplit("}", 1)[-1]
        value = (child.text or "").strip()
        if tag in {"build_depend", "build_export_depend", "exec_depend", "depend"}:
            if first_dependency_index is None:
                first_dependency_index = index
            if value and value not in seen:
                seen.add(value)
                dependencies.append(value)
        elif tag == "buildtool_depend" and value == "catkin":
            child.text = "ament_cmake"
    if dependencies:
        replacement = ET.Element("depend")
        replacement.text = dependencies[0]
        replacement_nodes = [replacement] + [ET.Element("depend") for _ in dependencies[1:]]
        for node, value in zip(replacement_nodes, dependencies):
            node.text = value
        first = first_dependency_index if first_dependency_index is not None else len(children)
        rebuilt: list[ET.Element] = []
        inserted = False
        for index, child in enumerate(children):
            tag = child.tag.rsplit("}", 1)[-1]
            if tag in {"build_depend", "build_export_depend", "exec_depend", "depend"}:
                if not inserted:
                    rebuilt.extend(replacement_nodes)
                    inserted = True
                continue
            rebuilt.append(child)
        if not inserted:
            rebuilt.extend(replacement_nodes)
        root[:] = rebuilt
    return _result(_PACKAGE_ID, source_path, source, _xml_text(root))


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


def _cmake_transform(source_path: str, source: str, package_name: str | None = None) -> StructuredRuleResult:
    if "ament_cmake" in source and re.search(r"(?m)^\s*ament_package\s*\(", source):
        return _result(_CMAKE_ID, source_path, source, source)
    if "catkin" not in source:
        return _result(_CMAKE_ID, source_path, source, source, "no supported catkin metadata was found")
    output = source
    minimum = re.search(r"(?m)^\s*cmake_minimum_required\s*\(\s*VERSION\s+[^)]+\)", output)
    if minimum:
        output = output[:minimum.start()] + "cmake_minimum_required(VERSION 3.8)" + output[minimum.end():]
    find = _balanced_command(output, "find_package")
    if not find or not find[1] or find[1][0] != "catkin":
        return _result(_CMAKE_ID, source_path, source, source, "catkin metadata could not be parsed structurally")
    _, tokens = find
    components = tokens[tokens.index("COMPONENTS") + 1 :] if "COMPONENTS" in tokens else []
    replacement = "find_package(ament_cmake REQUIRED)"
    for component in components:
        if component in {"catkin", "message_generation", "message_runtime"}:
            continue
        replacement += f"\nfind_package({component} REQUIRED)"
    output = output.replace(find[0], replacement, 1)

    catkin_package = _balanced_command(output, "catkin_package")
    if catkin_package:
        tokens = catkin_package[1]
        deps = [token for token in tokens if token not in {"CATKIN_DEPENDS", "DEPENDS", "INCLUDE_DIRS", "LIBRARIES"} and not token.startswith("${")]
        # Keep only dependency values following CATKIN_DEPENDS when present.
        if "CATKIN_DEPENDS" in tokens:
            start = tokens.index("CATKIN_DEPENDS") + 1
            stop = next((i for i in range(start, len(tokens)) if tokens[i] in {"DEPENDS", "INCLUDE_DIRS", "LIBRARIES"}), len(tokens))
            deps = tokens[start:stop]
        replacement = "ament_export_dependencies(" + " ".join(deps) + ")" if deps else "ament_export_dependencies()"
        output = output.replace(catkin_package[0], replacement, 1)

    output = output.replace("${catkin_INCLUDE_DIRS}", "${ament_INCLUDE_DIRS}")
    output = output.replace("${catkin_EXPORTED_TARGETS}", "${ament_EXPORTED_TARGETS}")
    output = output.replace("${catkin_LIBRARIES}", "${ament_LIBRARIES}")
    if "catkin_install_python" in output:
        command = _balanced_command(output, "catkin_install_python")
        if command:
            tokens = command[1]
            if "PROGRAMS" in tokens and "DESTINATION" in tokens:
                start = tokens.index("PROGRAMS") + 1
                stop = tokens.index("DESTINATION")
                programs = " ".join(tokens[start:stop])
                output = output.replace(command[0], f"install(PROGRAMS {programs} DESTINATION lib/{package_name or '${PROJECT_NAME}'})", 1)
    if "ament_package(" not in output:
        output = output.rstrip() + "\n\nament_package()\n"
    if "catkin" in output:
        return _result(_CMAKE_ID, source_path, source, source, "unsupported catkin construct remains after deterministic conversion")
    return _result(_CMAKE_ID, source_path, source, output)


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
    inferred_name = package_name
    packages: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "generate_distutils_setup":
            for keyword in node.keywords:
                if keyword.arg == "packages" and isinstance(keyword.value, (ast.List, ast.Tuple)):
                    packages = [item.value for item in keyword.value.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
                    if packages and inferred_name is None:
                        inferred_name = packages[0].split(".", 1)[0]
    if not inferred_name:
        return _result(_PYTHON_ID, source_path, source, source, "package name is not statically declared")
    package_list = packages or [inferred_name]
    package_literals = ", ".join(repr(value) for value in package_list)
    converted = f'''from setuptools import setup\n\npackage_name = {inferred_name!r}\n\nsetup(\n    name=package_name,\n    version='0.1.0',\n    packages=[{package_literals}],\n    data_files=[\n        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),\n        ('share/' + package_name, ['package.xml']),\n    ],\n    install_requires=['setuptools'],\n    zip_safe=True,\n)\n'''
    return _result(_PYTHON_ID, source_path, source, converted)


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
    for number, line in enumerate(lines, 1):
        stripped = line.split("#", 1)[0].strip()
        if not stripped or stripped == "---" or "=" in stripped:
            continue
        fields = stripped.split()
        type_name = fields[0] if fields else ""
        valid_type = bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(/[A-Za-z][A-Za-z0-9_]*)?(\[[0-9]*\])?", type_name))
        valid_field = bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", fields[1])) if len(fields) == 2 else False
        if not valid_type or not valid_field:
            return _result(_INTERFACE_ID, source_path, source, source, f"unsupported interface declaration at line {number}")
    path = PurePosixPath(source_path)
    name = path.name
    extension_directory = {".msg": "msg", ".srv": "srv", ".action": "action"}[suffix]
    target_package = package_name or "interfaces"
    if path.parent.name == extension_directory and path.parent.parent.name == target_package:
        return _result(_INTERFACE_ID, source_path, source, source)
    output_path = f"{target_package}/{extension_directory}/{name}"
    return _result(_INTERFACE_ID, source_path, source, source, output_path=output_path)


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
    spec = RuleSpec(_INTERFACE_ID, "rosidl-interface-model", "Move custom interfaces to the ROS 2 interfaces package", True, lambda path: PurePosixPath(path).suffix.lower() in {".msg", ".srv", ".action"}, _interface_transform)


__all__ = [
    "CMakeAmentRule", "InterfaceRule", "PackageFormatRule", "PythonPackagingRule",
    "apply_dependency_fix", "convert_cmake", "convert_interface", "convert_package_xml", "convert_setup_py",
]
