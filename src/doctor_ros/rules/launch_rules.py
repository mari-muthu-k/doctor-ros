"""Namespace-aware ROS 1 launch XML to ROS 2 launch XML conversion."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import PurePosixPath

from .engine import RuleSpec, StructuredRuleResult

LAUNCH_RULE_ID = "launch.ros2_xml"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _substitution(value: str) -> str:
    value = re.sub(r"\$\(arg\s+([^ )]+)\)", r"$(var \1)", value)
    value = re.sub(r"\$\(find\s+([^ )]+)\)", r"$(find-pkg-share \1)", value)
    return value


def _serialize(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode", short_empty_elements=True) + "\n"


def _convert(source_path: str, source: str, package_name: str | None = None) -> StructuredRuleResult:
    try:
        root = ET.fromstring(source)
    except ET.ParseError as exc:
        return StructuredRuleResult(LAUNCH_RULE_ID, source_path, source_path, source, "todo", f"launch XML parser failure: {exc}")
    if _local(root.tag) != "launch":
        return StructuredRuleResult(LAUNCH_RULE_ID, source_path, source_path, source, "todo", "launch root is not <launch>")

    unsupported: list[str] = []
    changed = False
    parents = {child: parent for parent in root.iter() for child in parent}
    for element in root.iter():
        tag = _local(element.tag)
        parent_tag = _local(parents[element].tag) if element in parents else None
        if tag in {"param", "rosparam"} and parent_tag in {"launch", "group"}:
            # ROS 2 has no parameter server: a parameter outside <node> applies
            # to the nodes launched after it in the same scope.
            if tag == "param" and set(element.attrib) == {"name", "value"}:
                element.tag = "set_parameter"
                changed = True
            else:
                unsupported.append(f"<{tag}> outside <node> needs a ROS 2 scope decision (set_parameter or a per-node <param from=...>)")
    for element in root.iter():
        tag = _local(element.tag)
        if "}" in element.tag:
            element.tag = tag
            changed = True
        if tag in {"arg", "remap", "param", "rosparam", "node", "group", "launch", "set_parameter"}:
            for key, value in list(element.attrib.items()):
                converted = _substitution(value)
                if converted != value:
                    element.attrib[key] = converted
                    changed = True
        if tag == "node":
            if "type" in element.attrib and "exec" not in element.attrib:
                element.attrib["exec"] = element.attrib.pop("type")
                changed = True
            if "ns" in element.attrib:
                # ROS 2 XML uses a namespace push action rather than node ns.
                namespace = element.attrib.pop("ns")
                push = ET.Element("push-ros-namespace", {"namespace": _substitution(namespace)})
                element.insert(0, push)
                changed = True
            if "pkg" not in element.attrib or "exec" not in element.attrib:
                unsupported.append("node without statically declared pkg and type/exec")
        elif tag == "group" and "ns" in element.attrib:
            namespace = element.attrib.pop("ns")
            push = ET.Element("push-ros-namespace", {"namespace": _substitution(namespace)})
            element.insert(0, push)
            changed = True
        elif tag == "rosparam":
            command = element.attrib.get("command")
            if command == "load" and element.attrib.get("file"):
                element.tag = "param"
                element.attrib = {"from": _substitution(element.attrib["file"])}
                changed = True
            else:
                unsupported.append("rosparam construct without a deterministic load file")
        elif tag in {"include", "machine", "test", "env"}:
            unsupported.append(f"unsupported launch element <{tag}>")
        elif tag not in {"launch", "arg", "group", "node", "remap", "param", "rosparam", "push-ros-namespace", "set_parameter"}:
            unsupported.append(f"unsupported launch element <{tag}>")

    if unsupported:
        return StructuredRuleResult(LAUNCH_RULE_ID, source_path, source_path, source, "todo", "; ".join(sorted(set(unsupported))))
    converted = _serialize(root)
    # A second pass over the normalized ROS 2 form must not create another edit.
    if converted == source:
        return StructuredRuleResult(LAUNCH_RULE_ID, source_path, source_path, source, "unchanged", "input already uses the ROS 2 launch representation")
    return StructuredRuleResult(LAUNCH_RULE_ID, source_path, source_path, converted, "changed")


def convert_launch_xml(source: str, *, source_path: str = "launch.launch") -> StructuredRuleResult:
    return _convert(source_path, source)


@dataclass(frozen=True)
class LaunchXmlRule:
    spec = RuleSpec(
        LAUNCH_RULE_ID,
        "namespace-aware-xml",
        "Convert ROS 1 launch XML to ROS 2 launch XML",
        True,
        lambda path: PurePosixPath(path).suffix.lower() in {".launch", ".xml"} and (
            PurePosixPath(path).name.endswith(".launch") or PurePosixPath(path).name.endswith(".launch.xml")
        ),
        _convert,
    )


__all__ = ["LAUNCH_RULE_ID", "LaunchXmlRule", "convert_launch_xml"]
