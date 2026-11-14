"""Parser ports used to keep services independent from parser libraries."""

from __future__ import annotations

from typing import Any, Protocol


class PythonParser(Protocol):
    def parse(self, source: str, *, path: str = "") -> Any: ...


class CppParser(Protocol):
    def parse(self, source: str, *, path: str = "") -> Any: ...


class XmlParser(Protocol):
    def parse(self, source: str, *, path: str = "") -> Any: ...


class YamlParser(Protocol):
    def parse(self, source: str, *, path: str = "") -> Any: ...
