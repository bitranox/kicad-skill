"""The problem list against KiCad: ground pads the real fill cannot reach, and a signal with no track, named by place.

R1's ground pad sits in the only pour; R3's and R4's ground pads have none, and net S joins R2.2 to R4.1 with no
track. KiCad's own DRC reports the ground gaps as unconnected items too; the list names each gap once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, ring_board

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.operations.board_problems import ProblemsData, list_board_problems
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.zones import ZoneShape, insert_items, zone_item

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

#: R1 (10, 10), R2 (25, 22), R3 (10, 34), R4 (40, 40); pad 2 sits 10.16 mm right of pad 1.
NETS = {
    ("R1", "1"): "GND",
    ("R1", "2"): "A",
    ("R2", "1"): "B",
    ("R2", "2"): "S",
    ("R3", "1"): "GND",
    ("R3", "2"): "D",
    ("R4", "1"): "S",
    ("R4", "2"): "GND",
}


def _board(tmp_path: Path) -> Path:
    board = ring_board(tmp_path / "p.kicad_pcb", nets=NETS)
    pour = zone_item("GND", "F.Cu", ZoneShape(Box(3, 3, 16, 16).polygon()), name="pour")
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [pour]), encoding="utf-8")
    return board


def test_every_gap_is_named_once_at_its_place_and_the_board_is_not_written(tmp_path: Path) -> None:
    board = _board(tmp_path)
    before = board.read_bytes()
    outcome = list_board_problems(board)
    assert isinstance(outcome.data, ProblemsData)
    found = [(p.source, p.kind, p.at, p.items) for p in outcome.data.problems if p.severity == "error"]
    assert sorted(found) == [
        ("drc", "unconnected", (35.16, 22.0), ["R2", "R2.2", "R4", "R4.1"]),
        ("ground", "cut-off-ground-pad", (10.0, 34.0), ["R3", "R3.1"]),
        ("ground", "cut-off-ground-pad", (50.16, 40.0), ["R4", "R4.2"]),
    ]
    assert (outcome.answer.value, outcome.data.errors) == ("no", 3)
    assert board.read_bytes() == before
    assert len(drc(board, schematic_parity=False, refill_zones=True).unconnected_items) > 1, (
        "KiCad must report the ground gaps as unconnected items too, or the folding was never exercised"
    )
