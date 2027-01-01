"""Reading a footprint's own frame out of a ``.kicad_pcb``: its numbers, its drawings and where they land on the board.

Shared by the footprint move (:mod:`kicad_skill.domain.placement`) and the board geometry reader
(:mod:`kicad_skill.domain.pcb.geometry`), so both read a footprint the same way. Everything works
on the surgical view of the text (:func:`kicad_skill.domain.sexpr.spans`).

In a KiCad board file (measured on 10.0.8): a footprint's ``(at x y angle)`` is its origin on the
board and its turn; its pads, properties and texts sit at positions relative to that origin but
carry an absolute angle; its drawings are relative; zones inside it hold board coordinates. A
footprint on the bottom side is stored already mirrored, so the same rule places it. Coordinates
are mm, y pointing down, a positive angle counter-clockwise on screen.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from kicad_skill.domain.sexpr import Span

__all__ = [
    "COURTYARD_LAYERS",
    "SHAPES",
    "XY",
    "FootprintFrame",
    "FrameError",
    "child",
    "finite_numbers",
    "floats",
    "footprint_frame",
    "is_locked",
    "layer",
    "local_centre",
    "outline_points",
    "reference",
    "shape_points",
    "turn",
    "turning_point",
    "wrap180",
    "wrap360",
    "xy",
]

XY = tuple[float, float]

#: The drawing kinds a footprint holds.
SHAPES = frozenset({"fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve"})
#: The layers a footprint's courtyard is drawn on (``B.CrtYd`` once the part is on the bottom side).
COURTYARD_LAYERS = frozenset({"F.CrtYd", "B.CrtYd"})

_FULL_TURN = 360.0
_HALF_TURN = 180.0


class FrameError(ValueError):
    """A list that must hold numbers holds something else; the message names the list."""


def wrap360(angle: float) -> float:
    """``angle`` in [0, 360), KiCad's range for pads and texts.

    Example:
        >>> wrap360(-90.0), wrap360(450.0)
        (270.0, 90.0)
    """
    return round(angle % _FULL_TURN, 6) % _FULL_TURN


def wrap180(angle: float) -> float:
    """``angle`` in (-180, 180], KiCad's range for a footprint.

    Example:
        >>> wrap180(270.0), wrap180(180.0)
        (-90.0, 180.0)
    """
    wrapped = wrap360(angle)
    return wrapped - _FULL_TURN if wrapped > _HALF_TURN else wrapped


def turn(point: XY, angle: float, pivot: XY = (0.0, 0.0)) -> XY:
    """``point`` turned by ``angle`` degrees about ``pivot`` the way KiCad turns it (y down, CCW on screen).

    Example:
        >>> [round(v, 6) for v in turn((1.0, 0.0), 90.0)]
        [0.0, -1.0]
    """
    rad = math.radians(angle)
    dx, dy = point[0] - pivot[0], point[1] - pivot[1]
    return (pivot[0] + dx * math.cos(rad) + dy * math.sin(rad), pivot[1] - dx * math.sin(rad) + dy * math.cos(rad))


def child(span: Span, head: str) -> Span | None:
    """The first item of ``span`` that is a list starting with ``head``, else ``None``."""
    return next((item for item in span.items if item.head == head), None)


def floats(span: Span | None) -> list[float]:
    """The unquoted atoms after the head of ``span`` as numbers; empty for ``None``.

    Raises:
        FrameError: one of them is not a number, or not a finite one: KiCad writes none.

    Example:
        >>> from kicad_skill.domain.sexpr import spans
        >>> floats(spans("(at 1.5 -2 90)"))
        [1.5, -2.0, 90.0]
    """
    if span is None:
        return []
    return finite_numbers(span.head, (item.text for item in span.items[1:] if not item.is_list and not item.quoted))


def finite_numbers(head: str, words: Iterable[str]) -> list[float]:
    """The ``words`` of the list ``head`` as numbers.

    Raises:
        FrameError: one of them is not a number, or not a finite one (``nan``, ``inf``, ``1e999``).
    """
    try:
        found = [float(word) for word in words]
    except ValueError:
        raise FrameError(f"({head} ...) holds something that is not a number") from None
    if not all(map(math.isfinite, found)):
        raise FrameError(f"({head} ...) holds a number that is not finite")
    return found


def reference(footprint: Span) -> str:
    """The footprint's reference designator, from its ``Reference`` property (KiCad 7: ``fp_text``)."""
    for item in footprint.items:
        match [i.text for i in item.items[1:3] if not i.is_list]:
            case ["Reference", ref] if item.head == "property":
                return ref
            case ["reference", ref] if item.head == "fp_text":  # KiCad 7 and older
                return ref
            case _:
                pass
    return ""


def is_locked(footprint: Span) -> bool:
    """The footprint is locked: a bare ``locked`` word (older boards) or ``(locked yes)``."""
    locked = any(not i.is_list and not i.quoted and i.text == "locked" for i in footprint.items)
    flag = child(footprint, "locked")
    return locked or (flag is not None and [i.text for i in flag.items[1:]] == ["yes"])


def xy(span: Span | None) -> XY | None:
    """The first two numbers of ``span`` as a point, else ``None``.

    Raises:
        FrameError: the list holds something that is not a number.
    """
    match floats(span):
        case [x, y, *_]:
            return (x, y)
        case _:
            return None


def shape_points(shape: Span) -> Iterator[XY]:
    """The points that bound a drawing; an arc counts by its ends and middle, a circle by its four extremes."""
    for head in ("start", "end", "mid", "center"):
        if (point := xy(child(shape, head))) is not None:
            yield point
    points = child(shape, "pts")
    for item in points.items[1:] if points is not None else ():
        if item.head == "xy" and (point := xy(item)) is not None:
            yield point
    center, end = xy(child(shape, "center")), xy(child(shape, "end"))
    if shape.head == "fp_circle" and center is not None and end is not None:
        radius = math.dist(center, end)
        for dx, dy in ((radius, 0.0), (-radius, 0.0), (0.0, radius), (0.0, -radius)):
            yield (center[0] + dx, center[1] + dy)


def layer(shape: Span) -> str:
    """The layer a drawing or text is on, else ``""``."""
    found = child(shape, "layer")
    return found.items[1].text if found is not None and len(found.items) > 1 else ""


def outline_points(footprint: Span) -> list[XY]:
    """The courtyard's points in the footprint's frame; without a courtyard, every drawing's and pad's."""
    shapes = [item for item in footprint.items if item.head in SHAPES]
    courtyard = [p for s in shapes if layer(s) in COURTYARD_LAYERS for p in shape_points(s)]
    if courtyard:
        return courtyard
    pads = [point for item in footprint.items if item.head == "pad" and (point := xy(child(item, "at")))]
    return [p for s in shapes for p in shape_points(s)] + pads


def local_centre(footprint: Span) -> XY | None:
    """The centre of the box around :func:`outline_points`, in the footprint's frame; ``None`` when it has none."""
    points = outline_points(footprint)
    if not points:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)


@dataclass(frozen=True)
class FootprintFrame:
    """A footprint's origin on the board and its turn: what places every relative point of it.

    Example:
        >>> [round(v, 6) for v in FootprintFrame(origin=(10.0, 20.0), angle=90.0).to_board((1.0, 0.0))]
        [10.0, 19.0]
    """

    origin: XY
    angle: float

    def to_board(self, local: XY) -> XY:
        """Where the footprint-relative point ``local`` lies on the board, rounded to 1 nm."""
        turned = turn(local, self.angle)
        return (round(self.origin[0] + turned[0], 6), round(self.origin[1] + turned[1], 6))

    def to_local(self, board: XY) -> XY:
        """The footprint-relative point that :meth:`to_board` places at ``board`` (not rounded).

        Example:
            >>> [round(v, 6) + 0.0 for v in FootprintFrame(origin=(10.0, 20.0), angle=90.0).to_local((10.0, 19.0))]
            [1.0, 0.0]
        """
        return turn((board[0] - self.origin[0], board[1] - self.origin[1]), -self.angle)


def footprint_frame(footprint: Span) -> FootprintFrame:
    """The frame of the part ``footprint``, from its own position.

    Raises:
        FrameError: it has no position, or one that is not made of numbers.
    """
    match floats(child(footprint, "at")):
        case [x, y, angle, *_]:
            return FootprintFrame(origin=(x, y), angle=angle)
        case [x, y]:
            return FootprintFrame(origin=(x, y), angle=0.0)
        case _:
            raise FrameError(f"footprint {reference(footprint) or '(no reference)'} has no (at x y) position")


def turning_point(footprint: Span, place: FootprintFrame) -> XY:
    """The board point a move turns ``footprint``, lying at ``place``, about: its :func:`local_centre`.

    Its origin when it has no outline to take a centre of.

    Example:
        >>> from kicad_skill.domain.sexpr import spans
        >>> part = spans('(footprint "R" (at 10 20 90) (fp_rect (start 0 -1) (end 4 1) (layer "F.CrtYd")))')
        >>> turning_point(part, footprint_frame(part))
        (10.0, 18.0)
    """
    local = local_centre(footprint)
    return place.origin if local is None else place.to_board(local)
