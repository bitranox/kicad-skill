"""What is drawn on a board's silkscreen and what its solder mask leaves open: what a label must not be printed on.

:func:`board_ink` reads both off a ``.kicad_pcb`` text, as shapes on the board: a :class:`Strip` for a line (an outline
is its lines, with nothing inside) and an :class:`Area` for what is filled. Measured on kicad-cli 10.0.8, DRC and SVG
export:

* a ``gr_text`` is printed even when its effects say ``hide``; only a footprint's text can be hidden,
* a rectangle, circle or polygon is filled by any ``fill`` but ``no`` and ``none``, hatching included; a polygon that
  names no fill is filled, the others are not,
* a drawing, a track or a zone that names a mask layer opens the mask there, alone or in one ``(layers ...)`` list with
  its copper,
* a via is open on a side only where :func:`open_sides` says so.

A text box and each cell of a table count whole, their text and border with them; a text too long for its box runs on
below it, which is not seen. A zone counts by its outline, filled or not, and a rule area not at all. A picture is not
printed. What cannot be told is named in :attr:`BoardInk.not_read`: a barcode and any item unknown here, a text with a
``${VARIABLE}`` and one in a font of the computer without its stored outline (both are still kept clear of, by the box
they have as written in KiCad's own font).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.dimension_ink import dimension_lines, dimension_pen
from kicad_skill.domain.pcb.frame import SHAPES, FootprintFrame, child, floats, footprint_frame, layer, xy
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.polygon import (
    MAX_SAGITTA,
    Box,
    Point,
    Polygon,
    convex_hull,
    flatten_arc,
    flatten_circle,
    rounded_box,
)
from kicad_skill.domain.pcb.shapes import drawing_piece, pts_corners
from kicad_skill.domain.pcb.texts import read_text, text_block

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from kicad_skill.domain.sexpr import Span

__all__ = ["Area", "BoardInk", "Shape", "Strip", "Via", "board_ink", "grown", "mask_openings", "open_sides"]

_DEFAULT_STROKE = 0.12  # KiCad's silkscreen line width for a drawing that names none
_NAMED = 2  # a text list's leading atoms: its name or kind, then what it says
_MIN_CORNERS = 3
_NOT_FILLED = frozenset({"no", "none"})
_BOARD_FRAME = FootprintFrame(origin=(0.0, 0.0), angle=0.0)
_SIDES = {"F": (Side.FRONT,), "B": (Side.BACK,), "*": tuple(Side), "F&B": tuple(Side)}
_FRAME_MARGIN = 0.8  # text heights: how far the frame of a leader's text stands off it, a little more than KiCad draws


def grown(box: Box, by: float) -> Box:
    """``box`` with every side moved out by ``by``.

    Example:
        >>> grown(Box(0, 0, 2, 1), 0.5)
        Box(x0=-0.5, y0=-0.5, x1=2.5, y1=1.5)
    """
    return Box(box.x0 - by, box.y0 - by, box.x1 + by, box.y1 + by)


@dataclass(frozen=True, slots=True)
class Strip:
    """A drawn line from ``a`` to ``b``, its ink ``half`` a stroke to each side and past its ends."""

    a: Point
    b: Point
    half: float

    @property
    def box(self) -> Box:
        """The box round its ink."""
        return grown(Box.around((self.a, self.b)), self.half)


@dataclass(frozen=True, slots=True)
class Area:
    """The inside of a filled shape. Its edge is drawn by strips of its own."""

    polygon: Polygon

    @property
    def box(self) -> Box:
        """The box round it."""
        return self.polygon.box


Shape = Strip | Area


@dataclass(frozen=True)
class Via:
    """A via's copper as a box, and the outer sides it reaches: those the mask leaves open and those it covers."""

    box: Box
    open: frozenset[Side]
    tented: frozenset[Side]


@dataclass(frozen=True)
class BoardInk:
    """What :func:`board_ink` read.

    Attributes:
        drawn: the silkscreen the board itself holds, by side.
        part_lines: the lines the parts draw on the silkscreen, by side.
        part_texts: the box of every text the parts show there, but the references, by side.
        openings: what the solder mask leaves open besides pads and vias, by side.
        vias: every via.
        not_read: items whose ink is unknown or only guessed, one entry per kind and layer (``2 x barcode on F.SilkS``).
    """

    drawn: list[tuple[Side, Shape]] = field(default_factory=list[tuple[Side, Shape]])
    part_lines: list[tuple[Side, Strip]] = field(default_factory=list[tuple[Side, Strip]])
    part_texts: list[tuple[Side, Box]] = field(default_factory=list[tuple[Side, Box]])
    openings: list[tuple[Side, Shape]] = field(default_factory=list[tuple[Side, Shape]])
    vias: tuple[Via, ...] = ()
    not_read: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Drawn:
    """One item's shapes, and what is not known about it (empty when all is)."""

    shapes: tuple[Shape, ...] = ()
    unknown: str = ""


def _layers(item: Span) -> list[str]:
    """The layers an item names, in ``(layer ...)`` or ``(layers ...)``."""
    if one := layer(item):
        return [one]
    several = child(item, "layers")
    return [i.text for i in several.items[1:] if not i.is_list] if several is not None else []


def _sides_on(names: Iterable[str], kind: str) -> frozenset[Side]:
    """The sides on which ``names`` hold a layer of ``kind`` (``SilkS``, ``Mask``, ``Cu``), wildcards read."""
    parts = (name.partition(".") for name in names)
    return frozenset(side for which, _, what in parts if what == kind for side in _SIDES.get(which, ()))


def _stroke(shape: Span) -> float:
    stroke = child(shape, "stroke")
    width = floats(child(stroke, "width")) if stroke is not None else floats(child(shape, "width"))
    return max(width[0], 0.0) if width else _DEFAULT_STROKE


def _outline(points: tuple[Point, ...], half: float, *, closed: bool) -> Iterator[Strip]:
    ends = (*points, points[0]) if closed or len(points) == 1 else points
    for a, b in pairwise(ends):
        yield Strip(a, b, half)


def _filled(polygon: Polygon, half: float = 0.0) -> tuple[Shape, ...]:
    return (Area(polygon), *_outline(polygon.points, half, closed=True))


def _is_filled(shape: Span, kind: str) -> bool:
    fill = child(shape, "fill")
    if fill is None:
        return kind == "poly"
    return not _NOT_FILLED.intersection(i.text for i in fill.items[1:])


def _drawing(item: Span, frame: FootprintFrame) -> _Drawn:
    """A line, rectangle, circle, arc, polygon or curve."""

    def place(local: tuple[float, float]) -> Point:
        return Point(*frame.to_board(local))

    kind = item.head.partition("_")[2]
    piece = drawing_piece(item, place)
    if piece is None:
        return _Drawn(unknown=item.head)
    points, half = piece.points, _stroke(item) / 2
    radius = floats(child(item, "radius"))
    if kind == "rect" and radius:
        box = rounded_box(Box.around(Point(p.x, p.y) for p in _unplaced(item)), radius[0])
        points = tuple(place((p.x, p.y)) for p in box.points)
    if kind not in {"line", "rect"} or radius:
        half += MAX_SAGITTA  # the chords of a flattened arc run this far inside it at most
    if piece.closed and len(points) >= _MIN_CORNERS and _is_filled(item, kind):
        return _Drawn(_filled(Polygon(points), half))
    return _Drawn(tuple(_outline(points, half, closed=piece.closed)))


def _unplaced(item: Span) -> tuple[Point, ...]:
    piece = drawing_piece(item)
    return piece.points if piece is not None else ()


def _user_text(item: Span) -> str | None:
    """What a text says, or ``None`` for a part's reference and for a list that says nothing."""
    atoms = [i.text for i in item.items[1:3] if not i.is_list]
    if item.head == "gr_text":
        return atoms[0] if atoms else None
    if item.head == "property":
        return atoms[1] if len(atoms) == _NAMED and atoms[0] != "Reference" else None
    if item.head == "fp_text" and len(atoms) == _NAMED and atoms[0] != "reference":
        return atoms[1]
    return None


def _text(item: Span, frame: FootprintFrame) -> _Drawn:
    """A text of the board: every line of it, knocked out of a filled box or not."""
    says = _user_text(item)
    if not says:
        return _Drawn()
    shown = read_text(item, says, frame)
    effects = child(item, "effects")
    font = child(effects, "font") if effects is not None else None
    face = child(font, "face") if font is not None else None
    cache = child(item, "render_cache")
    if face is not None and cache is not None and (outline := _cached(cache)) is not None:
        return _Drawn(_filled(outline))
    on = child(item, "layer")
    block = text_block(
        shown,
        italic=font is not None and _says_yes(font, "italic"),
        knockout=on is not None and any(i.text == "knockout" for i in on.items[2:]),
    )
    unknown = "text in a font of the computer" if face is not None else "text with a variable" if "${" in says else ""
    return _Drawn(_filled(block), unknown)


def _says_yes(item: Span, name: str) -> bool:
    flag = child(item, name)
    bare = any(not i.is_list and i.text == name for i in item.items[1:])
    return bare or (flag is not None and [i.text for i in flag.items[1:]] == ["yes"])


def _cached(cache: Span) -> Polygon | None:
    """The hull of a stored text outline."""
    points = [p for item in cache.items if item.head == "polygon" for p in pts_corners(item)]
    return convex_hull(points) if points else None


def _framed(item: Span, frame: FootprintFrame, half: float) -> _Drawn:
    """A text box or a table cell, whole."""
    start, end = xy(child(item, "start")), xy(child(item, "end"))
    corners = pts_corners(item)
    if start is not None and end is not None:
        corners = Box.around((Point(*start), Point(*end))).polygon().points
    if len(corners) < _MIN_CORNERS:
        return _Drawn(unknown=item.head)
    return _Drawn(_filled(Polygon(tuple(Point(*frame.to_board((p.x, p.y))) for p in corners)), half))


def _text_box(item: Span, frame: FootprintFrame) -> _Drawn:
    return _framed(item, frame, _stroke(item) / 2)


def _table(item: Span, frame: FootprintFrame) -> _Drawn:
    cells, border = child(item, "cells"), child(item, "border")
    half = _stroke(border) / 2 if border is not None else 0.0
    found = [_framed(c, frame, half) for c in (cells.items[1:] if cells is not None else ())]
    if not found or any(cell.unknown for cell in found):
        return _Drawn(unknown=item.head)
    return _Drawn(tuple(shape for cell in found for shape in cell.shapes))


def _dimension(item: Span, frame: FootprintFrame) -> _Drawn:
    lines = dimension_lines(item)
    if lines is None:
        return _Drawn(unknown=item.head)
    half = dimension_pen(item) / 2
    words = child(item, "gr_text")
    text = _text(words, frame) if words is not None else _Drawn()
    style = child(item, "style")
    framed = floats(child(style, "text_frame")) if style is not None else []
    shapes = text.shapes
    if framed and framed[0] > 0 and shapes and words is not None:
        shapes = _text_frame(Box.around(p for s in shapes if isinstance(s, Area) for p in s.polygon.points), half)
    return _Drawn((*(Strip(a, b, half) for a, b in lines), *shapes), text.unknown)


def _text_frame(text: Box, half: float) -> tuple[Shape, ...]:
    """The circle round a leader's text; it holds the rectangle KiCad may draw instead, but for that one's corners."""
    reach = ((text.width / 2) ** 2 + (text.height / 2) ** 2) ** 0.5
    margin = _FRAME_MARGIN * text.height
    circle = flatten_circle(text.centre, reach + margin)
    return (*_filled(grown(text, margin).polygon(), half), *_filled(circle, half))


def _zone(item: Span, _frame: FootprintFrame) -> _Drawn:
    """A zone's outline, filled; a zone inside a footprint holds board coordinates too."""
    if child(item, "keepout") is not None:
        return _Drawn()
    outline = child(item, "polygon")
    corners = pts_corners(outline) if outline is not None else ()
    return _Drawn(_filled(Polygon(corners))) if len(corners) >= _MIN_CORNERS else _Drawn(unknown=item.head)


def _track(item: Span, _frame: FootprintFrame) -> _Drawn:
    ends = [xy(child(item, head)) for head in ("start", "mid", "end")]
    points = [Point(*p) for p in ends if p is not None]
    if len(points) == len(ends):
        points = list(flatten_arc(*points))
    width = floats(child(item, "width"))
    return _Drawn(tuple(_outline(tuple(points), width[0] / 2 if width else 0.0, closed=False))) if points else _Drawn()


def _nothing(_item: Span, _frame: FootprintFrame) -> _Drawn:
    return _Drawn()


_READERS: dict[str, Callable[[Span, FootprintFrame], _Drawn]] = {
    **dict.fromkeys(("gr_line", "gr_rect", "gr_circle", "gr_arc", "gr_poly", "gr_curve", *SHAPES), _drawing),
    **dict.fromkeys(("gr_text_box", "fp_text_box"), _text_box),
    **dict.fromkeys(("segment", "arc"), _track),
    "gr_text": _text,
    "table": _table,
    "dimension": _dimension,
    "zone": _zone,
    "image": _nothing,
}


def _with_margin(shapes: Iterable[Shape], item: Span) -> Iterator[Shape]:
    """An opening's shapes, its lines widened by the mask margin the item itself names."""
    margin = max([0.0, *floats(child(item, "solder_mask_margin"))])
    for shape in shapes:
        yield replace(shape, half=shape.half + margin) if isinstance(shape, Strip) else shape


def _read_board_item(item: Span, ink: BoardInk, unknown: Counter[str]) -> None:
    names = _layers(item)
    silk, mask = _sides_on(names, "SilkS"), _sides_on(names, "Mask")
    if not silk and not mask:
        return
    reader = _READERS.get(item.head)
    drawn = reader(item, _BOARD_FRAME) if reader is not None else _Drawn(unknown=item.head)
    if drawn.unknown:
        unknown[f"{drawn.unknown} on {', '.join(names)}"] += 1
    ink.drawn.extend((side, shape) for side in Side if side in silk for shape in drawn.shapes)
    opened = tuple(_with_margin(drawn.shapes, item))
    ink.openings.extend((side, shape) for side in Side if side in mask for shape in opened)


def _read_part(footprint: Span, frame: FootprintFrame, ink: BoardInk) -> None:
    """A part's silkscreen, its reference left out, and the openings it draws in the mask."""
    for item in footprint.items:
        names = _layers(item)
        for side in _sides_on(names, "SilkS"):
            if item.head in SHAPES:
                lines = (s for s in _part_lines(item, frame))
                ink.part_lines.extend((side, line) for line in lines)
            elif item.head in {"fp_text", "property"} and (says := _user_text(item)) is not None:
                shown = read_text(item, says, frame)
                if not shown.hidden:
                    ink.part_texts.append((side, shown.ink.box))
        mask = _sides_on(names, "Mask")
        if mask and (reader := _READERS.get(item.head)) is not None:
            opened = tuple(_with_margin(reader(item, frame).shapes, item))
            ink.openings.extend((side, shape) for side in mask for shape in opened)


def _part_lines(item: Span, frame: FootprintFrame) -> Iterator[Strip]:
    piece = drawing_piece(item, lambda local: Point(*frame.to_board(local)))
    if piece is not None:
        yield from _outline(piece.points, _stroke(item) / 2, closed=piece.closed)


def _tenting(item: Span | None) -> dict[Side, bool]:
    """What a ``(tenting ...)`` list says of each side it decides: covered or not."""
    tenting = child(item, "tenting") if item is not None else None
    said: dict[Side, bool] = {}
    for side, word in ((Side.FRONT, "front"), (Side.BACK, "back")):
        flag = child(tenting, word) if tenting is not None else None
        if flag is not None and (value := [i.text for i in flag.items[1:]]) in (["yes"], ["no"]):
            said[side] = value == ["yes"]
        elif tenting is not None and any(not i.is_list and i.text == word for i in tenting.items[1:]):
            said[side] = True  # the older form: (tenting front back)
    return said


def open_sides(via: Span, setup: Span | None) -> frozenset[Side]:
    """The sides on which the solder mask leaves ``via`` open, by its own ``(tenting ...)``, else the board's.

    The board covers its vias when its ``(setup ...)`` says nothing. A ``(tenting ...)`` there covers only the sides it
    names, and ``(viasonmask yes)`` among the plot settings, from boards of KiCad 9 and older, covers none. A side the
    via leaves out, or gives as ``none``, follows the board. Measured on kicad-cli 10.0.8.

    Example:
        >>> from kicad_skill.domain.sexpr import spans
        >>> setup = spans("(setup (tenting (front yes) (back no)))")
        >>> [side.value for side in open_sides(spans("(via)"), setup)]
        ['B']
        >>> sorted(open_sides(spans("(via (tenting (front no)))"), None)) == [Side.FRONT]
        True
    """
    covered = dict.fromkeys(Side, True)
    if setup is not None and child(setup, "tenting") is not None:
        covered = {**dict.fromkeys(Side, False), **_tenting(setup)}
    plot = child(setup, "pcbplotparams") if setup is not None else None
    on_mask = child(plot, "viasonmask") if plot is not None else None
    if on_mask is not None and [i.text for i in on_mask.items[1:]] in (["yes"], ["true"]):
        covered = dict.fromkeys(Side, False)
    covered |= _tenting(via)
    return frozenset(side for side in Side if not covered[side])


def _via(item: Span, setup: Span | None) -> Via:
    where, size = Point(*(xy(child(item, "at")) or (0.0, 0.0))), floats(child(item, "size"))
    reached = _sides_on(_layers(item), "Cu")
    opened = open_sides(item, setup) & reached
    return Via(grown(Box(where.x, where.y, where.x, where.y), size[0] / 2 if size else 0.0), opened, reached - opened)


def _read_item(item: Span, ink: BoardInk, unknown: Counter[str]) -> None:
    if item.head == "footprint":
        _read_part(item, footprint_frame(item), ink)
    else:
        _read_board_item(item, ink, unknown)


def mask_openings(item: Span) -> tuple[Shape, ...]:
    """What the one board item ``item`` leaves open in the solder mask of either side, its pads not among them.

    Raises:
        FrameError: a coordinate or a size is not a number.
    """
    ink = BoardInk()
    _read_item(item, ink, Counter())
    return tuple(shape for _, shape in ink.openings)


def board_ink(root: Span) -> BoardInk:
    """What the board text ``root`` prints on its silkscreen and leaves open in its mask (see the module text).

    Raises:
        FrameError: a coordinate or a size is not a number.
    """
    ink, unknown, setup = BoardInk(), Counter[str](), child(root, "setup")
    vias: list[Via] = []
    for item in root.items:
        if item.head == "via":
            vias.append(_via(item, setup))
        else:
            _read_item(item, ink, unknown)
    return replace(ink, vias=tuple(vias), not_read=tuple(f"{n} x {what}" for what, n in sorted(unknown.items())))
