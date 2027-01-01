"""Labels placed by a project's own silkscreen rules pass KiCad's DRC against those rules."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import needs_kicad_cli

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.operations.board_labels import place_board_labels

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad_cli

SILK_CHECKS = {"text_height", "text_thickness", "silk_overlap", "silk_over_copper", "silk_edge_clearance"}
ASKING = {"min_text_height": 1.2, "min_text_thickness": 0.2, "min_silk_clearance": 0.4}
LAYERS = (
    '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user) (7 "B.SilkS" user) (1 "F.Mask" user)'
    ' (3 "B.Mask" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user))'
)


PART = (
    '(footprint "Lib:X" (layer "F.Cu") (at 10 10) (property "Reference" "(J1)" (at 0 0 0) (layer "F.SilkS")'
    " (effects (font (size 1.6 1.6) (thickness 0.3)))) (attr smd)"
    ' (fp_rect (start -2 -2) (end 2 2) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))'
    # Across the room above the part, so its label goes beside or below it.
    ' (fp_line (start -2 -4.41) (end 2 -4.41) (stroke (width 0.12) (type solid)) (layer "F.SilkS")))'
)

#: The room from the part's courtyard to the board edge, and what the DRC of ``ASKING`` finds when the label "(J1)"
#: was placed there by the fab's limits: 1.1 mm high at 2.6 mm, 0.35 mm off the edge at 2.65 mm.
ROOMS = pytest.mark.parametrize(("room", "fault"), [(2.6, "text_height"), (2.65, "silk_edge_clearance")])


def _board(folder: Path, room: float) -> Path:
    folder.mkdir()
    pcb = folder / "b.kicad_pcb"
    low, high = 8 - room, 12 + room
    edge = f"(gr_rect (start {low} 5) (end {high} {high}) (stroke (width 0.05) (type solid)) (fill no)"
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "kicad_skill_tests") (general (thickness 1.6)) (paper "A4")\n'
        + "\n".join((LAYERS, "(setup)", f'{edge} (layer "Edge.Cuts"))', PART, ")\n")),
        encoding="utf-8",
    )
    return pcb


def _ask(pcb: Path) -> None:
    rules = {"board": {"design_settings": {"rules": ASKING}}}
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(rules), encoding="utf-8")


def _silk_findings(pcb: Path) -> set[str]:
    return {v.type for v in drc(pcb, schematic_parity=False).violations} & SILK_CHECKS


@ROOMS
def test_a_label_placed_by_the_project_rules_passes_its_drc(tmp_path: Path, room: float, fault: str) -> None:
    pcb = _board(tmp_path / "asking", room)
    _ask(pcb)
    assert place_board_labels(pcb).answer.value == "yes"
    assert _silk_findings(pcb) == set(), f"the fab's limits alone give {fault}"


@ROOMS
def test_control_a_label_placed_by_the_fab_limits_alone_fails_that_drc(tmp_path: Path, room: float, fault: str) -> None:
    pcb = _board(tmp_path / "fab", room)
    assert place_board_labels(pcb).answer.value == "yes"
    _ask(pcb)
    assert fault in _silk_findings(pcb)
