"""A part the row search turns lies on the written board where the search put it.

The search turns a part about the middle of its courtyard as it was read, with circles and arcs cut into chords; a move
of the board's text turns it about the middle of the exact points. So each part is sent through the call of the engine,
whose stand-in answers with a turn and a shift, and through the step that applies the moves, and is then read anew.
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import STOCK
from role_fixtures import board
from test_krt_part_rows_process import engine

from kicad_skill.adapters.kicad_cli.runner import ToolRunner
from kicad_skill.adapters.krt.part_rows import RowSearch, part_rows
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import apply_moves
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.row_problem import PartRole, RowRequest, row_problem

if TYPE_CHECKING:
    from pathlib import Path

_CLOSE = 0.0002  # mm: a shift is written to a ten-thousandth, once along x and once along y
_AT = (24.123, 19.457)
_ANGLES = (0, 90, 180, 270, 30)


def _line(*points: tuple[float, float], layer: str = "F.CrtYd") -> str:
    ends = itertools.pairwise(points)
    return " ".join(f'(fp_line (start {a} {b}) (end {c} {d}) (layer "{layer}"))' for (a, b), (c, d) in ends)


#: What a part's outline is drawn as, round an origin that is not its middle.
SHAPES = {
    "round": '(fp_circle (center 1.25 0) (end 4.65 0) (layer "F.CrtYd"))',
    # the arc goes round by the right, and its three points tell nothing of how far it reaches up and down
    "arc and tab": '(fp_arc (start -0.1 -3.9) (mid 6.4 3.5) (end -1 -3) (layer "F.CrtYd"))'
    + _line((-0.1, -3.9), (-0.9, -4.8), (-1.9, -3.8), (-1, -3)),
    "slanted": '(fp_poly (pts (xy -1 -2) (xy 4 -1) (xy 6 3) (xy 0 1)) (layer "F.CrtYd"))',
    "rectangle": '(fp_rect (start -1 -2) (end 5 1) (layer "F.CrtYd"))',
    "open lines": _line((-1, -2), (5, -2), (5, 1)),
    "no courtyard": _line((-1, 0), (2, 0), layer="F.Fab"),
}


def _part(reference: str, shape: str, angle: float, *, side: str) -> str:
    drawn = shape.replace("F.", f"{side}.")
    pads = " ".join(
        f'(pad "{n}" smd rect (at {x} 0 {angle}) (size {w} 1) (layers "{side}.Cu") (net "{reference}{n}"))'
        for n, x, w in ((1, 0, 1), (2, 2.5, 3))
    )
    return (
        f'\t(footprint "Own:X" (layer "{side}.Cu") (at {_AT[0]} {_AT[1]} {angle})'
        f' (property "Reference" "{reference}" (at 0 0 {angle}) (layer "{side}.Fab")) (attr smd) {drawn} {pads})'
    )


#: The stand-in: every part gets one turn and a shift of its own, finer than a move is written.
_ANSWER = """
moves = [(n, 0.123456 * n, -0.234567 * n, {quarters}) for n in range(len(given["parts"]))]
return (True, 0.0, 0.0, 0, 0.0, moves, [])
"""


def _beside(tmp_path: Path, text: str, quarters: int) -> dict[str, float]:
    """How far each part lies from where the search put it.

    A part on the back or at an angle that is no quarter stands in a search. Here each may move, so that the step after
    the search holds for those too.
    """
    was = read_board(text)
    problem = row_problem(was, derive_roles(was), RowRequest(hot=frozenset()))
    problem = replace(problem, parts=tuple(replace(one, role=PartRole.FREE) for one in problem.parts))
    installation = engine(tmp_path, _ANSWER.format(quarters=quarters))
    answer = part_rows(installation, problem, RowSearch(seed=0), runner=ToolRunner())
    now = read_board(apply_moves(text, answer.moves, caps={}).text)
    far: dict[str, float] = {}
    for number, reference in enumerate(problem.references):
        old, new = was.footprint(reference), now.footprint(reference)
        assert (new.angle - old.angle) % 360 == 90 * quarters
        middle, put = new.courtyard_box.centre, old.courtyard_box.centre
        far[reference] = math.hypot(middle.x - put.x - 0.123456 * number, middle.y - put.y + 0.234567 * number)
    return far


@pytest.mark.parametrize("side", ["F", "B"])
@pytest.mark.parametrize("quarters", range(4))
def test_a_turned_part_lies_where_the_search_put_it(tmp_path: Path, quarters: int, side: str) -> None:
    ids = {f"X{n}{angle}": (name, angle) for n, name in enumerate(SHAPES) for angle in _ANGLES}
    text = board(*(_part(reference, SHAPES[name], angle, side=side) for reference, (name, angle) in ids.items()))
    beside = {ids[reference]: far for reference, far in _beside(tmp_path, text, quarters).items()}
    assert len(beside) == len(SHAPES) * len(_ANGLES)
    assert {case: far for case, far in beside.items() if far > _CLOSE} == {}


@pytest.mark.kicad
@pytest.mark.skipif(not STOCK.is_dir(), reason=f"no KiCad footprints under {STOCK}")
@pytest.mark.parametrize("quarters", range(4))
def test_a_turned_can_of_kicads_library_lies_where_the_search_put_it(tmp_path: Path, quarters: int) -> None:
    ids = {
        "X1": "Capacitor_THT:CP_Radial_D6.3mm_P2.50mm",
        "X2": "Package_TO_SOT_THT:TO-99-8",
        "X3": "Capacitor_THT:CP_Radial_D10.0mm_P5.00mm",
    }
    beside = _beside(tmp_path, board(*(_stock(reference, fp_id) for reference, fp_id in ids.items())), quarters)
    assert beside.keys() == ids.keys()
    assert {ids[reference]: far for reference, far in beside.items() if far > _CLOSE} == {}


def _stock(reference: str, fp_id: str) -> str:
    library, name = fp_id.split(":")
    text = (STOCK / f"{library}.pretty" / f"{name}.kicad_mod").read_text(encoding="utf-8")
    text = re.sub(r'\(footprint "[^"]*"', f'(footprint "{fp_id}" (at {_AT[0]} {_AT[1]})', text, count=1)
    return re.sub(r'\(property "Reference" "[^"]*"', f'(property "Reference" "{reference}"', text, count=1)
