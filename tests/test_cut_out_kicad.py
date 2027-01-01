"""A block's cut-out through KiCad's own reader: loaded with the area as its outline and the obstacles netless."""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, resaved, ring_board

from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.cut_out import cut_out
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

#: Around R1 (at 10 10) and R2 (at 25 22) of the ring board; R3 (at 10 34) and R4 (at 40 40) lie outside it.
_AREA = Box(5, 5, 40, 28).polygon()


def test_kicad_loads_the_cut_out_with_the_area_as_its_outline_and_the_obstacles_on_no_net(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    cut = cut_out(board.read_text(encoding="utf-8"), members=["R1"], area=[_AREA], grounds=())
    board.write_text(cut.text, encoding="utf-8")

    saved = read_board(resaved(board).read_text(encoding="utf-8"))

    assert saved.outline is not None
    assert {(round(p.x, 4), round(p.y, 4)) for p in saved.outline.points} == {(p.x, p.y) for p in _AREA.points}
    nets = {fp.reference: [pad.net for pad in fp.pads] for fp in saved.footprints}
    assert nets == {"R1": ["D", "A"], "R2": ["", ""]}
    assert cut.obstacles == ("R2",)


def test_kicad_reads_a_hole_inside_the_area_as_a_hole(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    hole = '\t(gr_rect (start 30 10) (end 32 14) (layer "Edge.Cuts"))\n'
    text = insert_items(board.read_text(encoding="utf-8"), [hole])
    board.write_text(cut_out(text, members=["R1"], area=[_AREA], grounds=()).text, encoding="utf-8")

    saved = read_board(resaved(board).read_text(encoding="utf-8"))

    assert [cutout.box for cutout in saved.cutouts] == [Box(30, 10, 32, 14)]


def test_kicad_keeps_carried_copper_clear_of_every_pad_and_on_no_net(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    foreign = (
        '\t(segment (start 15 7) (end 20 7) (width 0.25) (layer "F.Cu") (net "C") (uuid "{}"))\n',
        '\t(arc (start 30 10) (mid 32 12) (end 34 10) (width 0.25) (layer "F.Cu") (net "C") (uuid "{}"))\n',
        '\t(via (at 36 20) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "C") (uuid "{}"))\n',
    )
    ids = [f"7a1e0000-0000-4000-8000-0000000000c{k}" for k in range(3)]
    text = insert_items(
        board.read_text(encoding="utf-8"), [item.format(ident) for item, ident in zip(foreign, ids, strict=True)]
    )
    cut = cut_out(text, members=["R1"], area=[_AREA], grounds=())
    assert cut.copper == tuple(ids)
    board.write_text(cut.text, encoding="utf-8")

    saved = resaved(board).read_text(encoding="utf-8")

    assert {item.uuid: (item.kind.value, item.net) for item in copper_items(saved)} == {
        ids[0]: ("segment", ""),
        ids[1]: ("arc", ""),
        ids[2]: ("via", ""),
    }
