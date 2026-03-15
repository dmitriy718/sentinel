"""Tests for zone geometry — point-in-polygon and line crossing."""

from sentinel.inference.zones import point_in_polygon, line_crossing_direction


def test_point_inside_polygon():
    polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    assert point_in_polygon(0.5, 0.5, polygon) is True


def test_point_outside_polygon():
    polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    assert point_in_polygon(1.5, 0.5, polygon) is False


def test_point_on_edge():
    polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    result = point_in_polygon(0.0, 0.5, polygon)
    assert isinstance(result, bool)


def test_triangle_polygon():
    polygon = [[0.2, 0.2], [0.8, 0.2], [0.5, 0.8]]
    assert point_in_polygon(0.5, 0.4, polygon) is True
    assert point_in_polygon(0.1, 0.1, polygon) is False


def test_line_crossing_enters():
    line_start = [0.0, 0.5]
    line_end = [1.0, 0.5]
    prev_pos = (0.5, 0.3)
    curr_pos = (0.5, 0.7)
    result = line_crossing_direction(prev_pos, curr_pos, line_start, line_end)
    assert result == "in"


def test_line_crossing_exits():
    line_start = [0.0, 0.5]
    line_end = [1.0, 0.5]
    prev_pos = (0.5, 0.7)
    curr_pos = (0.5, 0.3)
    result = line_crossing_direction(prev_pos, curr_pos, line_start, line_end)
    assert result == "out"


def test_no_line_crossing():
    line_start = [0.0, 0.5]
    line_end = [1.0, 0.5]
    prev_pos = (0.5, 0.3)
    curr_pos = (0.5, 0.4)
    result = line_crossing_direction(prev_pos, curr_pos, line_start, line_end)
    assert result is None
