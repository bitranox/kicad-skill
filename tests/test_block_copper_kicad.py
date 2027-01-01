"""Routed blocks through KiCad's own reader: on the ring board and on every block of the frozen real board."""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import copy_real_board, needs_cli_and_footprints, needs_real_board, resaved, ring_board

from kicad_skill.domain.pcb.block_area import block_area, margin_floor
from kicad_skill.domain.pcb.block_copper import with_routed_block, without_blocks
from kicad_skill.domain.pcb.board_groups import block_groups, board_groups
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.cut_out import cut_out
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.roles import Roles

_IDS = ("7a1e0000-0000-4000-8000-0000000000b1", "7a1e0000-0000-4000-8000-0000000000b2")
#: A stub from R1's pad 1 (net D, at 10 10) and a via at its end, as a router writes them.
_STUB = (
    f'(segment (start 10 10) (end 10 5) (width 0.25) (layer "F.Cu") (net "D") (uuid "{_IDS[0]}"))',
    f'(via (at 10 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "D") (uuid "{_IDS[1]}"))',
)


class TestRingBoard:
    pytestmark = needs_cli_and_footprints

    def test_kicad_keeps_the_group_whole_and_the_copper_locked_and_drops_both_after_a_removal(
        self, tmp_path: Path
    ) -> None:
        board = ring_board(tmp_path / "ring.kicad_pcb")
        text = with_routed_block(board.read_text(encoding="utf-8"), block="left", references=["R1", "R2"], copper=_STUB)
        board.write_text(text, encoding="utf-8")

        saved = resaved(board).read_text(encoding="utf-8")

        (group,) = board_groups(saved)
        assert group.name == "block:left"
        assert set(group.members) == set(board_groups(text)[0].members)
        assert [item.locked for item in copper_items(saved)] == [True, True]
        board.write_text(without_blocks(saved, ["left"]), encoding="utf-8")
        again = resaved(board).read_text(encoding="utf-8")
        assert board_groups(again) == ()
        assert copper_items(again) == ()
        assert sorted(fp.reference for fp in read_board(again).footprints) == ["R1", "R2", "R3", "R4"]


def _real(tmp_path: Path) -> tuple[Path, Roles]:
    board = copy_real_board(tmp_path / "real")
    netlist = parse_netlist(board.with_suffix(".net").read_text(encoding="utf-8"))
    return board, derive_roles(read_board(board.read_text(encoding="utf-8")), netlist=netlist)


class TestRealBoard:
    pytestmark = needs_real_board

    def test_every_block_cuts_out_into_a_board_kicad_loads_with_its_parts_and_netless_obstacles(
        self, tmp_path: Path
    ) -> None:
        board, roles = _real(tmp_path)
        text = board.read_text(encoding="utf-8")
        geometry = read_board(text)
        margin = margin_floor(board.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
        blocks = sorted({name for name in roles.blocks.values() if name})
        assert len(blocks) >= 2, "the fixture's premise: the real board has several blocks"
        for name in blocks:
            members = roles.members(name)
            cut = cut_out(
                text, members=members, area=block_area(geometry, members, margin=margin), grounds=roles.grounds
            )
            board.write_text(cut.text, encoding="utf-8")
            saved = read_board(resaved(board).read_text(encoding="utf-8"))
            references = {fp.reference for fp in saved.footprints}
            assert references == {*members, *cut.obstacles}, name
            assert all(not pad.net for fp in saved.footprints if fp.reference in cut.obstacles for pad in fp.pads), name
            assert cut.nets, name

    def test_every_block_grouped_reads_as_intact_after_kicad_saves_it(self, tmp_path: Path) -> None:
        board, roles = _real(tmp_path)
        text = board.read_text(encoding="utf-8")
        for name in sorted({name for name in roles.blocks.values() if name}):
            text = with_routed_block(text, block=name, references=roles.members(name), copper=())
        board.write_text(text, encoding="utf-8")

        saved = resaved(board).read_text(encoding="utf-8")

        grouped = block_groups(saved, roles.blocks)
        assert grouped.findings == ()
        assert {block.block for block in grouped.blocks} == {name for name in roles.blocks.values() if name}
