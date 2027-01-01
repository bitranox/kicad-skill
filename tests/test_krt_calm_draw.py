"""The track drawing engine, the patch ``10-calm-draw.patch`` to the pinned router, run in the router's own Python.

Every board here is a few square millimetres, its problem written as the plain rows the engine takes. What a drawing
must keep is measured with this project's own geometry, never read from the engine's log.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from dataclasses import dataclass, field
from itertools import combinations, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from krt_fixtures import cargo_missing

from kicad_skill.adapters.krt.calm_draw import calm_draw, widest_ways
from kicad_skill.adapters.krt.provision import SHIPPED_PATCHES, KrtInstallation, find_build_tools, provision
from kicad_skill.domain.pcb.polygon import Point, Polygon, segment_distance
from kicad_skill.domain.pcb.redraw_problem import EngineInput
from kicad_skill.domain.routing.krt import DRAW_PATCH

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from kicad_skill.adapters.krt.settings import KrtSettings

PATCH = SHIPPED_PATCHES / DRAW_PATCH

pytestmark = [
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

XY = tuple[float, float]
Row = tuple[object, ...]

GAP = 0.2
STEP = 0.1
WIDTH = 0.4
VIA = 0.8
DRILL = 0.4
#: Lengths are compared to KiCad's own unit, a nanometre.
SAME = 1e-6
FRONT, BACK = 0, 1

OPTIONS: dict[str, float] = {
    "slant": 2.5,
    "bend_45": 0.8,
    "bend_90": 9.0,
    "room": 1.0,
    "room_price": 3.0,
    "back": 1.6,
    "via": 18.0,
    "pad_zone": 0.5,
    "pad_slant": 6.0,
    "pad_bend": 1.0,
    "branch_run": 0.6,
    "branch_via": 0.3,
    "rounds": 40,
    "tidy": 4,
    "better": 1,
    "hole_gap": 0.25,
    "hole_to_hole": 0.25,
}
COUNTS = ("rounds", "tidy", "better")
#: Slants, bends and layers cost nothing extra: what keeps a rule here is the rule, not its price.
CHEAP_SLANTS = {"slant": 1.0, "bend_45": 0.0, "bend_90": 0.0, "pad_slant": 0.0, "pad_bend": 0.0, "room_price": 0.0}

#: Run by the router's Python: one call as JSON on stdin, its answer or its error as JSON on stdout.
CHILD = """
import json, sys
sys.path.insert(0, sys.argv[1])
import grid_router
def rows(value):
    if isinstance(value, dict):
        return {name: rows(inner) for name, inner in value.items()}
    return tuple(map(rows, value)) if isinstance(value, list) else value
call = json.load(sys.stdin)
try:
    answer = {"answer": getattr(grid_router, call["name"])(*map(rows, call["arguments"]))}
except Exception as error:
    answer = {"error": [type(error).__name__, str(error)]}
if sys.platform == "linux":
    with open("/proc/self/status", encoding="ascii") as status:
        answer["peak_kb"] = next(int(line.split()[1]) for line in status if line.startswith("VmHWM"))
json.dump(answer, sys.stdout)
"""


class CallError(Exception):
    """The engine refused a call: the name of the Python exception, then its text."""


@pytest.fixture(scope="session")
def drawing_router(krt: KrtSettings) -> KrtInstallation:
    """The router as ``route setup`` builds it from the default settings, the build every ``krt`` test shares."""
    return provision(krt).installation


@dataclass(frozen=True)
class Way:
    """What the engine drew of one net."""

    found: bool
    price: float
    lines: tuple[tuple[int, tuple[XY, ...]], ...]
    vias: tuple[XY, ...]

    def pieces(self, layer: int | None = None) -> Iterator[tuple[XY, XY]]:
        for on, points in self.lines:
            if layer in (None, on):
                yield from pairwise(points)


@dataclass(frozen=True)
class Drawing:
    ways: tuple[Way, ...]
    touching: tuple[tuple[int, int], ...]
    searches: int
    raw: object
    peak_kb: int


@dataclass(frozen=True)
class Copper:
    """A filled polygon on one layer."""

    layer: int
    corners: tuple[XY, ...]

    def lines(self) -> list[Row]:
        return [(*a, *b) for a, b in pairwise((*self.corners, self.corners[0]))]

    def polygon(self) -> Polygon:
        return Polygon(tuple(Point(*corner) for corner in self.corners))


def box(layer: int, centre: XY, size: XY) -> Copper:
    (x, y), (w, h) = centre, (size[0] / 2, size[1] / 2)
    return Copper(layer, ((x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h)))


@dataclass
class Net:
    width: float = WIDTH
    terminals: list[Row] = field(default_factory=list[Row])
    pads: list[Copper] = field(default_factory=list[Copper])
    #: The clearance it keeps, and asks of the others.
    gap: float = GAP

    def pad(self, at: XY, *, layers: Sequence[int] = (FRONT, BACK), size: XY = (1.0, 1.0), group: int = -1) -> Net:
        """One more pad with a terminal at its centre, a group of its own unless ``group`` names one."""
        own = 100 + len(self.terminals) if group < 0 else group
        self.terminals.append((*at, FRONT in layers, BACK in layers, own))
        self.pads += [box(layer, at, size) for layer in layers]
        return self


@dataclass
class Board:
    """A board from (0, 0) to ``size``, mm, with a cell of the grid on its rim."""

    size: XY
    nets: list[Net]
    #: Copper of no net, a clearance away from everything.
    walls: list[Copper] = field(default_factory=list[Copper])
    #: Areas that bar tracks or vias, without a clearance.
    keepouts: list[tuple[str, Copper]] = field(default_factory=list[tuple[str, Copper]])
    #: The clearance the walls ask for.
    gap: float = GAP

    @property
    def grid(self) -> Row:
        return (round(self.size[0] / STEP) + 1, round(self.size[1] / STEP) + 1, STEP)

    def shapes(self) -> list[Row]:
        pads = [(net, pad) for net, own in enumerate(self.nets) for pad in own.pads]
        return [
            *((net, c.layer, "both", 0.0, self.nets[net].gap, 0.0, c.lines(), c.corners) for net, c in pads),
            *((None, c.layer, "both", 0.0, self.gap, 0.0, c.lines(), c.corners) for c in self.walls),
            *((None, c.layer, bars, 0.0, 0.0, None, c.lines(), c.corners) for bars, c in self.keepouts),
        ]

    def pads(self) -> list[Row]:
        return [(net, c.layer, 0.0, c.lines(), c.corners) for net, own in enumerate(self.nets) for c in own.pads]

    def rows(self) -> list[Row]:
        return [(own.width, VIA, DRILL, own.terminals, own.gap) for own in self.nets]


def _run(command: list[str], given: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 - the built router's Python, rustc, or the program rustc just built
        command, input=given, capture_output=True, check=False, timeout=300
    )


def call(router: KrtInstallation, name: str, *arguments: object) -> tuple[object, int]:
    """The answer of the engine's function ``name`` and the peak memory of the process, KB (0 off Linux)."""
    module = Path(router.root) / "src" / "rust_router"
    request = json.dumps({"name": name, "arguments": arguments})
    command = [str(router.python), "-c", CHILD, str(module)]
    done = _run(command, request.encode())
    assert done.returncode == 0, done.stderr.decode(errors="replace")
    reply = cast("dict[str, object]", json.loads(done.stdout))
    if "error" in reply:
        raise CallError(": ".join(cast("list[str]", reply["error"])))
    return reply["answer"], cast("int", reply.get("peak_kb", 0))


def draw(
    router: KrtInstallation,
    board: Board,
    *,
    starts: Sequence[float] = (18.0,),
    options: Mapping[str, float] | None = None,
) -> Drawing:
    prices = OPTIONS | dict(options or {})
    arguments = (board.grid, board.shapes(), board.pads(), board.rows(), starts, prices)
    answer, peak = call(router, "calm_draw", *arguments)
    ways, touching, searches, _log = cast("tuple[list[list[object]], list[list[int]], int, list[str]]", answer)
    return Drawing(tuple(map(_way, ways)), tuple((a, b) for a, b in touching), searches, answer, peak)


def _way(row: list[object]) -> Way:
    found, price, lines, vias = cast("tuple[bool, float, list[tuple[int, list[XY]]], list[XY]]", tuple(row))
    points = tuple((layer, tuple((x, y) for x, y in line)) for layer, line in lines)
    return Way(found, price, points, tuple((x, y) for x, y in vias))


def widest(router: KrtInstallation, board: Board) -> list[float]:
    return cast("list[float]", call(router, "widest_ways", board.grid, board.shapes(), board.rows(), OPTIONS)[0])


def apart(piece: tuple[XY, XY], copper: Copper) -> float:
    """How far the middle line of a piece is from copper, 0 when it touches it."""
    start, end = (Point(*p) for p in piece)
    polygon = copper.polygon()
    if polygon.contains(start) or polygon.contains(end):
        return 0.0
    return min(segment_distance(start, end, a, b) for a, b in polygon.edges())


def between(one: tuple[XY, XY], other: tuple[XY, XY]) -> float:
    (a, b), (c, d) = (tuple(Point(*p) for p in piece) for piece in (one, other))
    return segment_distance(a, b, c, d)


def is_straight(piece: tuple[XY, XY]) -> bool:
    (x0, y0), (x1, y1) = piece
    return min(abs(x1 - x0), abs(y1 - y0)) <= 1e-9


def assert_clear(board: Board, drawing: Drawing) -> None:
    """Every track and via of the drawing keeps the clearance to every other net's copper and to the walls."""
    for net, way in enumerate(drawing.ways):
        half, own = board.nets[net].width / 2, board.nets[net].gap
        pads = [(pad, one.gap) for other, one in enumerate(board.nets) if other != net for pad in one.pads]
        for copper, asked in [*((wall, board.gap) for wall in board.walls), *pads]:
            gap = max(own, asked)
            for piece in way.pieces(copper.layer):
                assert apart(piece, copper) >= half + gap - SAME, (net, piece, copper)
            for via in way.vias:
                assert apart((via, via), copper) >= VIA / 2 + gap - SAME, (net, via, copper)
    for (a, one), (b, other) in combinations(enumerate(drawing.ways), 2):
        gap = max(board.nets[a].gap, board.nets[b].gap)
        room = (board.nets[a].width + board.nets[b].width) / 2 + gap - SAME
        for layer in (FRONT, BACK):
            for piece in one.pieces(layer):
                assert all(between(piece, q) >= room for q in other.pieces(layer)), (a, b, piece)
        for via in one.vias:
            assert all(between((via, via), q) >= (VIA + board.nets[b].width) / 2 + gap - SAME for q in other.pieces())
            assert all(math.dist(via, q) >= VIA + gap - SAME for q in other.vias)
        for via in other.vias:
            assert all(between((via, via), q) >= (VIA + board.nets[a].width) / 2 + gap - SAME for q in one.pieces())


def cross() -> Board:
    """Two nets whose straight ways cross in the middle, their pads on the front only."""
    return Board(
        (10.0, 10.0),
        [
            Net().pad((1.0, 5.0), layers=[FRONT]).pad((9.0, 5.0), layers=[FRONT]),
            Net().pad((5.0, 1.0), layers=[FRONT]).pad((5.0, 9.0), layers=[FRONT]),
        ],
    )


def walled() -> Board:
    """A wall on both layers between the two pads of net 0; both pads of net 1 lie on one side of it."""
    return Board(
        (10.0, 6.0),
        [Net().pad((1.0, 3.0)).pad((9.0, 3.0)), Net().pad((1.0, 1.0)).pad((3.5, 1.0))],
        walls=[box(layer, (5.0, 3.0), (0.5, 6.0)) for layer in (FRONT, BACK)],
    )


def test_the_patch_fits_the_pinned_commit(drawing_router: KrtInstallation) -> None:
    """Red here when the pin moves and the patch no longer fits: a build without it is no error by itself."""
    assert drawing_router.drawing_problem is None
    assert DRAW_PATCH in [patch.name for patch in drawing_router.manifest.applied]


def test_the_patch_adds_two_files_and_three_lines_of_lib_rs() -> None:
    text = PATCH.read_text(encoding="utf-8")
    parts = text.split("diff --git ")[1:]
    names = [part.split(" ", 1)[0].removeprefix("a/") for part in parts]
    assert names == [f"rust_router/src/{name}" for name in ("calm_draw.rs", "calm_draw_py.rs", "lib.rs")]
    assert [("new file mode" in part) for part in parts] == [True, True, False]
    body = parts[2].split("@@", 1)[1].splitlines()
    assert [len([x for x in body if x.startswith(sign)]) for sign in "+-"] == [3, 0]


@pytest.mark.parametrize(
    "passes",
    [pytest.param({}, id="all passes"), pytest.param({"tidy": 0, "better": 0}, id="rising price alone")],
)
def test_nets_that_cross_are_drawn_apart(drawing_router: KrtInstallation, passes: Mapping[str, float]) -> None:
    board = cross()
    drawing = draw(drawing_router, board, options=passes)
    assert [way.found for way in drawing.ways] == [True, True]
    assert drawing.touching == ()
    assert_clear(board, drawing)


def test_the_package_asks_the_engine_what_the_plain_call_asks(drawing_router: KrtInstallation) -> None:
    """The whole way through the request and reply files, for both questions."""
    board = walled()
    options = {name: int(price) if name in COUNTS else price for name, price in OPTIONS.items()}
    grid = cast("tuple[int, int, float]", board.grid)
    given = EngineInput(grid, tuple(board.shapes()), tuple(board.pads()), tuple(board.rows()), (18.0,), options)
    drawing, plain = calm_draw(drawing_router, given), draw(drawing_router, board)
    assert [(way.found, way.price, way.lines, way.vias) for way in drawing.ways] == [
        (way.found, way.price, way.lines, way.vias) for way in plain.ways
    ]
    assert (drawing.touching, drawing.searches) == (plain.touching, plain.searches)
    assert list(widest_ways(drawing_router, given)) == widest(drawing_router, board)


def test_a_net_without_a_way_is_told_and_the_others_are_drawn(drawing_router: KrtInstallation) -> None:
    drawing = draw(drawing_router, walled(), starts=[7.0, 18.0])
    failed, other = drawing.ways
    assert (failed.found, failed.lines, failed.vias) == (False, (), ())
    assert other.found and other.lines
    # per start: each net once, then once per tidy and better pass; nothing is searched without end
    assert drawing.searches <= 2 * 2 * (1 + 4 + 1)


def test_nets_still_touching_at_the_end_are_told_as_pairs(drawing_router: KrtInstallation) -> None:
    corridor = [
        Net().pad((1.0, 1.0), size=(0.4, 0.4)).pad((9.0, 1.0), size=(0.4, 0.4)),
        Net().pad((1.0, 2.5), size=(0.4, 0.4)).pad((9.0, 2.5), size=(0.4, 0.4)),
        Net().pad((1.0, 5.0), size=(0.4, 0.4)).pad((9.0, 5.0), size=(0.4, 0.4)),
    ]
    # one track of 0.4 fits through the gap of 0.9 at x = 5, on either layer; three nets need it
    walls = [box(layer, (5.0, y), (1.0, h)) for layer in (FRONT, BACK) for y, h in ((1.05, 2.1), (4.5, 3.0))]
    drawing = draw(drawing_router, Board((10.0, 6.0), corridor, walls=walls), options={"rounds": 6})
    assert all(way.found for way in drawing.ways)
    pairs = drawing.touching
    assert pairs
    assert all(a < b for a, b in pairs)
    assert pairs == tuple(sorted(set(pairs), key=lambda pair: (pair[1], pair[0])))


def test_the_best_of_the_starting_prices_wins(drawing_router: KrtInstallation) -> None:
    board = tangle()
    starts = [1.0, 60.0]
    alone = [sum(way.price for way in draw(drawing_router, board, starts=[start]).ways) for start in starts]
    assert alone[0] != pytest.approx(alone[1])
    both = [draw(drawing_router, board, starts=order) for order in (starts, starts[::-1])]
    assert [sum(way.price for way in drawing.ways) for drawing in both] == [min(alone)] * 2


def test_nets_are_redrawn_while_the_sum_falls(drawing_router: KrtInstallation) -> None:
    parted, tidied = (
        sum(way.price for way in draw(drawing_router, tangle(), options={"tidy": tidy, "better": 0}).ways)
        for tidy in (0, 4)
    )
    assert tidied < parted - 1.0


def tangle() -> Board:
    """Four nets from the left to the right in the wrong order, their pads off the grid, one of them on the back."""
    rows = [1.53, 3.5, 5.47, 7.5]
    nets = [Net().pad((1.0, y), layers=[FRONT]).pad((12.96, rows[i])) for y, i in zip(rows, (2, 0, 3, 1), strict=True)]
    nets[0] = Net().pad((1.0, rows[0]), layers=[FRONT]).pad((12.96, rows[2]), layers=[BACK])
    return Board((14.0, 9.0), nets, walls=[box(BACK, (7.0, 4.5), (1.0, 3.0))])


def test_terminals_of_one_group_count_as_joined(drawing_router: KrtInstallation) -> None:
    board = walled()
    board.nets[0] = Net().pad((1.0, 3.0), group=7).pad((9.0, 3.0), group=7)
    alone = draw(drawing_router, board).ways[0]
    assert (alone.found, alone.lines, alone.vias) == (True, (), ())
    board.nets[0].pad((8.0, 5.0))
    joined = draw(drawing_router, board).ways[0]
    assert joined.found
    # the pad on the right is reached from the part of the group on its side of the wall
    assert min(x for piece in joined.pieces() for x, _y in piece) > 5.0


def test_a_signal_via_stands_in_no_pad(drawing_router: KrtInstallation) -> None:
    net = Net().pad((2.0, 2.0), layers=[FRONT], size=(2.0, 2.0)).pad((8.0, 2.0), layers=[BACK], size=(2.0, 2.0))
    way = draw(drawing_router, Board((10.0, 4.0), [net])).ways[0]
    assert len(way.vias) == 1
    assert all(apart((via, via), pad) > VIA / 2 for via in way.vias for pad in net.pads)


def under_a_strip() -> Board:
    """A strip on the front, right across the board, parts the two pads of a net: it is passed on the back."""
    net = Net().pad((1.0, 2.0), layers=[FRONT]).pad((9.0, 2.0), layers=[FRONT])
    return Board((10.0, 4.0), [net], walls=[box(FRONT, (5.0, 2.0), (0.2, 4.0))])


def test_a_via_stands_only_where_its_track_can_go_on(drawing_router: KrtInstallation) -> None:
    """A track of 1.6 needs more room beside the strip than its via of 0.8 does."""
    board = under_a_strip()
    board.nets[0].width = 1.6
    way = draw(drawing_router, board, options=CHEAP_SLANTS).ways[0]
    assert way.found
    assert all(abs(x - 5.0) >= 0.1 + GAP + 0.8 - SAME for x, _y in way.vias)


def test_a_hole_keeps_its_own_clearance(drawing_router: KrtInstallation) -> None:
    """Round a hole of 0.4 another net's track stays 0.8 from the via's centre, and 1.2 when 0.8 mm is asked."""
    board = under_a_strip()
    board.nets.append(Net().pad((3.0, 3.0), layers=[FRONT], size=(0.4, 0.4)))
    board.nets[1].pad((4.5, 3.0), layers=[FRONT], size=(0.4, 0.4))
    room: list[float] = []
    for gap in (0.25, 0.8):
        one, other = draw(drawing_router, board, options=CHEAP_SLANTS | {"hole_gap": gap}).ways
        room.append(min(between((via, via), piece) for via in one.vias for piece in other.pieces()))
    needed = DRILL / 2 + 0.8 + WIDTH / 2 - SAME
    assert room[0] < needed <= room[1]


def test_two_holes_of_one_net_keep_apart(drawing_router: KrtInstallation) -> None:
    """The strip bars tracks and no vias, so nothing but the holes themselves keeps the two vias apart."""
    board = under_a_strip()
    board.keepouts, board.walls = [("tracks", board.walls[0])], []
    for gap in (0.25, 0.35):
        way = draw(drawing_router, board, options=CHEAP_SLANTS | {"hole_to_hole": gap}).ways[0]
        apart_by = math.dist(*way.vias)
        assert DRILL + gap - SAME <= apart_by <= DRILL + gap + 2 * STEP


@pytest.mark.parametrize(
    "pads",
    [
        pytest.param([(1.03, 2.04), (8.97, 1.96)], id="one straight"),
        pytest.param([(1.03, 2.04), (8.97, 6.96)], id="round a corner"),
        pytest.param([(1.03, 2.04), (8.97, 1.96), (5.02, 6.03)], id="a branch"),
    ],
)
def test_every_piece_is_at_0_45_or_90_degrees(drawing_router: KrtInstallation, pads: list[XY]) -> None:
    net = Net()
    for at in pads:
        net.pad(at)
    way = draw(drawing_router, Board((10.0, 8.0), [net])).ways[0]
    for (x0, y0), (x1, y1) in way.pieces():
        dx, dy = abs(x1 - x0), abs(y1 - y0)
        assert min(dx, dy, abs(dx - dy)) <= 1e-9, ((x0, y0), (x1, y1))
    ends = [end for _layer, points in way.lines for end in (points[0], points[-1])]
    for at in pads:
        assert min(math.dist(at, end) for end in ends) <= SAME


def test_a_pad_is_left_and_reached_straight(drawing_router: KrtInstallation) -> None:
    net = Net().pad((2.0, 2.0), size=(2.0, 2.0)).pad((8.0, 8.0), size=(2.0, 2.0))
    way = draw(drawing_router, Board((10.0, 10.0), [net]), options=CHEAP_SLANTS).ways[0]
    slants = [piece for piece in way.pieces() if not is_straight(piece)]
    assert slants
    assert all(apart(piece, pad) > 0 for piece in slants for pad in net.pads)


def bends(way: Way) -> list[XY]:
    return [point for _layer, points in way.lines for point in points[1:-1]]


def test_a_wide_track_bends_a_track_s_width_away_from_its_pads(drawing_router: KrtInstallation) -> None:
    net = Net(width=1.6).pad((2.0, 2.0)).pad((12.0, 2.6))
    way = draw(drawing_router, Board((14.0, 7.0), [net])).ways[0]
    assert bends(way)
    assert all(apart((at, at), pad) >= net.width - SAME for at in bends(way) for pad in net.pads)


def test_a_track_bends_nearer_to_its_pad_where_only_that_is_short(drawing_router: KrtInstallation) -> None:
    net = Net(width=1.6).pad((2.0, 2.0)).pad((5.0, 3.0))
    board = Board((14.0, 9.0), [net])
    near, free = (draw(drawing_router, board, options={"pad_bend": price}).ways[0] for price in (1.0, 0.0))
    assert near.lines == free.lines
    # both its bends lie 0.4 mm or a little more from a pad, where they cost three quarters of the 1.0
    assert near.price - free.price == pytest.approx(1.44, abs=0.05)


def test_a_bend_inside_its_own_pad_costs_nothing_more(drawing_router: KrtInstallation) -> None:
    net = Net(width=1.6).pad((3.0, 2.0), size=(5.0, 2.4)).pad((4.5, 8.0))
    beside = (((1.6, 5.4), (3.2, 3.6)), ((8.0, 4.0), (4.0, 8.0)))
    board = Board((10.0, 10.0), [net], walls=[box(layer, *wall) for layer in (FRONT, BACK) for wall in beside])
    ways = [draw(drawing_router, board, options={"pad_bend": price}).ways[0] for price in (1.0, 3.0)]
    assert [bends(way) for way in ways] == [[(4.5, 2.0)]] * 2
    assert ways[0].price == ways[1].price


def test_a_square_corner_beside_its_own_pad_costs_more_by_its_room(drawing_router: KrtInstallation) -> None:
    net = Net(width=1.6).pad((2.0, 2.0), size=(4.0, 1.6)).pad((4.5, 8.0))
    beside = (((1.6, 5.4), (3.2, 3.6)), ((8.0, 4.0), (4.0, 8.0)))
    board = Board((10.0, 10.0), [net], walls=[box(layer, *wall) for layer in (FRONT, BACK) for wall in beside])
    square = {"bend_45": 4.0, "bend_90": 4.0}
    free, paid = (draw(drawing_router, board, options={"pad_bend": p, **square}).ways[0] for p in (0.0, 1.0))
    assert bends(free) == bends(paid) == [(4.5, 2.0)]  # 0.5 off the pad's edge, of a width of 1.6
    assert paid.price - free.price == pytest.approx(1.0 - 0.5 / 1.6, abs=1e-4)


def test_a_branch_leaves_its_run_at_90_degrees(drawing_router: KrtInstallation) -> None:
    net = Net(width=1.0).pad((6.0, 2.0)).pad((1.0, 2.0)).pad((11.0, 2.0)).pad((8.83, 7.0), size=(0.6, 0.6))
    way = draw(drawing_router, Board((12.0, 8.0), [net]), options=CHEAP_SLANTS).ways[0]
    *run, branch = (points for _layer, points in way.lines)
    assert all(y == pytest.approx(2.0) for points in run for _x, y in points)
    assert not any(math.dist(branch[0], end) < net.width for points in run for end in points)
    # the terminal lies between two cells: the run is left opposite it, not at a cell with a jog along the run
    assert len(branch) == 2
    assert [math.dist(*ends) <= SAME for ends in zip(branch, ((8.83, 2.0), (8.83, 7.0)), strict=True)] == [True, True]


def test_a_branch_starts_away_from_the_ends_of_its_run(drawing_router: KrtInstallation) -> None:
    """The wall bars every way off the run but those near its end, where a branch may start only at the pad itself."""
    net = Net(width=1.0).pad((6.0, 2.0)).pad((1.0, 2.0)).pad((11.0, 2.0)).pad((10.1, 7.0), size=(0.6, 0.6))
    walls = [box(FRONT, (4.675, 5.0), (9.35, 4.6)), box(BACK, (6.0, 4.0), (12.0, 8.0))]
    way = draw(drawing_router, Board((12.0, 8.0), [net], walls=walls), options=CHEAP_SLANTS | {"branch_run": 0.0}).ways[
        0
    ]
    assert way.found
    *_run, (_layer, branch) = way.lines
    assert branch[0] == pytest.approx((11.0, 2.0))


def test_a_way_is_found_only_when_its_exact_lines_are_clear(drawing_router: KrtInstallation) -> None:
    """The corner of the wall lies between two cells, so each cell is clear by less than the line between them lacks."""
    tip = 2.0 + WIDTH / 2 + GAP - 0.002
    wedge = Copper(FRONT, ((5.05, tip), (4.05, tip + 3.0), (6.05, tip + 3.0)))
    net = Net().pad((1.0, 2.0), layers=[FRONT]).pad((9.0, 2.0), layers=[FRONT])
    board = Board((10.0, 5.0), [net], walls=[wedge])
    drawing = draw(drawing_router, board, options={"room_price": 0.0})
    assert drawing.ways[0].found
    assert_clear(board, drawing)
    # with no room to step aside there is no way, rather than one that is too near
    board.walls.append(box(FRONT, (5.0, 0.775), (8.6, 1.55)))
    board.walls.append(box(BACK, (5.0, 3.0), (10.0, 6.0)))
    assert not draw(drawing_router, board, options={"room_price": 0.0}).ways[0].found


def test_a_track_ends_on_a_pad_only_with_its_whole_width(drawing_router: KrtInstallation) -> None:
    net = Net(width=1.0).pad((2.0, 2.0), size=(0.4, 0.4)).pad((8.0, 2.0))
    beside = [box(layer, (2.0, 2.75), (1.0, 0.2)) for layer in (FRONT, BACK)]
    assert not draw(drawing_router, Board((10.0, 6.0), [net], walls=beside)).ways[0].found
    # free on the back: it ends there
    way = draw(drawing_router, Board((10.0, 6.0), [net], walls=beside[:1])).ways[0]
    assert way.found
    assert all(layer == BACK for layer, points in way.lines if min(x for x, _y in points) < 2.5)


@pytest.mark.parametrize(("bars", "vias"), [("vias", False), ("tracks", True), ("both", False)])
def test_a_keep_out_bars_only_what_it_names(drawing_router: KrtInstallation, bars: str, vias: bool) -> None:
    """The pads lie on different layers inside the area: one via inside it is the only way between them."""
    net = Net().pad((2.0, 2.0), layers=[FRONT]).pad((5.0, 2.0), layers=[BACK])
    area = [(bars, box(layer, (3.5, 2.0), (7.0, 4.0))) for layer in (FRONT, BACK)]
    if bars != "vias":
        # tracks meet at x = 3.5 alone, where the via lies in both areas
        area = [(bars, box(FRONT, (5.35, 2.0), (3.3, 4.0))), (bars, box(BACK, (1.65, 2.0), (3.3, 4.0)))]
    way = draw(drawing_router, Board((7.0, 4.0), [net], keepouts=area)).ways[0]
    assert way.found is vias
    if bars == "vias":
        joined = Net().pad((2.0, 2.0)).pad((5.0, 2.0))
        assert draw(drawing_router, Board((7.0, 4.0), [joined], keepouts=area)).ways[0].found


def _arguments(**changes: object) -> list[object]:
    board = cross()
    rows: dict[str, object] = {
        "grid": board.grid,
        "shapes": board.shapes(),
        "pads": board.pads(),
        "nets": board.rows(),
        "starts": [18.0],
        "options": OPTIONS,
    }
    assert changes.keys() <= rows.keys()
    return list((rows | changes).values())


LINE = [(1.0, 1.0, 2.0, 1.0)]
NO_LINES: list[Row] = []
NO_CORNERS: list[XY] = []
NO_TERMINALS: list[Row] = []


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        pytest.param({"grid": (0, 5, 0.1)}, "the grid has no cells", id="no cells"),
        pytest.param({"grid": (2**40, 2**40, 0.1)}, "too many cells", id="too many cells"),
        pytest.param({"grid": (16_000, 16_000, 0.1)}, "too many cells", id="more states than numbers"),
        pytest.param({"grid": (101, 101, math.nan)}, "the grid's step is NaN", id="step not finite"),
        pytest.param(
            {"shapes": [(2, 0, "both", 0.2, 0.2, 0.0, LINE, NO_CORNERS)]}, "shape 0: the owner", id="owner is no net"
        ),
        pytest.param(
            {"shapes": [(-1, 0, "both", 0.2, 0.2, 0.0, LINE, NO_CORNERS)]}, "shape 0: the owner", id="owner below 0"
        ),
        pytest.param(
            {"shapes": [(None, 2, "both", 0.2, 0.2, 0.0, LINE, NO_CORNERS)]}, "shape 0: the layer", id="layer above 1"
        ),
        pytest.param(
            {"shapes": [(None, 0, "all", 0.2, 0.2, 0.0, LINE, NO_CORNERS)]},
            "tracks, vias, both or holes",
            id="bars unknown",
        ),
        pytest.param(
            {"shapes": [(None, 0, "both", math.inf, 0.2, 0.0, LINE, NO_CORNERS)]},
            "shape 0: off is inf",
            id="off not finite",
        ),
        pytest.param(
            {"shapes": [(None, 0, "both", 0.2, 0.2, 0.0, NO_LINES, NO_CORNERS)]}, "shape 0 has no lines", id="no lines"
        ),
        pytest.param(
            {"shapes": [(None, 0, "both", 0.2, 0.2, 0.0, [(math.nan, 1.0, 2.0, 1.0)], NO_CORNERS)]},
            "shape 0: x is NaN",
            id="line NaN",
        ),
        pytest.param(
            {"shapes": [(None, 0, "both", 0.2, math.nan, 0.0, LINE, NO_CORNERS)]},
            "shape 0: the gap is NaN",
            id="gap NaN",
        ),
        pytest.param(
            {"shapes": [(None, 0, "both", 0.2, 0.2, -0.1, LINE, NO_CORNERS)]},
            "shape 0: beyond is -0.1",
            id="beyond below 0",
        ),
        pytest.param(
            {"shapes": [(0, 0, "vias", 0.2, 0.2, None, LINE, NO_CORNERS)]},
            "shape 0 bars vias, has an owner and is no copper",
            id="an edge with an owner",
        ),
        pytest.param({"pads": [(2, 0, 0.0, LINE, NO_CORNERS)]}, "pad 0: the net", id="pad of no net"),
        pytest.param({"pads": [(0, 2, 0.0, LINE, NO_CORNERS)]}, "pad 0: the layer", id="pad's layer above 1"),
        pytest.param(
            {"nets": [(math.nan, VIA, DRILL, NO_TERMINALS, GAP)] * 2}, "net 0: the width is NaN", id="width NaN"
        ),
        pytest.param({"nets": [(WIDTH, 0.0, DRILL, NO_TERMINALS, GAP)] * 2}, "net 0: the via is 0", id="via 0"),
        pytest.param(
            {"nets": [(WIDTH, VIA, DRILL, NO_TERMINALS, -0.1)] * 2}, "net 0: the clearance is -0.1", id="gap below 0"
        ),
        pytest.param(
            {"nets": [(WIDTH, VIA, DRILL, [(99.0, 1.0, True, True, 0)], GAP)] * 2},
            "net 0: terminal 0",
            id="off the grid",
        ),
        pytest.param(
            {"nets": [(WIDTH, VIA, DRILL, [(math.nan, 1.0, True, True, 0)], GAP)] * 2},
            "net 0: terminal 0",
            id="point NaN",
        ),
        pytest.param({"starts": []}, "0 starting via prices", id="no start"),
        pytest.param({"starts": [math.inf]}, "a starting via price is inf", id="start not finite"),
        pytest.param({"options": OPTIONS | {"slant": 0.5}}, "slant is 0.5", id="slant below 1"),
        pytest.param({"options": OPTIONS | {"branch_run": -1.0}}, "branch_run is -1", id="price below 0"),
        pytest.param({"options": OPTIONS | {"pad_bend": math.nan}}, "pad_bend is NaN", id="price not finite"),
        pytest.param({"options": OPTIONS | {"rounds": 0}}, "rounds is 0", id="no rounds"),
        pytest.param({"options": OPTIONS | {"bend_54": 1.0}}, "unknown options: ['bend_54']", id="misspelt"),
        pytest.param(
            {"options": {k: v for k, v in OPTIONS.items() if k != "via"}}, "the option via is missing", id="missing"
        ),
    ],
)
def test_a_bad_argument_is_an_error_of_the_call(
    drawing_router: KrtInstallation, changes: Mapping[str, object], said: str
) -> None:
    with pytest.raises(CallError) as refused:
        call(drawing_router, "calm_draw", *_arguments(**changes))
    kind, text = str(refused.value).split(": ", 1)
    assert kind == "ValueError"
    assert said in text


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"nets": [(WIDTH, VIA, DRILL, NO_TERMINALS)] * 2}, id="a net"),
        pytest.param({"shapes": [(None, 0, "both", 0.2, LINE, NO_CORNERS)]}, id="a shape"),
        pytest.param({"options": OPTIONS | {"gap": GAP}}, id="one gap for all"),
    ],
)
def test_the_question_of_an_older_package_is_refused(
    drawing_router: KrtInstallation, changes: Mapping[str, object]
) -> None:
    """Its rows held one gap for all nets: taken as they are, a net would be drawn with the wrong one."""
    with pytest.raises(CallError):
        call(drawing_router, "calm_draw", *_arguments(**changes))


def gated(*, layers: Sequence[int] = (FRONT, BACK), net: float = GAP, gate: float = GAP) -> Board:
    """A net with the clearance ``net`` whose way leads through a gate 1.2 mm wide, in copper that asks for ``gate``."""
    walls = [box(layer, (5.0, y), (0.5, 2.4)) for layer in layers for y in (1.2, 4.8)]
    return Board((10.0, 6.0), [Net(gap=net).pad((1.0, 3.0)).pad((9.0, 3.0))], walls=walls, gap=gate)


@pytest.mark.parametrize(
    ("net", "gate", "found"),
    [(0.2, 0.2, True), (0.6, 0.2, False), (0.2, 0.6, False), (0.4, 0.2, True), (0.1, 0.4, True)],
)
def test_a_net_keeps_the_larger_of_two_clearances_to_standing_copper(
    drawing_router: KrtInstallation, net: float, gate: float, found: bool
) -> None:
    """The track is 0.4 mm wide, so a clearance of 0.4 mm is the largest that lets it through."""
    board = gated(net=net, gate=gate)
    drawing = draw(drawing_router, board)
    assert drawing.ways[0].found is found
    assert_clear(board, drawing)
    assert widest(drawing_router, board)[0] == pytest.approx(max(1.2 - 2 * max(net, gate), 0.0), abs=1e-5)


@pytest.mark.parametrize("wide", [0, 1, 2, 3])
@pytest.mark.parametrize("starts", [[1.0], [18.0]], ids=["many vias", "few vias"])
def test_a_net_of_a_wide_clearance_keeps_it_and_the_others_do_not(
    drawing_router: KrtInstallation, wide: int, starts: list[float]
) -> None:
    board = tangle()
    board.nets[wide].gap = 0.6
    drawing = draw(drawing_router, board, starts=starts)
    assert all(way.found for way in drawing.ways)
    assert drawing.touching == ()
    assert_clear(board, drawing)


def side_by_side(*gaps: float) -> Board:
    """Nets of these clearances from the left to the right of one layer, through a gate 1.7 mm wide."""
    nets = [
        Net(gap=gap).pad((1.0, y), layers=[FRONT], size=(0.4, 0.4)).pad((9.0, y), layers=[FRONT], size=(0.4, 0.4))
        for gap, y in zip(gaps, (1.5, 4.5), strict=True)
    ]
    walls = [box(FRONT, (5.0, y), (1.0, 2.15)) for y in (1.075, 4.925)]
    return Board((10.0, 6.0), nets, walls=[*walls, box(BACK, (5.0, 3.0), (10.0, 6.0))])


@pytest.mark.parametrize(("gaps", "apart_too"), [((0.2, 0.2), True), ((0.2, 0.6), False), ((0.6, 0.2), False)])
def test_two_drawn_nets_keep_the_larger_of_their_clearances(
    drawing_router: KrtInstallation, gaps: tuple[float, float], apart_too: bool
) -> None:
    """Two tracks of 0.4 mm and three gaps of 0.2 fit through the gate; a gap of 0.6 does not."""
    board = side_by_side(*gaps)
    drawing = draw(drawing_router, board, options={"rounds": 6})
    clear = all(way.found for way in drawing.ways) and drawing.touching == ()
    assert clear is apart_too
    if clear:
        assert_clear(board, drawing)


@pytest.mark.parametrize("wide", [0, 1])
def test_a_net_makes_way_for_the_wide_clearance_of_another(drawing_router: KrtInstallation, wide: int) -> None:
    """The gate leads the first net to 0.3 mm beside the straight way of the second, which moves aside for 0.6 mm."""
    nets = [
        Net().pad((1.0, y), layers=[FRONT], size=(0.4, 0.4)).pad((11.0, y), layers=[FRONT], size=(0.4, 0.4))
        for y in (2.0, 4.0)
    ]
    nets[wide].gap = 0.6
    # the first net keeps its own clearance to the gate too
    edge = 3.3 - WIDTH / 2 - nets[0].gap
    walls = [box(FRONT, (6.0, edge / 2), (1.0, edge)), box(FRONT, (6.0, 6.15), (1.0, 0.7))]
    walls.append(box(BACK, (6.0, 3.5), (12.0, 7.0)))
    board = Board((12.0, 7.0), nets, walls=walls)
    drawing = draw(drawing_router, board, options={"room_price": 0.0})
    assert all(way.found for way in drawing.ways)
    assert drawing.touching == ()
    assert_clear(board, drawing)


def own_tests(router: KrtInstallation, name: str, folder: Path) -> str:
    """Run the tests inside the Rust file ``name`` of the built router, compiled alone; what they printed."""
    source = Path(router.root) / "src" / "rust_router" / "src" / name
    program = folder / ("tests.exe" if sys.platform == "win32" else "tests")
    build = [
        str(find_build_tools().rustc),
        "--test",
        "--edition",
        "2021",
        "-A",
        "dead_code",
        "-o",
        str(program),
        str(source),
    ]
    built = _run(build)
    assert built.returncode == 0, built.stderr.decode(errors="replace")
    done = _run([str(program)])
    said = done.stdout.decode(errors="replace")
    assert done.returncode == 0, said
    return said


def test_the_engine_s_own_tests_pass(drawing_router: KrtInstallation, tmp_path: Path) -> None:
    """What no small board shows from outside: a panic at the join, the bounds of a lengthened slant and the maps."""
    said = own_tests(drawing_router, "calm_draw.rs", tmp_path)
    for name in (
        "a_panic_in_one_thread_is_an_error_that_tells_why",
        "a_lengthened_slant_leaves_a_branch_on_its_run",
        "a_lengthened_slant_leaves_half_the_room_wanted",
        "the_maps_tell_of_every_net_the_larger_of_the_two_clearances",
        "nets_of_one_clearance_need_no_second_map",
        "two_ways_clash_nearer_than_the_larger_of_their_clearances",
        "exact_lines_and_the_room_beside_them_keep_the_larger_clearance_to_standing_copper",
    ):
        assert f"test tests::{name} ... ok" in said, said


def test_the_widest_way_is_that_of_the_narrowest_place(drawing_router: KrtInstallation) -> None:
    gate = [box(layer, (5.0, y), (0.5, 2.0)) for layer in (FRONT, BACK) for y in (1.0, 5.0)]
    board = Board((10.0, 6.0), [Net().pad((1.0, 3.0)).pad((9.0, 3.0))], walls=gate)
    (width,) = widest(drawing_router, board)
    assert width == pytest.approx(2.0 - 2 * GAP, abs=1e-5)
    for asked, found in ((width - STEP, True), (width + STEP, False)):
        board.nets[0].width = asked
        assert draw(drawing_router, board).ways[0].found is found
    assert widest(drawing_router, walled())[0] == 0.0


def test_the_widest_way_changes_layers_where_a_via_fits(drawing_router: KrtInstallation) -> None:
    net = Net().pad((1.0, 3.0), layers=[FRONT]).pad((9.0, 3.0), layers=[FRONT])
    board = Board((10.0, 6.0), [net], walls=[box(FRONT, (5.0, 3.0), (0.5, 6.0))])
    assert widest(drawing_router, board)[0] > 1.0
    board.keepouts = [("vias", box(FRONT, (5.0, 3.0), (10.0, 6.0)))]
    assert widest(drawing_router, board) == [0.0]


@pytest.mark.parametrize(("net", "gate"), [(0.2, 0.2), (0.6, 0.2), (0.2, 0.6)])
def test_the_widest_way_at_a_pad_keeps_the_larger_clearance_to_what_stands_beside_it(
    drawing_router: KrtInstallation, net: float, gate: float
) -> None:
    """The copper is 0.75 mm from the pad's middle, which lies between two cells, so its own place is measured."""
    own = Net(gap=net).pad((2.03, 3.0), size=(0.4, 0.4)).pad((8.0, 3.0), size=(0.4, 0.4))
    walls = [box(layer, (2.03 - 1.0, 3.0), (0.5, 0.5)) for layer in (FRONT, BACK)]
    board = Board((10.0, 6.0), [own], walls=walls, gap=gate)
    assert widest(drawing_router, board)[0] == pytest.approx(2 * (0.75 - max(net, gate)), abs=1e-5)


@pytest.mark.parametrize(("net", "gate"), [(0.2, 0.2), (0.6, 0.2), (0.2, 0.6)])
def test_the_widest_way_changes_layers_only_where_its_via_keeps_the_larger_clearance(
    drawing_router: KrtInstallation, net: float, gate: float
) -> None:
    """A lane 1.5 mm wide, barred on the front in its middle: a track has room at 0.6 mm still, the via of 0.8 none."""
    walls = [box(layer, (5.0, y), (10.0, 0.5)) for layer in (FRONT, BACK) for y in (0.25, 2.25)]
    own = Net(gap=net).pad((1.0, 1.25), layers=[FRONT]).pad((9.0, 1.25), layers=[FRONT])
    board = Board((10.0, 2.5), [own], walls=[*walls, box(FRONT, (5.0, 1.25), (0.5, 1.5))], gap=gate)
    assert (widest(drawing_router, board)[0] > 0) is (max(net, gate) == 0.2)


def test_the_same_problem_gives_the_same_answer(drawing_router: KrtInstallation) -> None:
    one, other = (draw(drawing_router, tangle(), starts=[7.0, 12.0, 18.0, 30.0]) for _ in range(2))
    assert one.raw == other.raw


def test_the_answer_is_the_same_on_every_system(drawing_router: KrtInstallation) -> None:
    drawing = draw(drawing_router, tangle(), starts=[7.0, 18.0])
    assert drawing.ways == ANSWER
    assert (drawing.touching, drawing.searches) == ((), SEARCHES)


@pytest.mark.skipif(sys.platform != "linux", reason="the peak memory of a process is read from Linux's /proc")
def test_memory_does_not_grow_with_the_nets(drawing_router: KrtInstallation) -> None:
    """On one grid of 160 801 cells, 40 nets may take no more than a few arrays of one number per net more."""

    def peak(count: int) -> int:
        nets = [Net().pad((1.0, 1.0 + 0.95 * i)).pad((3.0, 1.0 + 0.95 * i)) for i in range(count)]
        drawing = draw(drawing_router, Board((40.0, 40.0), nets), options={"tidy": 1})
        assert all(way.found for way in drawing.ways)
        return drawing.peak_kb

    few, many = peak(10), peak(40)
    assert many < 1.1 * few


#: The whole answer to :func:`tangle` at two starting prices, to the last bit.
SEARCHES = 41
ANSWER: tuple[Way, ...] = (
    Way(
        found=True,
        price=40.522193908691406,
        lines=(
            (0, ((1.0, 1.53), (9.3, 1.53), (9.3, 1.5))),
            (1, ((9.3, 1.5), (9.3, 4.197207793864214), (10.572792206135786, 5.47), (12.96, 5.47))),
        ),
        vias=((9.3, 1.5),),
    ),
    Way(
        found=True,
        price=17.507123947143555,
        lines=(
            (
                0,
                (
                    (1.0, 3.5),
                    (10.010050506338834, 3.5),
                    (11.0, 2.5100505063388336),
                    (11.0, 1.6),
                    (11.07, 1.53),
                    (12.96, 1.53),
                ),
            ),
        ),
        vias=(),
    ),
    Way(
        found=True,
        price=17.507123947143555,
        lines=(
            (
                0,
                (
                    (1.0, 5.47),
                    (8.310050506338836, 5.47),
                    (9.3, 6.459949493661167),
                    (9.3, 7.4),
                    (9.4, 7.5),
                    (12.96, 7.5),
                ),
            ),
        ),
        vias=(),
    ),
    Way(
        found=True,
        price=33.01136779785156,
        lines=(
            (
                0,
                (
                    (1.0, 7.5),
                    (1.0, 8.9),
                    (1.1, 9.0),
                    (13.292893218813452, 9.0),
                    (14.0, 8.292893218813452),
                    (14.0, 3.5999999999999996),
                    (13.9, 3.5),
                    (12.96, 3.5),
                ),
            ),
        ),
        vias=(),
    ),
)
