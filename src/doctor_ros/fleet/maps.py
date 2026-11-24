"""ROS map decoding and frame geometry, in pure Python.

A ROS map is a YAML file (``image``, ``resolution``, ``origin``, ``negate``,
``occupied_thresh``) next to a PGM image. Pixel row 0 is the top of the map;
``origin`` is the pose of the bottom-left pixel in the map frame. Open-RMF
coordinates of a level are its map-frame metres, so each map's resolution
and origin fix the generated coordinates.
"""

from __future__ import annotations

import math
import posixpath
from dataclasses import dataclass
from typing import Any, Mapping

import yaml


class MapError(ValueError):
    def __init__(self, code: str, message: str, path: str = ""):
        super().__init__(message)
        self.code = code
        self.path = path


@dataclass(frozen=True)
class MapInfo:
    image: str
    resolution: float
    origin: tuple[float, float, float]
    negate: int = 0
    occupied_thresh: float = 0.65


@dataclass(frozen=True)
class MapGrid:
    width: int
    height: int
    resolution: float
    origin: tuple[float, float, float]
    occupied: bytes            # one byte per cell, row-major from the top row; 1 = occupied
    map_file: str = ""

    def contains(self, row: int, col: int) -> bool:
        return 0 <= row < self.height and 0 <= col < self.width

    def is_occupied(self, row: int, col: int) -> bool:
        return self.contains(row, col) and self.occupied[row * self.width + col] == 1


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_map_yaml(text: str, path: str = "") -> MapInfo:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise MapError("map_yaml_invalid", f"the map YAML could not be parsed: {exc}", path) from exc
    if not isinstance(data, Mapping):
        raise MapError("map_yaml_invalid", "the map YAML must be a mapping", path)
    image, resolution, origin = data.get("image"), data.get("resolution"), data.get("origin")
    if not isinstance(image, str) or not image.strip():
        raise MapError("map_yaml_invalid", "the map YAML needs an image file name", path)
    if not _number(resolution) or resolution <= 0:
        raise MapError("map_yaml_invalid", "the map resolution must be a positive number", path)
    if not isinstance(origin, list) or len(origin) < 2 or not all(_number(v) for v in origin[:3]):
        raise MapError("map_yaml_invalid", "the map origin must be [x, y, yaw]", path)
    yaw = float(origin[2]) if len(origin) > 2 else 0.0
    negate = data.get("negate", 0)
    threshold = data.get("occupied_thresh", 0.65)
    if negate not in (0, 1) or not _number(threshold) or not 0 <= threshold <= 1:
        raise MapError("map_yaml_invalid", "negate must be 0 or 1 and occupied_thresh in [0, 1]", path)
    return MapInfo(image.strip(), float(resolution), (float(origin[0]), float(origin[1]), yaw), int(negate),
                   float(threshold))


def image_path(map_file: str, info: MapInfo) -> str:
    """The repository path of a map image, resolved next to its map YAML."""

    if info.image.startswith("/") or (len(info.image) > 1 and info.image[1] == ":"):
        raise MapError("map_image_outside_repository",
                       "the map image path is absolute; use a path relative to the map YAML", map_file)
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(map_file), info.image.replace("\\", "/")))
    if resolved.startswith("../") or resolved == "..":
        raise MapError("map_image_outside_repository", "the map image is outside the repository", map_file)
    return resolved


def _header(data: bytes, count: int) -> tuple[list[int], int]:
    values: list[int] = []
    index = 2
    while len(values) < count:
        while index < len(data) and data[index:index + 1].isspace():
            index += 1
        if index < len(data) and data[index:index + 1] == b"#":
            while index < len(data) and data[index:index + 1] not in (b"\n", b"\r"):
                index += 1
            continue
        start = index
        while index < len(data) and data[index:index + 1].isdigit():
            index += 1
        if start == index:
            raise ValueError("malformed PGM header")
        values.append(int(data[start:index]))
    return values, index


def decode_pgm(data: bytes, path: str = "") -> tuple[int, int, list[int]]:
    """Decode a binary (P5) or ASCII (P2) PGM to ``(width, height, samples 0..255)``."""

    magic = data[:2]
    if magic not in (b"P5", b"P2"):
        raise MapError("map_image_unsupported", "only PGM map images (P5 or P2) are supported", path)
    try:
        (width, height, maxval), index = _header(data, 3)
        if width <= 0 or height <= 0 or not 0 < maxval < 65536:
            raise ValueError("invalid PGM dimensions")
        total = width * height
        if magic == b"P5":
            size = 1 if maxval < 256 else 2
            raster_size = total * size
            # Netpbm permits one whitespace byte after maxval. Accommodate a
            # CRLF delimiter only when its LF leaves one extra byte beyond the
            # declared raster; otherwise that byte can be a valid pixel value.
            delimiter = 2 if data[index:index + 2] == b"\r\n" and len(data) - index - 1 == raster_size + 1 else 1
            raster = data[index + delimiter:]
            if len(raster) < raster_size:
                raise ValueError("PGM raster is truncated")
            if size == 1:
                raw = list(raster[:total])
            else:
                raw = [raster[2 * i] << 8 | raster[2 * i + 1] for i in range(total)]
        else:
            raw = [int(token) for token in data[index:].split()[:total]]
            if len(raw) < total:
                raise ValueError("PGM raster is truncated")
    except ValueError as exc:
        raise MapError("map_image_invalid", f"the PGM image could not be decoded: {exc}", path) from exc
    samples = raw if maxval == 255 else [round(value * 255 / maxval) for value in raw]
    return width, height, samples


def load_map(map_yaml_text: str, image_bytes: bytes, *, map_file: str = "", image: str = "") -> MapGrid:
    info = parse_map_yaml(map_yaml_text, map_file)
    width, height, samples = decode_pgm(image_bytes, image or info.image)
    occupied = bytes(
        1 if ((value / 255.0) if info.negate else ((255 - value) / 255.0)) > info.occupied_thresh else 0
        for value in samples
    )
    return MapGrid(width, height, info.resolution, info.origin, occupied, map_file)


def to_map_frame(grid: MapGrid, x: float, y: float) -> tuple[float, float]:
    """Metres from the bottom-left image corner, along the image axes."""

    ox, oy, yaw = grid.origin
    dx, dy = x - ox, y - oy
    cos, sin = math.cos(yaw), math.sin(yaw)
    return cos * dx + sin * dy, -sin * dx + cos * dy


def world_to_cell(grid: MapGrid, x: float, y: float) -> tuple[int, int]:
    mx, my = to_map_frame(grid, x, y)
    col = math.floor(mx / grid.resolution)
    row = grid.height - 1 - math.floor(my / grid.resolution)
    return row, col


def cell_to_world(grid: MapGrid, row: int, col: int) -> tuple[float, float]:
    """The map-frame centre of a cell."""

    mx = (col + 0.5) * grid.resolution
    my = (grid.height - 1 - row + 0.5) * grid.resolution
    ox, oy, yaw = grid.origin
    cos, sin = math.cos(yaw), math.sin(yaw)
    return ox + cos * mx - sin * my, oy + sin * mx + cos * my


def apply_transform(transform: Mapping[str, float], x: float, y: float) -> tuple[float, float]:
    """Map a robot map-frame point into the level frame: ``scale * R(yaw) * p + t``."""

    scale, yaw = float(transform["scale"]), float(transform["yaw"])
    cos, sin = math.cos(yaw), math.sin(yaw)
    return (scale * (cos * x - sin * y) + float(transform["tx"]),
            scale * (sin * x + cos * y) + float(transform["ty"]))


def supercover(grid: MapGrid, start: tuple[float, float], end: tuple[float, float]) -> tuple[tuple[int, int], ...]:
    """Every ``(row, col)`` cell the segment touches, including cells outside the image.

    Grid traversal in cell units; where the segment passes exactly through a
    cell corner both side neighbours are included.
    """

    x0, y0 = (value / grid.resolution for value in to_map_frame(grid, *start))
    x1, y1 = (value / grid.resolution for value in to_map_frame(grid, *end))
    cx, cy = math.floor(x0), math.floor(y0)
    ex, ey = math.floor(x1), math.floor(y1)
    dx, dy = x1 - x0, y1 - y0
    step_x = (dx > 0) - (dx < 0)
    step_y = (dy > 0) - (dy < 0)
    delta_x = abs(1.0 / dx) if dx else math.inf
    delta_y = abs(1.0 / dy) if dy else math.inf
    next_x = ((cx + 1 - x0) if dx > 0 else (x0 - cx)) * delta_x if dx else math.inf
    next_y = ((cy + 1 - y0) if dy > 0 else (y0 - cy)) * delta_y if dy else math.inf
    cells = [(cx, cy)]
    remaining = abs(ex - cx) + abs(ey - cy)
    while remaining > 0:
        if abs(next_x - next_y) < 1e-12 and remaining >= 2:
            cells.extend(((cx + step_x, cy), (cx, cy + step_y)))
            cx, cy = cx + step_x, cy + step_y
            next_x += delta_x
            next_y += delta_y
            remaining -= 2
        elif next_x < next_y:
            cx += step_x
            next_x += delta_x
            remaining -= 1
        else:
            cy += step_y
            next_y += delta_y
            remaining -= 1
        cells.append((cx, cy))
    ordered: dict[tuple[int, int], None] = {}
    for col, from_bottom in cells:
        ordered[(grid.height - 1 - from_bottom, col)] = None
    return tuple(ordered)


__all__ = [
    "MapError",
    "MapGrid",
    "MapInfo",
    "apply_transform",
    "cell_to_world",
    "decode_pgm",
    "image_path",
    "load_map",
    "parse_map_yaml",
    "supercover",
    "to_map_frame",
    "world_to_cell",
]
