"""Dependency-injection ports for external operations."""

from .containers import (
    ContainerRuntime,
    DockerContainerRuntime,
    DockerRuntime,
    PodmanContainerRuntime,
    PodmanRuntime,
)
from .filesystem import FileSystem, FileSystemAdapter, FileSystemSnapshot
from .git import GitOperationError, GitRepository, GitRepositoryAdapter
from .parsers import CppParser, PythonParser, XmlParser, YamlParser
from .process import ProcessResult, ProcessRunner, SubprocessProcessRunner

__all__ = [
    "ContainerRuntime", "DockerRuntime", "DockerContainerRuntime", "PodmanRuntime", "PodmanContainerRuntime",
    "CppParser", "FileSystem", "GitRepository", "ProcessResult",
    "ProcessRunner", "SubprocessProcessRunner", "PythonParser", "XmlParser", "YamlParser",
    "FileSystemAdapter", "FileSystemSnapshot", "GitOperationError", "GitRepositoryAdapter",
]
