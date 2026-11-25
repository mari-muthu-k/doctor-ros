"""Deterministic YAML and JSON text for fleet configuration artifacts.

Identical data gives byte-identical text: keys are sorted, YAML uses block
style without aliases, floats are rounded to six decimals, line endings are
LF and every document ends with one newline.
"""

from __future__ import annotations

import json
import math
from typing import Any, Mapping

import yaml

FLOAT_DECIMALS = 6


def normalize(value: Any) -> Any:
    """Return plain data with tuples as lists and rounded, sign-stable floats."""

    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("fleet artifacts cannot contain NaN or infinite numbers")
        rounded = round(value, FLOAT_DECIMALS)
        return 0.0 if rounded == 0 else rounded
    if isinstance(value, Mapping):
        return {str(key): normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(item) for item in value]
    if hasattr(value, "to_dict"):
        return normalize(value.to_dict())
    raise TypeError(f"cannot emit {type(value).__name__}")


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:  # noqa: D401 - PyYAML hook
        return True


def dump_yaml(data: Any) -> str:
    text = yaml.dump(
        normalize(data),
        Dumper=_Dumper,
        sort_keys=True,
        default_flow_style=False,
        allow_unicode=True,
        width=4096,
        line_break="\n",
    )
    return text if text.endswith("\n") else text + "\n"


def dump_json(data: Any) -> str:
    return json.dumps(normalize(data), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


__all__ = ["FLOAT_DECIMALS", "dump_json", "dump_yaml", "normalize"]
