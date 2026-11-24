"""Task 5.1: ROS map decoding and frame transforms."""

from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from doctor_ros.fleet.maps import (
    MapError,
    MapGrid,
    apply_transform,
    cell_to_world,
    decode_pgm,
    image_path,
    load_map,
    parse_map_yaml,
    world_to_cell,
)
from fakes.fleet import map_yaml, pgm


def test_p2_and_p5_of_the_same_image_decode_equally():
    occupied = {(0, 0), (2, 3), (4, 1)}
    assert decode_pgm(pgm(5, 5, occupied)) == decode_pgm(pgm(5, 5, occupied, ascii=True))
    assert decode_pgm(pgm(5, 5, occupied, maxval=1000)) == decode_pgm(pgm(5, 5, occupied))


def test_p5_crlf_header_consumes_the_extra_delimiter_byte_without_shifting_occupancy():
    image = b"P5\n2 1\n255\r\n" + bytes((0, 254))

    assert decode_pgm(image) == (2, 1, [0, 254])
    grid = load_map(map_yaml(), image)
    assert grid.is_occupied(0, 0) and not grid.is_occupied(0, 1)


def test_p5_lf_header_preserves_a_first_pixel_whitespace_value():
    image = b"P5\n2 1\n255\n" + bytes((10, 254))

    assert decode_pgm(image) == (2, 1, [10, 254])


def test_occupancy_follows_negate_and_threshold():
    grid = load_map(map_yaml(), pgm(4, 3, {(1, 2)}), map_file="maps/ward.yaml")
    assert (grid.width, grid.height) == (4, 3)
    assert grid.is_occupied(1, 2) and not grid.is_occupied(0, 0)
    flipped = load_map(map_yaml(negate=1), pgm(4, 3, {(1, 2)}))
    assert not flipped.is_occupied(1, 2) and flipped.is_occupied(0, 0)
    assert not grid.is_occupied(5, 5) and not grid.contains(-1, 0)


def test_non_pgm_images_are_reported_not_skipped():
    with pytest.raises(MapError) as error:
        load_map(map_yaml("ward.png"), b"\x89PNG\r\n\x1a\nrest", map_file="maps/ward.yaml", image="maps/ward.png")
    assert error.value.code == "map_image_unsupported" and error.value.path == "maps/ward.png"
    with pytest.raises(MapError) as error:
        decode_pgm(b"P5\n4 4\n255\n\x00")
    assert error.value.code == "map_image_invalid"


def test_map_yaml_fields_and_image_paths():
    info = parse_map_yaml(map_yaml("../img/ward.pgm", 0.05, (-1.5, 2.0, 0.1)))
    assert info.resolution == 0.05 and info.origin == (-1.5, 2.0, 0.1)
    assert image_path("maps/floor/ward.yaml", info) == "maps/img/ward.pgm"
    with pytest.raises(MapError):
        image_path("maps/ward.yaml", parse_map_yaml(map_yaml("/home/user/ward.pgm")))
    with pytest.raises(MapError):
        image_path("ward.yaml", parse_map_yaml(map_yaml("../../ward.pgm")))
    with pytest.raises(MapError) as error:
        parse_map_yaml("image: a.pgm\nresolution: 0\norigin: [0, 0, 0]\n")
    assert error.value.code == "map_yaml_invalid"


def test_cell_coordinates_use_resolution_and_origin():
    grid = MapGrid(10, 10, 0.5, (-2.0, 1.0, 0.0), bytes(100))
    assert world_to_cell(grid, -2.0, 1.0) == (9, 0)
    assert world_to_cell(grid, 2.9, 5.9) == (0, 9)
    assert cell_to_world(grid, 9, 0) == (-1.75, 1.25)


def test_robot_transform_maps_into_the_level_frame():
    identity = {"tx": 0.0, "ty": 0.0, "yaw": 0.0, "scale": 1.0}
    assert apply_transform(identity, 1.5, -2.0) == (1.5, -2.0)
    x, y = apply_transform({"tx": 1.0, "ty": 2.0, "yaw": math.pi / 2, "scale": 2.0}, 1.0, 0.0)
    assert (round(x, 9), round(y, 9)) == (1.0, 4.0)


@settings(max_examples=200)
@given(
    st.floats(0.01, 1.0), st.floats(-50, 50), st.floats(-50, 50), st.floats(-math.pi, math.pi),
    st.integers(20, 200), st.integers(20, 200), st.floats(0.0, 1.0), st.floats(0.0, 1.0),
)
def test_world_cell_round_trip_is_within_half_a_cell_diagonal(resolution, ox, oy, yaw, width, height, u, v):
    """Feature: fleet-config, Property 6."""
    grid = MapGrid(width, height, resolution, (ox, oy, yaw), bytes(width * height))
    # Stay a little inside the image so float rounding at the border cannot leave it.
    mx, my = (0.001 + 0.998 * u) * width * resolution, (0.001 + 0.998 * v) * height * resolution
    x = ox + math.cos(yaw) * mx - math.sin(yaw) * my
    y = oy + math.sin(yaw) * mx + math.cos(yaw) * my
    row, col = world_to_cell(grid, x, y)
    assert grid.contains(row, col)
    cx, cy = cell_to_world(grid, row, col)
    assert math.hypot(cx - x, cy - y) <= resolution * math.sqrt(2) / 2 + 1e-9
