"""New tracks widened where there is room, before their bends are made round, and the ground pours they may cost.

A net is drawn at one width, the one its tightest passage lets through. Along each run the room is measured on pieces
of a grid step or less; what has room for the wanted width gets it, the rest is a neck.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.pcb.polygon import Point, point_segment_distance
from kicad_skill.domain.pcb.redraw_problem import Bars, CopperRun, NetCopper, Obstacle, copper_obstacles
from kicad_skill.domain.pcb.redraw_widths import on_width_grid
from kicad_skill.domain.pcb.widen_tracks import order_by_width, room_beside, shapes_near
from kicad_skill.domain.pcb.zones import COPPER_LAYERS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.redraw_problem import RedrawProblem
    from kicad_skill.domain.pcb.widen_tracks import PourState

__all__ = [
    "NECKS_APART",
    "Neck",
    "PourLimit",
    "Widened",
    "WidenedCopper",
    "widen_copper",
    "widen_within_pours",
]

#: Two necks closer than this are one, mm.
NECKS_APART = 3.0
#: A net that has no neck at this much less than the width it should have gets that, mm.
_LESS = 0.1
#: As much as the check of the written copper allows, mm.
_ROUNDING = 1e-5
_ON = 1e-4


@dataclass(frozen=True)
class Neck:
    """A stretch of a run that is narrower than its net should be.

    Attributes:
        layer: its layer.
        start: where it starts.
        end: where it ends.
        length: how long it is along the track, mm.
        width: its width, mm.
        obstacle: what stands at its tightest spot.
    """

    layer: str
    start: Point
    end: Point
    length: float
    width: float
    obstacle: str


@dataclass(frozen=True)
class WidenedCopper:
    """The new copper of a net after its widening, and where it stayed narrow."""

    copper: NetCopper
    necks: tuple[Neck, ...] = ()

    @property
    def reached(self) -> float:
        """Its widest new track, mm; 0 without one."""
        return max((width for run in self.copper.runs for width in run.widths), default=0.0)


class _Stretch(NamedTuple):
    """A piece of a run no longer than a grid step: where it is along the run, half the width it has room for."""

    start: float
    end: float
    room: float
    obstacle: str


class _Line:
    """A run by the way along it."""

    def __init__(self, points: Sequence[Point]) -> None:
        self.points = points
        self.at = [0.0]
        for a, b in pairwise(points):
            self.at.append(self.at[-1] + math.dist((a.x, a.y), (b.x, b.y)))

    @property
    def length(self) -> float:
        return self.at[-1]

    def point(self, way: float) -> Point:
        for (start, end), (a, b) in zip(pairwise(self.at), pairwise(self.points), strict=True):
            if way <= start:
                return a
            if way < end:
                part = (way - start) / (end - start)
                return Point(a.x + part * (b.x - a.x), a.y + part * (b.y - a.y))
        return self.points[-1]

    def ways_to(self, point: Point) -> Iterator[float]:
        """Where along it ``point`` lies, if it lies on it."""
        for start, (a, b) in zip(self.at[:-1], pairwise(self.points), strict=True):
            if point_segment_distance(point, a, b) <= _ON:
                yield start + math.dist((a.x, a.y), (point.x, point.y))


def widen_copper(
    problem: RedrawProblem, copper: NetCopper, others: Iterable[NetCopper], *, wanted: float
) -> WidenedCopper:
    """The new ``copper`` of a net, ``wanted`` mm wide where it has the room and nowhere narrower than drawn.

    Args:
        problem: what the copper answers; its clearances are kept.
        copper: the net's new copper, each run at the width it was drawn at.
        others: the new copper of the other nets, at the width it has now.
        wanted: the width the net should have, mm.
    """
    if wanted <= copper.net.width:
        return WidenedCopper(copper)
    new = [one for other in others for one in copper_obstacles(problem, other)]
    standing = [one for one in problem.facing(copper.net.name, new) if one.bars is not Bars.VIAS]
    full = _widened(copper, standing, wanted, step=problem.grid.step)
    less = round(wanted - _LESS, 6)
    if full.necks and less > copper.net.width:
        even = _widened(copper, standing, less, step=problem.grid.step)
        if not even.necks:
            return even
    return full


def _widened(copper: NetCopper, standing: Sequence[Obstacle], wanted: float, *, step: float) -> WidenedCopper:
    runs: list[CopperRun] = []
    necks: list[Neck] = []
    for run in copper.runs:
        line = _Line(run.points)
        near = [one for one in standing if COPPER_LAYERS[one.layer] == run.layer]
        stretches = _stretches(line, near, wanted / 2, step)
        narrow = [(one.start, one.end) for one in stretches if one.room < wanted / 2 - _ROUNDING]
        spans = _necks(narrow, line, _stations(line, run, copper), wanted)
        own = [_neck(line, run.layer, span, stretches, least=copper.net.width) for span in spans]
        runs.append(_cut(line, run.layer, list(zip(spans, own, strict=True)), wanted))
        necks += own
    return WidenedCopper(replace(copper, runs=tuple(runs)), tuple(necks))


def _stretches(line: _Line, standing: Sequence[Obstacle], half: float, step: float) -> list[_Stretch]:
    found: list[_Stretch] = []
    for (start, end), (a, b) in zip(pairwise(line.at), pairwise(line.points), strict=True):
        shapes = {id(shape) for shape in shapes_near((a, b), [one.shape for one in standing], reach=half)}
        near = [one for one in standing if id(one.shape) in shapes]
        count = max(1, math.ceil((end - start) / step - _ROUNDING))
        ways = [start + (end - start) * place / count for place in range(count + 1)]
        for w0, w1 in pairwise(ways):
            ends = (line.point(w0), line.point(w1))
            rooms = ((room_beside(ends, one.shape), one.name) for one in near)
            found.append(_Stretch(w0, w1, *min(rooms, default=(math.inf, ""))))
    return found


def _stations(line: _Line, run: CopperRun, copper: NetCopper) -> list[float]:
    """Where along a run no step of the width may be near: its corners, pads and vias, and where a branch starts."""
    side = COPPER_LAYERS.index(run.layer)
    places = [
        *(point for other in copper.runs if other is not run and other.layer == run.layer
          for point in (other.points[0], other.points[-1])),
        *(via.position for via in copper.vias),
        *(terminal.at for terminal in copper.net.terminals if side in terminal.layers),
    ]  # fmt: skip
    return [*line.at[1:-1], *(way for place in places for way in line.ways_to(place))]


def _necks(
    narrow: Iterable[tuple[float, float]], line: _Line, stations: Sequence[float], width: float
) -> list[tuple[float, float]]:
    """The ``narrow`` stretches as necks: near ones joined, each led ``width`` past a station it ends within."""
    necks = _joined(narrow)
    while True:
        led = _joined(_led_past(neck, line.length, stations, width) for neck in necks)
        if led == necks:
            return necks
        necks = led


def _joined(spans: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    done: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if done and start - done[-1][1] < NECKS_APART:
            done[-1] = (done[-1][0], max(done[-1][1], end))
        else:
            done.append((start, end))
    return done


def _led_past(neck: tuple[float, float], length: float, stations: Sequence[float], width: float) -> tuple[float, float]:
    start = min((at - width for at in stations if neck[0] - width < at <= neck[0]), default=neck[0])
    end = max((at + width for at in stations if neck[1] <= at < neck[1] + width), default=neck[1])
    # the ends of a run are at a pad, a via or another run
    return (0.0 if start < width else start), (length if length - end < width else end)


def _neck(line: _Line, layer: str, span: tuple[float, float], stretches: Iterable[_Stretch], *, least: float) -> Neck:
    tightest = min(
        (one for one in stretches if one.start < span[1] - _ROUNDING and one.end > span[0] + _ROUNDING),
        key=lambda one: one.room,
    )
    width = max(least, on_width_grid(2 * tightest.room))
    return Neck(layer, line.point(span[0]), line.point(span[1]), span[1] - span[0], width, tightest.obstacle)


def _cut(line: _Line, layer: str, necks: Sequence[tuple[tuple[float, float], Neck]], wanted: float) -> CopperRun:
    """The run with a point where each neck starts and ends."""
    ends = (at for span, _ in necks for at in span)
    # no second point beside a corner: the piece between them would be shorter than KiCad draws
    ways = sorted({*line.at, *(at for at in ends if min(abs(at - corner) for corner in line.at) > _ON)})
    widths = tuple(
        next((neck.width for (a, b), neck in necks if a <= (start + end) / 2 <= b), wanted)
        for start, end in pairwise(ways)
    )
    return CopperRun(layer, tuple(line.point(way) for way in ways), widths)


@dataclass(frozen=True)
class PourLimit:
    """What the ground pours must keep.

    Attributes:
        board: the pours of the board before anything was drawn, by net.
        keep: the share each pour keeps of its area in the same drawing before the widening, and all of them together
            of ``board``.
    """

    board: Mapping[str, PourState]
    keep: float

    def loss(self, drawn: Mapping[str, PourState], now: Mapping[str, PourState]) -> str:
        """Why the pours ``now`` are too small, ``drawn`` being those before the widening; ``""`` when they are not."""
        for net, was in sorted(drawn.items()):
            left = now[net].area if net in now else 0.0
            if left < self.keep * was.area:
                return f"{net}'s pour keeps {_share(left, was.area)} the drawing left it, {self.keep:.0%} is the least"
        had, has = (sum(one.area for one in pours.values()) for pours in (self.board, now))
        if has < self.keep * had:
            return f"the ground pours keep {_share(has, had)} they had, {self.keep:.0%} is the least"
        return ""


def _share(left: float, was: float) -> str:
    return f"{left / was:.1%} of the {was:.1f} mm2"


@dataclass(frozen=True)
class Widened:
    """The new copper of every net after the widening.

    Attributes:
        nets: it, in the order the copper was given.
        given_back: per net that went back to the width it was drawn at, why.
        fills: how often the pours were filled.
    """

    nets: tuple[WidenedCopper, ...]
    given_back: Mapping[str, str]
    fills: int


def widen_within_pours(
    problem: RedrawProblem,
    copper: Sequence[NetCopper],
    wanted: Mapping[str, float],
    *,
    limit: PourLimit,
    pours: Callable[[Sequence[NetCopper]], Mapping[str, PourState]],
) -> Widened:
    """Widen the nets of ``copper`` one after the other, the widest first, as far as the ground pours allow.

    While the pours have lost too much, the net that was widened last goes back to the width it was drawn at.

    Args:
        problem: what the copper answers.
        copper: the new copper of each net, as drawn.
        wanted: the width each net should have, mm; one that is not named keeps its own.
        limit: what the pours must keep.
        pours: the ground pours of the board with that new copper, by net: filled once before the widening, and after it
            at most once for each net that grew.
    """
    now = {one.net.name: WidenedCopper(one) for one in copper}
    drawn = dict(now)
    grown: list[str] = []
    for net in order_by_width((track for one in copper for track in one.tracks), wanted):
        others = [one.copper for name, one in now.items() if name != net]
        done = widen_copper(problem, now[net].copper, others, wanted=wanted[net])
        if done.copper != now[net].copper:
            grown.append(net)
        now[net] = done
    if not grown:
        return Widened(tuple(now.values()), {}, 0)
    before, fills = pours(copper), 1
    given_back: dict[str, str] = {}
    while grown:
        fills += 1
        loss = limit.loss(before, pours([one.copper for one in now.values()]))
        if not loss:
            break
        net = grown.pop()
        now[net] = drawn[net]
        given_back[net] = loss
    return Widened(tuple(now.values()), given_back, fills)
