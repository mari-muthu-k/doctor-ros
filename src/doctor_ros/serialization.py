"""Small serialization helpers for structured domain result boundaries."""

from __future__ import annotations

import json
from typing import Any


def to_json(value: Any, *, indent: int | None = None) -> str:
    """Serialize domain objects through their explicit ``to_dict`` boundary."""
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    return json.dumps(value, indent=indent, sort_keys=True, default=_default)


def _default(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "__fspath__"):
        return str(value)
    raise TypeError(f"cannot serialize {type(value).__name__}")
