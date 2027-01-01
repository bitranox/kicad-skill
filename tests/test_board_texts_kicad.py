"""Printed texts against KiCad: its DRC finds nothing new, and it keeps the group when it saves the board."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from kicad_fixtures import needs_kicad_cli
from text_fixtures import header, row, tht

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.kicad_cli.runner import run_kicad_cli
from kicad_skill.adapters.operations.board_labels import LabelsData, place_board_labels
from kicad_skill.adapters.operations.board_texts import TextsData, TextsInput, place_board_texts
from kicad_skill.domain.pcb.board_groups import board_groups
from kicad_skill.domain.pcb.text_print import TEXTS_GROUP

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad_cli

SILK = {"silk_overlap", "silk_over_copper", "silk_edge_clearance", "text_height", "text_thickness"}
LAYERS = (
    '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user) (7 "B.SilkS" user) (1 "F.Mask" user)'
    ' (3 "B.Mask" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user) (29 "B.CrtYd" user))'
)
EDGE = '(gr_rect (start 0 0) (end 50 40) (stroke (width 0.05) (type solid)) (fill no) (layer "Edge.Cuts"))'
REQUEST = {
    "pins": [
        *({"pad": f"J1.{n}", "text": t, "side": "both"} for n, t in enumerate(("+12-24V", "Q/4", "GND"), 1)),
        *({"pad": f"J2.{n}", "text": f"Q{n}4", "side": "both"} for n in range(1, 7)),
        *({"pad": f"J3.{n}", "text": "0-10V", "side": "both"} for n in (1, 2, 3)),
    ],
    "parts": [{"ref": r, "text": f"{r} (Qg)", "side": "both"} for r in ("J1", "J2", "J3")],
    "table": {"side": "back", "groups": [{"name": "JP1", "rows": [["1-2", "Q4"], ["(3-4)", "0-10V"]]}]},
}


def _pcb(tmp_path: Path) -> Path:
    parts = (
        tht("J1", 15, 33, row(3, 7.5), (22, 9)),
        tht("J2", 35, 12, header(), (6, 8)),
        tht("J3", 10, 12, row(3, 2.0), (8, 4)),
    )
    pcb = tmp_path / "p.kicad_pcb"
    head = '(kicad_pcb (version 20260206) (generator "kicad_skill_tests") (general (thickness 1.6)) (paper "A4")'
    pcb.write_text("\n".join((head, LAYERS, "(setup)", EDGE, *parts, ")\n")), encoding="utf-8")
    rules = {"board": {"design_settings": {"rules": {"min_silk_clearance": 0.15}}}}
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(rules), encoding="utf-8")
    return pcb


def _silk(pcb: Path) -> list[str]:
    return sorted(v.type for v in drc(pcb, schematic_parity=False).violations if v.type in SILK)


def test_texts_and_the_labels_placed_after_them_give_no_silk_finding(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    assert place_board_labels(pcb).answer.value == "yes"
    before = _silk(pcb)
    outcome = place_board_texts(pcb, TextsInput.model_validate(REQUEST))
    assert isinstance(outcome.data, TextsData)
    assert (outcome.answer.value, outcome.data.not_placed) == ("yes", [])
    assert {(t.side.value, t.angle) for t in outcome.data.texts} == {
        (side, angle) for side in ("front", "back") for angle in (0, 90)
    }, "both sides and both angles are judged"
    labels = place_board_labels(pcb)
    assert isinstance(labels.data, LabelsData)
    assert (labels.answer.value, labels.data.across) == ("yes", [])
    assert _silk(pcb) == before == []


def test_a_board_kicad_saved_again_is_printed_on_in_the_same_group(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path)
    args = TextsInput.model_validate(REQUEST)
    first = place_board_texts(pcb, args).data
    assert run_kicad_cli(["pcb", "upgrade", "--force", str(pcb)]).returncode == 0
    (saved,) = [g for g in board_groups(pcb.read_text(encoding="utf-8")) if g.name == TEXTS_GROUP]
    second = place_board_texts(pcb, args).data
    (again,) = [g for g in board_groups(pcb.read_text(encoding="utf-8")) if g.name == TEXTS_GROUP]
    assert isinstance(first, TextsData) and isinstance(second, TextsData)
    assert (second.texts, second.table, second.left_group) == (first.texts, first.table, [])
    assert (again.uuid, len(again.members)) == (saved.uuid, len(saved.members))
