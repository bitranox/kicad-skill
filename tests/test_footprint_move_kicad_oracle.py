"""A footprint moved and turned by the file edit sits exactly where pcbnew puts it for the same move.

The oracle is KiCad's own ``FOOTPRINT.Rotate`` and ``SetPosition`` (KiCad's Python, through
``KICAD_PYTHON``): the edited board is loaded into pcbnew and every pad's board position and
orientation, the footprint's own, and the corners of its zones are compared with pcbnew's result
for the original board, within 2 nm.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from board_fixtures import HAVE_REAL_BOARD, REAL_BOARD_SKIP_REASON, Placed, copy_real_board, write_board
from kicad_fixtures import KICAD_PYTHON, needs_kicad, run_tool

from kicad_skill.domain.placement import Pivot, move_footprint

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad

ORACLE = """
import json, sys
import pcbnew
board_path, ref, mode = sys.argv[1], sys.argv[2], sys.argv[3]
board = pcbnew.LoadBoard(board_path)
fp = board.FindFootprintByReference(ref)
if mode == "flip":
    fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
    pcbnew.SaveBoard(sys.argv[4], board)
    print(json.dumps({"layer": fp.GetLayerName()}))
    sys.exit(0)
if mode == "move":
    angle, px, py, tx, ty = (float(v) if v != "-" else None for v in sys.argv[4:9])
    fp.Rotate(pcbnew.VECTOR2I(pcbnew.FromMM(px), pcbnew.FromMM(py)), pcbnew.EDA_ANGLE(angle, pcbnew.DEGREES_T))
    if tx is not None:
        fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(tx), pcbnew.FromMM(ty)))
pads = [[p.GetNumber(), p.GetPosition().x, p.GetPosition().y, p.GetOrientationDegrees()] for p in fp.Pads()]
zones = []
for zone in fp.Zones():
    outline = zone.Outline()
    zones.append([[outline.CVertex(i).x, outline.CVertex(i).y] for i in range(outline.TotalVertices())])
where = fp.GetPosition()
print(json.dumps({"at": [where.x, where.y, fp.GetOrientationDegrees()], "pads": pads, "zones": zones}))
"""


def _oracle(board: Path, ref: str, mode: str, *args: str) -> dict[str, Any]:
    done = run_tool([KICAD_PYTHON, "-c", ORACLE, str(board), ref, mode, *args], timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def _same_angle(a: float, b: float) -> bool:
    return abs((a - b + 180) % 360 - 180) < 1e-6


def _assert_same_place(ours: dict[str, Any], kicad: dict[str, Any]) -> None:
    assert abs(ours["at"][0] - kicad["at"][0]) <= 2 and abs(ours["at"][1] - kicad["at"][1]) <= 2
    assert _same_angle(ours["at"][2], kicad["at"][2])
    assert len(ours["pads"]) == len(kicad["pads"]) > 0
    for mine, theirs in zip(ours["pads"], kicad["pads"], strict=True):
        assert mine[0] == theirs[0]
        assert abs(mine[1] - theirs[1]) <= 2 and abs(mine[2] - theirs[2]) <= 2, (mine, theirs)
        assert _same_angle(mine[3], theirs[3]), (mine, theirs)
    for mine_zone, their_zone in zip(ours["zones"], kicad["zones"], strict=True):
        for a, b in zip(mine_zone, their_zone, strict=True):
            assert abs(a[0] - b[0]) <= 2 and abs(a[1] - b[1]) <= 2, (a, b)


def _check(board: Path, ref: str, *, rotate: float, about: Pivot, to: tuple[float, float] | None) -> None:
    text = board.read_text(encoding="utf-8")
    moved = move_footprint(text, ref, rotate=rotate, about=about, to=to)
    edited = board.with_name(f"edited-{board.name}")
    edited.write_text(moved.text, encoding="utf-8")
    target = ["-", "-"] if to is None else [str(to[0]), str(to[1])]
    pivot = [str(moved.pivot[0]), str(moved.pivot[1])]
    kicad = _oracle(board, ref, "move", str(rotate), *pivot, *target)
    _assert_same_place(_oracle(edited, ref, "read"), kicad)


@pytest.mark.parametrize(
    ("rotate", "about", "to"),
    [
        (45.0, Pivot.CENTRE, None),
        (90.0, Pivot.ORIGIN, None),
        (-30.0, Pivot.CENTRE, (30.0, 25.0)),
        (0.0, Pivot.CENTRE, (12.5, 7.25)),
    ],
)
def test_a_stock_part_lands_where_pcbnew_puts_it(
    tmp_path: Path, rotate: float, about: Pivot, to: tuple[float, float] | None
) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 20, 20), Placed("R2", 40, 30)])
    _check(board, "R1", rotate=rotate, about=about, to=to)


def test_a_part_on_the_bottom_side_lands_where_pcbnew_puts_it(tmp_path: Path) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 20, 20)])
    flipped = tmp_path / "flipped.kicad_pcb"
    assert _oracle(board, "R1", "flip", str(flipped)) == {"layer": "B.Cu"}
    _check(flipped, "R1", rotate=60.0, about=Pivot.CENTRE, to=None)


@pytest.mark.skipif(not HAVE_REAL_BOARD, reason=REAL_BOARD_SKIP_REASON)
@pytest.mark.parametrize(
    ("ref", "rotate", "to"),
    [("R8", 180.0, None), ("RV1", 30.0, None), ("D1", 45.0, (30.0, 40.0))],
)
def test_parts_of_a_real_board_land_where_pcbnew_puts_them(
    tmp_path: Path, ref: str, rotate: float, to: tuple[float, float] | None
) -> None:
    board = copy_real_board(tmp_path / "real")
    _check(board, ref, rotate=rotate, about=Pivot.CENTRE, to=to)
