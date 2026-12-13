"""Rip-up and re-route on a finished sheet: the wires of turned pins deleted and drawn again on the grid.

A symbol turned in place cannot keep its wires by dragging their ends (a turn puts every pin on another side;
corners alone gave 6 clean turns of 39 on a real design). Instead :func:`rip_up` deletes each moving pin's wire
up to its far point, the first point that is not part of that run (another part's pin, a label, a power flag, a
no-connect flag, a junction of three or more pieces, a wire's loose end); the caller turns the symbol; and
:func:`route_jobs` draws a wire from each turned pin back to its far point on the 1.27 mm grid.

The router is a cheapest-path search over grid points (A*), each step one grid step, never through a point
anything else occupies (a wire, a pin and its line, a label, a flag) nor across a part's body, a power symbol, a
label's text or a sheet symbol. It prefers readable wires: a bend costs :data:`BEND_COST` steps, a step through a
part's reference or value text :data:`TEXT_COST`, a step next to the ends of routes still to come
:data:`RESERVE_COST` (so an early route does not wall a later one in), and a step 1.27 mm beside a wire or an
item :data:`NEAR_COST` (the spacing cost, which kept new 1.27 mm parallel runs to 4 in 39 turns where 28 had
them without it). A wire leaving a pin starts straight out of it, and one ending at a pin arrives straight in.

The routes are drawn shortest first. When one finds no path, it is moved to the front and all are drawn again
from the ripped drawing (:data:`FAILED_FIRST_RETRIES` times), then in other fixed orders, at most
``max_attempts`` attempts in all (:data:`TURN_MAX_ATTEMPTS`). A route that finds no path while drawn first finds
none in any order (the others only add obstacles), so the search stops there. The orders are fixed, so the same
drawing always routes the same way.

Time: one attempt searches once per route, each search bounded by the sheet's drawn area grown by
:data:`SEARCH_MARGIN` grid steps (never more than the page: an A4 page is about 35 000 grid points, four
search states each); a route that finds no path searches all of that. Every state a search takes off its queue is
one step of a :class:`SearchBudget` the caller may pass; the change pass gives all turns of one list one budget of
:data:`LIST_SEARCH_STEPS` steps, so a list's routing time has a stated bound whatever its turns, and a routing that
runs the budget out ends as :class:`SearchSpent`. Memory: the obstacle sets of one sheet (a few per grid point drawn
on) and one search's states, freed after each attempt; nothing grows with the number of attempts.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.schematic.geometry import GRID, Point, inside, key
from kicad_skill.domain.schematic.lint import cuts, field_box, label_box
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    from kicad_skill.domain.schematic.drag import Box, Segment
    from kicad_skill.domain.schematic.lint import SheetGeometry

__all__ = [
    "BEND_COST",
    "FAILED_FIRST_RETRIES",
    "LIST_SEARCH_STEPS",
    "NEAR_COST",
    "RESERVE_COST",
    "SEARCH_MARGIN",
    "TEXT_COST",
    "TURN_LENGTH_FACTOR",
    "TURN_MAX_ATTEMPTS",
    "TURN_MAX_PINS",
    "Field",
    "Lead",
    "PinExit",
    "RipUp",
    "RouteJob",
    "Routed",
    "SearchBudget",
    "SearchSpent",
    "Unrouted",
    "merge_straight",
    "parallel_run",
    "rip_up",
    "route_jobs",
    "turned",
    "wire_length",
    "wired_points",
]

#: The most wired pins a turned symbol (or a turned block's boundary) may have; more are refused unsearched.
TURN_MAX_PINS = 6

#: The most attempts (whole routings of every pin) one turn may take.
TURN_MAX_ATTEMPTS = 64

#: A turn whose wires are this many times as long as the wires it deleted, or longer, is kept only when it lowers
#: the lint (errors, then warnings, then crossings); a shorter one is kept as built.
TURN_LENGTH_FACTOR = 1.5

#: The most search steps (states taken off a route search's queue) the turns of one change list take together.
#: A step costs about the same on any page (measured: 3.0 microseconds a step over a whole empty A4 page, 3.9 over
#: A1, 5.3 at most in any search of pwm SMD's turns), so the budget bounds a list's searching to about 53 s. The rest
#: of a turn is not bounded by it: its checks grow with the sheet it changes and the design's connection check. As
#: measured on pwm SMD (6 sheets, 44 units), 256 turns took about 10 s of CPU in all and 0.21 s the longest entry,
#: search included, well under the judge's 300 s generator timeout; a much larger design takes longer. All 40 wired
#: parts of pwm SMD turned once each take 60,272 steps.
LIST_SEARCH_STEPS = 10_000_000

#: Attempts that move the route which found no path to the front before the other fixed orders are tried.
FAILED_FIRST_RETRIES = 6

#: What one bend costs, in grid steps.
BEND_COST = 4

#: What one step through a part's reference or value text costs, in grid steps.
TEXT_COST = 6

#: What one step next to the end of a route still to be drawn costs, in grid steps.
RESERVE_COST = 8

#: What one step 1.27 mm beside a wire or an item costs, in grid steps (the spacing cost).
NEAR_COST = 2

#: How far past what the sheet draws a route may wander, in grid steps.
SEARCH_MARGIN = 8

Cell = tuple[int, int]  # a grid point, in grid steps
Step = tuple[int, int]  # one grid step: (1, 0), (-1, 0), (0, 1) or (0, -1)
Edge = tuple[Cell, Cell]
_State = tuple[Cell, Step | None]  # a search state: where a route is and the way it came in

_STEPS: tuple[Step, ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))
_THROUGH = 2  # a run of wire goes on through a point where exactly two pieces meet
_SMALLEST_PRIME = 3
_RAY = 6  # grid steps straight out of a pin a wire may run past its own part's graphics
_LINE_END_ARRIVAL = 3  # times BEND_COST: a corner at a line's end or under a label reads as a junction
# Quarter turns counterclockwise on the sheet (y down): (dx, dy) -> (dx cos + dy sin, dy cos - dx sin).
_TURNS = {90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def _cell(p: Point) -> Cell:
    return round(p[0] / GRID), round(p[1] / GRID)


def _point(c: Cell) -> Point:
    return key((c[0] * GRID, c[1] * GRID))


def _pos(p: Point) -> str:
    return f"({number(p[0])}, {number(p[1])})"


def turned(p: Point, about: Point, angle: int) -> Point:
    """``p`` turned counterclockwise on the sheet by ``angle`` (90, 180 or 270) about ``about``.

    Example:
        >>> turned((2.54, 0.0), (0.0, 0.0), 90)
        (0.0, -2.54)

    Raises:
        ValueError: ``angle`` is not 90, 180 or 270.
    """
    if angle not in _TURNS:
        raise ValueError(f"angle {angle} is not 90, 180 or 270")
    cos, sin = _TURNS[angle]
    dx, dy = p[0] - about[0], p[1] - about[1]
    return key((about[0] + dx * cos + dy * sin, about[1] + dy * cos - dx * sin))


def wire_length(wires: Iterable[Segment]) -> float:
    """The total length of ``wires`` in mm (each horizontal or vertical)."""
    return sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in wires)


def wired_points(wires: Sequence[Segment], points: Iterable[Point]) -> list[Point]:
    """The ``points`` a wire ends on or runs through, in the order given."""
    keyed = [(key(a), key(b)) for a, b in wires]
    return [p for p in map(key, points) if any(p in w or inside(p, *w) for w in keyed)]


# --- rip-up ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Lead:
    """One deleted run of wire: from a moving point to its far point, where the route goes back to.

    ``far`` is another moving point when the run joined two of them.
    """

    start: Point
    far: Point


@dataclass(frozen=True)
class RipUp:
    """The wires left after a rip-up, the runs deleted, and their length in mm."""

    kept: tuple[Segment, ...]
    leads: tuple[Lead, ...]
    removed: float


_Touch = dict[Point, list[int]]  # a point -> the pieces of wire ending there


@dataclass(frozen=True)
class _Piece:
    wire: int
    a: Point
    b: Point


def _pieces(wires: Sequence[Segment], cuts_at: Collection[Point]) -> list[_Piece]:
    """Each wire split at every point of ``cuts_at`` strictly inside it, in wire order."""
    out: list[_Piece] = []
    for index, (a, b) in enumerate(wires):
        points = sorted({key(a), key(b)} | {p for p in cuts_at if inside(p, a, b)})
        out += [_Piece(index, p, q) for p, q in pairwise(points)]
    return out


@dataclass(frozen=True)
class _Runs:
    """The pieces of a sheet's wires, which pieces end at each point, and the points a run stops at."""

    pieces: Sequence[_Piece]
    touch: _Touch
    stops: set[Point]

    def walk(self, start: Point, first: int, gone: set[int]) -> Point:
        """Follow the run from ``start`` through piece ``first``, adding its pieces to ``gone``; return its end."""
        current, piece = start, first
        while True:
            gone.add(piece)
            here = self.pieces[piece]
            current = here.b if here.a == current else here.a
            onward = [i for i in self.touch[current] if i not in gone]
            if current in self.stops or len(self.touch[current]) != _THROUGH or not onward:
                return current
            piece = onward[0]


def _rejoined(wires: Sequence[Segment], pieces: Sequence[_Piece], gone: set[int]) -> list[Segment]:
    """``wires`` without the ``gone`` pieces: a wire not touched as drawn, a cut one as its contiguous runs."""
    kept: dict[int, list[_Piece]] = defaultdict(list)
    cut: set[int] = set()
    for index, piece in enumerate(pieces):
        (cut.add(piece.wire) if index in gone else kept[piece.wire].append(piece))
    out: list[Segment] = []
    for wire, (a, b) in enumerate(wires):
        if wire not in cut:
            out.append((a, b))
            continue
        runs: list[list[Point]] = []
        for piece in kept[wire]:
            if runs and runs[-1][-1] == piece.a:
                runs[-1].append(piece.b)
            else:
                runs.append([piece.a, piece.b])
        out += [(run[0], run[-1]) for run in runs]
    return out


def rip_up(wires: Sequence[Segment], *, starts: Collection[Point], stops: Collection[Point]) -> RipUp:
    """Delete the wire runs leaving each of ``starts`` up to their far points.

    A run ends at the first point that is one of ``stops`` or ``starts`` (pins, labels, flags: the caller lists
    them), where three or more pieces of wire meet, or where a wire ends loose. A wire passing through a start or a
    stop is split there; what is left of a cut wire is kept as its contiguous runs, every other wire as drawn.

    Args:
        wires: the sheet's wires.
        starts: the points that move (the turned pins), each on the grid.
        stops: every other point something connects at.

    Returns:
        The wires kept, one lead per deleted run (in the order of ``starts``, then of the wires), and the deleted
        length.
    """
    held = {key(p) for p in starts} | {key(p) for p in stops}
    pieces = _pieces(wires, held | {key(p) for w in wires for p in w})
    touch: _Touch = defaultdict(list)
    for index, piece in enumerate(pieces):
        touch[piece.a].append(index)
        touch[piece.b].append(index)
    runs = _Runs(pieces, touch, held)
    gone: set[int] = set()
    leads: list[Lead] = []
    for start in dict.fromkeys(map(key, starts)):
        for first in touch[start]:
            if first in gone:
                continue
            far = runs.walk(start, first, gone)
            if far != start:
                leads.append(Lead(start, far))
    removed = wire_length((p.a, p.b) for i, p in enumerate(pieces) if i in gone)
    return RipUp(tuple(_rejoined(wires, pieces, gone)), tuple(leads), removed)


# --- the obstacle field -----------------------------------------------------------------------------------------


def _line(a: Point, b: Point) -> list[Cell]:
    """The grid points of the horizontal or vertical segment a-b, from a to b."""
    ca, cb = _cell(a), _cell(b)
    count = max(abs(ca[0] - cb[0]), abs(ca[1] - cb[1]))
    if count == 0:
        return [ca]
    dx, dy = (cb[0] - ca[0]) // count, (cb[1] - ca[1]) // count
    return [(ca[0] + k * dx, ca[1] + k * dy) for k in range(count + 1)]


def _box_cells(box: Box) -> tuple[int, int, int, int]:
    return int(box[0] // GRID) - 1, int(box[1] // GRID) - 1, int(box[2] // GRID) + 2, int(box[3] // GRID) + 2


def _edges_into(box: Box) -> set[Edge]:
    """Both directions of every unit grid edge that enters the inside of ``box``."""
    x0, y0, x1, y1 = _box_cells(box)
    found: set[Edge] = set()
    for x in range(x0, x1):
        for y in range(y0, y1):
            for dx, dy in ((1, 0), (0, 1)):
                a, b = (x, y), (x + dx, y + dy)
                if cuts(_point(a), _point(b), box):
                    found |= {(a, b), (b, a)}
    return found


def _out_of(at: Point, end: Point) -> Step | None:
    """The direction a wire leaves a pin in: from the inner end of its line through its connection point."""
    a, e = _cell(at), _cell(end)
    if a == e:
        return None
    return (a[0] > e[0]) - (a[0] < e[0]), (a[1] > e[1]) - (a[1] < e[1])


@dataclass(frozen=True)
class PinExit:
    """A pin as the router sees it: its part, and the step a wire leaving it takes (None for a pin with no line)."""

    ref: str
    out: Step | None


def _bounds_of(cells: Iterable[Cell], page: Box | None) -> tuple[int, int, int, int]:
    listed = list(cells) or [(0, 0)]
    xs, ys = [c[0] for c in listed], [c[1] for c in listed]
    x0, y0, x1, y1 = min(xs) - SEARCH_MARGIN, min(ys) - SEARCH_MARGIN, max(xs) + SEARCH_MARGIN, max(ys) + SEARCH_MARGIN
    if page is None:
        return x0, y0, x1, y1
    p0, p1 = _cell((page[0], page[1])), _cell((page[2], page[3]))
    return max(x0, p0[0]), max(y0, p0[1]), min(x1, p1[0]), min(y1, p1[1])


@dataclass
class Field:
    """What a route may not cross and what it pays for on one sheet, in grid steps.

    Build it with :meth:`of` from the sheet as it stands, or :meth:`open` for a field with nothing on it (what a
    route looks like with every obstacle ignored).

    Attributes:
        bounds: the grid points a search may visit, x0, y0, x1, y1 inclusive.
        taken: points a route may not pass (it may end on one).
        blocked: edges into a body, a power symbol, a label's text or a sheet symbol.
        owners: for each blocked edge, the parts whose body it enters (``""`` for anything else).
        text: edges through a part's reference or value text.
        near: points next to a taken point.
        pins: each pin's grid point, its part and the direction a wire leaves it in.
    """

    bounds: tuple[int, int, int, int]
    taken: set[Cell] = field(default_factory=set[Cell])
    blocked: set[Edge] = field(default_factory=set[Edge])
    owners: dict[Edge, set[str]] = field(default_factory=dict[Edge, set[str]])
    text: set[Edge] = field(default_factory=set[Edge])
    near: set[Cell] = field(default_factory=set[Cell])
    pins: dict[Cell, PinExit] = field(default_factory=dict[Cell, PinExit])

    @classmethod
    def open(cls, bounds: tuple[int, int, int, int]) -> Field:
        """A field with nothing on it inside ``bounds`` (grid points)."""
        return cls(bounds)

    @classmethod
    def of(cls, geometry: SheetGeometry, *, page: Box | None = None) -> Field:
        """The field of a sheet as ``geometry`` shows it; ``page`` (mm) caps how far a search may wander."""
        made = cls((0, 0, 0, 0))
        made._pins_of(geometry)
        made._bodies_of(geometry)
        for part in geometry.parts:
            for text in part.fields:
                made.text |= _edges_into(field_box(text))
        for a, b in geometry.wires:
            made.taken.update(_line(a, b))
        made.taken.update(_cell(p) for p in (*(lab.at for lab in geometry.labels), *(p.at for p in geometry.powers)))
        made.taken.update(_cell(port.at) for port in geometry.ports)
        made.near = {(c[0] + dx, c[1] + dy) for c in made.taken for dx, dy in _STEPS}
        made.bounds = _bounds_of([*made.taken, *(e[0] for e in made.blocked)], page)
        return made

    def _pins_of(self, geometry: SheetGeometry) -> None:
        for part in geometry.parts:
            for pin in part.pins:
                line = _line(pin.at, pin.end)
                self.taken.update(line)  # its connection point and the line a reader sees
                self.pins[line[0]] = PinExit(part.ref, _out_of(pin.at, pin.end))

    def _bodies_of(self, geometry: SheetGeometry) -> None:
        boxes = [(part.ref, part.outline) for part in geometry.parts if part.outline is not None]
        boxes += [("", power.outline) for power in geometry.powers if power.outline is not None]
        boxes += [("", label_box(label)) for label in geometry.labels]
        boxes += [("", sheet.box) for sheet in geometry.sheets]
        for owner, box in boxes:
            for edge in _edges_into(box):
                self.blocked.add(edge)
                self.owners.setdefault(edge, set()).add(owner)

    def copy(self) -> Field:
        """A field to draw routes into; this one stays as it is."""
        return Field(self.bounds, set(self.taken), self.blocked, self.owners, self.text, set(self.near), self.pins)

    def add(self, path: Sequence[Cell]) -> None:
        """Mark a drawn route's points taken."""
        self.taken.update(path)
        self.near.update((c[0] + dx, c[1] + dy) for c in path for dx, dy in _STEPS)


# --- one route --------------------------------------------------------------------------------------------------


def _ray(start: Cell, out: Step | None) -> set[Edge]:
    """Both directions of the unit edges straight out of ``start`` in direction ``out``, :data:`_RAY` steps."""
    if out is None:
        return set()
    cells = [(start[0] + k * out[0], start[1] + k * out[1]) for k in range(_RAY + 1)]
    return {e for a, b in pairwise(cells) for e in ((a, b), (b, a))}


@dataclass(frozen=True)
class _Search:
    """One route's question: from ``start`` to ``goal``, arriving in ``arrive`` at ``arrive_cost`` otherwise."""

    start: Cell
    goal: Cell
    first: Step | None
    arrive: Step | None
    arrive_cost: int
    mine: frozenset[str]
    leads: frozenset[Edge]
    reserved: frozenset[Cell]


def _question(found: Field, start: Cell, goal: Cell, *, arrive: Step | None, reserved: Iterable[Cell]) -> _Search:
    start_pin, goal_pin = found.pins.get(start), found.pins.get(goal)
    first = start_pin.out if start_pin is not None else None
    last = goal_pin.out if goal_pin is not None else None
    cost = BEND_COST if last is not None or arrive is None else _LINE_END_ARRIVAL * BEND_COST
    into = (-last[0], -last[1]) if last is not None else arrive
    mine = frozenset(p.ref for p in (start_pin, goal_pin) if p is not None)
    leads = frozenset(_ray(start, first) | _ray(goal, last))
    return _Search(start, goal, first, into, cost, mine, leads, frozenset(reserved))


def _passable(found: Field, ask: _Search, here: Cell, there: Cell) -> bool:
    x0, y0, x1, y1 = found.bounds
    if not (x0 <= there[0] <= x1 and y0 <= there[1] <= y1):
        return False
    if there != ask.goal and there in found.taken:
        return False
    edge = (here, there)
    return edge not in found.blocked or (edge in ask.leads and found.owners[edge] <= ask.mine)


def _step_cost(found: Field, ask: _Search, edge: Edge, heading: Step | None) -> int:
    """What stepping along ``edge`` costs when the route so far ran in ``heading``."""
    here, there = edge
    step = (there[0] - here[0], there[1] - here[1])
    cost = 1 + (BEND_COST if heading is not None and step != heading else 0)
    cost += TEXT_COST if edge in found.text else 0
    if there != ask.goal:
        cost += RESERVE_COST if there in ask.reserved else 0
        cost += NEAR_COST if there in found.near else 0
    elif ask.arrive is not None and step != ask.arrive:
        cost += ask.arrive_cost
    return cost


class _NoPath(Enum):
    """Why a search drew nothing."""

    NONE = "no path"
    SPENT = "the budget ran out"


def _route(found: Field, ask: _Search, budget: SearchBudget | None) -> list[Cell] | _NoPath:
    """The cheapest path of grid points from ``ask.start`` to ``ask.goal``, or why there is none.

    Each state taken off the queue takes one step of ``budget``; when it has none left the search ends there.
    """
    goal = ask.goal

    def estimate(c: Cell) -> int:
        return abs(c[0] - goal[0]) + abs(c[1] - goal[1])

    best: dict[_State, int] = {(ask.start, ask.first): 0}
    came: dict[_State, _State] = {}
    heap: list[tuple[int, int, Cell, Step | None]] = [(estimate(ask.start), 0, ask.start, ask.first)]
    while heap:
        if budget is not None and not budget.take():
            return _NoPath.SPENT
        _, cost, here, heading = heapq.heappop(heap)
        if here == goal:
            return _path((here, heading), came)
        if cost > best.get((here, heading), cost):
            continue
        for step in _STEPS:
            there = (here[0] + step[0], here[1] + step[1])
            if not _passable(found, ask, here, there):
                continue
            total = cost + _step_cost(found, ask, (here, there), heading)
            if total < best.get((there, step), total + 1):
                best[(there, step)] = total
                came[(there, step)] = (here, heading)
                heapq.heappush(heap, (total + estimate(there), total, there, step))
    return _NoPath.NONE


def _path(end: _State, came: dict[_State, _State]) -> list[Cell]:
    path = [end[0]]
    state = end
    while state in came:
        state = came[state]
        path.append(state[0])
    return path[::-1]


def _runs(path: Sequence[Cell]) -> list[Segment]:
    """A grid path as its straight runs, in sheet points."""
    out: list[Segment] = []
    start = path[0]
    for a, b, c in zip(path, path[1:], path[2:], strict=False):  # each point with the next two
        if (b[0] - a[0], b[1] - a[1]) != (c[0] - b[0], c[1] - b[1]):
            out.append((_point(start), _point(b)))
            start = b
    out.append((_point(start), _point(path[-1])))
    return out


def _line_end_arrival(wires: Sequence[Segment], goal: Point) -> Step | None:
    """Into a point where exactly one wire ends: the step that continues that wire straight; else None.

    The new wire leaves the line's end away from the line, so it arrives there stepping towards the line.
    """
    ending = [w for w in wires if goal in (key(w[0]), key(w[1]))]
    if len(ending) != 1:
        return None
    a, b = key(ending[0][0]), key(ending[0][1])
    other = b if a == goal else a
    dx, dy = _cell(goal)[0] - _cell(other)[0], _cell(goal)[1] - _cell(other)[1]
    return (dx < 0) - (dx > 0), (dy < 0) - (dy > 0)


# --- all routes of one turn -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteJob:
    """One wire to draw: from ``start`` (a turned pin) to ``goal`` (its far point), on the grid."""

    start: Point
    goal: Point

    def distance(self) -> float:
        """The straight-line grid distance, mm (what "shortest first" sorts by)."""
        return abs(self.start[0] - self.goal[0]) + abs(self.start[1] - self.goal[1])


@dataclass(frozen=True)
class Routed:
    """Every job drawn: the new wires (straight runs), their length in mm, and the attempts it took."""

    wires: tuple[Segment, ...]
    length: float
    attempts: int


@dataclass
class SearchBudget:
    """The search steps one change list's routings may take together; every routing given it takes from it.

    Attributes:
        steps: the steps allowed in all.
        used: the steps taken so far.
    """

    steps: int
    used: int = 0

    def __post_init__(self) -> None:
        if self.steps < 0:
            raise ValueError(f"search steps {self.steps} is below 0")

    def take(self) -> bool:
        """Take one step; False, taking none, when every step is used."""
        if self.used >= self.steps:
            return False
        self.used += 1
        return True


@dataclass(frozen=True)
class SearchSpent:
    """The budget ran out while ``job`` was searched, in attempt ``attempts``: nothing was drawn."""

    job: RouteJob
    attempts: int


@dataclass(frozen=True)
class _Failed:
    """The job an attempt could not draw, and whether the budget ran out (else it found no path)."""

    job: RouteJob
    spent: bool


@dataclass(frozen=True)
class Unrouted:
    """No attempt drew every job: the job that failed last and the attempts made."""

    job: RouteJob
    attempts: int

    def detail(self) -> str:
        """One line naming the job and the attempts."""
        return f"no route from {_pos(self.job.start)} to {_pos(self.job.goal)} (attempts: {self.attempts})"


def _halo(jobs: Iterable[RouteJob]) -> set[Cell]:
    """The points next to the ends of ``jobs``: stepping there costs :data:`RESERVE_COST`."""
    ends = [_cell(p) for job in jobs for p in (job.start, job.goal)]
    return {(c[0] + dx, c[1] + dy) for c in ends for dx, dy in _STEPS}


def _prime_above(n: int) -> int:
    """The smallest prime above ``n``, at least 3 (so there are at least two multipliers)."""
    candidate = max(n + 1, _SMALLEST_PRIME)
    while any(candidate % d == 0 for d in range(2, int(candidate**0.5) + 1)):
        candidate += 1
    return candidate


def _reordered(jobs: Sequence[RouteJob], attempt: int) -> list[RouteJob]:
    """A fixed order of ``jobs`` for ``attempt``: job ``i`` goes to place ``(i + 1) * m + r`` modulo a prime.

    Each multiplier ``m`` (1 .. prime - 1) gives another order, each shift ``r`` another first job.
    """
    prime = _prime_above(len(jobs))
    factor = attempt % (prime - 1) + 1
    shift = attempt // (prime - 1)
    ranked = sorted(range(len(jobs)), key=lambda i: ((i + 1) * factor + shift) % prime)
    return [jobs[i] for i in ranked]


def _attempt(
    base: Field, order: Sequence[RouteJob], wires: Sequence[Segment], budget: SearchBudget | None
) -> list[Segment] | _Failed:
    """Draw ``order`` on a copy of ``base`` over ``wires``: the new wires, or the first job that could not be drawn."""
    drawn = base.copy()
    new: list[Segment] = []
    for index, job in enumerate(order):
        goal = key(job.goal)
        ask = _question(
            drawn,
            _cell(job.start),
            _cell(goal),
            arrive=_line_end_arrival([*wires, *new], goal),
            reserved=_halo(order[index + 1 :]),
        )
        path = _route(drawn, ask, budget)
        if isinstance(path, _NoPath):
            return _Failed(job, spent=path is _NoPath.SPENT)
        new += _runs(path) if len(path) > 1 else []
        drawn.add(path)
    return new


def route_jobs(
    base: Field,
    jobs: Sequence[RouteJob],
    *,
    wires: Sequence[Segment],
    max_attempts: int = TURN_MAX_ATTEMPTS,
    budget: SearchBudget | None = None,
) -> Routed | Unrouted | SearchSpent:
    """Draw a wire for every job over ``base``, shortest job first, retrying in other orders.

    Args:
        base: the sheet's field with the ripped wires gone and the symbol turned; not changed.
        jobs: the wires to draw.
        wires: the wires the sheet keeps (a route arriving where one wire ends continues it straight).
        max_attempts: the most attempts; each draws every job once in one order.
        budget: the search steps this routing may take, shared with the caller's other routings; None: no limit
            but ``max_attempts``.

    Returns:
        The new wires when an attempt drew every job, else the job that failed in the last attempt. A job that
        finds no path while drawn first fails in every order (the others only add obstacles), so the search stops
        there. When ``budget`` runs out during a search, the job searched and the attempt, nothing drawn.

    Raises:
        ValueError: ``max_attempts`` is below 1.
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts {max_attempts} is below 1")
    first = sorted(jobs, key=RouteJob.distance)
    order = first
    failed = first[0] if first else RouteJob((0.0, 0.0), (0.0, 0.0))
    for attempt in range(1, max_attempts + 1):
        drawn = _attempt(base, order, wires, budget)
        if not isinstance(drawn, _Failed):
            return Routed(tuple(drawn), wire_length(drawn), attempt)
        if drawn.spent:
            return SearchSpent(drawn.job, attempt)
        if drawn.job == order[0]:
            return Unrouted(drawn.job, attempt)  # it failed with nothing else drawn yet: no order can help it
        failed = drawn.job
        if attempt <= FAILED_FIRST_RETRIES:
            order = [failed, *(j for j in order if j != failed)]
        else:
            order = _reordered(first, attempt - FAILED_FIRST_RETRIES)
    return Unrouted(failed, max_attempts)


# --- tidying and judging ------------------------------------------------------------------------------------------


def merge_straight(wires: Sequence[Segment], new: Collection[Segment], *, held: Collection[Point]) -> list[Segment]:
    """``wires`` with two collinear wires that meet end to end joined, when one of them is new.

    Only where nothing else meets: no third wire and no point of ``held`` (pins, power symbols, flags) there.
    """
    out = [(key(a), key(b)) for a, b in wires]
    fresh = {(key(a), key(b)) for a, b in new}
    keep = {key(p) for p in held}
    while (joined := _join_once(out, fresh, keep)) is not None:
        out, fresh = joined
    return out


def _join_once(
    wires: list[Segment], fresh: set[Segment], held: set[Point]
) -> tuple[list[Segment], set[Segment]] | None:
    ends: dict[Point, list[Segment]] = defaultdict(list)
    for w in wires:
        ends[w[0]].append(w)
        ends[w[1]].append(w)
    for p, meeting in ends.items():
        if len(meeting) != _THROUGH or p in held or not (set(meeting) & fresh):
            continue
        (a, b), (c, d) = meeting
        u, v = (b if a == p else a), (d if c == p else c)
        if (u[0] == p[0] == v[0] or u[1] == p[1] == v[1]) and u != v:
            joined = (u, v)
            return [w for w in wires if w not in meeting] + [joined], (fresh - set(meeting)) | {joined}
    return None


def _unit_steps(wires: Iterable[Segment]) -> set[Edge]:
    steps: set[Edge] = set()
    for a, b in wires:
        line = _line(a, b)
        steps |= {(min(p, q), max(p, q)) for p, q in pairwise(line)}
    return steps


def _hugs(wires: Iterable[Segment]) -> set[tuple[Edge, Edge]]:
    """Each pair of unit steps of ``wires`` running side by side one grid step apart."""
    steps = _unit_steps(wires)
    found: set[tuple[Edge, Edge]] = set()
    for p, q in steps:
        across = (0, 1) if p[1] == q[1] else (1, 0)
        beside = ((p[0] + across[0], p[1] + across[1]), (q[0] + across[0], q[1] + across[1]))
        if beside in steps:
            found.add(((p, q), beside))
    return found


def parallel_run(before: Sequence[Segment], after: Sequence[Segment]) -> str | None:
    """A stretch of ``after`` running 1.27 mm beside and along another wire, a pair ``before`` did not have."""
    new = sorted(_hugs(after) - _hugs(before))
    if not new:
        return None
    (p, _), (q, _) = new[0]
    return f"wires run 1.27 mm apart side by side at {_pos(_point(p))} and {_pos(_point(q))}"
