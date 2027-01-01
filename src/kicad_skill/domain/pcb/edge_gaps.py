"""The gaps of a row of vias along a board's outline, and which one grew the most between two boards.

A gap is measured along the outline, from one via of the row to the next. The longest gap of a board says little: one
that was there before, beside a pot for example, can be longer than the one that is new. So each gap of the later board
is held against the longest piece the earlier board left free on that same stretch.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.polygon import Point, Polygon

__all__ = ["EdgeGap", "grown_gap"]

_PLACES = 3  # of a mm: vias at even steps differ by less in their sums


@dataclass(frozen=True)
class EdgeGap:
    """A stretch of the outline without a via of the row.

    Attributes:
        before: the longest piece of this stretch that had none on the earlier board, mm along the outline.
        after: how long the stretch is, mm along the outline.
        start: the via it begins at, as the outline runs.
        end: the via it ends at.
    """

    before: float
    after: float
    start: tuple[float, float]
    end: tuple[float, float]


def grown_gap(outline: Polygon, before: Sequence[Point], after: Sequence[Point], *, beyond: float) -> EdgeGap | None:
    """The gap of the row ``after`` that grew the most against the row ``before``, if by more than ``beyond`` mm.

    Args:
        outline: the line both rows follow.
        before: the vias of the earlier row.
        after: those of the later one.
        beyond: what a gap may grow without being told.

    Returns:
        ``None`` when no gap grew by so much, or when one of the rows has no via: there is nothing to compare then.
    """
    if not before or not after:
        return None
    whole = sum(math.dist((a.x, a.y), (b.x, b.y)) for a, b in outline.edges())
    had = [_walked(outline, at) for at in before]
    row = sorted(((_walked(outline, at), at) for at in after), key=lambda one: one[0])
    gaps = [
        _gap(had, first, second, whole=whole)
        for first, second in pairwise([*row, (row[0][0] + whole, row[0][1])])  # and on past the outline's first corner
    ]
    most = max(gaps, key=lambda gap: gap.after - gap.before)
    return most if most.after - most.before > beyond else None


def _gap(had: Sequence[float], first: tuple[float, Point], second: tuple[float, Point], *, whole: float) -> EdgeGap:
    (begins, start), (ends, end) = first, second
    long = ends - begins
    inside = sorted(at for at in ((one - begins) % whole for one in had) if at < long)
    before = max(b - a for a, b in pairwise([0.0, *inside, long]))
    return EdgeGap(round(before, _PLACES), round(long, _PLACES), (start.x, start.y), (end.x, end.y))


def _walked(outline: Polygon, at: Point) -> float:
    """How far along ``outline`` from its first corner the point of it lies that is nearest to ``at``."""
    nearest, found, passed = math.inf, 0.0, 0.0
    for a, b in outline.edges():
        long = math.dist((a.x, a.y), (b.x, b.y))
        along = ((at.x - a.x) * (b.x - a.x) + (at.y - a.y) * (b.y - a.y)) / long if long else 0.0
        along = min(max(along, 0.0), long)
        share = along / long if long else 0.0
        away = math.dist((at.x, at.y), (a.x + (b.x - a.x) * share, a.y + (b.y - a.y) * share))
        if away < nearest:
            nearest, found = away, passed + along
        passed += long
    return found
