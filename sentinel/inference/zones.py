"""Zone geometry — point-in-polygon and line crossing detection."""

from __future__ import annotations


def point_in_polygon(x: float, y: float, polygon: list[list[float]]) -> bool:
    """Ray-casting algorithm for point-in-polygon test.

    Args:
        x, y: Point coordinates (normalized 0-1).
        polygon: List of [x, y] vertices (normalized 0-1).
    """
    n = len(polygon)
    inside = False
    j = n - 1

    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]

        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i

    return inside


def _cross_product_sign(
    ax: float, ay: float, bx: float, by: float, px: float, py: float
) -> float:
    """Sign of cross product (B-A) x (P-A)."""
    return (bx - ax) * (py - ay) - (by - ay) * (px - ax)


def line_crossing_direction(
    prev_pos: tuple[float, float],
    curr_pos: tuple[float, float],
    line_start: list[float],
    line_end: list[float],
) -> str | None:
    """Detect if movement from prev_pos to curr_pos crosses a line segment.

    Returns "in", "out", or None.
    """
    lx1, ly1 = line_start
    lx2, ly2 = line_end
    px1, py1 = prev_pos
    px2, py2 = curr_pos

    d1 = _cross_product_sign(lx1, ly1, lx2, ly2, px1, py1)
    d2 = _cross_product_sign(lx1, ly1, lx2, ly2, px2, py2)
    d3 = _cross_product_sign(px1, py1, px2, py2, lx1, ly1)
    d4 = _cross_product_sign(px1, py1, px2, py2, lx2, ly2)

    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
        (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
    ):
        if d1 < 0 and d2 > 0:
            return "in"
        else:
            return "out"

    return None
