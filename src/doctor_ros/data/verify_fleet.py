#!/usr/bin/env python3
"""Verify a converted Fleet inside the Jazzy build container.

Standard library plus ROS 2 ``launch`` only.  It prints one JSON report on
stdout and collects every failure before reporting:

* ``py_compile`` of every Fleet Python file,
* a scan for leftover ``rospy``, ``actionlib`` and ``tf`` references, and for
  ROS 1 commands (``roscore``, ``roslaunch``, ...) in Dockerfiles and compose files,
* a load of every Fleet launch file with the ROS 2 launch parser,
* a check that no executable script has a shebang line ending in CR (CRLF checkout on Windows).

Usage: ``verify_fleet.py --src /ws/src [--install /ws/install] [--exclude NAME]...``
"""

import argparse
import contextlib
import hashlib
import json
import os
import py_compile
import re
import sys
import tempfile
import xml.etree.ElementTree as ET

SCHEMA_VERSION = 1
BANNED = ("rospy", "actionlib", "tf")
SKIPPED_DIRS = frozenset({"build", "install", "log", ".git", "__pycache__", "node_modules"})
LAUNCH_SUFFIXES = (".launch.xml", ".launch.py", ".launch.yaml", ".launch.yml")
SCANNED_LAUNCH_SUFFIXES = LAUNCH_SUFFIXES + (".launch",)
_BANNED_ALT = "|".join(BANNED)

_IMPORT = re.compile(r"^\s*import\s+(?P<names>.+)$")
_FROM_IMPORT = re.compile(r"^\s*from\s+(?P<module>[\w.]+)\s+import\b")
_PY_PACKAGE_ARG = re.compile(r"""\b(?:package|pkg)\s*=\s*['"](?P<name>%s)['"]""" % _BANNED_ALT)
_XML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_MANIFEST_TAG = re.compile(
    r"<(?P<tag>name|[a-z_]*depend)\b[^>]*>\s*(?P<name>%s)\s*</(?P=tag)\s*>" % _BANNED_ALT
)
_CMAKE_TOKEN = re.compile(r"(?<![\w.\-/$])(?P<name>%s)(?![\w.\-/])" % _BANNED_ALT)
_LAUNCH_PKG_ATTR = re.compile(r"""\b(?:pkg|package)\s*[=:]\s*["']?(?P<name>%s)(?![\w.\-])""" % _BANNED_ALT)
_LAUNCH_FIND = re.compile(
    r"\$\(\s*(?:find|find-pkg-share|find-pkg-prefix|find-pkg)\s+(?P<name>%s)\s*\)" % _BANNED_ALT
)


# ROS 1 commands that must not survive in a fleet Dockerfile or compose file.
ROS1_COMMANDS = ("roscore", "rosrun", "roslaunch", "rosservice", "rostopic", "rospack", "rosparam")
_ROS1_COMMAND = re.compile(r"(?<![\w\-./])(?P<name>%s)(?![\w\-])" % "|".join(ROS1_COMMANDS))
_COMPOSE_NAME = re.compile(r"^(docker-compose[\w.\-]*|compose)\.ya?ml$", re.IGNORECASE)


def _is_docker_file(name):
    lower = name.lower()
    return lower == "dockerfile" or lower.startswith("dockerfile.") or lower.endswith(".dockerfile")


def _blank_xml_comments(text):
    """Replace XML comments with spaces, keeping newlines so line numbers hold."""
    return _XML_COMMENT.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)


def _strip_hash_comment(line):
    """Drop a ``#`` comment that is outside of string quotes."""
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#":
            return line[:index]
    return line


def _hit(number, name, line):
    return {"line": number, "reference": name, "text": line.strip()[:200]}


def _banned_root(module):
    root = module.split(".", 1)[0]
    return root if root in BANNED else None


def _scan_python(text):
    hits = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = _strip_hash_comment(raw)
        found = []
        from_match = _FROM_IMPORT.match(line)
        if from_match:
            root = _banned_root(from_match.group("module"))
            if root:
                found.append(root)
        else:
            import_match = _IMPORT.match(line)
            if import_match:
                for part in import_match.group("names").split(","):
                    module = part.strip().split(" as ", 1)[0].strip()
                    root = _banned_root(module)
                    if root:
                        found.append(root)
        found.extend(match.group("name") for match in _PY_PACKAGE_ARG.finditer(line))
        hits.extend(_hit(number, name, raw) for name in dict.fromkeys(found))
    return hits


def _scan_pattern(text, patterns, comment_free):
    hits = []
    lines = comment_free.splitlines()
    originals = text.splitlines()
    for number, line in enumerate(lines, 1):
        names = []
        for pattern in patterns:
            names.extend(match.group("name") for match in pattern.finditer(line))
        original = originals[number - 1] if number <= len(originals) else line
        hits.extend(_hit(number, name, original) for name in dict.fromkeys(names))
    return hits


def scan_banned_references(text, kind):
    """Return ``[{"line", "reference", "text"}]`` for leftover ROS 1 references.

    ``kind`` is ``python``, ``package_xml``, ``cmake``, ``launch``, ``dockerfile``
    or ``compose``.  ``tf2``, ``tf2_ros`` and similar names never match, because
    only the exact names ``rospy``, ``actionlib`` and ``tf`` count.  A Dockerfile
    or compose file is checked for ROS 1 commands (``roscore``, ``rosrun``,
    ``roslaunch``, ``rosservice``, ``rostopic``, ``rospack``, ``rosparam``).
    Comments are not scanned.
    """
    if kind == "python":
        return _scan_python(text)
    if kind == "package_xml":
        return _scan_pattern(text, (_MANIFEST_TAG,), _blank_xml_comments(text))
    if kind == "cmake":
        stripped = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
        return _scan_pattern(text, (_CMAKE_TOKEN,), stripped)
    if kind in ("dockerfile", "compose"):
        cleaned = "\n".join(_strip_hash_comment(line) for line in text.splitlines())
        return _scan_pattern(text, (_ROS1_COMMAND,), cleaned)
    if kind == "launch":
        cleaned = _blank_xml_comments(text)
        cleaned = "\n".join(
            "" if line.lstrip().startswith("#") else line for line in cleaned.splitlines()
        )
        return _scan_pattern(text, (_LAUNCH_PKG_ATTR, _LAUNCH_FIND), cleaned)
    raise ValueError("unknown scan kind: %r" % (kind,))


def compile_files(paths):
    """py_compile each file; return ``[{"path", "line", "error"}]`` for failures."""
    failures = []
    with tempfile.TemporaryDirectory() as scratch:
        for index, path in enumerate(paths):
            target = os.path.join(scratch, "%d.pyc" % index)
            try:
                py_compile.compile(path, cfile=target, doraise=True)
            except py_compile.PyCompileError as exc:
                inner = exc.exc_value
                line = getattr(inner, "lineno", None)
                message = "%s: %s" % (exc.exc_type_name, getattr(inner, "msg", None) or inner)
                failures.append({"path": path, "line": line, "error": message})
            except (OSError, ValueError, SyntaxError) as exc:
                failures.append({"path": path, "line": getattr(exc, "lineno", None), "error": str(exc)})
    return failures


def _launch_arguments(description):
    try:
        return [
            {"name": item.name, "has_default": item.default_value is not None}
            for item in description.get_launch_arguments()
        ]
    except Exception:  # argument introspection is informational only
        return []


def load_launch_files(paths):
    """Load each launch file with the ROS 2 launch parser.

    Returns ``(failures, loaded)``.  Only parse or load errors are failures.
    A launch argument without a default is not an error, because the file is
    loaded without being run and includes are not executed.
    """
    try:
        from launch import LaunchContext
        from launch.launch_description_sources import AnyLaunchDescriptionSource
    except Exception as exc:  # launch is not importable in this interpreter
        error = "ROS 2 launch could not be imported: %s: %s" % (type(exc).__name__, exc)
        return [{"path": path, "error": error} for path in paths], []
    failures, loaded = [], []
    for path in paths:
        try:
            # A launch script may print; stdout carries only the JSON report.
            with contextlib.redirect_stdout(sys.stderr):
                source = AnyLaunchDescriptionSource(path)
                description = source.get_launch_description(LaunchContext())
        except BaseException as exc:  # parsers raise many types, and SystemExit from scripts
            if isinstance(exc, KeyboardInterrupt):
                raise
            failures.append({"path": path, "error": "%s: %s" % (type(exc).__name__, exc)})
            continue
        loaded.append({"path": path, "arguments": _launch_arguments(description)})
    return failures, loaded


def _package_name(manifest, default):
    try:
        node = ET.parse(manifest).getroot().find("name")
        if node is not None and (node.text or "").strip():
            return node.text.strip()
    except (ET.ParseError, OSError):
        pass
    return default


def find_fleet_packages(src, exclude=()):
    """Return ``{name: directory}`` for each package under ``src`` not excluded."""
    packages = {}
    for current, dirs, names in os.walk(src):
        dirs[:] = sorted(item for item in dirs if item not in SKIPPED_DIRS)
        if "package.xml" in names:
            name = _package_name(os.path.join(current, "package.xml"), os.path.basename(current))
            if name not in exclude:
                packages[name] = current
            dirs[:] = []  # nested packages are not supported; skip the subtree
    return packages


def _walk_files(root):
    for current, dirs, names in os.walk(root):
        dirs[:] = sorted(item for item in dirs if item not in SKIPPED_DIRS)
        for name in sorted(names):
            yield os.path.join(current, name)


def _is_python_script(path):
    if path.endswith(".py"):
        return True
    try:
        with open(path, "rb") as handle:
            first = handle.readline(200)
    except OSError:
        return False
    return first.startswith(b"#!") and b"python" in first


def _digest(path):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return None


def collect_files(packages, install=None):
    """Group Fleet files: Python sources, installed scripts, scan targets, launch files."""
    python_sources, scan_targets, launch_files = [], [], []
    for directory in packages.values():
        for path in _walk_files(directory):
            name = os.path.basename(path)
            if name.endswith(".py"):
                python_sources.append(path)
                if name.endswith(".launch.py"):
                    launch_files.append(path)
                scan_targets.append((path, "python"))
            elif name == "package.xml":
                scan_targets.append((path, "package_xml"))
            elif name == "CMakeLists.txt":
                scan_targets.append((path, "cmake"))
            elif name.endswith(SCANNED_LAUNCH_SUFFIXES):
                scan_targets.append((path, "launch"))
                if name.endswith(LAUNCH_SUFFIXES):
                    launch_files.append(path)
    seen = {digest for digest in map(_digest, python_sources) if digest}
    installed = []
    if install:
        for name in sorted(packages):
            for sub in ("lib", "share"):
                for path in _walk_files(os.path.join(install, name, sub)):
                    if not _is_python_script(path) or path.endswith(".launch.py"):
                        continue
                    digest = _digest(path)
                    if digest in seen:
                        continue  # a copy of a source file that is already checked
                    seen.add(digest)
                    installed.append(path)
    return {
        "python": sorted(python_sources),
        "installed_python": sorted(installed),
        "scan": sorted(scan_targets),
        "launch": sorted(set(launch_files)),
    }


def _scan_files(targets):
    failures = []
    for path, kind in targets:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as exc:
            failures.append({"path": path, "line": None, "reference": None, "text": str(exc)})
            continue
        for hit in scan_banned_references(text, kind):
            failures.append(dict(hit, path=path))
    return failures


def collect_docker_files(src):
    """Dockerfiles and compose files under ``src`` (vendored packages are cloned outside it)."""
    targets = []
    for current, dirs, names in os.walk(src):
        dirs[:] = sorted(item for item in dirs if item not in SKIPPED_DIRS)
        for name in sorted(names):
            if _is_docker_file(name):
                targets.append((os.path.join(current, name), "dockerfile"))
            elif _COMPOSE_NAME.match(name):
                targets.append((os.path.join(current, name), "compose"))
    return targets


CRLF_FIX = (
    "add a .gitattributes with '* text=auto eol=lf' and renormalize "
    "(git add --renormalize .), then check the files out again"
)


def find_crlf_scripts(packages):
    """Executable files of the Fleet packages whose shebang line ends in a carriage return.

    The kernel reads ``#!/usr/bin/env python3\\r`` as the interpreter ``python3\\r``, which does not
    exist, so the script exits 127. ``install(PROGRAMS)`` copies the file unchanged.
    """
    failures = []
    for directory in packages.values():
        for path in _walk_files(directory):
            if not os.access(path, os.X_OK):
                continue
            try:
                with open(path, "rb") as handle:
                    first = handle.readline(1024)
            except OSError:
                continue
            if first.startswith(b"#!") and first.rstrip(b"\n").endswith(b"\r"):
                shebang = first.rstrip(b"\r\n").decode("utf-8", errors="replace")
                failures.append({
                    "path": path,
                    "line": 1,
                    "shebang": shebang,
                    "error": "shebang line ends in CR (CRLF line endings); %s" % CRLF_FIX,
                })
    return failures


def verify(src, install=None, exclude=()):
    packages = find_fleet_packages(src, set(exclude))
    files = collect_files(packages, install)
    files["scan"] = sorted(set(files["scan"]) | set(collect_docker_files(src)))
    compile_paths = files["python"] + files["installed_python"]
    compile_failures = compile_files(compile_paths)
    scan_failures = _scan_files(files["scan"])
    launch_failures, launch_loaded = load_launch_files(files["launch"])
    crlf_failures = find_crlf_scripts(packages)
    count = len(compile_failures) + len(scan_failures) + len(launch_failures) + len(crlf_failures)
    return {
        "schema_version": SCHEMA_VERSION,
        "fleet_packages": sorted(packages),
        "excluded_packages": sorted(set(exclude)),
        "py_compile": {"checked": len(compile_paths), "failures": compile_failures},
        "banned_references": {"checked": len(files["scan"]), "failures": scan_failures},
        "launch_parse": {
            "checked": len(files["launch"]),
            "failures": launch_failures,
            "loaded": launch_loaded,
        },
        "crlf_scripts": {"failures": crlf_failures},
        "failure_count": count,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="verify_fleet")
    parser.add_argument("--src", default="/ws/src")
    parser.add_argument("--install", default=None)
    parser.add_argument("--exclude", action="append", default=[])
    args = parser.parse_args(argv)
    report = verify(args.src, args.install, args.exclude)
    sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    return 1 if report["failure_count"] else 0


if __name__ == "__main__":
    sys.exit(main())
