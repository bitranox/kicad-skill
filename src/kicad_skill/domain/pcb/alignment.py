"""How calm a placement looks: how many straight lines hold its parts, and what stands out of them.

:func:`alignment_figure` counts four things and adds them up; fewer is calmer:

1. the straight lines, level or upright, that hold every part, a part on its own being a line too;
2. for each kind of part, the lines it takes beyond its first;
3. the parts turned otherwise than most of their kind;
4. the places in a line where three neighbours of one kind stand unevenly.

A line is taken where it holds the most parts not yet held, so the count is what one sees at once, not the least there
could be. Parts that stand for what they are (:func:`~kicad_skill.domain.pcb.part_kinds.like_no_other`) are left out: no
row can hold a mounting hole or a connector at the edge. A locked part counts. The order of the footprints in the file
changes nothing.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.lint_support import part_names
from kicad_skill.domain.pcb.part_kinds import (
    has_two_ends,
    like_no_other,
    net_faces,
    part_kind,
    part_order,
    polarity,
)
from kicad_skill.domain.pcb.polygon import EPSILON

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.part_kinds import PartKind
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["AlignmentFigure", "alignment_figure"]

_IN_LINE = 0.1  # mm between the middles of two parts across a line
_REACH = 5.0  # mm between the courtyards of two neighbours of a line
_EVEN = 0.25  # mm by which two gaps of a row may differ
_HALF_TURN = 180
_FULL_TURN = 360


@dataclass(frozen=True)
class AlignmentFigure:
    """How calm a placement is, and what makes it less so. Parts are named as ``part_names`` names them.

    Attributes:
        rows: the lines of two and more parts, each from left to right or from top to bottom.
        alone: the parts no line holds with another, sorted.
        more_lines: the lines the kinds take beyond one each, in all.
        turned: the parts turned otherwise than most of their kind, sorted.
        uneven: three neighbours of one kind in a row whose two gaps differ.
        opposed: neighbours in a row, two parts of one footprint, that have a net on opposite sides. Not in ``total``.
        looks_away: polar parts that look another way than most of their letters in the row, sorted. Not in ``total``.
    """

    rows: tuple[tuple[str, ...], ...]
    alone: tuple[str, ...]
    more_lines: int
    turned: tuple[str, ...]
    uneven: tuple[tuple[str, str, str], ...]
    opposed: tuple[tuple[str, str], ...]
    looks_away: tuple[str, ...]

    @property
    def lines(self) -> int:
        """The straight lines that hold every part."""
        return len(self.rows) + len(self.alone)

    @property
    def total(self) -> int:
        """The figure: lower is calmer."""
        return self.lines + self.more_lines + len(self.turned) + len(self.uneven)


def alignment_figure(board: BoardGeometry, roles: Roles, hot: Collection[str]) -> AlignmentFigure:
    """How calm ``board`` looks.

    Args:
        board: the placed board.
        roles: its roles; the heat sources among them are not asked, ``hot`` is.
        hot: the hot parts, as :func:`~kicad_skill.domain.pcb.laid_cooling.heat_parts` tells them.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> from kicad_skill.domain.pcb.roles import derive_roles
        >>> part = '''(footprint "Lib:R" (layer "F.Cu") (at {at}) (property "Reference" "{ref}" (at 0 0))
        ...   (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd")))'''
        >>> parts = [part.format(ref=ref, at=at) for ref, at in (("R1", "5 5"), ("R2", "8 5"), ("R3", "11 9"))]
        >>> board = read_board(f"(kicad_pcb {' '.join(parts)})")
        >>> figure = alignment_figure(board, derive_roles(board), hot=())
        >>> figure.rows, figure.alone, figure.more_lines, figure.total
        ((('R1', 'R2'),), ('R3',), 1, 3)
    """
    parts = _parts(board, roles, hot)
    held = _lines(parts)
    kinds = _by_kind(parts)
    return AlignmentFigure(
        rows=tuple(tuple(part.name for part in line.parts) for line in held if len(line.parts) > 1),
        alone=tuple(sorted(line.parts[0].name for line in held if len(line.parts) == 1)),
        more_lines=sum(len(_lines(members)) - 1 for members in kinds),
        turned=tuple(sorted(part.name for members in kinds for part in _turned(members))),
        uneven=tuple(places for line in held for places in _uneven(line)),
        opposed=tuple(
            (one.name, other.name) for line in held for one, other in pairwise(line.parts) if _opposed(one, other)
        ),
        looks_away=tuple(sorted(part.name for line in held for part in _looking_away(line.parts))),
    )


@dataclass(frozen=True)
class _Part:
    """One part that counts. ``number`` is its place in an order that does not follow the file."""

    number: int
    name: str
    footprint: FootprintView
    kind: PartKind | None
    low: tuple[float, float]  # left and top of the courtyard's box
    high: tuple[float, float]  # right and bottom

    def middle(self, axis: int) -> float:
        return (self.low[axis] + self.high[axis]) / 2

    @property
    def turn(self) -> int:
        return round(self.footprint.angle) % (_FULL_TURN if has_two_ends(self.footprint) else _HALF_TURN)


@dataclass(frozen=True)
class _Line:
    axis: int  # 0 for a level line, 1 for an upright one
    parts: tuple[_Part, ...]

    @property
    def numbers(self) -> tuple[int, ...]:
        return tuple(part.number for part in self.parts)


def _parts(board: BoardGeometry, roles: Roles, hot: Collection[str]) -> tuple[_Part, ...]:
    odd = like_no_other(board, roles, hot)
    bulk = frozenset(dec.capacitor for dec in roles.decoupling if dec.bulk)
    named = sorted(zip(board.footprints, part_names(board), strict=True), key=lambda pair: part_order(pair[0]))
    counted = [(footprint, name) for footprint, name in named if footprint.reference not in odd]
    return tuple(
        _Part(number, name, footprint, part_kind(footprint, bulk), (box.x0, box.y0), (box.x1, box.y1))
        for number, (footprint, name) in enumerate(counted)
        for box in (footprint.courtyard_box,)
    )


def _by_kind(parts: Iterable[_Part]) -> list[tuple[_Part, ...]]:
    found: dict[PartKind, list[_Part]] = {}
    for part in parts:
        if part.kind is not None:
            found.setdefault(part.kind, []).append(part)
    return [tuple(found[kind]) for kind in sorted(found)]


# --- lines ---------------------------------------------------------------------------------------


def _lines(parts: Sequence[_Part]) -> list[_Line]:
    """Lines that hold every part, each time the one that holds the most not yet held.

    Of equal ones a level line wins, then the one whose last parts come last in the parts' order.
    """
    found = {(line.axis, line.numbers): line for axis in (0, 1) for line in _runs(parts, axis)}
    left = {part.number for part in parts}
    taken: list[_Line] = []
    while left:
        best = max(
            found.values(),
            key=lambda line: (len(left.intersection(line.numbers)), -line.axis, line.numbers[::-1]),
        )
        taken.append(best)
        left.difference_update(best.numbers)
    return taken


def _runs(parts: Sequence[_Part], axis: int) -> Iterator[_Line]:
    """The lines along ``axis`` through the middle of each part, cut where the next part is too far."""
    across = 1 - axis
    along = sorted(parts, key=lambda part: (part.middle(axis), part.number))
    for seed in parts:
        near = [part for part in along if abs(part.middle(across) - seed.middle(across)) <= _IN_LINE + EPSILON]
        run = [near[0]]
        for one, following in pairwise(near):
            if _gap(one, following, axis) > _REACH + EPSILON:
                yield _Line(axis, tuple(run))
                run = []
            run.append(following)
        yield _Line(axis, tuple(run))


def _gap(one: _Part, following: _Part, axis: int) -> float:
    return following.low[axis] - one.high[axis]


# --- what stands out -----------------------------------------------------------------------------


def _turned(members: Sequence[_Part]) -> list[_Part]:
    turns = Counter(part.turn for part in members)
    usual = min(turns, key=lambda turn: (-turns[turn], turn))
    return [part for part in members if part.turn != usual]


def _uneven(line: _Line) -> Iterator[tuple[str, str, str]]:
    for one, two, three in zip(line.parts, line.parts[1:], line.parts[2:], strict=False):
        if one.kind is None or not one.kind == two.kind == three.kind:
            continue
        if abs(_gap(one, two, line.axis) - _gap(two, three, line.axis)) > _EVEN + EPSILON:
            yield one.name, two.name, three.name


def _opposed(one: _Part, other: _Part) -> bool:
    if one.footprint.fp_id != other.footprint.fp_id:
        return False
    return any(
        mine.net == theirs.net and (mine.quarter + 2) % 4 == theirs.quarter
        for mine in net_faces(one.footprint)
        for theirs in net_faces(other.footprint)
    )


def _looking_away(parts: Iterable[_Part]) -> Iterator[_Part]:
    looks = {part.number: look for part in parts if (look := polarity(part.footprint)) is not None}
    count = Counter(looks.values())
    for part in parts:
        if (look := looks.get(part.number)) is None:
            continue
        rivals = [other for other in count if other.letters == look.letters]
        if look != min(rivals, key=lambda other: (-count[other], other.quarter)):
            yield part
