"""Read ``roslaunch`` commands from Docker Compose services.

A compose file that starts the same launch file once per container (one robot per
container) is the only place where the robot names are written down. The reader works
on YAML that is already parsed, so merge keys (``<<: *anchor``) are already applied.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence


_ARGUMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):=(.*)$", re.DOTALL)
_VARIABLE = re.compile(
    r"\$(?:\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)(?:(?P<operator>:?-)(?P<default>[^}]*))?\}"
    r"|(?P<plain>[A-Za-z_][A-Za-z0-9_]*))"
)


@dataclass(frozen=True)
class ComposeLaunch:
    """One compose service that runs ``roslaunch <package> <launch_file>``.

    ``arguments`` holds the ``key:=value`` tokens. A value is ``None`` when it uses a
    variable that the service environment does not define.
    """

    service: str
    package: str
    launch_file: str
    arguments: Mapping[str, str | None] = field(default_factory=dict)
    ros_master_uri: str | None = None


def _environment(service: Mapping[str, Any]) -> dict[str, str | None]:
    raw = service.get("environment")
    values: dict[str, str | None] = {}
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            values[str(key)] = None if value is None else _text(value)
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if not isinstance(item, str):
                continue
            key, separator, value = item.partition("=")
            values[key.strip()] = value if separator else None
    return values


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _resolve(value: str, environment: Mapping[str, str | None]) -> str | None:
    """Expand ``$VAR``, ``${VAR}`` and ``${VAR:-default}``; ``None`` if a variable is unknown."""
    unresolved = False

    def replace(match: re.Match[str]) -> str:
        nonlocal unresolved
        name = match.group("braced") or match.group("plain")
        operator = match.group("operator")
        default = match.group("default")
        if name in environment:
            current = environment[name]
            if current is None:
                # Listed without a value: it comes from outside the compose file.
                unresolved = True
                return ""
            if operator == ":-" and current == "":
                return default or ""
            return current
        if operator is not None:
            return default or ""
        unresolved = True
        return ""

    resolved = _VARIABLE.sub(replace, value)
    return None if unresolved else resolved


def _command_text(command: Any) -> str | None:
    if isinstance(command, str):
        return command
    if isinstance(command, Sequence) and not isinstance(command, (str, bytes)):
        return "\n".join(str(part) for part in command)
    return None


class ComposeRobotReader:
    """Find ``roslaunch`` services in parsed compose YAML.

    With ``accept_ros2`` a migrated ``ros2 launch <package> <file>`` command counts too.
    """

    def __init__(self, accept_ros2: bool = False) -> None:
        self.accept_ros2 = accept_ros2

    def read(self, data: Any, path: str = "") -> tuple[ComposeLaunch, ...]:
        services = data.get("services") if isinstance(data, Mapping) else None
        if not isinstance(services, Mapping):
            return ()
        launches: list[ComposeLaunch] = []
        for name, service in services.items():
            if not isinstance(service, Mapping):
                continue
            launch = self._service(str(name), service)
            if launch is not None:
                launches.append(launch)
        return tuple(launches)

    def _service(self, name: str, service: Mapping[str, Any]) -> ComposeLaunch | None:
        text = _command_text(service.get("command"))
        if not text:
            return None
        # Inside a compose file ``$$`` is a literal ``$`` that the container shell expands.
        text = text.replace("$$", "$")
        try:
            tokens = shlex.split(text, posix=True)
        except ValueError:
            return None
        start = next((index for index, token in enumerate(tokens) if token == "roslaunch"), None)
        if start is None and self.accept_ros2:
            start = next(
                (index + 1 for index, token in enumerate(tokens[:-1]) if token == "ros2" and tokens[index + 1] == "launch"),
                None,
            )
        if start is None:
            return None
        positional = tokens[start + 1:start + 3]
        if len(positional) < 2 or any(_ARGUMENT.match(token) for token in positional):
            return None
        environment = _environment(service)
        arguments: dict[str, str | None] = {}
        for token in tokens[start + 3:]:
            match = _ARGUMENT.match(token)
            if match is None:
                if token in {"&&", "||", ";", "|"}:
                    break
                continue
            arguments[match.group(1)] = _resolve(match.group(2), environment)
        master = environment.get("ROS_MASTER_URI")
        return ComposeLaunch(
            service=name,
            package=positional[0],
            launch_file=positional[1],
            arguments=arguments,
            ros_master_uri=_resolve(master, environment) if master else None,
        )


__all__ = ["ComposeLaunch", "ComposeRobotReader"]
