"""The loose ground vias too near a hole of a part that moved: ``board move`` names them, ``apply-moves`` takes them.

KiCad's DRC asks for a distance between two holes whatever their nets are, and between a hole and foreign copper, both
apart from the clearance of the nets.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ground_via, grouped_part, ident
from role_fixtures import board, pad, part
from routed_block_fixtures import LEFT, group, track, via
from test_pcb_screw_rings import hole_pad, screw

from kicad_skill.adapters.operations.board_moves import applied_moves
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.domain.pcb.block_moves import MoveRules, move_on_board, vias_under
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_vias import old_ground_vias
from kicad_skill.domain.pcb.keep_clear import HoleGaps
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.placement import FootprintMove

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic

RULES = MoveRules(caps={}, blocks=BLOCKS, overhang=(), grounds=("GND",), via_gap=0.2)
_WIDE = json.dumps({"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.5, "min_hole_clearance": 0.5}}}})
#: A part with one plated ground pad of 1.6 mm round a hole of 0.8 mm, and a screw hole without any copper.
_PIN = part("J1", 10, 30, hole_pad(size=1.6, drill="0.8", plated=True, net="GND", number="1"))
_BARE = screw("H1", (10, 30), hole_pad().replace('"*.Cu" "*.Mask"', '"*.Mask"'))
_RIM = {"J1": 0.4, "H1": 1.6}


def _beside(ref: str, gap: float, *, locked: bool = False) -> str:
    """``ref`` at (10, 30) and a ground via whose hole is ``gap`` mm from the rim of its hole at (30, 30)."""
    at = round(30 + _RIM[ref] + gap + 0.15, 4)
    return board(_PIN if ref == "J1" else _BARE, ground_via(at, 30, "near", locked=locked))


@pytest.mark.parametrize("ref", ["J1", "H1"])
@pytest.mark.parametrize(("gap", "gone"), [(0.0, True), (0.24, True)], ids=["rim on rim", "too near"])
def test_a_ground_via_too_near_a_moved_hole_gives_way_whatever_the_nets(ref: str, gap: float, *, gone: bool) -> None:
    moved = move_on_board(_beside(ref, gap), [PartMove(ref, shift=(20, 0))], RULES)
    assert [one.uuid for one in moved.vias] == [ident("near")] * gone
    assert len(read_board(moved.text).vias) == (not gone)


def test_a_ground_via_at_the_hole_distance_stays_and_a_locked_one_always() -> None:
    for text in (_beside("J1", 0.25), _beside("J1", 0.1, locked=True)):
        assert move_on_board(text, [PartMove("J1", shift=(20, 0))], RULES).vias == ()


def test_a_foreign_hole_asks_for_the_distance_to_the_vias_copper_too() -> None:
    """0.35 mm between the holes is enough, 0.2 mm from the hole to the copper is not."""
    assert move_on_board(_beside("H1", 0.35), [PartMove("H1", shift=(20, 0))], RULES).vias
    assert move_on_board(_beside("H1", 0.4), [PartMove("H1", shift=(20, 0))], RULES).vias == ()


def test_a_ground_via_too_near_a_hole_of_a_carried_block_gives_way() -> None:
    pins = hole_pad(size=1.6, drill="0.8", plated=True, net="GND", number="2")
    text = board(
        grouped_part("R1", 10, 10, pad("1", -1, 0, "A"), pad("3", 0, 0.5, "GND")),
        grouped_part("R2", 10, 14, pad("1", -1, 0, "A"), pins),
        track("a", "A", (9, 10), (9, 13), locked=True),
        track("a-arc", "A", (9, 13), (8.5, 13.5), (9, 14), locked=True),
        via("a-via", "A", 8, 12, locked=True),
        group("left", *LEFT),
        ground_via(10.6, 26, "near"),
    )
    moved = move_on_board(text, [BlockMove(block="left", shift=(0, 12))], RULES)
    assert (moved.carried, [one.uuid for one in moved.vias]) == (("left",), [ident("near")])


def test_the_vias_are_told_once_each_in_the_order_of_the_board() -> None:
    signal = part("J1", 10, 30, hole_pad(size=1.6, drill="0.8", plated=True, net="S", number="1"))
    vias = [ground_via(x, 30, f"v{x}") for x in (30, 40, 31, 30.5)]
    text = board(signal, *vias)
    found = move_on_board(text, [PartMove("J1", shift=(20, 0))], RULES).vias
    assert [one.uuid for one in found] == [ident("v30"), ident("v31"), ident("v30.5")]


@pytest.mark.parametrize("gaps", [HoleGaps(), HoleGaps(drilled=0.5, copper=0.4)], ids=["usual", "wide"])
def test_a_via_in_a_pad_of_its_net_gives_way_where_ground_vias_takes_it(gaps: HoleGaps) -> None:
    """The pad is so large that it alone would keep each via, so the hole decides in both."""
    pin = part("J1", 30, 30, hole_pad(size=6, drill="0.8", plated=True, net="GND", number="1"))
    text = board(pin, *(ground_via(round(30.1 + 0.05 * n, 3), 30, f"v{n}") for n in range(30)))
    under = [one.uuid for one in vias_under(text, ["J1"], via_gap=0.2, hole_gaps=gaps)]
    assert under == [one.uuid for one in old_ground_vias(text, ("GND",), hole_gaps=gaps).free]
    assert 0 < len(under) < 30


@pytest.mark.parametrize(("project", "gone"), [(None, 0), (_WIDE, 1)], ids=["no project", "0.5 mm"])
def test_the_moves_ask_for_the_distances_the_project_sets(project: str | None, gone: int) -> None:
    text = _beside("J1", 0.3)
    done = applied_moves(text, [PartMove("J1", shift=(20, 0))], derive_roles(read_board(text)), project=project)
    assert len(done.vias) == gone


@pytest.mark.parametrize(("project", "named"), [(None, 0), (_WIDE, 1)], ids=["no project", "0.5 mm"])
def test_board_move_names_the_vias_too_near_by_the_distances_the_project_sets(
    tmp_path: Path, project: str | None, named: int
) -> None:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_beside("J1", 0.3), encoding="utf-8")
    if project:
        pcb.with_suffix(".kicad_pro").write_text(project, encoding="utf-8")
    skipped = move_board_footprint(pcb, move=FootprintMove("J1", to=(30, 30))).skipped
    assert [one.what for one in skipped] == ["1 via of net GND"] * named
