"""Read packaged web assets (``doctor_ros/web/*``) through importlib.resources."""

from __future__ import annotations

import re
from importlib import resources

_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
}


def read_web_asset(name: str) -> bytes | None:
    """Return the asset bytes, or ``None`` for a bad name or a missing asset."""
    if not _NAME.fullmatch(name) or name.startswith("."):
        return None
    try:
        return resources.files("doctor_ros").joinpath("web", name).read_bytes()
    except (OSError, ModuleNotFoundError, ValueError):
        return None


def content_type_of(name: str) -> str:
    suffix = name[name.rfind("."):].lower() if "." in name else ""
    return CONTENT_TYPES.get(suffix, "application/octet-stream")


__all__ = ["content_type_of", "read_web_asset"]
