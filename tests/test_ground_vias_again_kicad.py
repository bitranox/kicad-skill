"""The ground vias of a board laid again as it had them, against KiCad: spacing, via, rings and mask of that board."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import needs_kicad_cli
from redraw_fixtures import with_supply_class
from test_ground_vias_kicad import JOINT, cage, drawn_plain, run
from test_pcb_ground_lattice import drawn, segment
from test_pcb_ground_lattice import pad as part_pad
from test_pcb_ground_lattice_kicad import board_file
from test_pcb_screw_rings import screw

from kicad_skill.adapters.operations.ground_vias import LaidVias, lay_again
from kicad_skill.domain.pcb.board_groups import board_groups
from kicad_skill.domain.pcb.found_lattice import FoundLattice, found_lattice
from kicad_skill.domain.pcb.geometry import ViaView, read_board
from kicad_skill.domain.pcb.ground_lattice import ViaSize
from kicad_skill.domain.pcb.ground_vias import ViaReason
from kicad_skill.domain.pcb.redraw_keep import KeptCopper, kept_copper
from kicad_skill.domain.pcb.screw_rings import is_ring_group
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad_cli

HOLE = (44.0, 34.0)
SCREW = screw("H1", HOLE)
#: A closed track that cuts a piece of the front's pour off, and the pad without which KiCad would drop that piece.
ISLAND = (*cage("SIG", 30, 20, 4, 4), part_pad(30, 20, 1.0, 1.0, net="GND"))


def loose(kept: KeptCopper) -> list[ViaView]:
    """The ground vias a drawing takes off."""
    return [one.view for one in kept.taken if isinstance(one.view, ViaView) and one.view.net in kept.relaid]


def again(pcb: Path) -> tuple[KeptCopper, LaidVias]:
    """The board of ``pcb`` with its loose copper off and its ground vias laid again."""
    kept = kept_copper(pcb.read_text(encoding="utf-8"))
    return kept, lay_again(pcb, kept.text, kept.relaid, found_lattice(loose(kept)))


def circles(text: str) -> int:
    """The openings of the solder mask drawn on the board."""
    return sum(1 for item in spans(text).items if item.is_list and item.head == "gr_circle")


@pytest.mark.parametrize(("spacing", "via"), [(3.4, "0.8/0.4"), (2.5, "0.6/0.3")])
def test_the_lattice_comes_back_with_the_spacing_and_the_via_it_had(tmp_path: Path, spacing: float, via: str) -> None:
    pcb = board_file(tmp_path, drawn(SCREW, JOINT))
    run(pcb, spacing=spacing, via=via, rings=False)
    kept, laid = again(pcb)
    after = loose(kept_copper(laid.text))
    assert {(one.position, one.size, one.drill) for one in after} == {
        (one.position, one.size, one.drill) for one in loose(kept)
    }
    assert len(after) > 50


def test_a_screw_hole_without_a_ring_gets_none_and_keeps_its_mask(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(SCREW, JOINT))
    run(pcb, rings=False)
    _, laid = again(pcb)
    assert [group.name for group in board_groups(laid.text)] == []
    assert circles(laid.text) == 0
    assert ViaReason.RING not in {one.reason for one in laid.placed}


def test_a_ring_stays_as_it_is_and_no_via_of_the_lattice_enters_its_opening(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(SCREW, JOINT))
    _, data = run(pcb)
    before = pcb.read_text(encoding="utf-8")
    assert sum(ring.vias for ring in data.rings) == 12
    _, laid = again(pcb)
    assert board_groups(laid.text) == board_groups(before)
    assert circles(laid.text) == circles(before) == 2
    near = [
        v for v in read_board(laid.text).vias if math.dist((v.position.x, v.position.y), HOLE) < 3.2 / 2 + 1.6 + 0.3
    ]
    assert len(near) == 12
    members = {uuid for group in board_groups(laid.text) if is_ring_group(group.name) for uuid in group.members}
    assert all(uuid in laid.text for uuid in members)


def test_without_a_lattice_only_the_vias_come_that_join_a_pour(tmp_path: Path) -> None:
    plain = board_file(tmp_path, drawn(JOINT))
    assert lay_again(plain, plain.read_text(encoding="utf-8"), ("GND",), FoundLattice(ViaSize(), None)).placed == ()
    cut = board_file(tmp_path, drawn_plain(JOINT, *ISLAND))
    laid = lay_again(cut, text_of(cut), ("GND",), FoundLattice(ViaSize(0.7, 0.35), None))
    assert [(one.reason, one.vias) for one in laid.placed] == [(ViaReason.JOIN, 1)]
    (new,) = read_board(laid.text).vias
    assert (new.size, new.drill) == (0.7, 0.35)
    assert not laid.report.unconnected_items


def test_a_via_below_the_boards_rules_is_laid_at_their_least(tmp_path: Path) -> None:
    cut = board_file(tmp_path, drawn_plain(JOINT, *ISLAND))
    laid = lay_again(cut, text_of(cut), ("GND",), FoundLattice(None, None))
    (new,) = read_board(laid.text).vias
    assert (new.size, new.drill) == (0.6, 0.3)


def test_a_net_of_a_wide_class_costs_the_lattice_only_the_vias_beside_it(tmp_path: Path) -> None:
    """The wide net keeps its 0.6 mm by KiCad's own check; beside the other tracks the vias stand as they did."""
    signals = [segment("SIG", (4, y), (46, y)) for y in (8.1, 12.3, 16.2, 28.4, 32.2)]
    pcb = board_file(tmp_path, drawn(JOINT, *signals, segment("HV", (4, 22.1), (46, 22.1))))
    run(pcb, rings=False)
    before, plain = again(pcb)
    with_supply_class(pcb, pattern="HV")
    _, laid = again(pcb)
    assert not laid.report.of_type("clearance")
    old, new = ({one.position for one in loose(kept_copper(done.text))} for done in (plain, laid))
    assert loose(before)
    far = {at for at in old if abs(at.y - 22.1) > 3.0}
    assert len(far) > 50
    assert far <= new


def text_of(pcb: Path) -> str:
    return pcb.read_text(encoding="utf-8")
