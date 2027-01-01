"""Rings of ground vias round the screw holes: which holes get one, what leaves one out, and a second run."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from test_pcb_ground_lattice import BOARD, drawn, rect, zone
from test_pcb_ground_lattice import pad as part_pad

from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import LatticeRules, ViaSize
from kicad_skill.domain.pcb.keep_clear import TrackGaps
from kicad_skill.domain.pcb.owned_groups import ClearedBoard
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.screw_rings import (
    RING_PREFIX,
    Cause,
    CauseKind,
    LeftOut,
    Ring,
    RingPlan,
    RingReason,
    RingRules,
    cleared_rings,
    out_of_their_rings,
    ring_items,
    ring_rules,
    screw_holes,
    with_rings,
    without_asking,
)
from kicad_skill.domain.pcb.standing_rings import rings_of_others
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from typing import Any

XY = tuple[float, float]
RULES = RingRules()
AT = (25.0, 20.0)


def hole_pad(
    at: XY = (0, 0), drill: str = "3.2", size: float = 3.2, *, plated: bool = False, net: str = "", number: str = ""
) -> str:
    kind, named = "thru_hole" if plated else "np_thru_hole", f' (net "{net}")' if net else ""
    return (
        f'(pad "{number}" {kind} circle (at {at[0]} {at[1]}) (size {size} {size}) (drill {drill})'
        f' (layers "*.Cu" "*.Mask"){named})'
    )


def screw(ref: str, at: XY, *pads: str, angle: float = 0, more: str = "") -> str:
    """A footprint of screw holes; one bare hole of 3.2 mm at its origin when no pads are given."""
    held = " ".join(pads or (hole_pad(),))
    return (
        f'(footprint "Lib:H" (layer "F.Cu") (uuid "part-{ref}") (at {at[0]} {at[1]} {angle})'
        f' (property "Reference" "{ref}" (at 0 0) (layer "F.Fab")) {held} {more})'
    )


def segment(
    net: str, a: XY, b: XY, uuid: str = "seg", *, layer: str = "F.Cu", width: float = 0.4, more: str = ""
) -> str:
    return (
        f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}) {more} (layer "{layer}") (net "{net}")'
        f' (uuid "{uuid}"))'
    )


def via(at: XY, net: str, uuid: str = "via", more: str = "") -> str:
    return (
        f'(via (at {at[0]} {at[1]}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") {more} (net "{net}") (uuid "{uuid}"))'
    )


def plan(
    text: str, *grounds: str, rules: RingRules = RULES, named: Collection[str] = (), at: Sequence[str] = ()
) -> RingPlan:
    holes = screw_holes(read_board(text), rules, named).taken
    chosen = [hole for hole in holes if not at or hole.reference in at]
    return ring_items(text, chosen, grounds or ("GND",), rules)


def only(text: str, *grounds: str, rules: RingRules = RULES, named: Collection[str] = ()) -> Ring:
    found = plan(text, *grounds, rules=rules, named=named)
    assert found.left_out == ()
    (ring,) = found.rings
    return ring


def left(text: str, *grounds: str, rules: RingRules = RULES, named: Collection[str] = ()) -> LeftOut:
    found = plan(text, *grounds, rules=rules, named=named)
    assert found.rings == ()
    (one,) = found.left_out
    return one


def round_hole(ring: Ring) -> list[XY]:
    """Each via of ``ring`` as its distance from the hole and its angle in degrees."""
    c = ring.hole.centre
    return sorted(
        (round(math.dist((p.x, p.y), (c.x, c.y)), 3), round(math.degrees(math.atan2(p.y - c.y, p.x - c.x)) % 360, 1))
        for p in ring.vias
    )


def run(text: str, *grounds: str, rules: RingRules = RULES) -> str:
    bare = cleared_rings(text).text
    return with_rings(bare, plan(bare, *grounds, rules=rules))


def heads(text: str) -> Counter[str]:
    return Counter(re.findall(r"^\s*\((via|gr_circle|zone|group|segment)\b", text, re.MULTILINE))


# --- which holes


def test_a_bare_hole_without_a_net_from_2_5_mm_on_is_a_screw_hole() -> None:
    text = drawn(
        screw("H1", (10, 10)),
        screw("H2", (20, 10), hole_pad(drill="2.5", size=2.5)),
        screw("H3", (30, 10), hole_pad(drill="2.4", size=2.4)),
        screw("H4", (40, 10), hole_pad(drill="1.9", size=1.9)),
    )
    found = screw_holes(read_board(text), RULES)
    assert [(h.reference, h.diameter) for h in found.taken] == [("H1", 3.2), ("H2", 2.5)]
    assert [h.reference for h in found.others] == ["H3"]


def test_a_hole_with_plating_a_net_a_pin_beside_it_or_no_round_shape_is_only_named() -> None:
    text = drawn(
        screw("P1", (8, 10), hole_pad(size=6, plated=True)),
        screw("P2", (16, 10), hole_pad(size=6, plated=True, net="GND", number="1")),
        screw("J1", (24, 10), hole_pad(), hole_pad((5, 0), "1.0", 2, plated=True, net="SIG", number="1")),
        screw("S1", (40, 10), hole_pad(drill="oval 2.6 4", size=4)),
    )
    found = screw_holes(read_board(text), RULES)
    assert found.taken == ()
    assert [(h.reference, h.number, h.net, h.diameter) for h in found.others] == [
        ("P1", "", "", 3.2),
        ("P2", "1", "GND", 3.2),
        ("J1", "", "", 3.2),
        ("S1", "", "", 4.0),
    ]


def test_a_named_part_gives_its_holes_a_plated_one_too_and_an_unknown_name_is_told() -> None:
    text = drawn(
        screw(
            "J1", (24, 10), hole_pad(size=6, plated=True, net="GND"), hole_pad((5, 0), "1.0", 2, plated=True, net="S")
        ),
        screw("J2", (10, 30), hole_pad(drill="1.0", size=2, plated=True, net="GND")),
    )
    found = screw_holes(read_board(text), RULES, ("J1", "J2", "J9"))
    assert [(h.reference, h.diameter) for h in found.taken] == [("J1", 3.2)]
    assert found.others == ()
    assert found.not_found == ("J2", "J9")


# --- the ring


def test_a_ring_laid_by_name_tells_the_next_run_to_lay_it_again() -> None:
    small = hole_pad(drill="2.2", size=2.2)
    text = drawn(screw("H1", (12, 20), small), screw("H2", (36, 20)))
    rings = plan(text, "GND", named=["H1"])
    ringed = with_rings(text, rings)
    assert {ring.hole.reference for ring in rings.rings} == {"H1", "H2"}
    assert without_asking(ringed, read_board(ringed), RULES) == ("H1",), "H2 gets one by itself"
    assert without_asking(text, read_board(text), RULES) == ()


def test_the_ring_of_one_hole_does_not_ask_for_the_other_hole_of_its_part() -> None:
    two = screw("H1", (12, 20), hole_pad(), hole_pad((24, 0), "2.2", 2.2))
    ringed = with_rings(drawn(two), plan(drawn(two), "GND"))
    assert len(group_of(ringed, "H1").members) > 12
    assert without_asking(ringed, read_board(ringed), RULES) == ()
    both = with_rings(drawn(two), plan(drawn(two), "GND", named=["H1"]))
    assert without_asking(both, read_board(both), RULES) == ("H1",)


TWO_HOLES = (hole_pad(), hole_pad((20, 0)))


@pytest.mark.parametrize(
    ("placed", "off"),
    [
        ({"at": (15, 20)}, ()),
        ({"at": (35, 20), "angle": 180}, ()),
        ({"at": (15, 20), "angle": 180}, ("H1",)),
        ({"at": (15, 20.1)}, ("H1",)),
    ],
    ids=["where it was", "turned hole onto hole", "one hole alone in a ring", "a little beside"],
)
def test_a_part_is_out_of_its_rings_when_one_of_them_has_no_hole_in_it(
    placed: dict[str, Any], off: tuple[str, ...]
) -> None:
    drawn_once = run(drawn(screw("H1", (15, 20), *TWO_HOLES)))
    moved = drawn_once.replace(screw("H1", (15, 20), *TWO_HOLES), screw("H1", placed.pop("at"), *TWO_HOLES, **placed))
    assert out_of_their_rings(moved, read_board(moved), ["H1", "H2"]) == off


def test_a_part_stands_in_its_own_rings_whatever_rings_other_parts_have() -> None:
    first, second = screw("H1", AT), screw("H2", (25, 35))
    text = run(drawn(first, second)).replace(second, screw("H2", (35, 35)))
    assert out_of_their_rings(text, read_board(text), ["H1", "H2"]) == ("H2",)


def test_a_ring_group_without_its_openings_is_no_ring_the_hole_stands_in() -> None:
    text = run(drawn(screw("H1", AT)))
    bare = re.sub(r"\t\(gr_circle\n.*?\n\t\)\n", "", text, flags=re.DOTALL)
    assert heads(bare)["gr_circle"] == 0, "the premise"
    assert out_of_their_rings(text, read_board(text), ["H1"]) == ()
    assert out_of_their_rings(bare, read_board(bare), ["H1"]) == ("H1",)


def test_a_ring_is_twelve_vias_at_equal_angles_in_an_opening_of_the_mask() -> None:
    ring = only(drawn(screw("H1", AT)))
    assert round_hole(ring) == [(2.7, 30.0 * k) for k in range(12)]
    assert (ring.net, ring.lost, ring.opening.centre) == ("GND", 0, Point(*AT))
    assert ring.opening.radius == pytest.approx(3.2)
    assert ring.keepout.radius == pytest.approx(3.4)


def test_both_radii_go_with_the_size_of_the_hole() -> None:
    ring = only(drawn(screw("H1", AT, hole_pad(drill="4.3", size=4.3))))
    assert {away for away, _ in round_hole(ring)} == {3.25}
    assert ring.opening.radius == pytest.approx(3.75)


def test_the_ring_lies_round_the_hole_of_a_part_turned_by_45_degrees() -> None:
    ring = only(drawn(screw("H1", AT, hole_pad((4, 0)), angle=45)))
    k = 4 * math.sqrt(0.5)
    assert (ring.hole.centre.x, ring.hole.centre.y) == pytest.approx((25 + k, 20 - k))
    assert round_hole(ring) == [(2.7, 30.0 * n) for n in range(12)]


def test_a_ring_at_the_edge_that_would_leave_the_board_is_left_out() -> None:
    # the copper of a via 2.7 mm out reaches 3.0 mm, and the edge asks 0.5 mm of it
    assert plan(drawn(screw("H1", (3.6, 20)))).rings != ()
    one = left(drawn(screw("H1", (3.4, 20))))
    assert (one.hole.reference, one.reason, one.cause) == ("H1", RingReason.OFF_BOARD, None)
    close = replace(RULES, lattice=LatticeRules(gaps=TrackGaps(edge=0.05)))
    assert left(drawn(screw("H1", (3.1, 20))), rules=close).reason is RingReason.OFF_BOARD


@pytest.mark.parametrize(
    "cut",
    [
        '(gr_rect (start 28 18) (end 30 22) (stroke (width 0.05)) (layer "Edge.Cuts"))',
        '(gr_line (start 28 18) (end 28 22) (stroke (width 0.05)) (layer "Edge.Cuts"))',
    ],
    ids=["cut-out", "open line"],
)
def test_a_ring_that_meets_another_edge_of_the_board_is_left_out(cut: str) -> None:
    assert left(drawn(screw("H1", AT), cut)).reason is RingReason.OFF_BOARD


def test_without_an_outline_no_ring_is_placed() -> None:
    text = f"(kicad_pcb (version 20260206) {zone('GND', BOARD)} {screw('H1', AT)})"
    assert left(text).reason is RingReason.OFF_BOARD


def test_a_ring_the_pour_does_not_hold_is_left_out() -> None:
    held = drawn(screw("H1", AT), zone("GND", rect(21.8, 0, 50, 40)), pour=False)
    assert plan(held).rings != ()
    for text in (
        drawn(screw("H1", AT), zone("GND", rect(21.9, 0, 50, 40)), pour=False),
        drawn(screw("H1", AT), zone("GND", BOARD, layers='"F.Cu"'), pour=False),
        drawn(screw("H1", AT), zone("", rect(27, 0, 50, 40), keepout="(copperpour not_allowed)")),
    ):
        one = left(text)
        assert (one.reason, one.cause) == (RingReason.OFF_POUR, None)


def test_a_second_zone_of_the_same_ground_over_part_of_the_ring_does_no_harm() -> None:
    ring = only(drawn(screw("H1", AT), zone("GND", rect(26, 10, 40, 30), priority=2)))
    assert len(ring.vias) == 12


@pytest.mark.parametrize(
    ("item", "spots"),
    [
        (part_pad(*AT, 0.01, 0.01, net="", more="np_thru_hole circle"), 12),
        (part_pad(28.4, 20, 1.0, 1.0, net="", more="np_thru_hole circle"), 11),
        (part_pad(28.4, 20, 0.8, 0.8, net="GND"), 11),
        (via((27.9, 20), "GND"), 11),
        (segment("SIG", (28, 19), (28, 21), layer="In1.Cu"), 11),
        (zone("", rect(27.6, 19.9, 27.8, 20.1), layers='"In1.Cu"', keepout="(tracks allowed) (vias not_allowed)"), 11),
    ],
    ids=["nothing", "hole", "pad of the ground", "via of the ground", "inner track", "via keep-out"],
)
def test_a_single_via_that_meets_something_is_left_out_and_counted(item: str, spots: int) -> None:
    ring = only(drawn(screw("H1", AT), item))
    assert (len(ring.vias), ring.lost) == (spots, 12 - spots)
    assert ((27.7, 20.0) in {(p.x, p.y) for p in ring.vias}) is (spots == 12)


def test_a_ring_none_of_whose_vias_finds_room_is_left_out() -> None:
    no_via = zone("", rect(20, 15, 30, 25), keepout="(tracks allowed) (vias not_allowed)")
    found = left(drawn(screw("H1", AT), no_via))
    assert (found.reason, found.cause) == (RingReason.NO_VIA, None)


@pytest.mark.parametrize("net", ["GND", ""])
def test_a_plated_pad_that_fills_the_place_of_the_ring_is_named_as_the_cause(net: str) -> None:
    pad = hole_pad(size=6.4, plated=True, net=net, number="1")
    found = left(drawn(screw("H1", AT, pad)), named=("H1",))
    assert (found.reason, found.cause) == (
        RingReason.NO_VIA,
        Cause(CauseKind.PAD, net, Point(*AT), "H1.1"),
    )


def test_control_a_small_plated_pad_is_not_blamed_for_what_a_via_keep_out_does() -> None:
    no_via = zone("", rect(20, 15, 30, 25), keepout="(tracks allowed) (vias not_allowed)")
    pad = hole_pad(size=3.8, plated=True, net="GND", number="1")
    found = left(drawn(screw("H1", AT, pad), no_via), named=("H1",))
    assert (found.reason, found.cause) == (RingReason.NO_VIA, None)


def test_the_vias_keep_the_boards_rules_among_themselves() -> None:
    # 24 vias would stand 0.705 mm apart, and the holes ask 0.3 + 0.5 mm from centre to centre
    close = replace(RULES, count=24, lattice=LatticeRules(apart=0.5, hole_to_hole=0.5))
    ring = only(drawn(screw("H1", AT)), rules=close)
    assert (len(ring.vias), ring.lost) == (12, 12)


def test_of_two_rings_that_meet_the_second_gives_way_via_by_via() -> None:
    text = drawn(screw("H2", (30, 20)), screw("H1", AT))
    found = plan(text)
    assert [ring.hole.reference for ring in found.rings] == ["H1", "H2"]  # by where they lie, not by the file
    first, second = found.rings
    assert (first.lost, len(second.vias) + second.lost) == (0, 12)
    assert second.lost > 0
    every = [p for ring in found.rings for p in ring.vias]
    gaps = [math.dist((a.x, a.y), (b.x, b.y)) for i, a in enumerate(every) for b in every[:i]]
    assert min(gaps) >= RULES.lattice.between(("GND",)) - 1e-6


# --- which ground


def test_each_ring_takes_the_pour_round_its_hole() -> None:
    left_half, right_half = rect(0, 0, 24, 40), rect(26, 0, 50, 40)
    text = drawn(
        screw("H1", (12, 20)), screw("H2", (38, 20)), zone("GND", left_half), zone("GNDA", right_half), pour=False
    )
    found = plan(text, "GND", "GNDA")
    assert [(r.hole.reference, r.net) for r in found.rings] == [("H1", "GND"), ("H2", "GNDA")]
    assert found.nets == ("GND", "GNDA")
    assert plan(text, "GND").nets == ("GND",)


# --- foreign copper


@pytest.mark.parametrize(
    ("item", "kind", "name"),
    [
        (segment("SIG", (20, 23.55), (30, 23.55)), CauseKind.TRACK, ""),
        (segment("SIG", (20, 23.55), (30, 23.55), layer="B.Cu"), CauseKind.TRACK, ""),
        (via((25, 23.65), "SIG"), CauseKind.VIA, ""),
        (part_pad(25, 23.8, 1.0, 1.0), CauseKind.PAD, "P25_23.8.1"),
        (zone("SIG", rect(20, 23.35, 30, 30), layers='"B.Cu"', priority=1), CauseKind.POUR, ""),
        (zone("SIG", rect(20, 23.35, 30, 30), layers='"B.Cu"'), CauseKind.POUR, ""),
    ],
    ids=["track", "back track", "via", "pad", "pour", "pour of the same rank"],
)
def test_copper_of_another_net_within_the_clearance_of_the_opening_leaves_the_ring_out(
    item: str, kind: CauseKind, name: str
) -> None:
    one = left(drawn(screw("H1", AT), item))
    assert one.reason is RingReason.FOREIGN_COPPER
    assert one.cause is not None
    assert (one.cause.kind, one.cause.net, one.cause.name) == (kind, "SIG", name)
    assert one.cause.message.startswith(f"{kind.value} ")
    assert "SIG" in one.cause.message


@pytest.mark.parametrize(
    "item",
    [
        segment("SIG", (20, 23.65), (30, 23.65)),
        segment("SIG", (20, 23.55), (30, 23.55), layer="In1.Cu"),
        via((25, 23.75), "SIG"),
        part_pad(25, 23.95, 1.0, 1.0),
        zone("SIG", rect(20, 23.45, 30, 30), layers='"B.Cu"', priority=1),
    ],
    ids=["track", "inner track", "via", "pad", "pour"],
)
def test_control_copper_of_another_net_farther_off_leaves_the_ring_alone(item: str) -> None:
    assert plan(drawn(screw("H1", AT), item)).rings != ()


def test_a_pour_of_another_net_with_lower_priority_leaves_the_ring_alone() -> None:
    def text(below: int) -> str:
        return drawn(screw("H1", AT), zone("SIG", BOARD, priority=below), zone("GND", BOARD, priority=1), pour=False)

    assert plan(text(0)).rings != ()
    assert plan(text(1)).rings == ()


def test_the_rank_of_the_grounds_pour_is_the_one_at_the_hole_not_of_a_zone_elsewhere() -> None:
    def text(cooling: Sequence[XY]) -> str:
        foreign = zone("SIG", rect(20, 23.35, 30, 30), layers='"B.Cu"', priority=1)
        return drawn(screw("H1", AT), foreign, zone("GND", cooling, priority=2))

    one = left(text(rect(2, 2, 6, 6)))
    assert one.reason is RingReason.FOREIGN_COPPER
    assert one.cause is not None
    assert (one.cause.kind, one.cause.net) == (CauseKind.POUR, "SIG")
    assert plan(text(rect(15, 10, 35, 35))).rings != ()


def test_the_nearest_of_several_foreign_items_is_named() -> None:
    far, near = segment("FAR", (20, 23.5), (30, 23.5), "a"), segment("NEAR", (20, 17), (30, 17), "b")
    cause = left(drawn(screw("H1", AT), far, near)).cause
    assert cause is not None
    assert cause.net == "NEAR"


def test_a_plated_hole_named_for_a_ring_takes_one_on_its_own_ground_and_none_on_another_net() -> None:
    def part(net: str) -> str:
        return drawn(screw("P1", AT, hole_pad(size=3.8, plated=True, net=net, number="1")))

    assert len(only(part("GND"), named=("P1",)).vias) == 12
    assert len(only(part(""), named=("P1",)).vias) == 12
    one = left(part("SIG"), named=("P1",))
    assert one.reason is RingReason.FOREIGN_COPPER
    assert one.cause is not None
    assert (one.cause.kind, one.cause.net, one.cause.name) == (CauseKind.PAD, "SIG", "P1.1")


# --- tracks of the ring's own ground


def test_a_track_of_its_own_ground_in_the_ring_goes_and_says_what_it_joined() -> None:
    text = drawn(
        screw("H1", AT),
        segment("GND", (20, 23.55), (30, 23.55), "in"),
        segment("GND", (19, 23.65), (31, 23.65), "beside"),
        segment("GND", (20, 21), (30, 21), "inner", layer="In1.Cu"),
        segment("GND", (25, 28), (25, 23.55), "branch", layer="F.Cu"),
        segment("GND", (24.5, 28), (24.5, 23.55), "other side", layer="B.Cu"),
    )
    tracks = {t.uuid: t for t in only(text).tracks}
    assert set(tracks) == {"in", "branch", "other side"}
    joined = {(p.x, p.y) for p in tracks["in"].joints}
    assert joined == {(20.0, 23.55), (30.0, 23.55), (25.0, 23.55)}
    assert tracks["other side"].layer == "B.Cu"


@pytest.mark.parametrize("more", ["(locked yes)", "block:supply", "mine"])
def test_a_locked_track_or_one_of_a_group_stays_and_leaves_the_ring_out(more: str) -> None:
    lock = more if more.startswith("(") else ""
    held = "" if lock else render_group(BoardGroup(more, "blk", ("seg",)))
    one = left(drawn(screw("H1", AT), segment("GND", (20, 21), (30, 21), more=lock), held))
    assert one.reason is RingReason.TRACK_STAYS
    assert one.cause is not None
    assert (one.cause.kind, one.cause.net) == (CauseKind.TRACK, "GND")
    others = "" if lock else render_group(BoardGroup(more, "blk", ("w",)))
    assert plan(drawn(screw("H1", AT), segment("GND", (20, 21), (30, 21)), others)).rings != ()


def test_a_track_without_an_id_cannot_be_taken_away_and_leaves_the_ring_out() -> None:
    bare = segment("GND", (20, 21), (30, 21)).replace(' (uuid "seg")', "")
    assert left(drawn(screw("H1", AT), bare)).reason is RingReason.TRACK_STAYS


def test_a_track_that_leads_to_a_place_without_the_pour_stays_and_leaves_the_ring_out() -> None:
    pour = zone("GND", rect(0, 0, 35, 40))
    inside = drawn(screw("H1", AT), segment("GND", (20, 21), (34, 21)), pour, pour=False)
    assert plan(inside).rings != ()
    no_pour = zone("", rect(33, 20, 34.5, 22), layers='"F.Cu"', keepout="(copperpour not_allowed)")
    for text in (
        drawn(screw("H1", AT), segment("GND", (20, 21), (36, 21)), pour, pour=False),
        drawn(screw("H1", AT), segment("GND", (20, 21), (34, 21)), pour, no_pour, pour=False),
    ):
        one = left(text)
        assert one.reason is RingReason.TRACK_CARRIES
        assert one.cause is not None
        assert one.cause.kind is CauseKind.TRACK


# --- on the board, and a second run


def group_of(text: str, ref: str) -> BoardGroup:
    (group,) = [g for g in board_groups(text) if g.name == RING_PREFIX + ref]
    return group


def test_the_items_stand_in_one_group_of_the_part_and_the_tracks_are_gone() -> None:
    text = drawn(screw("H1", AT), segment("GND", (20, 21), (30, 21), "gone"), segment("GND", (5, 5), (9, 5), "stays"))
    after = run(text)
    assert heads(after) == Counter(via=12, gr_circle=2, zone=2, group=1, segment=1)
    assert len(group_of(after, "H1").members) == len(set(group_of(after, "H1").members)) == 15
    assert '"gone"' not in after
    board = read_board(after)
    assert {(v.size, v.drill, v.net, v.layers) for v in board.vias} == {(0.6, 0.3, "GND", ("F.Cu", "B.Cu"))}
    (keepout,) = [z for z in board.zones if z.is_keepout]
    assert (keepout.keepout, keepout.layers) == (("tracks",), ("F.Cu", "B.Cu"))
    assert 3.398 < max(math.dist((p.x, p.y), AT) for p in keepout.polygons[0].points) <= 3.4
    for layer in ("F.Mask", "B.Mask"):
        assert re.search(
            rf"\(gr_circle\s+\(center 25 20\)\s+\(end 28\.2 20\)\s+\(stroke\s+\(width 0\)\s+\(type solid\)\s*\)\s+"
            rf'\(fill yes\)\s+\(layer "{re.escape(layer)}"\)',
            after,
        )
    assert "(locked" not in after


def test_the_via_is_drawn_in_the_size_of_the_rules() -> None:
    big = replace(RULES, lattice=LatticeRules(via=ViaSize(0.8, 0.4)))
    assert {(v.size, v.drill) for v in read_board(run(drawn(screw("H1", AT)), rules=big)).vias} == {(0.8, 0.4)}


def test_two_holes_of_one_part_share_its_group_and_a_part_without_a_name_has_its_own() -> None:
    two = screw("H1", (12, 20), hole_pad((-5, 0)), hole_pad((5, 0)))
    after = run(drawn(two, screw("", (38, 20))))
    assert len(group_of(after, "H1").members) == 30
    assert len(group_of(after, "part-").members) == 15


def test_a_second_run_gives_the_same_text() -> None:
    text = drawn(screw("H1", (12, 20)), screw("H2", (38, 20)))
    once = run(text)
    assert once != text
    assert run(once) == once
    assert cleared_rings(once).left_group == ()


def test_a_second_run_with_other_rules_replaces_the_ring_and_keeps_its_group() -> None:
    once = run(drawn(screw("H1", AT)))
    uuid = group_of(once, "H1").uuid
    outer = render_group(BoardGroup("mine", "outer", (uuid, "part-H1")))
    after = run(insert_items(once, [outer]), rules=replace(RULES, count=8))
    assert heads(after)["via"] == 8
    assert group_of(after, "H1").uuid == uuid
    assert outer in after


def test_a_ring_that_is_left_out_now_loses_what_it_had() -> None:
    once = run(drawn(screw("H1", (12, 20)), screw("H2", (38, 20))))
    after = run(insert_items(once, [segment("SIG", (33, 21), (43, 21)) + "\n"]))
    assert heads(after)["via"] == 12
    assert [g.name for g in board_groups(after)] == [RING_PREFIX + "H1"]


def test_what_the_user_put_in_the_group_stays_a_locked_via_too_and_serves_its_place() -> None:
    once = run(drawn(screw("H1", AT)))
    group = group_of(once, "H1")
    first = next(m for m in group.members if re.search(rf'\(at 27\.7 20\)[^@]{{1,120}}?"{m}"', once))
    locked = once.replace(f'(uuid "{first}")', f'(locked yes) (uuid "{first}")', 1)
    bare = cleared_rings(locked)
    assert bare.left_group == (f"via {first}",)
    ring = only(bare.text)
    assert (len(ring.vias), ring.lost, ring.standing) == (11, 0, 1)
    assert run(run(locked)) == run(locked)


#: Twelve vias, an opening on each side and the keep-out.
RING_ITEMS = 15
TWO_POURS = (zone("GND", rect(0, 0, 25, 40)), zone("GNDA", rect(25, 0, 50, 40)))


def test_a_part_with_a_hole_on_either_ground_keeps_the_ring_of_the_one_not_asked_for() -> None:
    """Both rings stand in one group: the one goes and comes again, the other stays in it as it was."""
    frame = screw("H1", (25, 20), hole_pad(at=(-15, 0)), hole_pad(at=(15, 0)))
    once = run(drawn(frame, *TWO_POURS, pour=False), "GND", "GNDA")
    (ring,) = rings_of_others(once, read_board(once), ("GNDA",), ("GND", "GNDA"))
    assert (ring.net, ring.is_round(Point(10, 20)), len(ring.items)) == ("GND", True, RING_ITEMS)
    cleared = cleared_rings(once, ring.items)
    assert (set(group_of(cleared.text, "H1").members), cleared.left_group) == (ring.items, ())
    found = screw_holes(read_board(cleared.text), RULES).taken
    again = with_rings(cleared.text, ring_items(cleared.text, [found[1]], ("GNDA",), RULES))
    assert heads(again) == heads(once)
    assert set(group_of(again, "H1").members) == set(group_of(once, "H1").members)


def test_a_group_with_no_ring_but_one_that_stays_keeps_the_users_items_too() -> None:
    once = run(drawn(screw("H1", (10, 20)), *TWO_POURS, pour=False), "GND", "GNDA")
    first = re.search(r'\(via\s.*?\(uuid "([^"]+)"\)', once, re.DOTALL)
    assert first is not None
    locked = once[: first.start()] + first.group(0).replace("(via", "(via (locked yes)", 1) + once[first.end() :]
    (ring,) = rings_of_others(locked, read_board(locked), ("GNDA",), ("GND", "GNDA"))
    assert first.group(1) not in ring.items
    assert cleared_rings(locked, ring.items) == ClearedBoard(locked)


def test_what_is_left_of_a_ring_without_its_circles_is_told_by_its_vias() -> None:
    """The user deleted the openings and the keep-out: twelve vias, no shape to tell where the ring was."""
    once = run(drawn(screw("H1", (10, 20)), *TWO_POURS, pour=False), "GND", "GNDA")
    ids = {uuid for group in board_groups(once) for uuid in group.members}
    shapes = [item for item in spans(once).items if item.is_list and item.head != "via" and item_id(item) in ids]
    assert len(shapes) == RING_ITEMS - 12
    for item in reversed(shapes):
        once = once[: item.start] + once[item.end :]
    rest = rings_of_others(once, read_board(once), ("GNDA",), ("GND", "GNDA"))
    assert [ring.net for ring in rest] == ["GND"] * 12
    assert rings_of_others(once, read_board(once), ("GND",), ("GND", "GNDA")) == ()


def test_a_mask_opening_the_user_drew_in_the_ring_stays_and_is_named() -> None:
    def circle(x: float, uuid: str, layer: str = "F.Mask") -> str:
        return (
            f'(gr_circle (center {x} 20) (end {x + 1} 20) (stroke (width 0)) (fill yes) (layer "{layer}")'
            f' (uuid "{uuid}"))'
        )

    text = drawn(screw("H1", AT), circle(27, "mine"), circle(30, "far"), circle(27, "silk", "F.SilkS"))
    assert only(text).openings == ("gr_circle mine",)
    after = run(text)
    assert circle(27, "mine") in after
    assert "mine" not in group_of(after, "H1").members
    drawing = '(fp_circle (center 1 0) (end 3 0) (stroke (width 0)) (fill yes) (layer "B.Mask"))'
    assert only(drawn(screw("H1", AT, more=drawing))).openings == ("H1",)


@pytest.mark.parametrize("ref", ["H1", ""], ids=["one name", "no name"])
def test_an_opening_of_a_part_is_judged_where_that_part_lies_whatever_its_name(ref: str) -> None:
    drawing = '(fp_circle (center 5 0) (end 6 0) (stroke (width 0)) (fill yes) (layer "F.Mask"))'
    parts = [
        screw(ref, (12, 20)).replace('"part-', '"first-'),
        screw(ref, (38, 20), hole_pad((5, 0)), angle=90, more=drawing).replace('"part-', '"second-'),
    ]
    for order in (parts, parts[::-1]):
        rings = plan(drawn(*order)).rings
        assert [(round(r.hole.centre.x), round(r.hole.centre.y), len(r.openings)) for r in rings] == [
            (12, 20, 0),
            (38, 15, 1),
        ]


def test_a_net_is_written_as_the_board_names_it() -> None:
    text = drawn(screw("H1", AT), zone("PWR{slash}GND", BOARD), pour=False)
    after = run(text, "PWR/GND")
    assert after.count('(net "PWR{slash}GND")') == 13


# --- rules


def test_the_clearances_come_from_the_boards_own_rules() -> None:
    project = {
        "board": {"design_settings": {"rules": {"min_hole_to_hole": 0.5}}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.4}]},
    }
    rules = ring_rules(json.dumps(project))
    assert rules.lattice.hole_to_hole == 0.5
    assert only(drawn(screw("H1", AT)), rules=rules).keepout.radius == pytest.approx(3.6)
    assert left(drawn(screw("H1", AT), segment("SIG", (20, 23.7), (30, 23.7))), rules=rules).cause is not None


@pytest.mark.parametrize("name", ["count", "via_out", "open_out", "smallest", "named_from"])
@pytest.mark.parametrize("value", [0, -1, math.nan, math.inf])
def test_a_rule_that_is_none_is_refused(name: str, value: float) -> None:
    with pytest.raises(ValueError, match=name):
        replace(RULES, **{name: value})


def test_the_circles_for_the_lattice_are_the_openings() -> None:
    found = plan(drawn(screw("H1", AT)))
    assert found.avoid == (found.rings[0].opening,)
