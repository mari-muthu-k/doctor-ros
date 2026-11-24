"""Branch-name validation shared by the CLI, MCP server and setup service."""

from __future__ import annotations

_FORBIDDEN_CHARACTERS = frozenset("~^:?*[\\")


class InvalidBranchName(ValueError):
    """Raised when a value is not a safe local Git branch name."""


def validate_branch_name(value: str) -> str:
    """Return *value* when it is a valid, option-safe local branch name.

    The checks are lexical and match ``git check-ref-format --branch`` plus a
    rejection of a leading ``-`` so a name can never be parsed as an option.
    """

    if not isinstance(value, str) or not value:
        raise InvalidBranchName(f"invalid branch name: {value!r}")
    reason = _invalid_reason(value)
    if reason is not None:
        raise InvalidBranchName(f"invalid branch name: {value!r} ({reason})")
    return value


def _invalid_reason(value: str) -> str | None:
    if value.startswith("-"):
        return "must not start with '-'"
    if value == "@":
        return "must not be '@'"
    if any(ord(char) < 0x20 or ord(char) == 0x7F or char.isspace() for char in value):
        return "must not contain whitespace or control characters"
    if any(char in _FORBIDDEN_CHARACTERS for char in value):
        return "must not contain any of ~ ^ : ? * [ \\"
    if ".." in value:
        return "must not contain '..'"
    if "@{" in value:
        return "must not contain '@{'"
    if value.endswith("/") or value.endswith("."):
        return "must not end with '/' or '.'"
    for component in value.split("/"):
        if not component:
            return "must not contain an empty path component"
        if component.startswith("."):
            return "path components must not start with '.'"
        if component.endswith(".lock"):
            return "path components must not end with '.lock'"
    return None


__all__ = ["InvalidBranchName", "validate_branch_name"]
