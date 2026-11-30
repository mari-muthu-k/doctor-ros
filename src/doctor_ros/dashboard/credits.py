"""Credits file: a hand-editable YAML list of spend entries kept outside the working tree."""

from __future__ import annotations

import datetime
import os
import re
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Sequence

import yaml

from doctor_ros.ports.git_layout import RepositoryNotFound, resolve_git_layout

MAX_ENTRIES = 1000
MAX_STAGE_LENGTH = 100
MAX_NOTE_LENGTH = 500
MAX_CREDITS = Decimal("999999.99")
_CENT = Decimal("0.01")
_DATE_TEXT = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

HEADER = """\
# Credits spent on this fleet's migration.
# Add one entry per line item under "entries:". Each entry has four fields:
#   date:    the day of the spend, written YYYY-MM-DD (for example "2024-01-15")
#   stage:   the migration stage or task name, 1 to 100 characters
#   credits: a number from 0 to 999999.99 with at most 2 decimal places
#   note:    optional free text, up to 500 characters
# Example:
#   - date: "2024-01-15"
#     stage: "analyze"
#     credits: 12.50
#     note: "initial scan"
"""


class CreditsWriteError(OSError):
    """The credits file could not be written; ``path`` names it."""

    def __init__(self, path: Path, message: str = ""):
        self.path = Path(path)
        super().__init__(f"cannot write credits file {self.path}" + (f": {message}" if message else ""))


@dataclass(frozen=True)
class CreditEntry:
    date: str
    stage: str
    credits: Decimal
    note: str = ""


@dataclass(frozen=True)
class CreditsReadResult:
    entries: tuple[CreditEntry, ...]
    invalid_positions: tuple[int, ...]
    total: Decimal
    parse_error: str | None
    path: Path


def credits_path_for(fleet_path: Path, fleet_id: str) -> Path:
    try:
        layout = resolve_git_layout(fleet_path)
    except (RepositoryNotFound, OSError):
        return Path.home() / ".doctor-ros" / "credits" / f"{Path(fleet_path).name}-{fleet_id}.yaml"
    base = layout.common_dir / "doctor-ros"
    if not layout.is_subfolder:
        return base / "credits.yaml"
    return base / "fleets" / layout.fleet_key / "credits.yaml"


def total_text(total: Decimal) -> str:
    return f"{total:.2f} credits"


def _date_text(value: Any) -> str | None:
    if isinstance(value, datetime.datetime):
        return None
    if isinstance(value, datetime.date):
        text = value.isoformat()
    elif isinstance(value, str):
        text = value
    else:
        return None
    if not _DATE_TEXT.match(text):
        return None
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        return None
    return text


def _credits_value(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
        if not number.is_finite() or number < 0 or number > MAX_CREDITS:
            return None
        if number != number.quantize(_CENT):
            return None
        return number.quantize(_CENT)
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _entry_from(raw: Any) -> CreditEntry | None:
    if not isinstance(raw, dict):
        return None
    date = _date_text(raw.get("date"))
    stage = raw.get("stage")
    credits = _credits_value(raw.get("credits"))
    note = raw.get("note")
    if note is None:
        note = ""
    if date is None or credits is None:
        return None
    if not isinstance(stage, str) or not 1 <= len(stage) <= MAX_STAGE_LENGTH:
        return None
    if not isinstance(note, str) or len(note) > MAX_NOTE_LENGTH:
        return None
    return CreditEntry(date, stage, credits, note)


def _quote(text: str) -> str:
    """A YAML double-quoted scalar; anything a YAML reader could mangle is escaped."""
    parts = []
    for char in text:
        code = ord(char)
        if char == '"':
            parts.append('\\"')
        elif char == "\\":
            parts.append("\\\\")
        elif 0x20 <= code <= 0x7E or (
            code >= 0xA0 and code not in (0x2028, 0x2029, 0xFEFF, 0xFFFE, 0xFFFF) and not 0xD800 <= code <= 0xDFFF
        ):
            parts.append(char)
        elif code <= 0xFFFF:
            parts.append(f"\\u{code:04x}")
        else:
            parts.append(f"\\U{code:08x}")
    return '"' + "".join(parts) + '"'


def _render(entries: Sequence[CreditEntry]) -> str:
    if not entries:
        return HEADER + "entries: []\n"
    lines = [HEADER + "entries:"]
    for entry in entries:
        lines.append(f"  - date: {_quote(entry.date)}")
        lines.append(f"    stage: {_quote(entry.stage)}")
        lines.append(f"    credits: {Decimal(entry.credits).quantize(_CENT):f}")
        lines.append(f"    note: {_quote(entry.note)}")
    return "\n".join(lines) + "\n"


class CreditsStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def ensure_exists(self) -> Path:
        if not self.path.exists():
            self._write_text(_render(()))
        return self.path

    def read(self) -> CreditsReadResult:
        empty = CreditsReadResult((), (), Decimal("0.00"), None, self.path)
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return empty
        except (OSError, UnicodeError) as exc:
            return self._failed(f"cannot read credits file {self.path}: {exc}")
        try:
            data = yaml.safe_load(text)
        except (yaml.YAMLError, ValueError) as exc:
            return self._failed(f"cannot parse credits file {self.path}: {exc}")
        if data is None:
            return empty
        if not isinstance(data, dict):
            return self._failed(f"cannot parse credits file {self.path}: top level must be a mapping with 'entries'")
        raw_entries = data.get("entries")
        if raw_entries is None:
            return empty
        if not isinstance(raw_entries, list):
            return self._failed(f"cannot parse credits file {self.path}: 'entries' must be a list")
        valid: list[CreditEntry] = []
        invalid: list[int] = []
        for position, raw in enumerate(raw_entries, start=1):
            entry = _entry_from(raw) if position <= MAX_ENTRIES else None
            if entry is None:
                invalid.append(position)
            else:
                valid.append(entry)
        total = sum((entry.credits for entry in valid), Decimal("0.00"))
        return CreditsReadResult(tuple(valid), tuple(invalid), total, None, self.path)

    def write(self, entries: Sequence[CreditEntry]) -> None:
        self._write_text(_render(entries))

    @staticmethod
    def sorted_for_display(entries: Sequence[CreditEntry]) -> list[CreditEntry]:
        return sorted(entries, key=lambda entry: entry.date, reverse=True)

    def _failed(self, message: str) -> CreditsReadResult:
        return CreditsReadResult((), (), Decimal("0.00"), message, self.path)

    def _write_text(self, text: str) -> None:
        temporary: str | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".credits-", suffix=".tmp")
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            os.replace(temporary, self.path)
            temporary = None
        except OSError as exc:
            raise CreditsWriteError(self.path, str(exc)) from exc
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass


__all__ = [
    "CreditEntry", "CreditsReadResult", "CreditsStore", "CreditsWriteError", "credits_path_for", "total_text",
]
