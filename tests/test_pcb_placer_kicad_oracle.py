"""The placer judged by KiCad: after a placement, DRC finds no courtyard overlap and every pad keeps its net.

Two oracles from kicad-cli 10: ``pcb drc`` through :func:`~kicad_skill.check.courtyard_overlaps`
(overlaps named by footprint UUID, never by the localised description), and ``pcb export
ipcd356``, which lists every pad with its reference, pad number and net as KiCad reads them from
the placed file. A move that dropped or swapped a pad's net, or left two parts on top of each
other, shows in one of the two.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

import pytest
from board_fixtures import (
    HAVE_REAL_BOARD,
    REAL_BOARD_SKIP_REASON,
    copy_real_board,
    needs_cli_and_footprints,
    ring_board,
)
from kicad_fixtures import kicad_cli

from kicad_skill.check import courtyard_overlaps
from kicad_skill.domain.pcb.floorplan import plan_blocks
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.placer import Fill, PlacementSpec, Placer, Region
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from pathlib import Path

_IPC_PAD = re.compile(r"^3[1-6]7(?P<net>.{14}).{3}(?P<ref>.{6})[- ](?P<pin>.{4})")
#: The parts the case fixes on the real board, where it has them: edge connectors, the ISP header,
#: the panel pot and the mounting holes.
REAL_FIXED = ("J1", "J2", "J3", "J4", "J5", "RV1", "H1", "H2", "H3", "H4")


def _pad_nets(board: Path) -> Counter[tuple[str, str, str]]:
    """Every pad KiCad exports, as (reference, pad, net), counted."""
    out = board.with_suffix(".ipc")
    kicad_cli("pcb", "export", "ipcd356", "-o", str(out), str(board))
    found = Counter(
        (m["ref"].strip(), m["pin"].strip(), m["net"].strip())
        for line in out.read_text(encoding="utf-8").splitlines()
        if (m := _IPC_PAD.match(line)) and m["ref"].strip() != "VIA"
    )
    assert found, "kicad-cli exported no pads"
    return found


pytestmark = needs_cli_and_footprints


@pytest.mark.parametrize("fill", [Fill.ROWS, Fill.NETS])
def test_packed_parts_keep_their_nets_and_overlap_nowhere(tmp_path: Path, fill: Fill) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    before = _pad_nets(board)
    placer = Placer(board.read_text(encoding="utf-8"))
    placer.apply(PlacementSpec(regions=(Region(Box(5, 5, 40, 30), ("R1", "R2", "R3", "R4"), fill),)))
    placed = tmp_path / "placed" / "ring.kicad_pcb"
    placed.parent.mkdir()
    placed.write_text(placer.text(), encoding="utf-8")
    assert placer.unplaced(["R1", "R2", "R3", "R4"]) == ()
    assert courtyard_overlaps(placed).clear
    assert _pad_nets(placed) == before


@pytest.mark.skipif(not HAVE_REAL_BOARD, reason=REAL_BOARD_SKIP_REASON)
def test_a_real_board_replaced_by_its_blocks_keeps_its_nets_and_overlaps_nowhere(tmp_path: Path) -> None:
    board = copy_real_board(tmp_path / "real")
    before = _pad_nets(board)
    text = board.read_text(encoding="utf-8")
    geometry = read_board(text)
    netlist = parse_netlist(board.with_suffix(".net").read_text(encoding="utf-8"))
    roles = derive_roles(geometry, netlist=netlist)
    present = {fp.reference for fp in geometry.footprints}
    plan = plan_blocks(geometry, roles, fixed=[ref for ref in REAL_FIXED if ref in present])
    placer = Placer(text)
    placer.apply(plan.spec)
    board.write_text(placer.text(), encoding="utf-8")
    assert placer.unplaced(plan.spec.refs()) == ()
    assert courtyard_overlaps(board).clear
    assert _pad_nets(board) == before
