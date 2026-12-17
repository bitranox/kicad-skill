"""A footprint's pads as board geometry: centre, absolute angle, size, drill, net and copper outline.

A pad's ``(at x y angle)`` holds a position relative to its footprint and an absolute angle (the
footprint's turn already added in), so the centre is the footprint's frame applied to the position
and the angle is read as written. The copper outline is a polygon for clearance checks: a
rectangle for ``rect``, rounded corners for ``roundrect`` (its ``roundrect_rratio`` times the shorter
side, KiCad's 0.25 when not written) and ``oval`` (a stadium), each arc flattened within 0.01 mm; a
16-gon for ``circle``; the plain rectangle for ``trapezoid`` and ``chamfered_rect`` (not cut); and for
``custom`` the box around its anchor and its primitives. A drill ``(offset dx dy)`` moves the copper
off the hole, turned with the pad.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.board import pad_net
from kicad_skill.domain.pcb.frame import FrameError, child, floats, turn, wrap360, xy
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, regular_polygon, rounded_box
from kicad_skill.domain.pcb.shapes import drawing_piece
from kicad_skill.domain.sexpr import parse

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.frame import XY, FootprintFrame
    from kicad_skill.domain.sexpr import Span

__all__ = ["CIRCLE_SIDES", "DEFAULT_ROUNDRECT_RATIO", "PAD_SAGITTA", "PadView", "read_pad"]

#: Corners of the polygon standing in for a round pad.
CIRCLE_SIDES = 16
#: How far a flattened pad corner may fall inside the true arc, mm: pads are small, so finer than drawings.
PAD_SAGITTA = 0.01
#: Pad shapes whose outline is drawn without flattening a curve.
_EXACT_SHAPES = frozenset({"rect", "trapezoid", "custom"})
#: KiCad's corner ratio for a ``roundrect`` pad that writes none.
DEFAULT_ROUNDRECT_RATIO = 0.25


@dataclass(frozen=True)
class PadView:
    """One pad as it lies on the board.

    Attributes:
        number: the pad number (``""`` for a mounting hole).
        kind: ``thru_hole``, ``smd``, ``np_thru_hole`` or ``connect``.
        shape: ``circle``, ``rect``, ``roundrect``, ``oval``, ``trapezoid``, ``chamfered_rect`` or ``custom``.
        layers: the layers it is on, as written (``*.Cu`` stands for every copper layer).
        centre: its position on the board (the hole's position for a drilled pad), mm.
        angle: its absolute angle, degrees in [0, 360).
        size: width and height in its own frame, mm.
        drill: the hole's width and height (equal for a round hole); ``None`` without a hole.
        net: the net it is on, as KiCad shows it; ``""`` for none.
        pinfunction: the schematic pin's name, when the board carries it.
        pintype: the schematic pin's electrical type, when the board carries it.
        outline: the copper's outline on the board (see the module text for the approximation).
    """

    number: str
    kind: str
    shape: str
    layers: tuple[str, ...]
    centre: Point
    angle: float
    size: tuple[float, float]
    drill: tuple[float, float] | None
    net: str
    pinfunction: str
    pintype: str
    outline: Polygon

    @property
    def is_copper(self) -> bool:
        """It has copper: a paste-only pad (a tab's paste windows) or a bare mask opening has none."""
        return any(layer.endswith(".Cu") for layer in self.layers)

    @property
    def outline_slack(self) -> float:
        """How far the true copper may reach past ``outline``, mm.

        A curve is flattened with its corners on it, so the true curve bulges past the flat sides: a circle by
        ``r (1 - cos(pi / sides))``, a rounded corner by at most ``PAD_SAGITTA``. Straight-sided copper is exact, and a
        custom pad's outline is the box around all its primitives, which never falls short of them.

        Example:
            >>> outline = Box(0, 0, 1, 1).polygon()
            >>> pad = PadView("1", "smd", "rect", ("F.Cu",), Point(0, 0), 0.0, (1, 1), None, "", "", "", outline)
            >>> pad.outline_slack
            0.0
        """
        if self.shape == "circle":
            return self.size[0] / 2 * (1 - math.cos(math.pi / CIRCLE_SIDES))
        return 0.0 if self.shape in _EXACT_SHAPES else PAD_SAGITTA


def _atom(span: Span, index: int) -> str:
    return span.items[index].text if len(span.items) > index and not span.items[index].is_list else ""


def _text_child(span: Span, head: str) -> str:
    found = child(span, head)
    return _atom(found, 1) if found is not None else ""


def _size(pad: Span) -> tuple[float, float]:
    match floats(child(pad, "size")):
        case [width, height, *_]:
            return (width, height)
        case [width]:
            return (width, width)
        case _:
            return (0.0, 0.0)


def _at(pad: Span) -> tuple[XY, float]:
    """The pad's position relative to its footprint, and its absolute angle (0 when not written)."""
    match floats(child(pad, "at")):
        case [x, y, angle, *_]:
            return (x, y), wrap360(angle)
        case [x, y]:
            return (x, y), 0.0
        case _:
            return (0.0, 0.0), 0.0


def _drill(pad: Span) -> tuple[tuple[float, float] | None, XY]:
    """The hole's size and the offset of the copper from it; ``(drill oval 2.1 1.8)`` is a slot."""
    drill = child(pad, "drill")
    if drill is None:
        return None, (0.0, 0.0)
    try:
        numbers = [float(i.text) for i in drill.items[1:] if not i.is_list and not i.quoted and i.text != "oval"]
    except ValueError:
        raise FrameError("(drill ...) holds something that is not a number") from None
    offset = xy(child(drill, "offset")) or (0.0, 0.0)
    match numbers:
        case [width, height, *_]:
            return (width, height), offset
        case [width]:
            return (width, width), offset
        case _:
            return None, offset


def _custom_box(pad: Span, size: tuple[float, float]) -> Box:
    """The box, in the pad's own frame, around a custom pad's anchor and every primitive drawing."""
    points = [Point(-size[0] / 2, -size[1] / 2), Point(size[0] / 2, size[1] / 2)]
    primitives = child(pad, "primitives")
    for shape in primitives.items[1:] if primitives is not None else ():
        piece = drawing_piece(shape) if shape.is_list else None
        points.extend(piece.points if piece is not None else ())
    return Box.around(points)


def _own_box(pad: Span, shape: str, size: tuple[float, float]) -> Box:
    """The copper's box in the pad's own frame, centred on the copper."""
    if shape == "custom":
        return _custom_box(pad, size)
    return Box(-size[0] / 2, -size[1] / 2, size[0] / 2, size[1] / 2)


def _corner_radius(pad: Span, shape: str, size: tuple[float, float]) -> float:
    if shape == "oval":
        return min(size) / 2
    if shape != "roundrect":
        return 0.0
    ratio = floats(child(pad, "roundrect_rratio"))
    return (ratio[0] if ratio else DEFAULT_ROUNDRECT_RATIO) * min(size)


def _outline(pad: Span, shape: str, copper: Point, angle: float) -> Polygon:
    size = _size(pad)
    if shape == "circle":
        return regular_polygon(copper, size[0] / 2, CIRCLE_SIDES)
    rounded = rounded_box(_own_box(pad, shape, size), _corner_radius(pad, shape, size), sagitta=PAD_SAGITTA)
    corners = (turn((p.x, p.y), angle) for p in rounded.points)
    return Polygon(tuple(Point(round(copper.x + x, 6), round(copper.y + y, 6)) for x, y in corners))


def _net(text: str, pad: Span) -> str:
    """The pad's net, read by the board netlist's own pad reader on this pad's text."""
    tree = parse(text[pad.start : pad.end]).tree
    return pad_net(tree) if isinstance(tree, list) else ""


def read_pad(text: str, pad: Span, frame: FootprintFrame) -> PadView:
    """The pad ``pad`` of the board ``text`` placed by its footprint's ``frame``.

    Raises:
        FrameError: a number of the pad is not a number.
    """
    local, angle = _at(pad)
    centre = Point(*frame.to_board(local))
    drill, offset = _drill(pad)
    shift = turn(offset, angle)
    copper = Point(centre.x + shift[0], centre.y + shift[1])
    layers = child(pad, "layers")
    return PadView(
        number=_atom(pad, 1),
        kind=_atom(pad, 2),
        shape=_atom(pad, 3),
        layers=tuple(i.text for i in layers.items[1:]) if layers is not None else (),
        centre=centre,
        angle=angle,
        size=_size(pad),
        drill=drill,
        net=_net(text, pad),
        pinfunction=_text_child(pad, "pinfunction"),
        pintype=_text_child(pad, "pintype"),
        outline=_outline(pad, _atom(pad, 3), copper, angle),
    )
