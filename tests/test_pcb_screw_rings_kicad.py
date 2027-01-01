"""Rings round the screw holes against KiCad: its DRC of them, a track across one, and a run after KiCad saved."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import needs_kicad_cli
from test_pcb_ground_lattice import BOARD, drawn, rect, zone
from test_pcb_ground_lattice import pad as part_pad
from test_pcb_ground_lattice_kicad import board_file
from test_pcb_screw_rings import AT, hole_pad, screw, segment

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.domain.pcb.board_groups import board_groups
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.screw_rings import (
    RING_PREFIX,
    RingReason,
    cleared_rings,
    ring_items,
    ring_rules,
    screw_holes,
    with_rings,
)
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.screw_rings import RingPlan

pytestmark = needs_kicad_cli

#: Not about the rings: the parts of these boards are in no library.
NOT_ASKED = {"lib_footprint_issues"}
CORNERS = [("H1", (4.0, 4.0)), ("H2", (46.0, 4.0)), ("H3", (4.0, 36.0)), ("H4", (46.0, 36.0))]
IN_THE_WAY = "00000000-0000-4000-8000-000000000001"
GROUND_PAD = part_pad(12, 20, 1.5, 1.5, net="GND", more="thru_hole circle")  # joins the pours of both sides


def findings(pcb: Path) -> Counter[str]:
    """What KiCad's DRC says of ``pcb``, of any severity, once its zones are filled and it is saved."""
    return Counter(v.type for v in refill_and_check(pcb).violations if v.type not in NOT_ASKED)


def ringed(pcb: Path) -> RingPlan:
    """A run on the file ``pcb``."""
    text = cleared_rings(pcb.read_text(encoding="utf-8")).text
    rules, board = ring_rules(pcb.with_suffix(".kicad_pro").read_text(encoding="utf-8")), read_board(text)
    grounds = tuple({z.net for z in board.zones if z.net.startswith("GND")})
    found = ring_items(text, screw_holes(board, rules).taken, grounds, rules)
    pcb.write_text(with_rings(text, found), encoding="utf-8")
    return found


def test_kicad_finds_nothing_wrong_with_four_rings_on_a_crowded_board(tmp_path: Path) -> None:
    across = rect(20, 8, 32, 32)
    text = drawn(
        *(screw(ref, at) for ref, at in CORNERS),
        screw("T1", (41, 20), hole_pad((4, 0)), angle=45),
        zone("GND", BOARD, across),
        zone("GNDA", rect(20.5, 8.5, 31.5, 31.5)),
        GROUND_PAD,
        part_pad(26, 20, 1.5, 1.5, net="GNDA"),
        part_pad(9.0, 1.5, 1.0, 1.0),
        part_pad(40.0, 1.5, 1.0, 1.0),
        segment("SIG", (9, 1.5), (40, 1.5)),
        segment("GND", (4, 7), (12, 7), IN_THE_WAY),
        pour=False,
    )
    pcb = board_file(tmp_path, text)
    before = findings(pcb)
    found = ringed(pcb)
    assert [(r.net, len(r.vias)) for r in found.rings] == [("GND", 12)] * 5
    assert [t.uuid for r in found.rings for t in r.tracks] == [IN_THE_WAY]
    assert findings(pcb) - before == Counter()


def test_a_run_after_kicad_saved_the_board_changes_no_place_and_no_id(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(*(screw(ref, at) for ref, at in CORNERS), GROUND_PAD))
    findings(pcb)  # KiCad gives these parts ids of its own when it saves
    first = ringed(pcb)
    findings(pcb)
    groups = {g.name: (g.uuid, sorted(g.members)) for g in board_groups(pcb.read_text(encoding="utf-8"))}
    assert sorted(groups) == [f"{RING_PREFIX}{ref}" for ref, _ in CORNERS]
    assert {len(members) for _, members in groups.values()} == {15}
    vias = Counter(read_board(pcb.read_text(encoding="utf-8")).vias)
    assert ringed(pcb) == first
    findings(pcb)
    again = pcb.read_text(encoding="utf-8")
    assert {g.name: (g.uuid, sorted(g.members)) for g in board_groups(again)} == groups
    assert Counter(read_board(again).vias) == vias


#: A track of SIG between two pads of SIG, 2.8 mm beside the hole: over the opening, off the hole.
CROSSING = (part_pad(15, 22.8, 1, 1), part_pad(35, 22.8, 1, 1), segment("SIG", (15, 22.8), (35, 22.8), "crossing"))


def test_a_track_of_another_net_across_a_ring_is_an_error_of_kicads(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(screw("H1", AT), GROUND_PAD, CROSSING[0], CROSSING[1]))
    ringed(pcb)
    clean = findings(pcb)
    assert clean == Counter()
    pcb.write_text(insert_items(pcb.read_text(encoding="utf-8"), [CROSSING[2] + "\n"]), encoding="utf-8")
    report = refill_and_check(pcb)
    bad = {v.type: v.severity.value for v in report.violations if v.type not in NOT_ASKED}
    assert bad.get("solder_mask_bridge") == "error"  # the head of a screw joins the track with the ground
    assert bad.get("items_not_allowed") == "error"  # and the keep-out tells every router
    assert {t.net for t in read_board(pcb.read_text(encoding="utf-8")).tracks} == {"SIG"}


def test_control_the_same_track_without_the_ring_is_no_error_and_the_ring_is_left_out(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(screw("H1", AT), GROUND_PAD, *CROSSING))
    assert findings(pcb) == Counter()
    (one,) = ringed(pcb).left_out
    assert one.reason is RingReason.FOREIGN_COPPER


@pytest.mark.parametrize("away", [0.003, -0.02], ids=["outside", "inside"])
def test_the_keepout_reaches_as_far_as_the_plan_looked(tmp_path: Path, away: float) -> None:
    y = AT[1] + 3.45 + 0.2 + away
    pcb = board_file(tmp_path, drawn(screw("H1", AT), GROUND_PAD))
    (ring,) = ringed(pcb).rings
    assert ring.keepout.radius == pytest.approx(3.45)
    ends = (part_pad(15, y, 1, 1, net="GND"), part_pad(35, y, 1, 1, net="GND"))
    items = [f"{item}\n" for item in (*ends, segment("GND", (15, y), (35, y), "near"))]
    pcb.write_text(insert_items(pcb.read_text(encoding="utf-8"), items), encoding="utf-8")
    assert ("items_not_allowed" in findings(pcb)) is (away < 0)
    text = cleared_rings(pcb.read_text(encoding="utf-8")).text
    rules = ring_rules(pcb.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
    (again,) = ring_items(text, screw_holes(read_board(text), rules).taken, ("GND",), rules).rings
    assert bool(again.tracks) is (away < 0)
