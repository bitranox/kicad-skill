"""Every bend of a board's routed tracks made round: an arc in place of the 45 and 90 degree corners a router leaves.

Where two straight tracks of one net and width meet, the corner becomes an arc tangent to both. Its radius is 3 x
the track width, shrunk down to half the width where the straights are too short or other copper too near. Two
corners turning the same way (a straight, its 45 degree diagonal, a straight) become ONE arc tangent to the outer
straights that hugs the diagonal; where that has no room, each corner gets its own.

A jog or an end piece shorter than half the width, the router's grid showing through, is taken out first, and no
straight turns for it: the two beside it run on to where their lines meet, or one of them moves over sideways, the
shorter one if it can. A straight stays where it is when it ends where the path does, when a pad, a via or another
track of the net is joined to it, or when it would come too near to other copper. A jog neither side can close stays,
its corners rounded where they have the room. No straight moves so that the track enters a pad of its net aslant, and
the last short piece into a pad is no jog. Where only that, or a corner right at a pad, stands in the way, the jogs
between two straights become one 45 degree diagonal, placed so that the track leaves the pads at both its ends straight.

An arc never comes nearer to foreign copper, a hole, the board's edge or a keep-out than the clearance asked for,
or than the tracks it replaces already did. A corner no arc fits stays as it was and is named with the reason.
An arc starts where the track has left the pad it comes from or runs through, so the track leaves the pad straight:
at the pad's edge, or up to half a track width further out as long as a radius of a whole width remains. A corner so
near the pad that not even the least radius starts outside gets that least radius, for of all arcs there the tightest
slants least where it crosses the edge; the bare corner it replaces would show as a kink. A via is round and covers
an arc's start whichever way it leaves, so an arc may start inside one.

Left alone and not named: a bend inside a pad or via of its own net, whose copper covers it, and a point where three
tracks meet, which is a branch. Tracks ending on, or a pad or via lying on, a straight keep it: the arc starts past
them.

No new track joins two owners. Where the tracks of a KiCad group meet those of another one or of none, each side is
rounded up to that point and no further, so a corner right there stays and is named, and a routed block
(:mod:`~kicad_skill.domain.pcb.board_groups`) loses no copper to an item outside it. Within one owner the new tracks
take over the group, and a new track is locked when one of those it replaces was
(:func:`~kicad_skill.domain.pcb.replaced_copper.replace_copper`): a straight stands for the tracks it runs along, an
arc for those of the straights it joins.

New tracks are on the net name the file holds (``PWR{slash}GND``): KiCad reads the name it shows (``PWR/GND``) as a
second net, and only copper that touches a pad is put right when it loads the board.

Pure text in, text out. KiCad's DRC stays the judge: the caller refills the zones and checks the result.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import KeepClear, Shape, TrackGaps, own_copper
from kicad_skill.domain.pcb.polygon import EPSILON, Box, Point, first_crossing, flatten_arc, point_segment_distance
from kicad_skill.domain.pcb.replaced_copper import CopperSwap, replace_copper
from kicad_skill.domain.pcb.track_paths import PAIR, node_of, straight_tracks, track_paths, why_apart

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from kicad_skill.domain.pcb.keep_clear import CopperGaps
    from kicad_skill.domain.pcb.polygon import Polygon
    from kicad_skill.domain.pcb.replaced_copper import ReplacedItem
    from kicad_skill.domain.pcb.track_paths import Node, Path

__all__ = ["WIDEST_ARC", "LeftBend", "RoundedBends", "round_bends"]

#: The arc radius aimed at, and the least one taken, as multiples of the track width.
_TARGET = 3.0
_LEAST = 0.5

#: So much straight, in track widths, an arc leaves at a pad where its radius stays at least ``_EASY`` widths for it.
_LEAD = 0.5
_EASY = 1.0

#: One arc takes two corners up to this radius, in track widths, where the caller says no other; beyond it the straight
#: between them stays.
WIDEST_ARC = 6.0

#: A straight shorter than this many track widths is a jog to straighten, not a straight to join an arc to.
_JOG = 0.5

#: Each try after the first takes this much of the radius before it.
_SHRINK = 0.85

#: Below this turn two tracks are one straight line; above the other it is a turn back on itself (degrees).
_LEAST_TURN = 0.5
_MOST_TURN = 175.0
_HALF_RIGHT = 45.0

#: Off the line at 0, 45 or 90 degrees by less than this, mm, a straight lies on it: a file holds four decimals.
_WRITTEN = 1.5e-4

#: Points along a track tested for clearance stand this far apart, mm, and the gap they find is trusted to ``_SLACK``.
_STEP = 0.05
_SLACK = 0.003


@dataclass(frozen=True)
class LeftBend:
    """A corner that stayed angular: its net, layer, place (mm), how far it turns (degrees) and why."""

    net: str
    layer: str
    at: Point
    turn: float
    reason: str


@dataclass(frozen=True)
class RoundedBends:
    """What :func:`round_bends` made of a board.

    Attributes:
        text: the board with the arcs.
        rounded: how many arcs it got.
        merged: how many of them replaced two corners.
        left: the corners that stayed angular.
        replaced: which new tracks stand for which old ones, for
            :func:`~kicad_skill.domain.pcb.kept_blocks.kept_blocks`; new tracks outside every group have no entry.
    """

    text: str
    rounded: int
    merged: int
    left: tuple[LeftBend, ...]
    replaced: tuple[ReplacedItem, ...]


def round_bends(
    text: str, *, gaps: CopperGaps | None = None, widest: float = WIDEST_ARC, only: Collection[str] | None = None
) -> RoundedBends:
    """Replace every bend of the board ``text``'s straight tracks with an arc where one fits.

    Args:
        text: the board file's text.
        gaps: the clearances an arc keeps; the usual ones when not given.
        widest: the largest radius, in track widths, of one arc that takes two corners.
        only: the UUIDs of the tracks whose bends are made round; every track's when not given. Where one of them
            meets another, its path ends, as at a branch.

    Raises:
        BoardFileError, BoardGeometryError: the text is not a whole board.
    """
    board = read_board(text)
    tracks = straight_tracks(text, board)
    if only is not None:
        items = copper_items(text)
        tracks = [track for track in tracks if items[track.index].uuid in only]
    shapes = KeepClear(board, gaps or TrackGaps())
    swaps: list[CopperSwap] = []
    left: list[LeftBend] = []
    rounded = merged = 0
    paths = list(track_paths(board, tracks))
    left.extend(_split_corners(paths))
    for path in paths:
        rounder = _Rounder(path, shapes, widest=widest)
        if rounder.moved:  # the next net must not move into the room this one just took
            shapes.add_line(path.first.net, path.first.layer, rounder.line, path.first.width)
        done = rounder.run()
        left.extend(done.left)
        if not done.arcs and not rounder.moved:
            continue
        rounded += done.arcs
        merged += done.merged
        swaps.extend(done.swaps)
    copper = replace_copper(text, swaps)
    return RoundedBends(copper.text, rounded, merged, tuple(left), copper.replaced)


def _split_corners(paths: Sequence[Path]) -> Iterator[LeftBend]:
    """The corners where two paths end on each other because no track can stand for both."""
    ends: dict[tuple[str, str, Node], list[tuple[Path, Point]]] = defaultdict(list)
    for path in paths:
        for end, beside in ((path.points[0], path.points[1]), (path.points[-1], path.points[-2])):
            ends[path.first.net, path.first.layer, node_of(end)].append((path, beside))
    for (net, layer, node), here in ends.items():
        if node not in here[0][0].open_ends or len(here) != PAIR:
            continue
        turn = _turn(here[0][1], Point(*node), here[1][1])
        if turn >= _LEAST_TURN:
            reason = why_apart(here[0][0].tracks[0], here[1][0].tracks[0])
            yield LeftBend(net, layer, Point(*node), round(turn, 1), reason)


# -- the arcs --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Corner:
    """Two straights to join by an arc at ``at``, where their lines cross; ``was`` is the track it replaces there."""

    before: Point
    at: Point
    after: Point
    was: tuple[Point, ...]

    @property
    def turn(self) -> float:
        return _turn(self.before, self.at, self.after)


@dataclass(frozen=True)
class _Arc:
    start: Point
    mid: Point
    end: Point


@dataclass(frozen=True)
class _Line:
    """The points of a path, and for the straight between each two the places of the tracks it stands for."""

    points: tuple[Point, ...]
    legs: tuple[frozenset[int], ...]


@dataclass(frozen=True)
class _Piece:
    """A point or an arc of the rounded path.

    Attributes:
        shape: the point or the arc.
        leg: the tracks the straight leading to it stands for.
        old: the tracks an arc stands for: those of every straight it takes a part of.
    """

    shape: Point | _Arc
    leg: frozenset[int]
    old: frozenset[int] = frozenset()


@dataclass(frozen=True)
class _Done:
    swaps: list[CopperSwap]
    arcs: int
    merged: int
    left: list[LeftBend]


class _Rounder:
    """Rounds the corners of one path."""

    def __init__(self, path: Path, shapes: KeepClear, *, widest: float) -> None:
        self._path = path
        self._widest = widest
        self._width = path.first.width
        self._shapes = shapes.foreign(path.first.net, path.first.layer)
        self._own = own_copper(shapes.board, path.first.net, path.first.layer)
        self._pads = [own.outline for own in self._own if own.outline is not None]
        arcs = [t for t in shapes.board.tracks if t.is_arc and (t.net, t.layer) == (path.first.net, path.first.layer)]
        self._arc_ends = {node_of(end) for arc in arcs for end in (arc.start, arc.end)}
        line = _straightened(_Line(path.points, tuple(frozenset({track.index}) for track in path.tracks)))
        self._line = self._without_jogs(line)
        self._points = self._line.points
        self.moved = self._points != line.points

    @property
    def line(self) -> tuple[Point, ...]:
        """The points of the path once its jogs are out, the arcs not drawn yet."""
        return self._points

    def run(self) -> _Done:
        points, legs = self._points, self._line.legs
        left: list[LeftBend] = []
        merged = 0
        corner = 1
        kept = [_Piece(points[0], frozenset())]
        used = 0.0  # how much of the straight coming into the corner the arc before it took
        while corner < len(points) - 1:
            if corner + 2 < len(points) and (joined := self._merge(corner)) is not None:
                arc = self._fit(joined, used, self._spare(corner + 1), widest=self._hugging(joined))
                if arc is not None:
                    kept.append(_Piece(arc, legs[corner - 1], legs[corner - 1] | legs[corner] | legs[corner + 1]))
                    merged += 1
                    used = _gap(points[corner + 1], arc.end)
                    corner += 2
                    continue
            here = _Corner(points[corner - 1], points[corner], points[corner + 1], (points[corner],))
            if here.turn < _LEAST_TURN:  # too slight to round, and smoothing it away would tilt a straight
                kept.append(_Piece(points[corner], legs[corner - 1]))
                used = 0.0
                corner += 1
                continue
            arc = self._fit(here, used, self._spare(corner), widest=_TARGET * self._width)
            if arc is None:
                left.append(self._left(here))
                kept.append(_Piece(points[corner], legs[corner - 1]))
                used = 0.0
            else:
                kept.append(_Piece(arc, legs[corner - 1], legs[corner - 1] | legs[corner]))
                used = _gap(points[corner], arc.end)
            corner += 1
        kept.append(_Piece(points[-1], legs[-1]))
        arcs = sum(isinstance(piece.shape, _Arc) for piece in kept)
        return _Done(list(self._swaps(kept)), arcs, merged, left)

    def _without_jogs(self, line: _Line) -> _Line:
        """``line`` with each jog that can go taken out."""
        index = 0
        while index < len(line.legs) and len(line.legs) > 1:
            shorter = self._jog_out(line, index)
            if shorter is None:
                index += 1
            else:
                line, index = _straightened(shorter), 0
        return line

    def _jog_out(self, line: _Line, index: int) -> _Line | None:
        points = line.points
        a, b = points[index], points[index + 1]
        if _gap(a, b) >= _JOG * self._width:
            return None
        inside = 0 < index < len(points) - 2
        if inside and _signed(points[index - 1], a, b) * _signed(a, b, points[index + 2]) > 0:
            return None  # a chamfer: one arc takes it
        if (index == 0 and self._goes_on_round(a)) or (index == len(points) - 2 and self._goes_on_round(b)):
            return None  # without it the track would leave the arc at an angle
        first = max(index - 2, 0)
        was = points[first : index + 4]
        ways = [
            way
            for way in _ways_out(points, index, self._width)
            if self._may_go(was, way.points[first : index + 3], way.moved)
        ]
        straight = [way for way in ways if not self._aslant_at_a_pad(was, way.points[first : index + 3])]
        best = next((way for way in straight if not self._cramped(way.points[first : index + 3])), None)
        if best is None and ways and (diagonal := self._one_diagonal(line, index)) is not None:
            return diagonal
        best = best or next(iter(straight), None)
        return None if best is None else _Line(best.points, _legs_without(line.legs, index))

    def _goes_on_round(self, end: Point) -> bool:
        """Whether an arc of the net goes on where the path has its ``end``."""
        return node_of(end) in self._arc_ends

    def _one_diagonal(self, line: _Line, index: int) -> _Line | None:
        """The jog at ``index`` and those beside it as one diagonal between the two straights, which run on to it.

        It stands where the jogs were, moved along the straights until the arcs at both its ends start outside the
        net's pads; between two pads too near for that, in the middle.
        """
        points = line.points
        long = [leg for leg, (a, b) in enumerate(pairwise(points)) if _gap(a, b) >= _JOG * self._width]
        before = max((leg for leg in long if leg < index), default=None)
        after = min((leg for leg in long if leg > index), default=None)
        if before is None or after is None:
            return None
        a, b, c, d = points[before], points[before + 1], points[after], points[after + 1]
        way = _unit(a, b)
        side = (c.x - b.x) * -way[1] + (c.y - b.y) * way[0]
        if _turn(a, b, Point(b.x + d.x - c.x, b.y + d.y - c.y)) >= _LEAST_TURN or abs(side) < EPSILON:
            return None
        if after - before == PAIR and abs(_turn(a, b, c) - _HALF_RIGHT) < _LEAST_TURN:
            return None  # one diagonal already
        along = (c.x - b.x) * way[0] + (c.y - b.y) * way[1]  # from b, the way the straights run
        first, last = -self._to_a_pad(b, a), along + self._to_a_pad(c, d)
        least = _LEAST * self._width * math.tan(math.radians(_HALF_RIGHT) / 2)
        low, high = first + least, last - least - abs(side)
        start = min(max((along - abs(side)) / 2, low), high) if low <= high else (low + high) / 2
        end = start + abs(side)
        if start <= -_gap(a, b) or end >= along + _gap(c, d):
            return None
        near = Point(b.x + way[0] * start, b.y + way[1] * start)
        far = Point(b.x + way[0] * end - way[1] * side, b.y + way[1] * end + way[0] * side)
        was, now = points[before : after + 2], (a, near, far, d)
        if not self._may_go(was, now, None) or self._aslant_at_a_pad(was, now):
            return None
        jogs = frozenset[int]().union(*line.legs[before + 1 : after])
        return _Line(
            (*points[: before + 1], near, far, *points[after + 1 :]),
            (*line.legs[: before + 1], jogs, *line.legs[after:]),
        )

    def _to_a_pad(self, start: Point, far: Point) -> float:
        """How far it is from ``start`` towards ``far`` to a pad of the net, or to ``far`` without one."""
        met = [off for pad in self._pads if (off := first_crossing(start, far, pad)) is not None]
        return min(met, default=_gap(start, far))

    def _cramped(self, now: Sequence[Point]) -> bool:
        """Whether a corner of ``now`` lies too near a pad of the net for the least arc to start outside it."""
        return any(
            min(self._to_a_pad(at, a), self._to_a_pad(at, b))
            < _LEAST * self._width * math.tan(math.radians(_turn(a, at, b)) / 2)
            for a, at, b in zip(now, now[1:], now[2:], strict=False)
        )

    def _may_go(
        self, was: Sequence[Point], now: Sequence[Point], moved: tuple[tuple[Point, Point], tuple[Point, Point]] | None
    ) -> bool:
        """Whether the track may run as ``now``: what it joins stays joined, and it keeps clear.

        ``moved`` is the straight that moved over for it, where it was and where it is.
        """
        carried = [h for h in self._path.holds if self._carries(was, h)]
        return (
            all(self._carries(now, hold) for hold in carried)
            and (moved is None or not self._is_held(*moved))
            and self._keeps(now, self._allowed(was, *now))
        )

    def _aslant_at_a_pad(self, was: Sequence[Point], now: Sequence[Point]) -> bool:
        """Whether the track crosses the edge of one of the net's pads further off 0 and 90 degrees ``now``."""
        return any(_slant_at(now, pad) > _slant_at(was, pad) + _LEAST_TURN for pad in self._pads)

    def _is_held(self, was: tuple[Point, Point], now: tuple[Point, Point]) -> bool:
        """Whether a pad, a via or a track of the net joined to the straight ``was`` lies further from it ``now``.

        A pad or via the path ends in does not hold it: the track stays joined to that one by its end.
        """
        ends = self._path.points[0], self._path.points[-1]
        joined = [
            own.centre
            for own in self._own
            if own.shape.apart(*was) <= self._width / 2 and not any(own.covers(end) for end in ends)
        ]
        centres = {own.centre for own in self._own}
        joined += [hold for hold in self._path.holds if hold not in centres and self._carries(was, hold)]
        return any(point_segment_distance(p, *now) > point_segment_distance(p, *was) + EPSILON for p in joined)

    def _carries(self, line: Sequence[Point], hold: Point) -> bool:
        return any(point_segment_distance(hold, a, b) <= self._width / 2 for a, b in pairwise(line))

    def _merge(self, corner: int) -> _Corner | None:
        """Corners ``corner`` and the next as one, when both turn the same way."""
        a, b, c, d = self._points[corner - 1 : corner + 3]
        turns = _signed(a, b, c), _signed(b, c, d)
        if turns[0] * turns[1] <= 0 or abs(sum(turns)) > _MOST_TURN:
            return None
        at = _crossing(a, b, c, d)
        joined = None if at is None else _Corner(a, at, d, (b, c))
        return joined if joined is not None and self._hugging(joined) <= self._widest * self._width else None

    def _hugging(self, corner: _Corner) -> float:
        """The radius whose arc's middle lies on the straight it replaces, or the target when that is larger."""
        away = point_segment_distance(corner.at, corner.was[0], corner.was[-1])
        spread = 1 / math.cos(math.radians(corner.turn) / 2) - 1
        return max(_TARGET * self._width, away / spread)

    def _spare(self, corner: int) -> float:
        """What the arc at ``corner`` may take of the straight after it, leaving the next corner its share."""
        points = self._points
        length = _gap(points[corner], points[corner + 1])
        if corner + 2 >= len(points):
            return length
        turn = _turn(points[corner], points[corner + 1], points[corner + 2])
        return max(length / 2, length - _TARGET * self._width * math.tan(math.radians(turn) / 2))

    def _fit(self, corner: _Corner, used: float, spare: float, *, widest: float) -> _Arc | None:
        if corner.turn > _MOST_TURN:
            return None
        first, last = corner.was[0], corner.was[-1]
        into = min(_gap(corner.before, corner.at) - used, self._held(corner.at, first, corner.before))
        out = min(_gap(corner.at, last) + spare, self._held(corner.at, last, corner.after))
        half = math.tan(math.radians(corner.turn) / 2)
        least = _LEAST * self._width
        if len(corner.was) > 1:  # an arc starting inside the diagonal's own corners would leave the track's way
            least = max(least, min(_gap(corner.at, first), _gap(corner.at, last)) / half)
        into = min(into, self._outside(corner, first, corner.before, least * half))
        out = min(out, self._outside(corner, last, corner.after, least * half))
        radius = min(widest, min(into, out) / half)
        allowed = self._allowed((corner.before, *corner.was, corner.after), corner.at)
        while radius >= least - 1e-9:
            arc = _arc(corner, radius)
            if self._clear(corner, arc, allowed):
                return arc
            radius = max(radius * _SHRINK, least) if radius > least else 0.0
        return None

    def _held(self, at: Point, start: Point, far: Point) -> float:
        """How far from ``at`` the straight from ``start`` to ``far`` first carries something that must stay on it."""
        reach = [
            _gap(at, start) + _gap(start, hold)
            for hold in self._path.holds
            if point_segment_distance(hold, start, far) <= self._width / 2 and _gap(hold, far) > self._width / 2
        ]
        return min(reach, default=math.inf)

    def _outside(self, corner: _Corner, start: Point, far: Point, least: float) -> float:
        """How much of the straight from ``start`` to ``far`` an arc at ``corner`` may take to start outside the pads.

        The arc of the least radius takes ``least``, and that much it may take even where a pad lies nearer.
        """
        met = [off for pad in self._pads if (off := first_crossing(start, far, pad)) is not None]
        room = min(met, default=math.inf) + _gap(corner.at, start)
        easy = _EASY * self._width * math.tan(math.radians(corner.turn) / 2)
        return max(least, min(room, max(easy, room - _LEAD * self._width)))

    def _allowed(self, was: Sequence[Point], *more: Point) -> list[tuple[Shape, float]]:
        """Each shape near the track ``was`` with the gap to keep: its own, or less where there was less."""
        reach = Box.around((*was, *more))
        near: list[tuple[Shape, float]] = []
        old = [p for a, b in pairwise(was) for p in _samples(a, b)]
        for shape in self._shapes:
            margin = shape.gap + self._width
            if not shape.box.overlaps(Box(reach.x0 - margin, reach.y0 - margin, reach.x1 + margin, reach.y1 + margin)):
                continue
            had = min(shape.distance(p) for p in old) - self._width / 2
            near.append((shape, min(shape.gap + _SLACK, had)))
        return near

    def _clear(self, corner: _Corner, arc: _Arc, allowed: Sequence[tuple[Shape, float]]) -> bool:
        line = [corner.was[0], arc.start, *flatten_arc(arc.start, arc.mid, arc.end), arc.end, corner.was[-1]]
        run = line[1:-1] if len(corner.was) == 1 else line
        return self._keeps(run, allowed)

    def _keeps(self, line: Sequence[Point], allowed: Sequence[tuple[Shape, float]]) -> bool:
        new = [p for a, b in pairwise(line) for p in _samples(a, b)]
        return all(shape.distance(p) - self._width / 2 >= gap - 1e-6 for shape, gap in allowed for p in new)

    def _left(self, corner: _Corner) -> LeftBend:
        least = max(_LEAST * math.tan(math.radians(corner.turn) / 2), _JOG) * self._width
        short = min(_gap(corner.before, corner.at), _gap(corner.at, corner.after)) < least
        reason = "a straight beside it is too short" if short else "no arc keeps clear of what lies beside it"
        first = self._path.first
        return LeftBend(first.net, first.layer, corner.at, round(corner.turn, 1), reason)

    def _swaps(self, kept: Sequence[_Piece]) -> Iterator[CopperSwap]:
        here: Point | None = None
        for piece in kept:
            shape = piece.shape
            start = shape.start if isinstance(shape, _Arc) else shape
            if here is not None and node_of(here) != node_of(start):
                yield CopperSwap(self._path.item(here, start), tuple(sorted(piece.leg)))
            if isinstance(shape, _Arc):
                yield CopperSwap(self._path.item(shape.start, shape.end, shape.mid), tuple(sorted(piece.old)))
                here = shape.end
            else:
                here = shape


def _gap(a: Point, b: Point) -> float:
    return math.hypot(b.x - a.x, b.y - a.y)


def _signed(a: Point, b: Point, c: Point) -> float:
    """How far the way a-b-c turns at b, degrees, its sign the side it turns to."""
    into, out = (b.x - a.x, b.y - a.y), (c.x - b.x, c.y - b.y)
    return math.degrees(math.atan2(into[0] * out[1] - into[1] * out[0], into[0] * out[0] + into[1] * out[1]))


def _turn(a: Point, b: Point, c: Point) -> float:
    return abs(_signed(a, b, c))


@dataclass(frozen=True)
class _Way:
    """A path with one jog out, and the straight that ``moved`` over for it: where it was and where it is."""

    points: tuple[Point, ...]
    moved: tuple[tuple[Point, Point], tuple[Point, Point]] | None = None


def _legs_without(legs: Sequence[frozenset[int]], jog: int) -> tuple[frozenset[int], ...]:
    """``legs`` without the ``jog``, whose tracks the straights on both its sides then stand for too."""
    beside = {max(jog - 1, 0), min(jog + 1, len(legs) - 1)}
    return tuple(leg | legs[jog] if at in beside else leg for at, leg in enumerate(legs) if at != jog)


def _ways_out(points: tuple[Point, ...], index: int, reach: float) -> Iterator[_Way]:
    """The ways to close the jog at ``index`` with every straight at its own angle, the best first.

    No corner travels further than ``reach``, or two straights almost in line would meet somewhere far away.
    """
    if 0 < index < len(points) - 2 and (met := _run_together(points, index, reach)) is not None:
        yield met
    a, b = points[index], points[index + 1]
    sides: list[tuple[float, _Way]] = []
    if (way := _moved_over(points, index, reach)) is not None:
        sides.append((_gap(points[index - 1], a), way))
    if (way := _moved_over(points[::-1], len(points) - 2 - index, reach)) is not None:
        sides.append((_gap(b, points[index + 2]), _Way(way.points[::-1], way.moved)))
    yield from (way for _, way in sorted(sides, key=lambda side: side[0]))


def _run_together(points: tuple[Point, ...], index: int, reach: float) -> _Way | None:
    """The straights on both sides of the jog run on, or cut back, to the point where their lines meet."""
    before, a, b, after = points[index - 1 : index + 3]
    at = _crossing(before, a, b, after)
    if at is None or max(_gap(a, at), _gap(b, at)) > reach:
        return None
    if not (_same_way(before, a, before, at) and _same_way(b, after, at, after)):
        return None
    return _Way((*points[:index], at, *points[index + 2 :]))


def _moved_over(points: tuple[Point, ...], index: int, reach: float) -> _Way | None:
    """The straight before the jog moved sideways to end at the jog's far end, the one before it longer or shorter."""
    first = index - 2
    if first < 0:
        return None
    ahead, start, a, b = points[first : index + 2]
    at = _crossing(ahead, start, b, Point(b.x - a.x + start.x, b.y - a.y + start.y))
    if at is None or _gap(start, at) > reach:
        return None
    if not (_same_way(ahead, start, ahead, at) and _same_way(start, a, at, b)):
        return None
    return _Way((*points[: index - 1], at, *points[index + 1 :]), ((start, a), (at, b)))


def _slant_at(line: Sequence[Point], pad: Polygon) -> float:
    """The furthest off 0 and 90 degrees one of the straights of ``line`` crosses the edge of ``pad``, degrees."""
    crossing = [(a, b) for a, b in pairwise(line) if first_crossing(a, b, pad) is not None]
    ways = [math.degrees(math.atan2(abs(b.y - a.y), abs(b.x - a.x))) for a, b in crossing]
    return max((min(way, 90 - way) for way in ways), default=0.0)


def _same_way(a: Point, b: Point, c: Point, d: Point) -> bool:
    """Whether c-d, on or beside the line a-b, runs the way a-b does and is no mere point."""
    return (b.x - a.x) * (d.x - c.x) + (b.y - a.y) * (d.y - c.y) > EPSILON


def _off_line(a: Point, b: Point) -> float:
    """How far b lies off the nearest line at 0, 45 or 90 degrees through a, mm."""
    x, y = abs(b.x - a.x), abs(b.y - a.y)
    return min(x, y, abs(x - y) / math.sqrt(2))


def _in_line(a: Point, b: Point, c: Point) -> bool:
    """Whether a-b-c is one straight track: it hardly turns, and a-c is no tilted stand-in for one that was not."""
    if _turn(a, b, c) >= _LEAST_TURN:
        return False
    return _off_line(a, c) <= _WRITTEN or min(_off_line(a, b), _off_line(b, c)) > _WRITTEN


def _straightened(line: _Line) -> _Line:
    """``line`` without the points on a straight line through their neighbours, the straights there made one."""
    kept, legs = [line.points[0]], list[frozenset[int]]()
    for point, reached in zip(line.points[1:], line.legs, strict=True):
        leg = reached
        while len(kept) > 1 and _in_line(kept[-2], kept[-1], point):
            kept.pop()
            leg |= legs.pop()
        kept.append(point)
        legs.append(leg)
    return _Line(tuple(kept), tuple(legs))


def _crossing(a: Point, b: Point, c: Point, d: Point) -> Point | None:
    """Where the line a-b, run on past b, meets the line d-c, run on past c."""
    u, v = (b.x - a.x, b.y - a.y), (d.x - c.x, d.y - c.y)
    cross = u[0] * v[1] - u[1] * v[0]
    if abs(cross) < EPSILON:
        return None
    t = ((c.x - a.x) * v[1] - (c.y - a.y) * v[0]) / cross
    return Point(a.x + u[0] * t, a.y + u[1] * t)


def _arc(corner: _Corner, radius: float) -> _Arc:
    """The arc of ``radius`` tangent to both straights of ``corner``."""
    at = corner.at
    into, out = _unit(corner.before, at), _unit(at, corner.after)
    half = math.radians(corner.turn) / 2
    reach = radius * math.tan(half)
    inward = (out[0] - into[0], out[1] - into[1])
    size = math.hypot(*inward)
    depth = radius * (1 / math.cos(half) - 1)
    return _Arc(
        Point(at.x - into[0] * reach, at.y - into[1] * reach),
        Point(at.x + inward[0] / size * depth, at.y + inward[1] / size * depth),
        Point(at.x + out[0] * reach, at.y + out[1] * reach),
    )


def _unit(a: Point, b: Point) -> tuple[float, float]:
    length = _gap(a, b)
    return ((b.x - a.x) / length, (b.y - a.y) / length)


def _samples(a: Point, b: Point) -> Iterator[Point]:
    steps = max(1, math.ceil(_gap(a, b) / _STEP))
    for i in range(steps + 1):
        yield Point(a.x + (b.x - a.x) * i / steps, a.y + (b.y - a.y) * i / steps)
