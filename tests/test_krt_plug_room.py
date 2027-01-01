"""The search and the judge keep the same room for every pair of parts: both are asked about random placements.

Of invented parts with courtyards of every shape, and of KiCad's own footprints where they are installed.

The search is handed a board's start and moves its parts by number; the judge reads the board as it was written then.
So the one is asked with the poses, the other with a board drawn anew, and neither sees what the other was told.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections import Counter
from dataclasses import dataclass
from random import Random
from typing import TYPE_CHECKING, cast

import pytest
from kicad_fixtures import STOCK
from krt_fixtures import cargo_missing
from role_fixtures import board, pad
from test_krt_calm_draw import call

from kicad_skill.adapters.krt.provision import KrtInstallation, provision
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.plug_families import is_low
from kicad_skill.domain.pcb.plug_room import plug_shortfalls, room_of
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.row_problem import RowRequest, row_problem

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.row_problem import RowProblem

pytestmark = [
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

_PLUGS = (
    "IDC-Header_2x05_P2.54mm_Latch_Vertical",
    "JST_VH_B4P-VH_1x04_P3.96mm_Vertical",
    "JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical",
    "Molex_Mini-Fit_Jr_5566-06A_2x01_P4.20mm_Vertical",
    "PhoenixContact_MSTBVA_2,5_4-G-5,08_1x04_P5.08mm_Vertical",
    "PinHeader_2x05_P2.54mm_Vertical",
    "PinHeader_1x02_P2.54mm_Vertical",
    "USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal",
    "DSUB-9_Pins_Vertical_P2.77x2.84mm",
    "Something",
)
_LOW = ("R_0805_2012Metric", "C_1210_3225Metric", "SOT-23", "D_SOD-123")
_TALL = ("CP_Elec_6.3x5.4", "SOIC-8_3.9x4.9mm_P1.27mm", "Anything")
_HOLE = "MountingHole_3.2mm_M3"
_STAND = (("S0", "Anything"), ("S1", _PLUGS[1]))
_FORGIVEN = 0.01  # mm: the judge forgives 0.005, and lengths are handed over to a ten-thousandth


@dataclass(frozen=True)
class _Placed:
    """A part, its courtyard round an origin that is not its middle, and where it stands."""

    reference: str
    name: str
    corners: tuple[tuple[float, float], ...]
    at: tuple[float, float]
    turns: int
    askew: int = 0  # degrees it stands off a quarter turn, as only a part that stays does

    @property
    def text(self) -> str:
        (x, y), points = self.at, " ".join(f"(xy {x} {y})" for x, y in self.corners)
        shape = f'(fp_poly (pts {points}) (layer "F.CrtYd"))'
        if self.name == _HOLE:
            shape = '(fp_circle (center 0 0) (end 3 0) (layer "F.CrtYd"))'
        return (
            f'\t(footprint "Own:{self.name}" (layer "F.Cu") (at {x} {y} {90 * self.turns + self.askew})'
            f' (property "Reference" "{self.reference}" (at 0 0) (layer "F.Fab")) (attr through_hole) {shape}'
            f" {pad('1', -0.5, 0, f'A{self.reference}')} {pad('2', 0.5, 0, 'B')})"
        )


#: Outlines in a square from (0, 0) to (1, 1), ``a`` and ``b`` of it cut away.
_SHAPES: dict[str, Callable[[float, float], list[tuple[float, float]]]] = {
    "rectangle": lambda a, b: [(0, 0), (1, 0), (1, 1), (0, 1)],
    "L": lambda a, b: [(0, 0), (1, 0), (1, b), (a, b), (a, 1), (0, 1)],
    "U": lambda a, b: [(0, 0), (1, 0), (1, 1), (0.9, 1), (0.9, b), (a / 2, b), (a / 2, 1), (0, 1)],
    "round": lambda a, b: [
        (0.5 + math.cos(math.pi * n / 12) / 2, 0.5 + math.sin(math.pi * n / 12) / 2) for n in range(24)
    ],
    "bevelled": lambda a, b: [(0, 0), (1, 0), (1, 1 - b / 2), (1 - a / 2, 1), (a / 2, 1), (0, 1 - b / 2)],
    "askew": lambda a, b: [(a, 0), (1, b), (1 - a, 1), (0, 1 - b)],
    "slanted bay": lambda a, b: [(0, 0), (1, 0), (1, 1), (0.8, 1), (a, b), (0.1, 1), (0, 1)],
}


def _corners(random: Random) -> tuple[tuple[float, float], ...]:
    """Half of them rectangles, the others of any shape."""
    w, h = round(random.uniform(1, 14), 2), round(random.uniform(1, 8), 2)
    x, y = round(random.uniform(-w, 0), 2), round(random.uniform(-h, 0), 2)
    shape = random.choice(["rectangle"] * (len(_SHAPES) - 2) + [*_SHAPES])
    cut = _SHAPES[shape](random.uniform(0.2, 0.8), random.uniform(0.2, 0.8))
    return tuple((round(x + w * a, 2), round(y + h * b, 2)) for a, b in cut)


def _anywhere(random: Random) -> tuple[tuple[float, float], int]:
    return (round(random.uniform(5, 45), 2), round(random.uniform(5, 35), 2)), random.randrange(4)


def _parts(random: Random) -> list[_Placed]:
    names = [("J", random.choice(_PLUGS)) for _ in range(5)]
    names += [("R", random.choice(_LOW)) for _ in range(4)] + [("X", random.choice(_TALL)) for _ in range(4)]
    names += [("H", _HOLE)]
    parts = [
        _Placed(f"{letter}{n}", name, _corners(random), *_anywhere(random)) for n, (letter, name) in enumerate(names)
    ]
    askew = [_Placed(ref, name, _corners(random), *_anywhere(random), 33) for ref, name in _STAND]
    return [*parts, *askew]


def _moved(random: Random, part: _Placed) -> _Placed:
    if part.askew:
        return part
    at, turns = _anywhere(random)
    return dataclasses.replace(part, at=at, turns=turns)


def _drawn(parts: Sequence[_Placed]) -> BoardGeometry:
    return read_board(board(*(part.text for part in parts)))


def _by_the_search(
    router: KrtInstallation, given: RowProblem, moved: BoardGeometry, turned: dict[str, int]
) -> dict[tuple[str, str], float]:
    record = dataclasses.asdict(given)
    names = cast("tuple[str, ...]", record.pop("references"))
    del record["turning_offsets"], record["plug_room"]
    middle = {one.reference: one.courtyard_box.centre for one in moved.footprints}
    poses = [(middle[name].x, middle[name].y, turned[name]) for name in names]
    lacks = cast("list[tuple[int, int, float]]", call(router, "plug_lacks", record, poses)[0])
    return {cast("tuple[str, str]", tuple(sorted((names[i], names[j])))): lack for i, j, lack in lacks}


def _by_the_judge(moved: BoardGeometry, asked: float | None) -> dict[tuple[str, str], float]:
    found = plug_shortfalls(moved, (), asked)
    return {(pair.first, pair.second): pair.missing for pair in found.movable}


@pytest.fixture(scope="session")
def router(krt: KrtSettings) -> KrtInstallation:
    return provision(krt).installation


@pytest.mark.parametrize("asked", [None, 2.5, 0.0])
@pytest.mark.parametrize("seed", range(12))
def test_the_search_and_the_judge_miss_the_same_room_at_every_pair(
    router: KrtInstallation, seed: int, asked: float | None
) -> None:
    random = Random(seed)  # noqa: S311 - the same boards on every run, nothing secret
    start = _parts(random)
    new = [_moved(random, part) for part in start]
    turned = {was.reference: (now.turns - was.turns) % 4 for was, now in zip(start, new, strict=True)}

    differ, told = _compared(router, _drawn(start), _drawn(new), turned, asked)

    assert differ == {}
    assert (told >= 3) is (asked != 0.0)


def _compared(
    router: KrtInstallation, view: BoardGeometry, moved: BoardGeometry, turned: dict[str, int], asked: float | None
) -> tuple[dict[tuple[str, str], tuple[float, float]], int]:
    """The pairs of which the two tell unlike figures (the search's first), and how many pairs the judge tells of."""
    given = row_problem(view, derive_roles(view), RowRequest(hot=frozenset(), plug_room=asked))
    search, judge = _by_the_search(router, given, moved, turned), _by_the_judge(moved, asked)
    differ = {
        pair: (search.get(pair, 0.0), judge.get(pair, 0.0))
        for pair in search.keys() | judge.keys()
        if abs(search.get(pair, 0.0) - judge.get(pair, 0.0)) > _FORGIVEN
    }
    return differ, len(judge)


# --- KiCad's own footprints ---

_STOCK_PLUGS = (
    "Connector_JST:JST_VH_B4P-VH_1x04_P3.96mm_Vertical",
    "Connector_JST:JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical",
    "Connector_IDC:IDC-Header_2x05_P2.54mm_Latch_Vertical",
    "Connector_PinHeader_2.54mm:PinHeader_2x05_P2.54mm_Vertical",
    "Connector_Phoenix_MSTB:PhoenixContact_MSTBVA_2,5_4-G-5,08_1x04_P5.08mm_Vertical",
    "Connector_Dsub:DSUB-9_Pins_Vertical_P2.77x2.84mm",
    "Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal",
)
_STOCK_OTHERS = (
    "Capacitor_THT:CP_Radial_D10.0mm_P5.00mm",
    "Capacitor_THT:CP_Radial_D16.0mm_P7.50mm",
    "Capacitor_THT:CP_Radial_D5.0mm_P2.00mm",
    "Capacitor_SMD:CP_Elec_10x10",
    "Package_TO_SOT_SMD:SOT-223-3_TabPin2",
    "Package_QFP:LQFP-48_7x7mm_P0.5mm",
    "Potentiometer_THT:Potentiometer_Bourns_3386P_Vertical",
    "Resistor_SMD:R_0805_2012Metric",
    "MountingHole:MountingHole_3.2mm_M3",
)


def _stock(reference: str, fp_id: str, at: tuple[float, float], turns: int) -> str:
    """The footprint as KiCad's library has it, placed."""
    library, name = fp_id.split(":")
    text = (STOCK / f"{library}.pretty" / f"{name}.kicad_mod").read_text(encoding="utf-8")
    text = re.sub(r'\(footprint "[^"]*"', f'(footprint "{fp_id}" (at {at[0]} {at[1]} {90 * turns})', text, count=1)
    return re.sub(r'\(property "Reference" "[^"]*"', f'(property "Reference" "{reference}"', text, count=1)


@pytest.mark.kicad
@pytest.mark.skipif(not STOCK.is_dir(), reason=f"no KiCad footprints under {STOCK}")
def test_the_two_agree_on_kicads_own_footprints(router: KrtInstallation) -> None:
    told = 0
    differ: list[object] = []
    for seed in range(8):
        random = Random(seed)  # noqa: S311 - the same boards on every run, nothing secret
        ids = {f"J{n}": name for n, name in enumerate(_STOCK_PLUGS)}
        ids |= {f"{'H' if 'Hole' in name else 'X'}{n}": name for n, name in enumerate(_STOCK_OTHERS)}
        poses = [{ref: _anywhere(random) for ref in ids} for _ in range(2)]
        view, moved = (read_board(board(*(_stock(ref, ids[ref], *pose[ref]) for ref in ids))) for pose in poses)
        turned = {ref: (poses[1][ref][1] - poses[0][ref][1]) % 4 for ref in ids}
        unlike, count = _compared(router, view, moved, turned, None)
        differ += [((ids[a], ids[b]), figures) for (a, b), figures in unlike.items()]
        told += count
    assert differ == []
    assert told >= 100


def _sides(shape: str) -> str:
    return _told_by(_SHAPES[shape](0.4, 0.3))


def _told_by(corners: Sequence[tuple[float, float]]) -> str:
    """A shape by how many of its sides run level or upright, and how many do not."""
    pairs = list(zip(corners, [*corners[1:], corners[0]], strict=True))
    straight = sum(math.isclose(a[0], b[0], abs_tol=1e-9) or math.isclose(a[1], b[1], abs_tol=1e-9) for a, b in pairs)
    return f"{straight} straight and {len(pairs) - straight} slanted sides"


def test_these_boards_hold_every_case_the_two_could_differ_in() -> None:
    """Unlike rooms, low neighbours that want less, courtyards of every shape, parts askew and round holes."""
    cases = {"unlike", "less beside low", "low", "holes", "askew", *map(_sides, _SHAPES)}
    assert len(cases) == 5 + len(_SHAPES)
    seen: Counter[str] = Counter()
    for seed in range(12):
        parts = _parts(Random(seed))  # noqa: S311 - as above
        for part, one in zip(parts, _drawn(parts).footprints, strict=True):
            room = room_of(one, None)
            seen["unlike"] += room is not None and room.beside_tall.x != room.beside_tall.y
            seen["less beside low"] += room is not None and room.beside_tall != room.beside_low
            seen["low"] += is_low(one)
            seen["holes"] += part.name == _HOLE
            seen["askew"] += bool(part.askew)
            seen[_told_by(part.corners)] += part.name != _HOLE
    assert min(seen[case] for case in cases) >= 5, seen
