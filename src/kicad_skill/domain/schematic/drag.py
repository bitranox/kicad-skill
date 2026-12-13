"""Dragging wires on a finished sheet, and the geometry checks a drag must pass.

A drag moves some points of a drawing (the pins of a moved symbol, the end a label sits on) and takes
every wire end on them along, as KiCad's drag does. A wire left diagonal gets one corner. Which of its two
corners is the choice of the caller: :func:`drag_wires` reads one bit per diagonal segment from ``choice``,
bit 0 the corner that keeps the segment's original direction from its fixed end, bit 1 the other.
:func:`corner_choices` lists the choices to try, the direction-keeping ones first, at most
:data:`MAX_CORNER_CHOICES`.

The checks compare a drawing before and after a drag and report only damage the drag made, never damage
that was there before. They see what neither ERC nor the netlist sees: a diagonal wire, two wires lying on
one stretch, a wire end landing on another wire's middle (a tee nobody drew), a part body on another, and
a part leaving the frame it sat in. Each returns ``None`` when the drawing passes, else one line naming
the first damage found.

Example:
    >>> drag_wires([((0.0, 0.0), (5.08, 0.0))], {(5.08, 0.0): (5.08, 2.54)})
    [((0.0, 0.0), (5.08, 0.0)), ((5.08, 0.0), (5.08, 2.54))]
    >>> drag_wires([((0.0, 0.0), (5.08, 0.0))], {(5.08, 0.0): (5.08, 2.54)}, choice=1)
    [((0.0, 0.0), (0.0, 2.54)), ((0.0, 2.54), (5.08, 2.54))]
    >>> list(corner_choices(1)), len(corner_choices(9))
    ([0, 1], 16)
"""

from __future__ import annotations

from itertools import combinations
from typing import TYPE_CHECKING

from kicad_skill.domain.schematic.geometry import Point, inside, key
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "MAX_CORNER_CHOICES",
    "Box",
    "Segment",
    "body_overlap",
    "corner_choices",
    "diagonal_count",
    "diagonal_wire",
    "drag_wires",
    "is_diagonal",
    "left_frame",
    "wire_on_wire",
    "wire_overlap",
]

Segment = tuple[Point, Point]
Box = tuple[float, float, float, float]  # x0, y0, x1, y1 on the sheet (y down)

_CHOICE_BITS = 4
#: The most corner choices a drag tries: one bit per diagonal segment, the first four segments varied.
MAX_CORNER_CHOICES = 1 << _CHOICE_BITS
_EPS = 1e-6  # touching is not overlapping; a box edge this far outside still counts as inside


def _pos(p: Point) -> str:
    return f"({number(p[0])}, {number(p[1])})"


def _wire(w: Segment) -> str:
    return f"{_pos(w[0])}-{_pos(w[1])}"


def is_diagonal(a: Point, b: Point) -> bool:
    """True when the segment a-b is neither horizontal nor vertical."""
    a, b = key(a), key(b)
    return a[0] != b[0] and a[1] != b[1]


def _dragged(w: Segment, moves: Mapping[Point, Point]) -> Segment:
    a, b = key(w[0]), key(w[1])
    return key(moves.get(a, a)), key(moves.get(b, b))


def diagonal_count(wires: Sequence[Segment], moves: Mapping[Point, Point]) -> int:
    """How many of ``wires`` the drag ``moves`` (old point -> new point) would leave diagonal."""
    return sum(is_diagonal(*_dragged(w, moves)) for w in wires)


def corner_choices(count: int) -> range:
    """The ``choice`` values to try for ``count`` diagonal segments, all direction-keeping corners first.

    Choice 0 takes the direction-keeping corner on every segment; bit ``k`` set takes the other corner on
    the ``k``-th diagonal segment. At most :data:`MAX_CORNER_CHOICES`, so a drag with more than four
    diagonal segments varies only the first four.
    """
    return range(1 << min(count, _CHOICE_BITS))


def _corner(old: Segment, new: Segment, moves: Mapping[Point, Point], *, keep: bool) -> Point:
    """The corner for ``new``: on its fixed end's line in the original direction when ``keep``, else across."""
    a, b = key(old[0]), key(old[1])
    fixed, moved = (new[1], new[0]) if a in moves and b not in moves else new
    horizontal = a[1] == b[1]
    if horizontal == keep:
        return moved[0], fixed[1]
    return fixed[0], moved[1]


def drag_wires(wires: Sequence[Segment], moves: Mapping[Point, Point], *, choice: int = 0) -> list[Segment]:
    """``wires`` with every end in ``moves`` (old point -> new point) moved, one corner per diagonal segment.

    A wire whose ends meet is dropped; wires the drag does not reach stay as they are, in their order.

    Args:
        wires: the sheet's wire segments.
        moves: where each moved point goes; keys and values on the grid.
        choice: which corner each diagonal segment gets, one bit per segment in wire order
            (see :func:`corner_choices`).
    """
    out: list[Segment] = []
    k = 0
    for w in wires:
        new = _dragged(w, moves)
        if new[0] == new[1]:
            continue
        if not is_diagonal(*new):
            out.append(new)
            continue
        corner = key(_corner(w, new, moves, keep=not (choice >> k) & 1))
        k += 1
        out += [(new[0], corner), (corner, new[1])]
    return out


def diagonal_wire(before: Sequence[Segment], after: Sequence[Segment]) -> str | None:
    """The first wire of ``after`` that is diagonal and was not in ``before``; None: there is none."""
    old = {(key(a), key(b)) for a, b in before}
    found = next((w for w in after if is_diagonal(*w) and (key(w[0]), key(w[1])) not in old), None)
    return None if found is None else f"wire {_wire(found)} is diagonal"


def _span(w: Segment, axis: int) -> tuple[float, float]:
    return min(w[0][axis], w[1][axis]), max(w[0][axis], w[1][axis])


def _shared_stretch(w: Segment, v: Segment) -> bool:
    for line, along in ((1, 0), (0, 1)):  # both horizontal on one y, or both vertical on one x
        if w[0][line] == w[1][line] == v[0][line] == v[1][line]:
            (a0, a1), (b0, b1) = _span(w, along), _span(v, along)
            return min(a1, b1) - max(a0, b0) > _EPS
    return False


def _ordered(w: Segment) -> Segment:
    a, b = key(w[0]), key(w[1])
    return (a, b) if a <= b else (b, a)


def _overlaps(wires: Sequence[Segment]) -> set[tuple[Segment, Segment]]:
    """Each pair of wires on one stretch, ends and pair ordered; two equal wires make a pair too."""
    pairs = combinations(sorted(map(_ordered, wires)), 2)
    return {(w, v) for w, v in pairs if _shared_stretch(w, v)}


def wire_overlap(before: Sequence[Segment], after: Sequence[Segment]) -> str | None:
    """Two wires of ``after`` lying on one stretch longer than zero, a pair ``before`` did not have."""
    new = sorted(_overlaps(after) - _overlaps(before))
    if not new:
        return None
    w, v = new[0]
    return f"wires {_wire(w)} and {_wire(v)} lie on one stretch"


def _ends_on_middles(wires: Sequence[Segment]) -> set[Point]:
    keyed = [(key(a), key(b)) for a, b in wires]
    return {end for w in keyed for end in w if any(inside(end, *v) for v in keyed)}


def wire_on_wire(before: Sequence[Segment], after: Sequence[Segment], *, tee: Point | None = None) -> str | None:
    """A wire end of ``after`` on another wire's middle (a tee) at a point ``before`` had no such end.

    ``tee`` is the one point where the change means to start a tee (a flag's own wire leaving its line there).
    """
    new = sorted(_ends_on_middles(after) - _ends_on_middles(before) - ({key(tee)} if tee is not None else set()))
    return None if not new else f"a wire end lands on the middle of another wire at {_pos(new[0])}"


def _bodies_overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] - _EPS and b[0] < a[2] - _EPS and a[1] < b[3] - _EPS and b[1] < a[3] - _EPS


def _body_pairs(bodies: Mapping[str, Box]) -> set[tuple[str, str]]:
    return {(m, n) for m, n in combinations(sorted(bodies), 2) if _bodies_overlap(bodies[m], bodies[n])}


def body_overlap(before: Mapping[str, Box], after: Mapping[str, Box]) -> str | None:
    """Two part bodies of ``after`` (boxes by name) overlapping, a pair ``before`` did not have; touching is fine."""
    new = sorted(_body_pairs(after) - _body_pairs(before))
    return None if not new else f"the bodies of {new[0][0]} and {new[0][1]} overlap"


def _holds(outer: Box, inner: Box) -> bool:
    return (
        outer[0] - _EPS <= inner[0]
        and outer[1] - _EPS <= inner[1]
        and inner[2] <= outer[2] + _EPS
        and inner[3] <= outer[3] + _EPS
    )


def left_frame(before: Box, after: Box, frames: Sequence[tuple[Box, str]]) -> str | None:
    """The first of ``frames`` (box, name) that held the box ``before`` and does not hold it ``after``.

    The caller lists the block frames and the page's drawing area, so a part keeps every frame it sat in,
    and a part outside every frame keeps to the drawing area.
    """
    lost = next((name for box, name in frames if _holds(box, before) and not _holds(box, after)), None)
    return None if lost is None else f"it leaves {lost}"
