"""Moves on a board whose ground vias ``board ground-vias`` laid: none stays in a foreign pad, what is lost is named.

Judged by geometry on the written text, whatever net a via there has: KiCad gives one that touches a pad of another net
that net when it loads the board, so its DRC finds nothing wrong there.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ground_via, ident
from kicad_fixtures import needs_kicad_cli
from moves_bench import MovesBench, moves_bench
from role_fixtures import pad, part
from routed_block_fixtures import routed_blocks_board
from test_pcb_screw_rings import hole_pad, screw

from kicad_skill.adapters.operations.clear_loose import ClearedNet
from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.polygon import point_polygon_distance

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [*needs_kicad_cli, pytest.mark.os_posix]

#: A part in no block, both of its pads on a signal.
_SIGNAL = part("R9", 25, 30, pad("1", -1, 0, "S"), pad("2", 1, 0, "S"))
_LATTICE = tuple(ground_via(x, y, f"l{x}-{y}") for x in range(12, 45, 4) for y in (18, 24, 34))


def _ring(ref: str, x: float, y: float) -> tuple[str, ...]:
    """A screw hole and its ring as ``ground-vias`` groups it: 12 vias, 2.75 mm round the hole."""
    turns = [math.tau * step / 12 for step in range(12)]
    vias = [
        ground_via(round(x + 2.75 * math.cos(turn), 4), round(y + 2.75 * math.sin(turn), 4), f"{ref}{at}")
        for at, turn in enumerate(turns)
    ]
    held = BoardGroup(f"kicad_skill:ring {ref}", ident(f"ring-{ref}"), tuple(ident(f"{ref}{at}") for at in range(12)))
    hole = screw(ref, (x, y), hole_pad()).replace(f'"part-{ref}"', f'"{ident(ref)}"')
    return hole, *vias, render_group(held)


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MovesBench:
    return moves_bench(tmp_path, monkeypatch)


def _in_foreign_pads(text: str) -> list[tuple[float, float]]:
    """The places of the vias whose copper lies nearer than 0.2 mm to a pad that is not on ground."""
    board = read_board(text)
    pads = [one for fp in board.footprints for one in fp.pads]
    return [
        (via.position.x, via.position.y)
        for via in board.vias
        for one in pads
        if one.net != "GND"
        and point_polygon_distance(via.position, one.outline) < one.outline_slack + via.size / 2 + 0.2
    ]


def _vias(text: str) -> int:
    return len(read_board(text).vias)


def test_a_part_put_onto_vias_of_the_lattice_leaves_none_in_its_pads(bench: MovesBench) -> None:
    bench.pcb.write_text(routed_blocks_board(_SIGNAL, *_LATTICE), encoding="utf-8")
    before = _vias(bench.written)
    outcome, data = bench.apply(PartMove("R9", shift=(-2, 4)))  # pad 2 onto (24, 34)
    assert data.kept
    assert _in_foreign_pads(bench.written) == []
    assert data.deleted_ground == [ClearedNet(net="GND", tracks=0, vias=1)]
    assert _vias(bench.written) == before - 1, "every other via of the lattice stands"
    assert outcome.skipped == ()


def test_a_ground_pad_put_onto_a_via_of_the_lattice_keeps_it(bench: MovesBench) -> None:
    ground = part("R9", 25, 30, pad("1", -1, 0, "GND"), pad("2", 1, 0, "GND"))
    bench.pcb.write_text(routed_blocks_board(ground, *_LATTICE), encoding="utf-8")
    before = _vias(bench.written)
    data = bench.apply(PartMove("R9", shift=(-2, 4)))[1]
    assert (data.kept, data.deleted_ground, _vias(bench.written)) == (True, [], before)


def test_a_block_put_onto_a_ring_takes_vias_of_it_and_names_the_ring(bench: MovesBench) -> None:
    bench.pcb.write_text(routed_blocks_board(*_ring("H1", 14.2, 26)), encoding="utf-8")
    outcome, data = bench.apply(BlockMove(block="left", shift=(0, 14)))
    assert data.kept
    assert _in_foreign_pads(bench.written) == []
    (lost,) = data.deleted_ground
    (ring,) = [group for group in board_groups(bench.written) if group.name == "kicad_skill:ring H1"]
    assert lost.vias > 0 and len(ring.members) == 12 - lost.vias
    (told,) = outcome.skipped
    assert told.what == "group kicad_skill:ring H1"
    assert f"{lost.vias} via" in told.reason


def test_a_screw_hole_moved_away_from_its_ring_is_named_and_stands_on_no_via(bench: MovesBench) -> None:
    bench.pcb.write_text(routed_blocks_board(*_ring("H1", 24, 27), *_LATTICE), encoding="utf-8")
    outcome, data = bench.apply(PartMove("H1", shift=(4, 7)))  # onto (28, 34)
    assert data.kept
    assert _in_foreign_pads(bench.written) == []
    told = {entry.what: entry.reason for entry in outcome.skipped}
    assert told == {
        "group kicad_skill:ring H1": "left behind at the old place of H1, which has no ring where it stands now; "
        "board ground-vias lays it there"
    }


def test_a_screw_hole_turned_about_itself_is_not_said_to_have_left_its_ring(bench: MovesBench) -> None:
    *items, group = _ring("H1", 13, 28)
    opening = (
        '(gr_circle (center 13 28) (end 16.2 28) (stroke (width 0) (type solid)) (fill yes) (layer "F.Mask")'
        f' (uuid "{ident("opening")}"))'
    )
    held = group.replace("(members ", f'(members "{ident("opening")}" ', 1)
    assert held != group, "the premise"
    bench.pcb.write_text(routed_blocks_board(_SIGNAL, *items, opening, held), encoding="utf-8")
    outcome, data = bench.apply(PartMove("H1", rotate=90), PartMove("R9", shift=(1, 0)))
    assert (data.kept, outcome.skipped) == (True, ())


def test_a_ring_whose_screw_hole_stays_is_not_named(bench: MovesBench) -> None:
    bench.pcb.write_text(routed_blocks_board(_SIGNAL, *_ring("H1", 13, 28)), encoding="utf-8")
    assert bench.apply(PartMove("R9", shift=(1, 0)))[0].skipped == ()
