"""Move and turn one footprint in a ``.kicad_pcb`` text, changing only the numbers that place it.

The edit is surgical (:func:`kicad_skill.domain.sexpr.spans`): every byte outside the rewritten
numbers stays as KiCad wrote it. In a KiCad board file (measured on 10.0.8 against the PCB editor's own
``FOOTPRINT.Rotate``):

* the footprint's ``(at x y angle)`` is its origin on the board and its turn, the angle in
  (-180, 180] and left out at 0;
* pads, properties and texts keep their positions, which are relative to the footprint, but
  carry an absolute angle, which turns with the footprint (pads in [0, 360));
* drawings (lines, rectangles, arcs, polygons) are relative and unchanged;
* zones inside the footprint (keep-outs) hold board coordinates and move with it.

KiCad flips a text that reads upside down when it saves the board; this edit leaves the text at
the turned angle, so KiCad may flip it by 180 degrees on its next save. A footprint holding an
item whose placement rule is not known here (a dimension, a text box, an image, a table) is
refused rather than half-moved, and so is a locked footprint.

The turn is about the centre of the footprint's courtyard, taken in the footprint's own frame so
two quarter turns equal one half turn (fallback: the box around its drawings and pads), or about
its origin (``Pivot.ORIGIN``), which is what KiCad's rotate does to a footprint: a THT part turns
about its pad 1. Coordinates are mm, y pointing down, a positive angle counter-clockwise on screen.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.domain.sexpr import SexprError, Span, spans

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["FootprintMove", "MovedFootprint", "Pivot", "Placement", "PlacementError", "move_footprint"]

_Point = tuple[float, float]

#: Children whose placement rule this edit does not know; a footprint holding one is refused.
UNSUPPORTED = frozenset({"dimension", "fp_text_box", "image", "table", "barcode"})
#: Children whose ``(at ...)`` angle is absolute and turns with the footprint.
_TURNING = frozenset({"pad", "property", "fp_text"})
_SHAPES = frozenset({"fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve"})
_COURTYARDS = frozenset({"F.CrtYd", "B.CrtYd"})


class PlacementError(ValueError):
    """The footprint cannot be moved as asked: it is missing, ambiguous, locked or holds an unknown item."""


class Pivot(str, Enum):
    """What a footprint is turned about."""

    CENTRE = "centre"
    ORIGIN = "origin"


@dataclass(frozen=True)
class Placement:
    """A footprint's origin on the board (mm) and its turn (degrees)."""

    x: float
    y: float
    angle: float


@dataclass(frozen=True)
class FootprintMove:
    """One request to move a part: turn ``reference`` by ``rotate`` degrees about ``about``, then put it at ``to``.

    Raises:
        PlacementError: neither a position nor a turn was given, or the reference is empty.
    """

    reference: str
    to: tuple[float, float] | None = None
    rotate: float = 0.0
    about: Pivot = Pivot.CENTRE

    def __post_init__(self) -> None:
        if not self.reference.strip():
            raise PlacementError("name the footprint to move by its reference, such as R8")
        if self.to is None and self.rotate == 0:
            raise PlacementError("neither a position nor an angle was given; nothing to move")


@dataclass(frozen=True)
class MovedFootprint:
    """The board text after the move, where the footprint was and is, and the point it was turned about."""

    text: str
    reference: str
    before: Placement
    after: Placement
    pivot: _Point


def _number(value: float) -> str:
    """A board number as KiCad writes it: at most 6 decimals (1 nm), no trailing zeros, no ``-0``."""
    text = f"{round(value, 6):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


_FULL_TURN = 360.0
_HALF_TURN = 180.0


def _wrap360(angle: float) -> float:
    """``angle`` in [0, 360), KiCad's range for pads and texts."""
    return round(angle % _FULL_TURN, 6) % _FULL_TURN


def _wrap180(angle: float) -> float:
    """``angle`` in (-180, 180], KiCad's range for a footprint."""
    wrapped = _wrap360(angle)
    return wrapped - _FULL_TURN if wrapped > _HALF_TURN else wrapped


def _turn(point: _Point, angle: float, pivot: _Point = (0.0, 0.0)) -> _Point:
    """``point`` turned by ``angle`` degrees about ``pivot`` the way KiCad turns it (y down, CCW on screen)."""
    rad = math.radians(angle)
    dx, dy = point[0] - pivot[0], point[1] - pivot[1]
    return (pivot[0] + dx * math.cos(rad) + dy * math.sin(rad), pivot[1] - dx * math.sin(rad) + dy * math.cos(rad))


def _child(span: Span, head: str) -> Span | None:
    return next((item for item in span.items if item.head == head), None)


def _floats(span: Span | None) -> list[float]:
    if span is None:
        return []
    try:
        return [float(item.text) for item in span.items[1:] if not item.is_list and not item.quoted]
    except ValueError:
        raise PlacementError(f"({span.head} ...) holds something that is not a number") from None


def _reference(footprint: Span) -> str:
    for item in footprint.items:
        match [i.text for i in item.items[1:3] if not i.is_list]:
            case ["Reference", ref] if item.head == "property":
                return ref
            case ["reference", ref] if item.head == "fp_text":  # KiCad 7 and older
                return ref
            case _:
                pass
    return ""


def _find(root: Span, reference: str) -> Span:
    found = [item for item in root.items if item.head == "footprint" and _reference(item) == reference]
    if not found:
        raise PlacementError(f"the board has no footprint {reference}")
    if len(found) > 1:
        raise PlacementError(f"{len(found)} footprints are {reference}; give each part its own reference")
    return found[0]


def _check_movable(footprint: Span, reference: str) -> None:
    locked = any(not i.is_list and not i.quoted and i.text == "locked" for i in footprint.items)
    flag = _child(footprint, "locked")
    if locked or (flag is not None and [i.text for i in flag.items[1:]] == ["yes"]):
        raise PlacementError(f"{reference} is locked; unlock it in KiCad first")
    unknown = sorted({item.head for item in footprint.items} & UNSUPPORTED)
    if unknown:
        raise PlacementError(f"{reference} holds {', '.join(unknown)}, which this edit cannot place; move it in KiCad")


def _xy(span: Span | None) -> _Point | None:
    match _floats(span):
        case [x, y, *_]:
            return (x, y)
        case _:
            return None


def _shape_points(shape: Span) -> Iterator[_Point]:
    """The points that bound a drawing; an arc counts by its ends and middle, a circle by its four extremes."""
    for head in ("start", "end", "mid", "center"):
        if (point := _xy(_child(shape, head))) is not None:
            yield point
    points = _child(shape, "pts")
    for xy in points.items[1:] if points is not None else ():
        if xy.head == "xy" and (point := _xy(xy)) is not None:
            yield point
    center, end = _xy(_child(shape, "center")), _xy(_child(shape, "end"))
    if shape.head == "fp_circle" and center is not None and end is not None:
        radius = math.dist(center, end)
        for dx, dy in ((radius, 0.0), (-radius, 0.0), (0.0, radius), (0.0, -radius)):
            yield (center[0] + dx, center[1] + dy)


def _layer(shape: Span) -> str:
    layer = _child(shape, "layer")
    return layer.items[1].text if layer is not None and len(layer.items) > 1 else ""


def _outline_points(footprint: Span) -> list[_Point]:
    """The courtyard's points in the footprint's frame; without a courtyard, every drawing's and pad's."""
    shapes = [item for item in footprint.items if item.head in _SHAPES]
    courtyard = [p for s in shapes if _layer(s) in _COURTYARDS for p in _shape_points(s)]
    if courtyard:
        return courtyard
    pads = [point for item in footprint.items if item.head == "pad" and (point := _xy(_child(item, "at")))]
    return [p for s in shapes for p in _shape_points(s)] + pads


def _pivot(footprint: Span, placed: Placement, about: Pivot) -> _Point:
    points = _outline_points(footprint)
    if about is Pivot.ORIGIN or not points:
        return (placed.x, placed.y)
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    local = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
    turned = _turn(local, placed.angle)
    return (round(placed.x + turned[0], 6), round(placed.y + turned[1], 6))


def _placement(footprint: Span, reference: str) -> tuple[Placement, Span]:
    """The footprint's placement and the ``(at ...)`` list it is written in."""
    at = _child(footprint, "at")
    match _floats(at):
        case [x, y] if at is not None:
            return Placement(x=x, y=y, angle=0.0), at
        case [x, y, angle, *_] if at is not None:
            return Placement(x=x, y=y, angle=angle), at
        case _:
            raise PlacementError(f"{reference} has no (at x y) position")


def _at_text(at: Span, values: list[float]) -> str:
    return "(" + " ".join([at.items[0].text, *(_number(v) for v in values)]) + ")"


_Edit = tuple[int, int, str]


def _child_angle(at: Span, turn: float) -> _Edit | None:
    """The new ``(at x y angle)`` of a pad, property or text: its angle turned, its position kept."""
    match _floats(at):
        case [x, y]:
            angle = _wrap360(turn)
            return (at.start, at.end, _at_text(at, [x, y, angle] if angle else [x, y]))
        case [x, y, old, *_]:
            return (at.start, at.end, _at_text(at, [x, y, _wrap360(old + turn)]))
        case _:
            return None


@dataclass(frozen=True)
class _Motion:
    """A turn by ``angle`` about ``pivot``, then a shift by ``shift``: how every board point of the part moves."""

    angle: float
    pivot: _Point
    shift: _Point

    def apply(self, point: _Point) -> _Point:
        turned = _turn(point, self.angle, self.pivot)
        return (turned[0] + self.shift[0], turned[1] + self.shift[1])


def _zone_edits(footprint: Span, motion: _Motion) -> Iterator[_Edit]:
    """Zones inside a footprint hold board coordinates: every corner moves with the part."""
    for zone in (item for item in footprint.items if item.head == "zone"):
        for outline in (item for item in zone.items if item.head in ("polygon", "filled_polygon")):
            points = _child(outline, "pts")
            for xy in points.items[1:] if points is not None else ():
                if xy.head == "xy" and (point := _xy(xy)) is not None:
                    yield (xy.start, xy.end, _at_text(xy, list(motion.apply(point))))


def _child_edits(footprint: Span, turn: float) -> Iterator[_Edit]:
    if turn % _FULL_TURN == 0:
        return
    for item in footprint.items:
        at = _child(item, "at") if item.head in _TURNING else None
        if at is not None and (edit := _child_angle(at, turn)) is not None:
            yield edit


def _apply(text: str, edits: list[_Edit]) -> str:
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _new_placement(placed: Placement, *, pivot: _Point, to: _Point | None, rotate: float) -> tuple[Placement, _Motion]:
    turned = _turn((placed.x, placed.y), rotate, pivot)
    origin = to if to is not None else turned
    motion = _Motion(angle=rotate, pivot=pivot, shift=(origin[0] - turned[0], origin[1] - turned[1]))
    after = Placement(x=round(origin[0], 6), y=round(origin[1], 6), angle=_wrap180(placed.angle + rotate))
    return after, motion


def move_footprint(
    text: str, reference: str, *, to: _Point | None = None, rotate: float = 0.0, about: Pivot = Pivot.CENTRE
) -> MovedFootprint:
    """Turn footprint ``reference`` by ``rotate`` degrees about its centre (or origin), then put its origin at ``to``.

    Args:
        text: the ``.kicad_pcb`` text.
        reference: the footprint's reference designator.
        to: the new origin in mm; ``None`` leaves it where the turn puts it.
        rotate: degrees, positive counter-clockwise on screen.
        about: turn about the courtyard's centre or the footprint's origin.

    Raises:
        PlacementError: nothing to do; the footprint is missing, ambiguous, locked, holds an item
            this edit cannot place, or the text is not a whole board.

    Example:
        >>> board = '(kicad_pcb (footprint "R" (at 1 2) (property "Reference" "R1") (pad "1" smd (at 0 0))))'
        >>> move_footprint(board, "R1", rotate=90, about=Pivot.ORIGIN).text
        '(kicad_pcb (footprint "R" (at 1 2 90) (property "Reference" "R1") (pad "1" smd (at 0 0 90))))'
    """
    FootprintMove(reference=reference, to=to, rotate=rotate, about=about)  # refuses a request that moves nothing
    try:
        root = spans(text)
    except SexprError as error:
        raise PlacementError(f"the board file does not parse whole: {error}") from None
    footprint = _find(root, reference)
    _check_movable(footprint, reference)
    before, at = _placement(footprint, reference)
    pivot = _pivot(footprint, before, about)
    after, motion = _new_placement(before, pivot=pivot, to=to, rotate=rotate)
    edits = [(at.start, at.end, _at_text(at, [after.x, after.y, after.angle] if after.angle else [after.x, after.y]))]
    edits += [*_child_edits(footprint, rotate), *_zone_edits(footprint, motion)]
    return MovedFootprint(text=_apply(text, edits), reference=reference, before=before, after=after, pivot=pivot)
