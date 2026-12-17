"""Every bend of a board's routed tracks made round: an arc in place of the 45 and 90 degree corners a router leaves.

Where two straight tracks of one net and width meet, the corner becomes an arc tangent to both. Its radius is 3 x
the track width, shrunk down to half the width where the straights are too short or other copper too near. Two
corners turning the same way (a straight, its 45 degree diagonal, a straight) become ONE arc tangent to the outer
straights that hugs the diagonal; where that has no room, each corner gets its own. A jog or an end piece shorter
than half the width, the router's grid showing through, is straightened first: no arc fits beside it.

An arc never comes nearer to foreign copper, a hole, the board's edge or a keep-out than the clearance asked for,
or than the tracks it replaces already did. A corner no arc fits stays as it was and is named with the reason.
Left alone and not named: a bend inside a pad or via of its own net, whose copper covers it, and a point where three
tracks meet, which is a branch. Tracks ending on, or a pad or via lying on, a straight keep it: the arc starts past
them.

Pure text in, text out. KiCad's DRC stays the judge: the caller refills the zones and checks the result.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView, read_board
from kicad_skill.domain.pcb.keep_clear import KeepClear, Shape, TrackGaps, own_copper
from kicad_skill.domain.pcb.polygon import EPSILON, Box, Point, flatten_arc, point_segment_distance
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import quoted

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

__all__ = ["LeftBend", "RoundedBends", "round_bends"]

#: The arc radius aimed at, and the least one taken, as multiples of the track width.
_TARGET = 3.0
_LEAST = 0.5

#: A straight shorter than this many track widths is a jog to straighten, not a straight to join an arc to.
_JOG = 0.5

#: Each try after the first takes this much of the radius before it.
_SHRINK = 0.85

#: Below this turn two tracks are one straight line; above the other it is a turn back on itself (degrees).
_LEAST_TURN = 0.5
_MOST_TURN = 175.0

#: Two track ends meeting make a corner; more make a branch.
_PAIR = 2

_DIGITS = 4

#: Points along a track tested for clearance stand this far apart, mm, and the gap they find is trusted to ``_SLACK``.
_STEP = 0.05
_SLACK = 0.003

Node = tuple[float, float]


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
    """

    text: str
    rounded: int
    merged: int
    left: tuple[LeftBend, ...]


def round_bends(text: str, *, gaps: TrackGaps | None = None) -> RoundedBends:
    """Replace every bend of the board ``text``'s straight tracks with an arc where one fits.

    Raises:
        BoardFileError, BoardGeometryError: the text is not a whole board.
    """
    board = read_board(text)
    segments = [item for item in board_span(text).items if item.is_list and item.head in ("segment", "arc")]
    tracks = [_Track(i, view) for i, view in enumerate(board.tracks) if not view.is_arc]
    shapes = KeepClear(board, gaps or TrackGaps())
    cuts: set[int] = set()
    items: list[str] = []
    left: list[LeftBend] = []
    rounded = merged = 0
    paths = list(_paths(board, tracks))
    left.extend(_width_changes(paths))
    for path in paths:
        done = _Rounder(path, shapes).run()
        left.extend(done.left)
        if not done.arcs:
            continue
        rounded += done.arcs
        merged += done.merged
        cuts.update(track.index for track in path.tracks)
        items.extend(done.items)
    for index in sorted(cuts, reverse=True):
        text = text[: segments[index].start] + text[segments[index].end :]
    return RoundedBends(insert_items(text, items) if items else text, rounded, merged, tuple(left))


# -- what the tracks are ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Track:
    """A straight track and its place among the board's tracks and arcs."""

    index: int
    view: TrackView


@dataclass(frozen=True)
class _Path:
    """Straight tracks of one width in a row: ``points`` has one more entry than ``tracks``.

    ``holds`` are the places other copper of the net may join it: an arc never takes the straight there.
    ``open_ends`` are the net's corners of two tracks with different widths, where a path ends in the open.
    """

    tracks: tuple[_Track, ...]
    points: tuple[Point, ...]
    holds: tuple[Point, ...]
    open_ends: frozenset[Node]

    @property
    def first(self) -> TrackView:
        return self.tracks[0].view


def _node(point: Point) -> Node:
    return (round(point.x, _DIGITS), round(point.y, _DIGITS))


def _paths(board: BoardGeometry, tracks: Sequence[_Track]) -> Iterator[_Path]:
    groups: dict[tuple[str, str], list[_Track]] = defaultdict(list)
    for track in tracks:
        if _node(track.view.start) != _node(track.view.end):
            groups[track.view.net, track.view.layer].append(track)
    for (net, layer), group in groups.items():
        yield from _net_paths(board, net, layer, group)


def _net_paths(board: BoardGeometry, net: str, layer: str, group: list[_Track]) -> Iterator[_Path]:
    ends: dict[Node, int] = defaultdict(int)
    for view in board.tracks:
        if (view.net, view.layer) == (net, layer):
            ends[_node(view.start)] += 1
            ends[_node(view.end)] += 1
    meeting: dict[Node, list[_Track]] = defaultdict(list)
    for track in group:
        meeting[_node(track.view.start)].append(track)
        meeting[_node(track.view.end)].append(track)
    own = own_copper(board, net, layer)
    open_pairs = {
        node: here
        for node, here in meeting.items()
        if len(here) == ends[node] == _PAIR and not any(shape.covers(Point(*node)) for shape in own)
    }
    joints = {node for node, (one, other) in open_pairs.items() if one.view.width == other.view.width}
    holds = [shape.centre for shape in own]
    todo = {track.index: track for track in group}
    while todo:
        chain, points = _chain(next(iter(todo.values())), meeting, joints)
        for track in chain:
            todo.pop(track.index, None)
        inner = {_node(point) for point in points}
        others = [Point(*node) for node in ends if node not in inner]
        yield _Path(tuple(chain), tuple(points), (*holds, *others), frozenset(open_pairs.keys() - joints))


def _width_changes(paths: Sequence[_Path]) -> Iterator[LeftBend]:
    """The corners where two paths of different widths end on each other: no arc has both widths."""
    ends: dict[tuple[str, str, Node], list[tuple[_Path, Point]]] = defaultdict(list)
    for path in paths:
        for end, beside in ((path.points[0], path.points[1]), (path.points[-1], path.points[-2])):
            ends[path.first.net, path.first.layer, _node(end)].append((path, beside))
    for (net, layer, node), here in ends.items():
        if node not in here[0][0].open_ends or len(here) != _PAIR:
            continue
        turn = _turn(here[0][1], Point(*node), here[1][1])
        if turn >= _LEAST_TURN:
            yield LeftBend(net, layer, Point(*node), round(turn, 1), "the two tracks differ in width")


def _chain(track: _Track, meeting: dict[Node, list[_Track]], joints: set[Node]) -> tuple[list[_Track], list[Point]]:
    """``track`` with everything joined to it end to end at the ``joints``, and the points along it."""
    chain, points = [track], [track.view.start, track.view.end]
    for _ in range(2):
        while (node := _node(points[-1])) in joints:
            following = next(t for t in meeting[node] if t.index != chain[-1].index)
            if following in chain:
                break
            chain.append(following)
            points.append(following.view.end if _node(following.view.start) == node else following.view.start)
        chain.reverse()
        points.reverse()
    return chain, points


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
class _Done:
    items: list[str]
    arcs: int
    merged: int
    left: list[LeftBend]


class _Rounder:
    """Rounds the corners of one path."""

    def __init__(self, path: _Path, shapes: KeepClear) -> None:
        self._path = path
        self._width = path.first.width
        self._shapes = shapes.foreign(path.first.net, path.first.layer)
        self._points = self._without_jogs(_straightened(path.points))

    def run(self) -> _Done:
        points = self._points
        arcs: list[_Arc | None] = []
        left: list[LeftBend] = []
        merged = 0
        corner = 1
        kept: list[Point | _Arc] = [points[0]]
        used = 0.0  # how much of the straight coming into the corner the arc before it took
        while corner < len(points) - 1:
            if corner + 2 < len(points) and (joined := self._merge(corner)) is not None:
                arc = self._fit(joined, used, self._spare(corner + 1), widest=self._hugging(joined))
                if arc is not None:
                    kept.append(arc)
                    arcs.append(arc)
                    merged += 1
                    used = _gap(points[corner + 1], arc.end)
                    corner += 2
                    continue
            here = _Corner(points[corner - 1], points[corner], points[corner + 1], (points[corner],))
            arc = self._fit(here, used, self._spare(corner), widest=_TARGET * self._width)
            if arc is None:
                left.append(self._left(here))
                kept.append(points[corner])
                used = 0.0
            else:
                kept.append(arc)
                arcs.append(arc)
                used = _gap(points[corner], arc.end)
            corner += 1
        kept.append(points[-1])
        return _Done(list(self._items(kept)), len(arcs), merged, left)

    def _without_jogs(self, points: tuple[Point, ...]) -> tuple[Point, ...]:
        """``points`` with each jog that can go taken out: its two ends become one point, the path's own end kept."""
        index = 0
        while index < len(points) - 1 and len(points) > 2:  # noqa: PLR2004 - a path of two points has no corner
            shorter = self._jog_out(points, index)
            if shorter is None:
                index += 1
            else:
                points, index = _straightened(shorter), 0
        return points

    def _jog_out(self, points: tuple[Point, ...], index: int) -> tuple[Point, ...] | None:
        a, b = points[index], points[index + 1]
        if _gap(a, b) >= _JOG * self._width:
            return None
        first, last = index == 0, index + 2 == len(points)
        if not first and not last and _signed(points[index - 1], a, b) * _signed(a, b, points[index + 2]) > 0:
            return None  # a chamfer: one arc takes it
        one = a if first else b if last else Point((a.x + b.x) / 2, (a.y + b.y) / 2)
        was = points[max(index - 1, 0) : index + 3]
        now = (*points[max(index - 1, 0) : index], one, *points[index + 2 : index + 3])
        carried = [h for h in self._path.holds if self._carries(was, h)]
        if not all(self._carries(now, hold) for hold in carried) or not self._keeps(now, self._allowed(was)):
            return None
        return (*points[:index], one, *points[index + 2 :])

    def _carries(self, line: Sequence[Point], hold: Point) -> bool:
        return any(point_segment_distance(hold, a, b) <= self._width / 2 for a, b in pairwise(line))

    def _merge(self, corner: int) -> _Corner | None:
        """Corners ``corner`` and the next as one, when both turn the same way."""
        a, b, c, d = self._points[corner - 1 : corner + 3]
        turns = _signed(a, b, c), _signed(b, c, d)
        if turns[0] * turns[1] <= 0 or abs(sum(turns)) > _MOST_TURN:
            return None
        at = _crossing(a, b, c, d)
        return None if at is None else _Corner(a, at, d, (b, c))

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
        into = min(_gap(corner.before, corner.at) - used, self._held(corner.at, corner.was[0], corner.before))
        out = min(_gap(corner.at, corner.was[-1]) + spare, self._held(corner.at, corner.was[-1], corner.after))
        half = math.tan(math.radians(corner.turn) / 2)
        radius, least = min(widest, min(into, out) / half), _LEAST * self._width
        if len(corner.was) > 1:  # an arc starting inside the diagonal's own corners would leave the track's way
            least = max(least, min(_gap(corner.at, corner.was[0]), _gap(corner.at, corner.was[-1])) / half)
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
        least = _LEAST * self._width * math.tan(math.radians(corner.turn) / 2)
        short = min(_gap(corner.before, corner.at), _gap(corner.at, corner.after)) < least
        reason = "a straight beside it is too short" if short else "no arc keeps clear of what lies beside it"
        first = self._path.first
        return LeftBend(first.net, first.layer, corner.at, round(corner.turn, 1), reason)

    def _items(self, kept: Sequence[Point | _Arc]) -> Iterator[str]:
        here: Point | None = None
        for piece in kept:
            start = piece.start if isinstance(piece, _Arc) else piece
            if here is not None and _node(here) != _node(start):
                yield self._item("segment", here, start)
            if isinstance(piece, _Arc):
                yield self._item("arc", piece.start, piece.end, piece.mid)
                here = piece.end
            else:
                here = piece

    def _item(self, kind: str, start: Point, end: Point, mid: Point | None = None) -> str:
        between = "" if mid is None else f" (mid {_show(mid)})"
        first = self._path.first
        return (
            f"\t({kind} (start {_show(start)}){between} (end {_show(end)}) (width {first.width:g})"
            f" (layer {quoted(first.layer)}) (net {quoted(first.net)}))\n"
        )


def _show(point: Point) -> str:
    return f"{round(point.x, _DIGITS) + 0.0:.10g} {round(point.y, _DIGITS) + 0.0:.10g}"


def _gap(a: Point, b: Point) -> float:
    return math.hypot(b.x - a.x, b.y - a.y)


def _signed(a: Point, b: Point, c: Point) -> float:
    """How far the way a-b-c turns at b, degrees, its sign the side it turns to."""
    into, out = (b.x - a.x, b.y - a.y), (c.x - b.x, c.y - b.y)
    return math.degrees(math.atan2(into[0] * out[1] - into[1] * out[0], into[0] * out[0] + into[1] * out[1]))


def _turn(a: Point, b: Point, c: Point) -> float:
    return abs(_signed(a, b, c))


def _straightened(points: Sequence[Point]) -> tuple[Point, ...]:
    """``points`` without those on a straight line through their neighbours."""
    kept: list[Point] = []
    for point in points:
        while len(kept) > 1 and _turn(kept[-2], kept[-1], point) < _LEAST_TURN:
            kept.pop()
        kept.append(point)
    return tuple(kept)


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
