"""The lattice of ground vias against KiCad: how it reads a zone of several polygons, and its DRC of the places."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import needs_kicad_cli
from test_pcb_ground_lattice import BOARD, HOLE, RING, drawn, pad, rect, segment, via, zone

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import lattice_points, lattice_rules
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.zones import insert_items, net_fills

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.kicad_cli.checks import DrcReport

pytestmark = needs_kicad_cli

LAYERS = (
    '(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal) (1 "F.Mask" user)'
    ' (3 "B.Mask" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user) (29 "B.CrtYd" user) (35 "F.Fab" user))'
)
RULE_TYPES = {
    "clearance",
    "copper_edge_clearance",
    "hole_clearance",
    "hole_to_hole",
    "holes_co_located",
    "items_not_allowed",
    "shorting_items",
    "via_dangling",
}


def board_file(tmp_path: Path, text: str) -> Path:
    pcb = tmp_path / "lattice.kicad_pcb"
    head = '(kicad_pcb (version 20260206) (generator "kicad_skill_tests") (general (thickness 1.6)) (paper "A4")'
    pcb.write_text(text.replace("(kicad_pcb (version 20260206)", f"{head}\n{LAYERS}\n(setup)", 1), encoding="utf-8")
    minimums = {"min_hole_to_hole": 0.5, "min_hole_clearance": 0.3, "min_copper_edge_clearance": 0.4}
    project = {
        "board": {"design_settings": {"rules": minimums}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.25, "track_width": 0.4}]},
    }
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(project), encoding="utf-8")
    return pcb


@pytest.mark.parametrize(
    ("later", "inside"),
    [
        (rect(20, 10, 30, 30), Point(25, 20)),
        (rect(60, 5, 70, 15), Point(65, 10)),  # apart from the first: no second outline either
    ],
    ids=["nested", "apart"],
)
def test_kicad_reads_every_polygon_of_a_zone_after_the_first_as_a_hole(
    tmp_path: Path, later: list[tuple[float, float]], inside: Point
) -> None:
    ground = zone("GND", rect(1, 1, 49, 39), later)
    pcb = board_file(tmp_path, drawn(pad(5, 5, 1, 1, net="GND"), ground, outline=rect(0, 0, 80, 40), pour=False))
    refill_and_check(pcb)
    text = pcb.read_text(encoding="utf-8")
    pieces = [piece for _, layer, piece in net_fills(text, "GND") if layer == "F.Cu"]
    assert any(piece.contains(Point(10, 20)) for piece in pieces)
    assert not any(piece.contains(inside) for piece in pieces)
    (saved,) = read_board(text).zones
    assert len(saved.polygons) == 2


def _findings(report: DrcReport) -> list[str]:
    return sorted(v.type for v in report.violations if v.type in RULE_TYPES)


def test_kicad_finds_nothing_wrong_with_the_places_on_a_crowded_board(tmp_path: Path) -> None:
    text = drawn(
        zone("GND", BOARD, HOLE),
        zone("GNDA", RING),
        zone("VOUT", rect(36, 4, 45, 12), layers='"F.Cu"', priority=1),
        zone("", rect(4, 28, 12, 36), layers='"In1.Cu"', keepout="(tracks allowed) (vias not_allowed)"),
        pad(8, 8, 1.0, 6.0, angle=30),
        pad(15, 33, 2.0, 2.0, net="GND", more="thru_hole circle"),
        pad(40, 33, 3.2, 3.2, net="", more="np_thru_hole circle"),
        via(35, 20, "SIG"),
        segment("SIG", (3, 21), (17, 21), layer='(layer "In1.Cu")'),
        segment("SIG", (35, 20), (46, 31), layer='(layer "B.Cu")'),
        pour=False,
    )
    pcb = board_file(tmp_path, text)
    text = pcb.read_text(encoding="utf-8")
    before = _findings(refill_and_check(pcb))
    rules = lattice_rules(pcb.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
    found = lattice_points(read_board(text), ("GND", "GNDA"), rules)
    assert {(p.net, p.reason.value) for p in found} >= {("GND", "edge"), ("GND", "grid"), ("GNDA", "grid")}
    items = [f"{via(p.at.x, p.at.y, p.net)}\n" for p in found]
    pcb.write_text(insert_items(text, items), encoding="utf-8")
    assert _findings(refill_and_check(pcb)) == before


def test_control_a_via_too_near_a_hole_and_a_track_is_found(tmp_path: Path) -> None:
    text = drawn(segment("SIG", (10, 21), (17, 21)), via(12, 20.4, "GND"), via(30, 20, "GND"), via(30.6, 20, "GND"))
    assert {"clearance", "hole_to_hole"} <= set(_findings(refill_and_check(board_file(tmp_path, text))))
