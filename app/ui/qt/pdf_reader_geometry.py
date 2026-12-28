"""Pure geometry/zoom/search math for the study PDF reader.

This module is deliberately free of any PySide6 import so it can be unit-tested
on a machine with no display and no OpenGL driver. The window in
``pdf_reader.py`` calls these helpers; the tests call them directly.
"""

from __future__ import annotations


def map_content_to_page(
    point_sizes: list[tuple[float, float]],
    viewport_width: float,
    margin_top: float,
    margin_left: float,
    margin_right: float,
    spacing: float,
    scale: float,
    x: float,
    y: float,
):
    """Map a point in the scrollable viewport content to (page, point_in_points).

    ``point_sizes`` is, per page, the PDF size in *points* (1/72 inch). ``scale``
    is pixels per point at the current zoom. Returns ``(page_index, sx, sy)`` in
    PDF points, or ``(None, None, None)`` when the point is outside every page.
    This is the math behind right-to-left-correct text selection: it finds which
    page a click landed on and converts it to document coordinates.
    """
    if scale <= 0:
        return None, None, None
    current_y = margin_top
    for index, (w_pt, h_pt) in enumerate(point_sizes):
        w_px = w_pt * scale
        h_px = h_pt * scale
        if w_px <= 0 or h_px <= 0:
            continue
        left = margin_left + max(
            0.0, (viewport_width - margin_left - margin_right - w_px) / 2.0
        )
        if current_y <= y <= current_y + h_px and left <= x <= left + w_px:
            return index, (x - left) / scale, (y - current_y) / scale
        current_y += h_px + spacing
    return None, None, None


def page_rect_to_content(
    point_sizes: list[tuple[float, float]],
    viewport_width: float,
    margin_top: float,
    margin_left: float,
    margin_right: float,
    spacing: float,
    scale: float,
    page_index: int,
    rect: tuple[float, float, float, float],
):
    """Map a rectangle in a page's PDF points to the scrollable content (px).

    The inverse of ``map_content_to_page`` for a whole rectangle: it is what
    lets the reader draw a selection highlight in the viewport, where the
    selection itself is known in document points. Returns ``(x, y, w, h)`` in
    content pixels, or ``None`` when the page does not exist or the scale is
    unusable.
    """
    if scale <= 0 or page_index < 0 or page_index >= len(point_sizes):
        return None
    top = margin_top
    for index, (w_pt, h_pt) in enumerate(point_sizes):
        if index == page_index:
            w_px = w_pt * scale
            h_px = h_pt * scale
            if w_px <= 0 or h_px <= 0:
                return None
            left = margin_left + max(
                0.0, (viewport_width - margin_left - margin_right - w_px) / 2.0
            )
            x, y, w, h = rect
            return (left + x * scale, top + y * scale, w * scale, h * scale)
        top += h_pt * scale + spacing
    return None


def ordered_points(first: tuple[float, float], second: tuple[float, float]):
    """The earlier end of a drag first: topmost line, then leftmost point.

    A selection is drawn from where the drag began to where it ended, in either
    direction; the reader needs one order so the first and last line of the
    highlight can be clipped to the drag's own two ends.
    """
    if first[1] < second[1] or (first[1] == second[1] and first[0] <= second[0]):
        return first, second
    return second, first


def zoom_after_step(factor: float, step: float, lo: float, hi: float) -> float:
    """Apply one zoom step and clamp to the allowed range."""
    return min(hi, max(lo, factor * step))


def wrap_index(index: int, total: int, delta: int = 1) -> int:
    """Move within a list of matches, wrapping around at both ends."""
    if total <= 0:
        return 0
    return (index + delta) % total
