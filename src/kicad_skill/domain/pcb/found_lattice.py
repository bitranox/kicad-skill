"""The lattice of ground vias a board has: read from where its loose ground vias stand, to lay it again.

The vias of a lattice stand at one distance from their nearest neighbour, but for those that had to give way, and they
fill an area: from many of them that distance leads to neighbours in two directions, square to each other. So do the
vias of no row along an edge or a track and of no ring round a screw hole, however many of them share a distance. The
distance the most vias have that fill an area so tells the lattice. The lattice that is laid
(:mod:`~kicad_skill.domain.pcb.ground_lattice`) is staggered: half rows stand between full ones, and the nearest
neighbour lies ``step / sqrt(2)`` away. A square lattice of another tool comes back staggered, with its distance between
neighbours and as many vias to the area.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.ground_lattice import ViaSize
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.silk_room import Grid

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import ViaView

__all__ = ["FoundLattice", "found_lattice", "is_thinned"]

#: So many vias at one distance make a lattice, and so large a share of all: a third to a half of a lattice of this
#: package stand at its distance, the others slid out of the way, and any two vias alone are each other's neighbour.
_LEAST_VIAS = 10
_LEAST_SHARE = 0.2
#: So many vias, set against those at that distance, have neighbours there in two directions, and ``_LEAST_VIAS`` do:
#: half as many or more in a lattice of this package between tracks and pads, next to none in a row.
_AREA_SHARE = 0.33
#: Two directions this far apart are not in line, degrees. In a lattice they are 90 apart, a little less where the fit
#: to the board drew it out one way; round a ring of six they are 60.
_ACROSS = 70.0
#: Distances this near the usual one are it, mm: written positions part those of one lattice by a hundredth.
_SAME = 0.02
#: How far the nearest neighbour is looked for, mm: twice as far each time none is there, as for a wide lattice, up to
#: 10 m. KiCad's own coordinates end at 2.1 m, so a via without one by then has none.
_LOOKS = tuple(10.0 * 2**k for k in range(11))
#: A step is written on this grid, mm: the fit to the board makes it a little longer or shorter than what was asked.
_STEP_GRID = 0.05
_DIGITS = 2


@dataclass(frozen=True)
class FoundLattice:
    """The loose ground vias of a board as a lattice.

    Attributes:
        via: the via most of them are; ``None`` without any.
        step: the step of the staggered lattice with their distance between neighbours, mm; ``None`` where they form
            none.
    """

    via: ViaSize | None = None
    step: float | None = None


def found_lattice(vias: Collection[ViaView]) -> FoundLattice:
    """The lattice the loose ground ``vias`` of a board form, all grounds together."""
    if not vias:
        return FoundLattice()
    sizes = Counter((via.size, via.drill) for via in vias)
    size, drill = min(sizes, key=lambda one: (-sizes[one], one))
    return FoundLattice(ViaSize(size, drill), _step([via.position for via in vias]))


def is_thinned(before: int, after: int) -> bool:
    """Whether of ``before`` vias so few are left that more than single ones are gone: too few to have been a lattice
    never are.

    Example:
        >>> is_thinned(20, 9), is_thinned(20, 10), is_thinned(9, 0)
        (True, False, False)
    """
    return before >= _LEAST_VIAS and 2 * after < before


def _step(places: Sequence[Point]) -> float | None:
    filed: Grid[Point] = Grid()
    for at in places:
        filed.add(Box(at.x, at.y, at.x, at.y), at)
    near = Counter(round(off, _DIGITS) for off in _nearest(places, filed))
    for usual in sorted(near, key=lambda off: (-near[off], off)):
        if near[usual] < max(_LEAST_VIAS, _LEAST_SHARE * len(places)):
            break
        filling = sum(_is_across(_ways(at, usual, filed)) for at in places)
        if filling >= max(_LEAST_VIAS, _AREA_SHARE * near[usual]):
            return round(round(usual * math.sqrt(2) / _STEP_GRID) * _STEP_GRID, _DIGITS)
    return None


def _is_across(ways: Sequence[float]) -> bool:
    """Whether two of the directions ``ways``, degrees, are not in line."""
    return any(abs((one - other + 90) % 180 - 90) >= _ACROSS for one, other in combinations(ways, 2))


def _nearest(places: Sequence[Point], filed: Grid[Point]) -> Iterator[float]:
    """How far the nearest other place is from each, mm; nothing for one without another."""
    for at in places:
        found = (min((off for off, _ in _others(at, reach, filed)), default=None) for reach in _LOOKS)
        nearest = next((off for off in found if off is not None), None)
        if nearest is not None:
            yield nearest


def _ways(at: Point, usual: float, filed: Grid[Point]) -> list[float]:
    """In which directions other places lie the distance ``usual`` from ``at``, degrees."""
    return [way for off, way in _others(at, usual + 2 * _SAME, filed) if abs(off - usual) <= _SAME]


def _others(at: Point, reach: float, filed: Grid[Point]) -> Iterator[tuple[float, float]]:
    """The other places less than ``reach`` from ``at``: how far each is, mm, and in which direction, degrees."""
    for other in filed.near(Box(at.x - reach, at.y - reach, at.x + reach, at.y + reach)):
        x, y = other.x - at.x, other.y - at.y
        if other is not at and (off := math.hypot(x, y)) < reach:
            yield off, math.degrees(math.atan2(y, x))
