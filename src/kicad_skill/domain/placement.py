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
about its pad 1. A group of parts turns as one rigid piece: about the first part's centre (:func:`turn_group`, a
part and its caps) or about the centre of the box around all their courtyards (:func:`turn_block`). Coordinates are
mm, y pointing down, a positive angle counter-clockwise on screen.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb import frame
from kicad_skill.domain.sexpr import SexprError, Span, spans

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

__all__ = [
    "FootprintMove",
    "MovedFootprint",
    "Pivot",
    "Placement",
    "PlacementError",
    "RigidMotion",
    "joint_centre",
    "move_footprint",
    "point_text",
    "require_finite",
    "shift_group",
    "turn_block",
    "turn_group",
]

_Point = tuple[float, float]

#: Children whose placement rule this edit does not know; a footprint holding one is refused.
UNSUPPORTED = frozenset({"dimension", "fp_text_box", "image", "table", "barcode"})
#: Children whose ``(at ...)`` angle is absolute and turns with the footprint.
_TURNING = frozenset({"pad", "property", "fp_text"})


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


def require_finite(what: str, *numbers: float) -> None:
    """Refuse a move by a number that is none or has no end: written to a board, no program can read it.

    Args:
        what: what is moved, as the message names it.
        numbers: the position or shift, and the angle, of the move.

    Raises:
        PlacementError: one of ``numbers`` is ``nan`` or infinite.

    Example:
        >>> require_finite("R5", 1.0, 2.5)
        >>> require_finite("R5", float("nan"), 9)
        Traceback (most recent call last):
        ...
        kicad_skill.domain.placement.PlacementError: the numbers of the move of R5 are not all finite numbers: nan, 9
    """
    if not all(math.isfinite(number) for number in numbers):
        given = ", ".join(f"{number:g}" for number in numbers)
        raise PlacementError(f"the numbers of the move of {what} are not all finite numbers: {given}")


@dataclass(frozen=True)
class FootprintMove:
    """One request to move a part: turn ``reference`` by ``rotate`` degrees about ``about``, then put it at ``to``.

    Raises:
        PlacementError: neither a position nor a turn was given, a number of them is not finite, or the reference is
            empty.
    """

    reference: str
    to: tuple[float, float] | None = None
    rotate: float = 0.0
    about: Pivot = Pivot.CENTRE

    def __post_init__(self) -> None:
        if not self.reference.strip():
            raise PlacementError("name the footprint to move by its reference, such as R8")
        require_finite(self.reference, *(self.to or ()), self.rotate)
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


def _find(root: Span, reference: str) -> Span:
    return _pick(_footprints(root), reference)


def _footprints(root: Span) -> dict[str, list[Span]]:
    """Every footprint on the board under its reference, in one pass over the board.

    A block turn looks up each of its parts here, so a block of n parts reads the footprints once rather than n
    times; a scan per part made the turn's cost grow with the part count on top of the one parse.
    """
    index: dict[str, list[Span]] = {}
    for item in root.items:
        if item.head == "footprint":
            index.setdefault(frame.reference(item), []).append(item)
    return index


def _pick(index: Mapping[str, Sequence[Span]], reference: str) -> Span:
    found = index.get(reference, ())
    if not found:
        raise PlacementError(f"the board has no footprint {reference}")
    if len(found) > 1:
        raise PlacementError(f"{len(found)} footprints are {reference}; give each part its own reference")
    return found[0]


def _check_movable(footprint: Span, reference: str) -> None:
    if frame.is_locked(footprint):
        raise PlacementError(f"{reference} is locked; unlock it in KiCad first")
    unknown = sorted({item.head for item in footprint.items} & UNSUPPORTED)
    if unknown:
        raise PlacementError(f"{reference} holds {', '.join(unknown)}, which this edit cannot place; move it in KiCad")


def _pivot(footprint: Span, placed: Placement, about: Pivot) -> _Point:
    origin = (placed.x, placed.y)
    if about is Pivot.ORIGIN:
        return origin
    return frame.turning_point(footprint, frame.FootprintFrame(origin, placed.angle))


def _placement(footprint: Span, reference: str) -> tuple[Placement, Span]:
    """The footprint's placement and the ``(at ...)`` list it is written in."""
    at = frame.child(footprint, "at")
    match frame.floats(at):
        case [x, y] if at is not None:
            return Placement(x=x, y=y, angle=0.0), at
        case [x, y, angle, *_] if at is not None:
            return Placement(x=x, y=y, angle=angle), at
        case _:
            raise PlacementError(f"{reference} has no (at x y) position")


def _at_text(at: Span, values: list[float]) -> str:
    return "(" + " ".join([at.items[0].text, *(_number(v) for v in values)]) + ")"


_Edit = tuple[int, int, str]


def point_text(at: Span, point: _Point) -> str:
    """The list ``at`` (``(at ...)``, ``(start ...)``, ``(xy ...)``) with ``point`` in place of its numbers."""
    return _at_text(at, list(point))


def _child_angle(at: Span, turn: float) -> _Edit | None:
    """The new ``(at x y angle)`` of a pad, property or text: its angle turned, its position kept."""
    match frame.floats(at):
        case [x, y]:
            angle = frame.wrap360(turn)
            return (at.start, at.end, _at_text(at, [x, y, angle] if angle else [x, y]))
        case [x, y, old, *_]:
            return (at.start, at.end, _at_text(at, [x, y, frame.wrap360(old + turn)]))
        case _:
            return None


@dataclass(frozen=True)
class RigidMotion:
    """A turn by ``angle`` about ``pivot``, then a shift by ``shift``: how every board point of a moved piece moves."""

    angle: float
    pivot: _Point
    shift: _Point

    def apply(self, point: _Point) -> _Point:
        turned = frame.turn(point, self.angle, self.pivot)
        return (turned[0] + self.shift[0], turned[1] + self.shift[1])


def _zone_edits(footprint: Span, motion: RigidMotion) -> Iterator[_Edit]:
    """Zones inside a footprint hold board coordinates: every corner moves with the part."""
    for zone in (item for item in footprint.items if item.head == "zone"):
        for outline in (item for item in zone.items if item.head in ("polygon", "filled_polygon")):
            points = frame.child(outline, "pts")
            for xy in points.items[1:] if points is not None else ():
                if xy.head == "xy" and (point := frame.xy(xy)) is not None:
                    yield (xy.start, xy.end, _at_text(xy, list(motion.apply(point))))


def _child_edits(footprint: Span, turn: float) -> Iterator[_Edit]:
    if turn % _FULL_TURN == 0:
        return
    for item in footprint.items:
        at = frame.child(item, "at") if item.head in _TURNING else None
        if at is not None and (edit := _child_angle(at, turn)) is not None:
            yield edit


def _apply(text: str, edits: list[_Edit]) -> str:
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _new_placement(
    placed: Placement, *, pivot: _Point, to: _Point | None, rotate: float
) -> tuple[Placement, RigidMotion]:
    turned = frame.turn((placed.x, placed.y), rotate, pivot)
    origin = to if to is not None else turned
    motion = RigidMotion(angle=rotate, pivot=pivot, shift=(origin[0] - turned[0], origin[1] - turned[1]))
    after = Placement(x=round(origin[0], 6), y=round(origin[1], 6), angle=frame.wrap180(placed.angle + rotate))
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
    request = FootprintMove(reference=reference, to=to, rotate=rotate, about=about)  # refuses one that moves nothing
    return _moved(text, request)


def _root(text: str) -> Span:
    """The board ``text`` parsed.

    Raises:
        PlacementError: the text does not parse whole.
    """
    try:
        return spans(text)
    except SexprError as error:
        raise PlacementError(f"the board file does not parse whole: {error}") from None


def _moved(text: str, request: FootprintMove, *, centre: _Point | None = None) -> MovedFootprint:
    """The move done on ``text``; ``centre`` is a board point to turn about in place of ``request.about``."""
    root = _root(text)
    try:
        return _move(text, _find(root, request.reference), request, centre)
    except frame.FrameError as error:
        raise PlacementError(str(error)) from None


def _move(text: str, footprint: Span, request: FootprintMove, centre: _Point | None) -> MovedFootprint:
    _check_movable(footprint, request.reference)
    before, at = _placement(footprint, request.reference)
    pivot = centre if centre is not None else _pivot(footprint, before, request.about)
    after, motion = _new_placement(before, pivot=pivot, to=request.to, rotate=request.rotate)
    edits = _edits(footprint, at, after, motion)
    return MovedFootprint(
        text=_apply(text, edits), reference=request.reference, before=before, after=after, pivot=pivot
    )


def _edits(footprint: Span, at: Span, after: Placement, motion: RigidMotion) -> list[_Edit]:
    """The edits that put ``footprint`` at ``after``: its ``(at ...)``, its children's angles, its zones' corners."""
    origin = (at.start, at.end, _at_text(at, [after.x, after.y, after.angle] if after.angle else [after.x, after.y]))
    return [origin, *_child_edits(footprint, motion.angle), *_zone_edits(footprint, motion)]


def turn_group(text: str, reference: str, rotate: float, *, along: Sequence[str] = ()) -> MovedFootprint:
    """Turn ``reference`` about its centre and the parts ``along`` about that same point, as one rigid group.

    A part that keeps its decoupling caps at its pins turns with them: each cap keeps its place and side relative
    to the part. The result is the first part's move, its text holding the whole group's.

    Raises:
        PlacementError: one of the parts cannot be moved (missing, ambiguous, locked, holding an unknown item);
            nothing is turned then.

    Example:
        >>> board = (
        ...     '(kicad_pcb (footprint "R" (at 0 0) (property "Reference" "R1") (pad "1" smd (at 0 0)))'
        ...     ' (footprint "C" (at 2 0) (property "Reference" "C1") (pad "1" smd (at 0 0))))'
        ... )
        >>> turned = turn_group(board, "R1", 180, along=["C1"]).text
        >>> '(footprint "C" (at -2 0 180)' in turned
        True
    """
    moved = move_footprint(text, reference, rotate=rotate)
    group = moved.text
    for member in along:
        group = _moved(group, FootprintMove(reference=member, rotate=rotate), centre=moved.pivot).text
    return replace(moved, text=group)


def turn_block(text: str, references: Sequence[str], rotate: float) -> str:
    """Turn the parts ``references`` by ``rotate`` degrees as one rigid group about the centre of their joint box.

    The box holds every part's courtyard as it lies on the board (a part without one counts by its drawings and
    pads, as :func:`move_footprint` finds its centre); each part keeps its place and turn relative to the others. A
    part named twice is turned once.

    Raises:
        PlacementError: no part is named, the turn is a whole number of full turns, or a part cannot be moved
            (missing, ambiguous, locked, holding an unknown item); nothing is turned then.

    Example:
        >>> board = (
        ...     '(kicad_pcb (footprint "R" (at 0 0) (property "Reference" "R1") (pad "1" smd (at 0 0)))'
        ...     ' (footprint "R" (at 4 0) (property "Reference" "R2") (pad "1" smd (at 0 0))))'
        ... )
        >>> turned = turn_block(board, ["R1", "R2"], 180)
        >>> '(footprint "R" (at 4 0 180)' in turned, '(footprint "R" (at 0 0 180)' in turned
        (True, True)
    """
    if not references:
        raise PlacementError("a block turn names no part")
    if rotate % _FULL_TURN == 0:
        raise PlacementError(f"a turn of {rotate:g} degrees leaves every part as it was; nothing to turn")
    # One parse for the whole group: the edits of different footprints never overlap, so they apply together, and a
    # block of n parts costs one read of the board rather than n.
    root = _root(text)
    try:
        # Keyed by reference, so a part named twice is found, and turned, once.
        index = _footprints(root)
        found = {reference: _pick(index, reference) for reference in references}
        centre = _joint_centre(found)
        edits = [edit for reference, footprint in found.items() for edit in _turn(footprint, reference, rotate, centre)]
    except frame.FrameError as error:
        raise PlacementError(str(error)) from None
    return _apply(text, edits)


def joint_centre(text: str, references: Sequence[str]) -> _Point:
    """The point :func:`turn_block` turns ``references`` about: the centre of the box around their courtyards.

    Raises:
        PlacementError: a part is missing or ambiguous, or the text is not a whole board.
    """
    index = _footprints(_root(text))
    try:
        return _joint_centre({reference: _pick(index, reference) for reference in references})
    except frame.FrameError as error:
        raise PlacementError(str(error)) from None


def _joint_centre(footprints: Mapping[str, Span]) -> _Point:
    """The centre of the box around the courtyards of ``footprints`` as they lie on the board, rounded to 1 nm."""
    points: list[_Point] = []
    for reference, footprint in footprints.items():
        placed, _ = _placement(footprint, reference)
        place = frame.FootprintFrame(origin=(placed.x, placed.y), angle=placed.angle)
        points += [place.to_board(p) for p in frame.outline_points(footprint)] or [(placed.x, placed.y)]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (round((min(xs) + max(xs)) / 2, 6), round((min(ys) + max(ys)) / 2, 6))


def _turn(footprint: Span, reference: str, rotate: float, centre: _Point) -> list[_Edit]:
    """The edits turning ``footprint`` by ``rotate`` degrees about the board point ``centre``.

    Raises:
        PlacementError: the footprint is locked or holds an item this edit cannot place.
    """
    _check_movable(footprint, reference)
    before, at = _placement(footprint, reference)
    after, motion = _new_placement(before, pivot=centre, to=None, rotate=rotate)
    return _edits(footprint, at, after, motion)


def shift_group(text: str, references: Sequence[str], by: _Point) -> str:
    """Shift each part of ``references`` by ``by`` mm, its turn kept: the group moves as one piece, a part named twice
    once.

    Raises:
        PlacementError: ``by`` is no shift, or one of the parts cannot be moved; nothing is shifted then.

    Example:
        >>> board = '(kicad_pcb (footprint "R" (at 1 2) (property "Reference" "R1") (pad "1" smd (at 0 0))))'
        >>> shift_group(board, ["R1"], (0.5, -2))
        '(kicad_pcb (footprint "R" (at 1.5 0) (property "Reference" "R1") (pad "1" smd (at 0 0))))'
    """
    if by == (0, 0):
        raise PlacementError("a shift of (0, 0) mm moves nothing")
    # one parse for the whole group, as in turn_block
    index = _footprints(_root(text))
    try:
        found = {reference: _pick(index, reference) for reference in references}
        return _apply(text, [edit for reference, part in found.items() for edit in _shift(part, reference, by)])
    except frame.FrameError as error:
        raise PlacementError(str(error)) from None


def _shift(footprint: Span, reference: str, by: _Point) -> list[_Edit]:
    """The edits shifting ``footprint`` by ``by`` mm.

    Raises:
        PlacementError: the footprint is locked or holds an item this edit cannot place.
    """
    _check_movable(footprint, reference)
    before, at = _placement(footprint, reference)
    after, motion = _new_placement(
        before, pivot=(before.x, before.y), to=(before.x + by[0], before.y + by[1]), rotate=0
    )
    return _edits(footprint, at, after, motion)
