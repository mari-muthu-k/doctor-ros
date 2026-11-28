"""Read the header of PGM map images (P5 binary and P2 ASCII)."""

from __future__ import annotations

from dataclasses import dataclass


class MapImageError(ValueError):
    """Raised when an image is not a supported, well-formed PGM."""


@dataclass(frozen=True)
class PgmHeader:
    width: int
    height: int
    max_value: int
    variant: str


def read_pgm_header(data: bytes) -> PgmHeader:
    """Parse ``P5``/``P2`` magic, width, height and max value, skipping ``#`` comments."""
    if data[:2] not in (b"P5", b"P2"):
        raise MapImageError("unsupported map image: not a PGM file (expected magic P5 or P2)")
    variant = data[:2].decode("ascii")
    position = 2
    values: list[int] = []
    while len(values) < 3:
        # Skip whitespace and comment lines between header tokens.
        while position < len(data):
            byte = data[position:position + 1]
            if byte == b"#":
                while position < len(data) and data[position:position + 1] not in (b"\n", b"\r"):
                    position += 1
            elif byte.isspace():
                position += 1
            else:
                break
        start = position
        while position < len(data) and not data[position:position + 1].isspace() and data[position:position + 1] != b"#":
            position += 1
        token = data[start:position]
        if not token:
            raise MapImageError("PGM header is truncated")
        if not token.isdigit():
            raise MapImageError(f"PGM header has a non-numeric value: {token[:20]!r}")
        values.append(int(token))
    width, height, max_value = values
    if width <= 0 or height <= 0 or not 0 < max_value <= 65535:
        raise MapImageError(f"PGM header has invalid dimensions or max value: {width}x{height}, {max_value}")
    return PgmHeader(width, height, max_value, variant)


__all__ = ["MapImageError", "PgmHeader", "read_pgm_header"]
