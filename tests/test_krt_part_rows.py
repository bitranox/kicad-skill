"""The row engine, the patch ``20-part-rows.patch`` to the pinned router, run in the router's own Python.

One test per rule, on boards of a few parts written as the plain records the engine takes. What a rule asks for is
measured on the places that come back, never read from the engine's own verdict alone. Three larger invented problems
with their stored answers are the check that every system finds the same rows.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from krt_fixtures import cargo_missing
from make_part_rows_problems import RIM
from test_krt_calm_draw import CallError, call, own_tests

from kicad_skill.adapters.krt.provision import SHIPPED_PATCHES, KrtInstallation, provision
from kicad_skill.domain.routing.krt import DRAW_PATCH, ROWS_PATCH

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.adapters.krt.settings import KrtSettings

pytestmark = [
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

#: A problem, a part or the options as the engine takes them; the tests on refusals put anything into one.
Record = dict[str, Any]
Box = tuple[float, float, float, float]

STORED = Path(__file__).with_name("data") / "part_rows"
PASSES = 60_000
BULK_START = 1.0
PLUG = 1.5
OPTIONS: Record = {"passes": PASSES, "plug_fills": True, "start": 0.6, "row_gap": 0.5}


@dataclass(frozen=True)
class Row:
    """Parts on one line, in their order along it."""

    upright: bool
    line: float
    gap: float
    parts: tuple[int, ...]


@dataclass(frozen=True)
class Answer:
    legal: bool
    broken: float
    link: float
    crossings: int
    empty: float
    #: The parts the engine names, moved or not.
    moved: tuple[int, ...]
    #: Middle and quarter turns from the start of every part, those that stand too.
    at: tuple[tuple[float, float, int], ...]
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class Engine:
    router: KrtInstallation

    def ask(self, given: Record, options: Record, seed: int) -> list[Any]:
        """The engine's answer as JSON has it; the child hands every list over as a tuple."""
        return cast("list[Any]", call(self.router, "part_rows", given, options, seed)[0])

    def lacks(self, given: Record, *poses: tuple[float, float, int]) -> dict[tuple[int, int], float]:
        """The pairs that lack plug room with every part at its pose, or as given, and how much."""
        at = poses or tuple((*one["at"], 0) for one in given["parts"])
        told = cast("list[tuple[int, int, float]]", call(self.router, "plug_lacks", given, at)[0])
        return {(i, j): lack for i, j, lack in told}

    def solve(self, given: Record, seed: int = 0, **options: object) -> Answer:
        legal, broken, link, crossings, empty, moves, rows = self.ask(given, OPTIONS | options, seed)
        at = [(*part["at"], 0) for part in given["parts"]]
        for i, x, y, turn in moves:
            at[i] = (at[i][0] + x, at[i][1] + y, turn)
        lines = tuple(Row(upright, line, gap, tuple(parts)) for upright, line, gap, parts in rows)
        return Answer(legal, broken, link, crossings, empty, tuple(m[0] for m in moves), tuple(at), lines)


@pytest.fixture(scope="session")
def engine(krt: KrtSettings) -> Engine:
    """The engine in the router as ``route setup`` builds it from the default settings."""
    return Engine(provision(krt).installation)


def room_of(x: float, y: float | None = None, *, low: tuple[float, float] | None = None) -> list[list[float]]:
    """A plug's room along x and along y, as much beside a low part as beside a tall one unless ``low`` says less."""
    tall = [x, x if y is None else y]
    return [tall, tall if low is None else list(low)]


def part(x: float, y: float, w: float = 4.0, h: float = 2.0, **given: object) -> Record:
    made: Record = {
        "role": "free",
        "kind": 0,
        "polar": False,
        "long": "level" if w > h else "upright" if h > w else "square",
        "turn": 0,
        "at": [x, y],
        "size": [w, h],
        "header": False,
        "plug": None,
        "low": False,
        "mark": None,
        "keep_out": False,
        "hole": False,
        "overhang": False,
        "courtyard": [[-w / 2, -h / 2, w / 2, h / 2]],
        "covers": [[-w / 2, -h / 2, w / 2, h / 2]],
        "outlines": [],
        "pads": [],
        "copper": [],
        "faces": [],
        "pad_box": None,
    }
    return made | given


def board(*parts: Record, size: tuple[float, float] = (40.0, 30.0), **given: object) -> Record:
    made: Record = {
        "board": [0.0, 0.0, *size],
        "parts": list(parts),
        "caps": [],
        "heats": [],
        "entry": [],
        "holes": [],
        "vias": [],
        "blocks": [None] * len(parts),
        "borders": [],
        "rows": [],
    }
    return made | given


def cap(part: int, *, limit: float, pad: Sequence[float], pin: Sequence[float], bulk: bool = False) -> Record:
    """A capacitor at a pin of part 0."""
    return {"part": part, "serves": 0, "limit": limit, "bulk": bulk, "pad": pad, "pin": pin, "round": 0.0}


def six(**given: Any) -> Record:
    """Six equal parts strewn about."""
    return board(*(part(x, y, **given) for x, y in [(5, 5), (17, 7), (30, 4), (8, 20), (21, 24), (33, 19)]))


def box(given: Record, got: Answer, i: int) -> Box:
    x, y, turn = got.at[i]
    w, h = given["parts"][i]["size"]
    w, h = (h, w) if turn & 1 else (w, h)
    return x - w / 2, y - h / 2, x + w / 2, y + h / 2


def gap(a: Box, b: Box) -> float:
    """The larger of the gaps along x and y; below 0 when the boxes overlap."""
    return max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3])


def apart(a: Box, b: Box) -> float:
    return math.hypot(max(0.0, b[0] - a[2], a[0] - b[2]), max(0.0, b[1] - a[3], a[1] - b[3]))


def spot(x: float, y: float) -> Box:
    return x, y, x, y


def quarter_turned(rect: Box, turns: int) -> Box:
    for _ in range(turns):
        rect = rect[1], -rect[2], rect[3], -rect[0]
    return rect


def gaps_along(given: Record, got: Answer, row: Row) -> list[float]:
    axis = int(row.upright)
    return [b[axis] - a[axis + 2] for a, b in pairwise(box(given, got, i) for i in row.parts)]


def test_the_patch_fits_the_pinned_commit_beside_the_drawing_engine(engine: Engine) -> None:
    """Red here when the pin moves and a patch no longer fits: a build without it is no error by itself."""
    manifest = engine.router.manifest
    assert manifest.left_out == ()
    assert [patch.name for patch in manifest.applied] == [DRAW_PATCH, ROWS_PATCH]


def test_the_patch_adds_two_files_and_three_lines_of_lib_rs() -> None:
    parts = (SHIPPED_PATCHES / ROWS_PATCH).read_text(encoding="utf-8").split("diff --git ")[1:]
    names = [part.split(" ", 1)[0].removeprefix("a/") for part in parts]
    assert names == [f"rust_router/src/{name}" for name in ("lib.rs", "part_rows.rs", "part_rows_py.rs")]
    assert [("new file mode" in part) for part in parts] == [False, True, True]
    body = parts[0].split("@@", 1)[1].splitlines()
    assert [len([line for line in body if line.startswith(sign)]) for sign in "+-"] == [3, 0]


def test_the_engine_s_own_tests_pass(engine: Engine, tmp_path: Path) -> None:
    """Its own logarithm and power, which make the answer the same on every system, agree with the system's."""
    said = own_tests(engine.router, "part_rows.rs", tmp_path)
    assert "test tests::the_own_logarithm_and_power_agree_with_the_systems ... ok" in said, said


@pytest.mark.parametrize("seed", range(4))
def test_strewn_equal_parts_come_into_rows_turned_alike(engine: Engine, seed: int) -> None:
    got = engine.solve(six(), seed)
    assert got.legal
    assert sorted(i for row in got.rows for i in row.parts) == [0, 1, 2, 3, 4, 5]
    assert min(len(row.parts) for row in got.rows) > 1
    assert all(len({got.at[i][2] & 1 for i in row.parts}) == 1 for row in got.rows)


def test_a_row_stands_exactly_on_its_line_with_one_gap(engine: Engine) -> None:
    given = six()
    got = engine.solve(given)
    row = got.rows[0]
    across = 0 if row.upright else 1
    assert all(abs(got.at[i][across] - row.line) < 1e-9 for i in row.parts)
    gaps = gaps_along(given, got, row)
    assert max(gaps) - min(gaps) < 1e-9
    assert min(gaps) >= 0.5 - 1e-9


def test_no_two_courtyards_come_nearer_than_the_gap(engine: Engine) -> None:
    given = board(*(part(2.5 + 5 * (i % 4), 2 + 3 * (i // 4), kind=i % 3) for i in range(12)), size=(20.0, 9.0))
    got = engine.solve(given)
    assert got.legal
    boxes = [box(given, got, i) for i in range(12)]
    assert min(gap(a, b) for i, a in enumerate(boxes) for b in boxes[:i]) >= 0.3 - 1e-5


def test_no_part_leaves_the_board(engine: Engine) -> None:
    """The four would stand in one row, which is longer than the board."""
    given = board(*(part(2.5 + 5 * (i % 2), 1.5 + 3 * (i // 2)) for i in range(4)), size=(10.0, 6.0))
    for seed in range(4):
        got = engine.solve(given, seed)
        assert got.legal
        for i in range(4):
            x0, y0, x1, y1 = box(given, got, i)
            assert min(x0, y0, 10 - x1, 6 - y1) >= -1e-6


def test_a_pad_keeps_its_distance_to_the_edge(engine: Engine) -> None:
    """Four in the corners of a small board, where the row they are drawn to would push their pads to the edge."""
    pads = [1.5, -1.9, -0.9, 1.9, 0.9]
    given = board(*(part(3.6 + 4.6 * (i % 2), 2.6 + 3 * (i // 2), pad_box=pads) for i in range(4)), size=(11.8, 8.2))
    for seed in range(4):
        got = engine.solve(given, seed)
        assert got.legal
        for x, y, turn in got.at:
            w, h = (0.9, 1.9) if turn & 1 else (1.9, 0.9)
            assert min(x - w, y - h, 11.8 - x - w, 8.2 - y - h) >= 1.5 - 1e-5


def test_a_part_that_stands_does_not_move_and_is_no_answer(engine: Engine) -> None:
    given = six()
    given["parts"][2]["role"] = "stands"
    got = engine.solve(given)
    assert got.legal
    assert sorted(got.moved) == [0, 1, 3, 4, 5]


def test_a_courtyard_keeps_clear_of_a_screw_hole(engine: Engine) -> None:
    given = six() | {"holes": [[20.0, 15.0], [20.0, 5.0], [12.0, 10.0], [28.0, 10.0], [20.0, 25.0]]}
    for seed in range(3):
        got = engine.solve(given, seed)
        assert got.legal
        for x, y in given["holes"]:
            assert min(apart(box(given, got, i), spot(x, y)) for i in range(6)) >= 4.5 - 1e-6


def test_a_pad_keeps_clear_of_a_via_that_stays(engine: Engine) -> None:
    copper: list[Box] = [(-1.9, -0.9, -0.9, 0.9), (0.9, -0.9, 1.9, 0.9)]
    vias = [(2.0 + 4 * i, 2.0 + 4 * j, 0.6) for i in range(10) for j in range(7)]
    got = engine.solve(six(copper=copper) | {"vias": vias})
    assert got.legal
    for x, y, turn in got.at:
        for a, b, c, d in (quarter_turned(pad, turn) for pad in copper):
            assert all(apart((x + a, y + b, x + c, y + d), spot(vx, vy)) >= room - 1e-5 for vx, vy, room in vias)


def test_a_small_capacitor_comes_no_further_from_its_pin(engine: Engine) -> None:
    chip = part(20, 15, 8, 8, role="stands", kind=None)
    others = [part(x, y) for x, y in [(5, 5), (5, 25), (34, 5)]]
    served = [cap(1, limit=1.5, pad=[-1.5, 0, -1.5, 0], pin=[4, 0, 4, 0])]
    got = engine.solve(board(chip, part(27, 15, role="alone"), *others, caps=served))
    x, y, turn = got.at[1]
    px, py = [(-1.5, 0), (0, 1.5), (1.5, 0), (0, -1.5)][turn]
    assert got.legal
    assert math.dist((x + px, y + py), (24, 15)) <= 1.5 + 1e-3


def test_a_part_keeps_its_distance_to_a_hot_one(engine: Engine) -> None:
    hot = part(20, 15, 6, 6, role="stands", kind=None)
    given = board(hot, *(part(x, y) for x, y in [(4, 4), (36, 4), (4, 26), (36, 26)]))
    given["heats"] = [[i, 0, 10.0] for i in (1, 2, 3, 4)]
    got = engine.solve(given)
    assert min(apart(box(given, got, 0), box(given, got, i)) for i in (1, 2, 3, 4)) >= 10 - 2e-3


def test_the_supply_path_keeps_its_order(engine: Engine) -> None:
    chain = [part(3, 15, kind=None, role="stands"), part(12, 15, kind=0), part(20, 15, kind=1), part(28, 15, kind=0)]
    given = board(*chain, part(20, 5, kind=1), part(12, 25, kind=0), entry=[0, 1, 2, 3])
    for seed in range(3):
        got = engine.solve(given, seed)
        far = [math.dist(got.at[i][:2], (3, 15)) for i in (1, 2, 3)]
        assert got.legal
        assert far == sorted(far)


@pytest.mark.parametrize("quarter", [0, 1, 2, 3])
def test_equal_parts_in_a_row_have_one_net_on_one_side(engine: Engine, quarter: int) -> None:
    """Net 0 joins all of them; one stands half a turn off, and nothing else tells it."""
    parts = [part(4 + 5 * i, 15, faces=[[0, 0], [i + 1, 2]]) for i in range(3)]
    parts.append(part(19, 15, faces=[[0, 2], [4, 0]]))
    parts.append(part(33, 5 + quarter, 3, 3, kind=None, role="stands"))
    got = engine.solve(board(*parts), seed=quarter)
    sides = {(p["faces"][0][1] + got.at[i][2]) % 4 for i, p in enumerate(parts[:4])}
    assert [sorted(row.parts) for row in got.rows] == [[0, 1, 2, 3]]
    assert len(sides) == 1


def test_headers_turn_pin_one_to_the_side_most_have(engine: Engine) -> None:
    heads = [
        part(x, y, 3, 8, header=True, plug=room_of(PLUG), polar=True, long="square", turn=turn)
        for x, y, turn in [(5, 8, 0), (15, 20, 0), (27, 9, 2)]
    ]
    got = engine.solve(board(*heads))
    assert {(turn + head["turn"]) % 4 for head, (_, _, turn) in zip(heads, got.at, strict=True)} == {0}


def test_equal_parts_stand_beside_each_other_in_a_row(engine: Engine) -> None:
    given = board(*(part(4 + 5 * i, 15, kind=i % 2) for i in range(6)), rows=[[0, 1, 2, 3, 4, 5]])
    order = [i % 2 for i in engine.solve(given, start=0.0).rows[0].parts]
    assert order in ([0, 0, 0, 1, 1, 1], [1, 1, 1, 0, 0, 0])


@pytest.mark.parametrize("room", [1.5, 3.0])
def test_a_header_gets_its_plug_room(engine: Engine, room: float) -> None:
    """A part that stands is 0.4 mm beside it, so no row gives the room, and the start holds the header there."""
    header = part(9, 4, 3, 6, header=True, plug=room_of(room), polar=True, long="square", kind=1)
    given = board(header, part(5, 4, 4.2, 6, kind=None, role="stands"), size=(18.0, 8.0))
    got = engine.solve(given, start=5.0)
    assert gap(box(given, got, 0), box(given, got, 1)) >= room - 2e-3


def test_the_empty_rectangle_shrinks(engine: Engine) -> None:
    parts = (part(3 + 4.5 * (i % 4), 3 + 3 * (i // 4), kind=i // 2, long="square") for i in range(8))
    assert engine.solve(board(*parts, size=(60.0, 40.0))).empty < 0.9 * 40 * 40.75


@pytest.mark.parametrize("role", ["free", "stands"])
@pytest.mark.parametrize(
    ("plug", "plug_fills", "left"),
    [
        pytest.param(True, True, 3.5 * 10, id="a plug fills its room"),
        pytest.param(True, False, 5 * 10, id="not asked for"),
        pytest.param(False, True, 5 * 10, id="no plug"),
    ],
)
def test_the_room_a_plug_needs_is_not_empty(
    engine: Engine, role: str, *, plug: bool, plug_fills: bool, left: float
) -> None:
    """A part across the whole board leaves 5 mm on each side; its plug takes 1.5 mm of it, moving or not."""
    middle = part(10, 5, 10, 10, role=role, kind=None if role == "stands" else 1, plug=room_of(PLUG) if plug else None)
    given = board(middle, part(18, 5, 1, 1), size=(20.0, 10.0))
    got = engine.solve(given, passes=100, start=100.0, plug_fills=plug_fills)
    assert got.at[0][:2] == pytest.approx((10, 5))
    assert got.empty == pytest.approx(left)


def between_two_neighbours(role: str, **given: object) -> Record:
    """A part with one neighbour drawn to it by a net on each side; only the plug room holds them off."""
    kind = None if role == "stands" else 1
    middle = part(20, 15, 8, 8, role=role, kind=kind, pads=[(0, 3.0, 0.0), (1, -3.0, 0.0)], **given)
    return board(middle, part(28, 15, pads=[(0, -1.5, 0.0)]), part(12, 15, kind=2, pads=[(1, 1.5, 0.0)]))


@pytest.mark.parametrize("role", ["free", "stands"])
@pytest.mark.parametrize("seed", range(4))
def test_a_header_reaches_its_plug_room_beside_two_linked_neighbours(engine: Engine, role: str, seed: int) -> None:
    given = between_two_neighbours(role, header=True, plug=room_of(PLUG))
    got = engine.solve(given, seed)
    assert got.legal
    assert min(gap(box(given, got, 0), box(given, got, i)) for i in (1, 2)) >= 1.5 - 2e-3


@pytest.mark.parametrize("role", ["free", "stands"])
def test_a_part_that_is_no_header_gets_plug_room_when_the_problem_says_so(engine: Engine, role: str) -> None:
    """A switch or another connector: the engine asks for no name."""
    given = between_two_neighbours(role, plug=room_of(PLUG))
    got = engine.solve(given)
    assert min(gap(box(given, got, 0), box(given, got, i)) for i in (1, 2)) >= 1.5 - 2e-3


def lying(x: float, y: float, **given: object) -> Record:
    """A plug whose part lies level, 8 x 4 mm: 3 mm at its long sides and 1 mm at its ends."""
    return part(x, y, 8, 4, plug=room_of(1.0, 3.0), **given)


@pytest.mark.parametrize(
    ("dx", "dy", "lack"),
    [
        pytest.param(0, 4.5, 1.5, id="above its long side"),
        pytest.param(7.5, 0, 0.5, id="at its end"),
        # 0.6 along x and 0.8 along y: 1 mm away, where the room goes over from 1 mm to 3 mm.
        pytest.param(7.6, 3.8, 1 / math.hypot(0.6, 0.8 / 3) - 1, id="past its corner"),
        pytest.param(7.0, 3.0, 3.0, id="on its corner, where the larger one holds"),
        pytest.param(0, 3.0, 3.0, id="touching its long side"),
        pytest.param(7.0, 0, 1.0, id="touching its end"),
    ],
)
def test_the_room_at_the_sides_is_not_the_room_at_the_ends(engine: Engine, dx: float, dy: float, lack: float) -> None:
    given = board(lying(15, 15), part(15 + dx, 15 + dy, 6, 2))
    assert engine.lacks(given) == {(0, 1): pytest.approx(lack)}


@pytest.mark.parametrize(("turn", "lack"), [(0, 0.5), (1, 2.5), (2, 0.5), (3, 2.5)])
def test_the_room_turns_with_the_part(engine: Engine, turn: int, lack: float) -> None:
    """Its neighbour stands 0.5 mm from its end, or from its long side once it is turned."""
    given = board(lying(15, 15), part(30, 15, 6, 6))
    reach = 4.0 if turn % 2 == 0 else 2.0
    assert engine.lacks(given, (15, 15, turn), (15 + reach + 0.5 + 3, 15, 0)) == {(0, 1): pytest.approx(lack)}


def test_a_low_neighbour_needs_less(engine: Engine) -> None:
    plug = part(15, 15, 8, 4, plug=room_of(12.0, 1.0, low=(1.5, 1.0)))
    given = board(plug, part(23, 15), part(7, 15, low=True), part(15, 18.5, low=True))
    assert engine.lacks(given) == {(0, 1): pytest.approx(10.0), (0, 3): pytest.approx(0.5)}


def test_of_two_plugs_the_larger_room_holds(engine: Engine) -> None:
    beside = part(25, 15, 8, 4, plug=room_of(2.0))
    assert engine.lacks(board(lying(15, 15), beside)) == {}
    assert engine.lacks(board(lying(15, 15), beside), (15, 15, 0), (24.5, 15, 0)) == {(0, 1): pytest.approx(0.5)}


#: The parts :func:`hemmed_in` strews about; they come last.
STREWN = 8


def hemmed_in(room: list[list[float]]) -> Record:
    """A long header between parts that stand at both its ends, and eight parts strewn beside it.

    No other place on the board takes the header, so it lacks most of the 12 mm it wants at its ends wherever it goes.
    """
    header = part(12, 20, 6, 26, kind=1, polar=True, header=True, plug=room)
    ends = [(x, y) for x in (9.8, 14.2) for y in (2.0, 5.0, 35.0, 38.0)]
    stands = [part(x, y, role="stands", kind=None) for x, y in [(3, 10), (3, 20), (3, 30), *ends]]
    middle = part(28, 20, 12, 6, role="stands", kind=None)
    strewn = [(20, 4), (27, 6), (33, 3), (21, 12), (32, 12), (22, 29), (33, 31), (26, 36)]
    return board(header, *stands, middle, *(part(x, y) for x, y in strewn), size=(37.0, 40.0))


@pytest.mark.parametrize("seed", range(4))
def test_plug_room_that_cannot_be_had_spoils_no_row(engine: Engine, seed: int) -> None:
    """The header must not spend the search off the board, where it lacks nothing, and leave the others as they were."""
    given = hemmed_in(room_of(1.0, 12.0))
    got = engine.solve(given, seed)
    assert got.legal
    assert engine.lacks(given, *got.at), "the board's premise: no legal place gives the header its room"
    strewn = range(len(given["parts"]) - STREWN, len(given["parts"]))
    assert sum(i in row.parts for row in got.rows for i in strewn) >= STREWN - 2


def test_of_two_ways_that_take_up_the_same_share_the_longer_one_is_told(engine: Engine) -> None:
    """1 of 3 mm beside and 2 of 6 mm above take up a third each: 4 mm are missing, whichever side comes first."""
    plug = part(15, 15, 2, 2, plug=room_of(3, 6))
    corners = [[-3, -12], [2, -12], [2, 0], [-12, 0], [-12, -2], [-3, -2]]
    for first in range(len(corners)):
        round_two_sides = [corners[first:] + corners[:first]]
        given = board(plug, part(20, 20, covers=[], outlines=round_two_sides))
        assert engine.lacks(given) == {(0, 1): pytest.approx(4)}


def test_a_screw_hole_is_round(engine: Engine) -> None:
    """Off the corner its rim counts where the rooms are unlike, half its width where they are one."""
    hole = part(22, 20, 6, 6, role="stands", kind=None, hole=True, covers=[], outlines=[RIM])
    # half a mm beside and one and a half above, where the side of the rim is nearest in units of 1 and 3 mm
    lack = math.hypot(0.5, 1.5) / math.hypot(0.5 / 1, 1.5 / 3) - math.hypot(0.5, 1.5)
    assert engine.lacks(board(lying(15, 15), hole)) == {(0, 1): pytest.approx(lack)}
    alike = lying(15, 15) | {"plug": room_of(3.0)}
    assert engine.lacks(board(alike, hole)) == {(0, 1): pytest.approx(3 - (math.hypot(3, 3) - 3))}


def test_a_row_leaves_the_room_of_the_side_it_runs_along(engine: Engine) -> None:
    """Three plugs that need 6 mm at their ends and 1 mm at their sides, held in one row."""
    ends = [part(8 + 12 * i, 15, 6, 4, kind=0, plug=room_of(6.0, 1.0)) for i in range(3)]
    got = engine.solve(board(*ends, rows=[[0, 1, 2]], size=(60.0, 40.0)), start=0.0)
    (row,) = got.rows
    along_ends = row.upright == (got.at[row.parts[0]][2] % 2 == 1)
    assert min(gaps_along(board(*ends), got, row)) >= (6.0 if along_ends else 1.0) - 1e-9


def test_a_plug_fills_more_where_it_needs_more(engine: Engine) -> None:
    """Across the board and turned either way, 1 mm at its ends leaves the 4 mm beyond them empty."""
    across = part(10, 5, 10, 10, role="stands", kind=None, plug=room_of(1.0, 3.0))
    given = board(across, part(18, 5, 1, 1), size=(20.0, 10.0))
    assert engine.solve(given, passes=100, start=100.0).empty == pytest.approx(4 * 10)


def test_a_keep_out_area_takes_no_plug_room(engine: Engine) -> None:
    """Beside an area 0.4 mm away the header keeps its place; a part that stands there drives it off."""

    def header_beside(*, keep_out: bool) -> float:
        header = part(9, 4, 3, 6, header=True, plug=room_of(PLUG), polar=True, long="square")
        fence = part(5, 4, 4.2, 6, kind=None, role="stands", keep_out=keep_out)
        return engine.solve(board(header, fence, size=(18.0, 8.0)), start=50.0).at[0][0]

    assert header_beside(keep_out=True) == pytest.approx(9, abs=0.1)
    assert header_beside(keep_out=False) >= 10.0


@pytest.mark.parametrize("seed", range(4))
def test_a_named_row_keeps_its_parts_and_the_rest_still_form_rows(engine: Engine, seed: int) -> None:
    spots = [(4, 3), (14, 4), (24, 2.5), (5, 11), (16, 12), (25, 10), (10, 7.5), (20, 7)]
    parts = (part(x, y, kind=int(i > 3)) for i, (x, y) in enumerate(spots))
    got = engine.solve(board(*parts, size=(40.0, 14.0), rows=[[0, 4, 2]]), seed)
    assert got.legal
    assert sorted(sorted(row.parts) for row in got.rows) == [[0, 2, 4], [1, 3, 5, 6, 7]]


@pytest.mark.parametrize("seed", range(4))
def test_polar_parts_of_one_family_look_one_way_in_a_row(engine: Engine, seed: int) -> None:
    """Two kinds, so no other rule turns them; the second's mark points the other way at the start."""
    marks = [2 * (i % 2) for i in range(4)]
    parts = [part(8 + 6 * i, 15, kind=i % 2, polar=True, mark=(0, mark)) for i, mark in enumerate(marks)]
    got = engine.solve(board(*parts, rows=[[0, 1, 2, 3]]), seed)
    assert len({(mark + turn) % 4 for mark, (_, _, turn) in zip(marks, got.at, strict=True)}) == 1


def test_polar_parts_of_two_families_may_look_two_ways(engine: Engine) -> None:
    marks = [2 * (i % 2) for i in range(4)]
    parts = [part(8 + 6 * i, 15, kind=i % 2, polar=True, mark=(i % 2, mark)) for i, mark in enumerate(marks)]
    answers = [engine.solve(board(*parts, rows=[[0, 1, 2, 3]]), seed) for seed in range(4)]
    looks = [{(mark + turn) % 4 for mark, (_, _, turn) in zip(marks, got.at, strict=True)} for got in answers]
    assert any(len(ways) == 2 for ways in looks)


@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "small"])
def test_bulk_capacitors_come_further_than_others_to_stand_in_one_row(engine: Engine, *, bulk: bool) -> None:
    """The way costs more than a row of other parts is worth, and less than one of bulk capacitors is."""
    given = board(part(48, 21, 4, 4, role="stands", kind=None), part(4, 3), part(50, 3), size=(54.0, 24.0))
    given["caps"] = [cap(i, limit=99.0, pad=[0, 0, 0, 0], pin=[0, 0, 0, 0], bulk=bulk) for i in (1, 2)]
    assert bool(engine.solve(given, start=BULK_START).rows) is bulk


@pytest.mark.parametrize("wide", [0.5, 1.0])
def test_a_row_keeps_the_gap_asked_for(engine: Engine, wide: float) -> None:
    """They start 0.5 mm apart and going far costs much, so only what the row must keep moves them."""
    given = board(*(part(6 + 4.5 * i, 6) for i in range(6)), size=(40.0, 12.0), rows=[[0, 1, 2, 3, 4, 5]])
    got = engine.solve(given, start=50.0, row_gap=wide)
    assert got.legal
    assert got.rows
    for row in got.rows:
        assert min(gaps_along(given, got, row)) == pytest.approx(wide, abs=0.05)


def test_a_part_that_overlaps_at_the_start_is_put_right(engine: Engine) -> None:
    given = six()
    given["parts"][1]["at"] = [6.0, 5.5]
    assert engine.solve(given).legal


def test_no_room_is_no_legal_answer_and_not_an_error(engine: Engine) -> None:
    got = engine.solve(board(*(part(5, 3) for _ in range(6)), size=(10.0, 6.0)), passes=5000)
    assert not got.legal
    assert got.broken > 0


def test_one_part_alone_is_an_answer(engine: Engine) -> None:
    assert engine.solve(board(part(5, 5)), passes=2000).legal


def test_the_same_question_has_the_same_answer_and_another_seed_another(engine: Engine) -> None:
    first, again, other = (engine.solve(six(), seed) for seed in (0, 0, 1))
    assert first == again
    assert first.at != other.at


Spoil = Callable[[Record], object]

BAD: list[tuple[str, Spoil, str]] = [
    ("no part", lambda g: g.update(parts=[], blocks=[]), "no part may move"),
    ("all stand", lambda g: [p.update(role="stands") for p in g["parts"]], "no part may move"),
    ("role", lambda g: g["parts"][0].update(role="moves"), "stands, moves alone or is free"),
    ("long", lambda g: g["parts"][0].update(long="slanted"), "lies square, upright or level"),
    ("place", lambda g: g["parts"][0].update(at=[math.nan, 1.0]), "part 0 has no usable geometry"),
    ("no courtyard", lambda g: g["parts"][0].update(courtyard=[]), "part 0 has no usable geometry"),
    ("nothing a plug meets", lambda g: g["parts"][0].update(covers=[]), "part 0 has no usable geometry"),
    ("a line for an outline", lambda g: g["parts"][0].update(outlines=[[[0, 0], [1, 1]]]), "part 0 has no usable"),
    (
        "an outline to nowhere",
        lambda g: g["parts"][0].update(outlines=[[[0, 0], [1, 1], [math.inf, 0]]]),
        "part 0 has no usable geometry",
    ),
    ("kind", lambda g: g["parts"][0].update(kind=99), "part 0 has no usable geometry"),
    ("net", lambda g: g["parts"][0].update(pads=[[10**9, 0.0, 0.0]]), "part 0 has no usable geometry"),
    ("no area", lambda g: g.update(board=[0.0, 0.0, 0.0, 30.0]), "the board has no area"),
    ("large board", lambda g: g.update(board=[0.0, 0.0, 1e5, 1e5]), "more than 4000000 cells"),
    ("blocks", lambda g: g.update(blocks=[None]), "1 blocks for 6 parts"),
    ("hot part", lambda g: g.update(heats=[[0, 77, 3.0]]), "names what is not there"),
    ("mark", lambda g: g["parts"][0].update(mark=[99, 0]), "part 0 has no usable geometry"),
    ("short box", lambda g: g.update(board=[0.0, 0.0, 30.0]), "board: expected a sequence of length 4"),
    (
        "short courtyard",
        lambda g: g["parts"][0].update(courtyard=[[0.0, 1.0]]),
        "courtyard: expected a sequence of length 4",
    ),
    ("short face", lambda g: g["parts"][0].update(faces=[[0]]), "faces: expected tuple of length 2"),
    ("negative kind", lambda g: g["parts"][0].update(kind=-1), "kind: can't convert negative"),
    ("missing name", lambda g: g["parts"][0].pop("plug"), "parts: 'plug'"),
    ("negative room", lambda g: g["parts"][0].update(plug=room_of(-1.0)), "the plug room of part 0 is out of range"),
    ("room one way", lambda g: g["parts"][0].update(plug=room_of(3.0, 0.0)), "the plug room of part 0 is out of range"),
    ("two rows", lambda g: g.update(rows=[[0, 1], [1, 2]]), "in two rows"),
    ("empty row", lambda g: g.update(rows=[[]]), "a named row is empty"),
    (
        "many parts",
        lambda g: g.update(parts=g["parts"] * 80, blocks=[None] * 480),
        "480 parts, the search takes at most 400",
    ),
]


@pytest.mark.parametrize(("spoil", "says"), [pytest.param(spoil, says, id=name) for name, spoil, says in BAD])
def test_a_problem_the_search_cannot_take_is_an_error_of_the_call(engine: Engine, spoil: Spoil, says: str) -> None:
    given = six()
    spoil(given)
    with pytest.raises(CallError, match=rf"(?s)^ValueError: .*{re.escape(says)}"):
        engine.solve(given, passes=10)


@pytest.mark.parametrize(("name", "value"), [("passes", 0), ("start", math.nan), ("row_gap", -0.5)])
def test_an_option_out_of_range_is_an_error_of_the_call(engine: Engine, name: str, value: float) -> None:
    with pytest.raises(CallError, match=r"^ValueError: .*out of range"):
        engine.ask(six(), OPTIONS | {name: value}, 0)


@pytest.mark.parametrize(
    ("name", "plug_fills"), [("invented_80_by_45", True), ("invented_70_by_64", False), ("invented_130_by_90", True)]
)
def test_a_larger_board_gives_the_stored_answer_on_every_system(engine: Engine, name: str, *, plug_fills: bool) -> None:
    """To the last bit: the engine uses no function whose result is the system's to choose."""
    given, stored = (
        json.loads((STORED / f"{name}{end}").read_text(encoding="utf-8")) for end in (".json", ".answer.json")
    )
    assert engine.ask(given, OPTIONS | {"passes": 100_000, "plug_fills": plug_fills}, 0) == stored


@pytest.mark.parametrize("name", ["invented_80_by_45", "invented_70_by_64", "invented_130_by_90"])
def test_a_stored_answer_is_a_legal_one_far_from_the_start(name: str) -> None:
    """An answer in which nothing moved would say nothing about the search."""
    legal, *_, moves, rows = json.loads((STORED / f"{name}.answer.json").read_text(encoding="utf-8"))
    far = sorted(math.hypot(x, y) for _, x, y, _ in moves)
    assert legal
    assert far[0] > 0.1
    assert far[len(far) // 2] > 10
    assert len(rows) > 5
