"""Crop a board SVG to a window in board millimetres, so a picture of one place can be drawn from the whole board.

kicad-cli exports a board as an SVG of its page (``--page-size-mode 0``): the root element's ``viewBox`` starts at
``0 0`` and runs in millimetres, the same frame as the board file's coordinates (y down). Pointing the ``viewBox`` at
a window therefore shows exactly that window, and ``width`` / ``height`` set the picture's pixels. A cross marks the
window's centre, the place asked about; a picture of a whole board asks about no place, so it can leave the cross out.
An SVG whose frame is not the board's (another origin, another unit, a scale) is refused rather than cropped to the
wrong place.
"""

from __future__ import annotations

import re

__all__ = ["RenderError", "crop_svg"]

#: The root element of an SVG document, up to its closing ``>``.
_ROOT = re.compile(r"<svg\b[^>]*>")

#: A number in an attribute, with an optional unit.
_NUMBER = r"(-?[0-9]+(?:\.[0-9]+)?)"

#: How far the page's own size may differ from its viewBox and still count as millimetre for millimetre, mm.
_SAME = 1e-3

#: The centre cross: its arm as a share of the window side, and its line as a share of the arm.
_ARM = 0.04
_LINE = 0.12


class RenderError(ValueError):
    """The SVG is not a board page this module can crop: no root element, or a frame other than board millimetres."""


def crop_svg(svg: str, box: tuple[float, float, float, float], *, pixels: int, mark_centre: bool = True) -> str:
    """``svg`` showing only ``box`` (``x0, y0, x1, y1``, mm), ``pixels`` wide, with a cross at the box's centre.

    The height follows the box's shape. Only the root element's ``width``, ``height`` and ``viewBox`` change, and
    the cross is drawn last, over everything; ``mark_centre=False`` leaves it out.

    Raises:
        RenderError: no ``<svg>`` root with a ``width``, ``height`` and ``viewBox``, or a ``viewBox`` that does not
            start at ``0 0`` or does not match the page size in millimetres.

    Examples:
        >>> page = '<svg width="100mm" height="50mm" viewBox="0 0 100 50"><path d="M0 0"/></svg>'
        >>> cropped = crop_svg(page, (10.0, 10.0, 20.0, 15.0), pixels=200)
        >>> cropped[: cropped.index(">") + 1]
        '<svg width="200" height="100" viewBox="10 10 10 5">'
    """
    root = _ROOT.search(svg)
    if root is None:
        raise RenderError("no <svg> root element")
    tag = root.group(0)
    _check_frame(tag)
    x0, y0, x1, y1 = box
    wide, high = x1 - x0, y1 - y0
    if wide <= 0 or high <= 0:
        raise RenderError(f"the window ({x0:g}, {y0:g}, {x1:g}, {y1:g}) has no area")
    size = {
        "width": f"{pixels}",
        "height": f"{round(pixels * high / wide)}",
        "viewBox": f"{x0:g} {y0:g} {wide:g} {high:g}",
    }
    for name, value in size.items():
        tag = re.sub(rf'\b{name}="[^"]*"', f'{name}="{value}"', tag, count=1)
    cropped = svg[: root.start()] + tag + svg[root.end() :]
    if not mark_centre:
        return cropped
    end = cropped.rindex("</svg>")
    return cropped[:end] + _cross((x0 + x1) / 2, (y0 + y1) / 2, min(wide, high)) + cropped[end:]


def _check_frame(tag: str) -> None:
    """Refuse a root whose ``viewBox`` is not the page in millimetres from ``0 0``."""
    view = re.search(rf'\bviewBox="{_NUMBER}\s+{_NUMBER}\s+{_NUMBER}\s+{_NUMBER}"', tag)
    width = re.search(rf'\bwidth="{_NUMBER}mm"', tag)
    height = re.search(rf'\bheight="{_NUMBER}mm"', tag)
    if view is None or width is None or height is None:
        raise RenderError("the <svg> root has no viewBox and no width and height in mm: not a board page")
    left, top, wide, high = (float(view.group(i)) for i in range(1, 5))
    if abs(left) > _SAME or abs(top) > _SAME:
        raise RenderError(f"the viewBox starts at ({left:g}, {top:g}), not at the page origin: not board coordinates")
    if abs(wide - float(width.group(1))) > _SAME or abs(high - float(height.group(1))) > _SAME:
        raise RenderError("the viewBox is not the page size in mm: the board is scaled, not drawn 1:1")


def _cross(x: float, y: float, side: float) -> str:
    arm = side * _ARM
    line = arm * _LINE
    return (
        f'<g stroke="#ff00ff" stroke-width="{line:g}" fill="none">'
        f'<line x1="{x - arm:g}" y1="{y:g}" x2="{x + arm:g}" y2="{y:g}"/>'
        f'<line x1="{x:g}" y1="{y - arm:g}" x2="{x:g}" y2="{y + arm:g}"/></g>\n'
    )
