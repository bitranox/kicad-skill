"""Which ground vias go and which stay, the smallest via a board allows, and which new vias the filled pour holds."""

from __future__ import annotations

import json

import pytest
from test_pcb_ground_lattice import drawn, rect, zone
from test_pcb_ground_lattice import pad as part_pad
from test_pcb_screw_rings import segment, via

from kicad_skill.domain.pcb.block_copper import without_vias
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import ViaSize
from kicad_skill.domain.pcb.ground_vias import (
    StayReason,
    ViaMinimum,
    hole_density,
    old_ground_vias,
    unheld_vias,
    via_minimum,
)
from kicad_skill.domain.pcb.keep_clear import HoleGaps

XY = tuple[float, float]
AT = (25.0, 20.0)
FREE = via((10, 10), "GND", "free")


def named_zone(name: str, net: str = "GND", box: tuple[float, float, float, float] = (20, 15, 30, 25)) -> str:
    return zone(net, rect(*box), layers='"F.Cu"').replace("(zone ", f'(zone (name "{name}") ', 1)


def pad_with_hole(at: XY, size: float, drill: str, *, net: str = "GND", kind: str = "thru_hole", angle: int = 0) -> str:
    """A part of one round pad, its hole as the file writes it."""
    named = f'(net "{net}")' if net else ""
    return (
        f'(footprint "Lib:H" (layer "F.Cu") (at {at[0]} {at[1]}) (pad "1" {kind} circle (at 0 0 {angle})'
        f' (size {size} {size}) (drill {drill}) (layers "*.Cu" "*.Mask") {named}))'
    )


def free(text: str, *grounds: str, gone: tuple[str, ...] = ()) -> list[str]:
    return [one.uuid for one in old_ground_vias(text, grounds or ("GND",), gone_tracks=gone).free]


def reasons(text: str) -> list[StayReason]:
    return [one.reason for one in old_ground_vias(text, ("GND",)).stays]


# --- which vias go


def test_a_loose_via_of_the_grounds_goes_and_one_of_another_net_is_not_looked_at() -> None:
    text = drawn(FREE, via((15, 10), "SIG", "sig"), via((20, 10), "GNDA", "other"))
    assert free(text) == ["free"]
    assert free(text, "GND", "GNDA") == ["free", "other"]
    assert reasons(text) == []


@pytest.mark.parametrize(
    ("items", "reason"),
    [
        ((via(AT, "GND", "v", "(locked yes)"),), StayReason.LOCKED),
        ((via(AT, "GND", "v"), render_group(BoardGroup("block:mcu", "g", ("v",)))), StayReason.BLOCK),
        ((via(AT, "GND", "v"), render_group(BoardGroup("mine", "g", ("v",)))), StayReason.GROUP),
        ((via(AT, "GND", "v"), named_zone("kicad_skill:cooling U1")), StayReason.HEAT_ZONE),
        ((via(AT, "GND", "v"), part_pad(*AT, 2, 2, net="GND")), StayReason.PAD),
        ((via(AT, "GND", "v"), segment("GND", (30, 20), AT)), StayReason.TRACK_END),
        ((via(AT, "GND", "v"), segment("GND", (30, 20), (25.29, 20))), StayReason.TRACK_END),
    ],
    ids=["locked", "block", "own group", "heat zone", "pad", "track end", "track end on its rim"],
)
def test_a_via_that_does_something_stays_and_says_why(items: tuple[str, ...], reason: StayReason) -> None:
    text = drawn(FREE, *items)
    assert (free(text), reasons(text)) == (["free"], [reason])


@pytest.mark.parametrize(
    "items",
    [
        (render_group(BoardGroup("mine", "g", ("w",))),),
        (named_zone("kicad_skill:cooling U1", "SIG"),),
        (named_zone("kicad_skill:cooling-keepout U1"),),
        (named_zone("kicad_skill:cooling U1", box=(26, 15, 30, 25)),),
        (part_pad(27, 20, 2, 2, net="GND"),),
        (segment("GND", (20, 20), (30, 20)),),
        (segment("GND", (30, 20), (25.31, 20)),),
        (segment("SIG", (30, 20), AT),),
    ],
    ids=[
        "group of others",
        "foreign heat",
        "heat keep-out",
        "beside heat",
        "beside a pad",
        "mid track",
        "near",
        "foreign",
    ],
)
def test_control_a_via_near_something_that_does_not_hold_it_goes(items: tuple[str, ...]) -> None:
    text = drawn(via(AT, "GND", "v"), *items)
    assert (free(text), reasons(text)) == (["v"], [])


X, Y = AT


@pytest.mark.parametrize(
    "items",
    [
        (pad_with_hole(AT, 3.2, "3.2", net="", kind="np_thru_hole"),),
        (pad_with_hole((X - 1.5, Y), 3.2, "3.2", net="", kind="np_thru_hole"),),
        (pad_with_hole(AT, 8, "3.2", net="", kind="np_thru_hole"),),
        (pad_with_hole(AT, 6, "3"),),
        (pad_with_hole((X - 1.8, Y), 6, "3"),),
        (pad_with_hole((X - 1.8, Y), 6, "oval 1 3", angle=90),),
        (part_pad(*AT, 2, 2, net="GND"), pad_with_hole((X - 2.1, Y), 3.2, "3.2", net="", kind="np_thru_hole")),
        (part_pad(*AT, 2, 2, net="SIG"),),
        (part_pad(*AT, 2, 2, net=""),),
    ],
    ids=[
        "in a bare hole",
        "in its rim",
        "in the ring of a bare hole",
        "in the hole of a ground pad",
        "beside that hole",
        "beside a turned slot",
        "in a ground pad beside a hole",
        "in a pad of another net",
        "in a pad of no net",
    ],
)
def test_a_via_in_a_hole_or_a_foreign_pad_goes_whatever_pad_is_round_it(items: tuple[str, ...]) -> None:
    text = drawn(via(AT, "GND", "v"), *items)
    assert (free(text), reasons(text)) == (["v"], [])


@pytest.mark.parametrize(
    "item",
    [
        pad_with_hole((X - 1.9, Y), 6, "3"),
        pad_with_hole((X - 1.8, Y), 6, "oval 1 3"),
        pad_with_hole((X - 2.4, Y), 7, "3.2 (offset 1 0)"),
    ],
    ids=["at the gap", "beside the narrow side of a slot", "in copper set off from its hole"],
)
def test_control_a_via_in_a_ground_pad_clear_of_its_hole_stays(item: str) -> None:
    text = drawn(via(AT, "GND", "v"), item)
    assert (free(text), reasons(text)) == ([], [StayReason.PAD])


def test_how_near_a_hole_may_be_is_the_boards_to_say() -> None:
    text = drawn(via(AT, "GND", "v"), pad_with_hole((X - 1.9, Y), 6, "3"))
    wide = old_ground_vias(text, ("GND",), hole_gaps=HoleGaps(drilled=0.5))
    assert [one.uuid for one in wide.free] == ["v"]


def test_what_is_held_stays_in_a_hole_too() -> None:
    hole = pad_with_hole(AT, 3.2, "3.2", net="", kind="np_thru_hole")
    assert reasons(drawn(via(AT, "GND", "v", "(locked yes)"), hole)) == [StayReason.LOCKED]
    assert reasons(drawn(via(AT, "GND", "v"), hole, segment("GND", (30, 20), AT))) == [StayReason.TRACK_END]


def test_a_via_at_the_end_of_a_track_that_goes_is_free() -> None:
    text = drawn(via(AT, "GND", "v"), segment("GND", (30, 20), AT, "one"), segment("SIG", (0, 1), (9, 1), "two"))
    assert free(text, gone=("two",)) == []
    assert free(text, gone=("one",)) == ["v"]


def test_a_via_without_an_id_goes_too_and_out_of_the_right_place() -> None:
    bare = via(AT, "GND").replace(' (uuid "via")', "")
    text = drawn(segment("SIG", (0, 1), (9, 1)), bare, via((15, 10), "SIG", "sig"))
    old = old_ground_vias(text, ("GND",))
    assert [one.uuid for one in old.free] == [""]
    left = read_board(without_vias(text, old.free))
    assert ([v.net for v in left.vias], len(left.tracks)) == (["SIG"], 1)


# --- the smallest via


def _project(**rules: float) -> str:
    return json.dumps({"board": {"design_settings": {"rules": rules}}})


def test_the_smallest_via_is_read_from_the_boards_rules() -> None:
    rules = _project(min_via_diameter=0.5, min_through_hole_diameter=0.2, min_via_annular_width=0.1)
    assert via_minimum(rules) == ViaMinimum(0.5, 0.2, 0.1)
    assert via_minimum(None) == ViaMinimum()


@pytest.mark.parametrize(
    ("least", "says", "raised"),
    [
        (ViaMinimum(0.7), "diameter 0.6 mm below 0.7 mm", ViaSize(0.7, 0.3)),
        (ViaMinimum(drill=0.35), "drill 0.3 mm below 0.35 mm", ViaSize(0.6, 0.35)),
        (ViaMinimum(ring=0.2), "copper round the hole 0.15 mm below 0.2 mm", ViaSize(0.7, 0.3)),
        (ViaMinimum(0.6, 0.3, 0.15), "", ViaSize()),
    ],
    ids=["diameter", "drill", "ring", "just enough"],
)
def test_a_via_below_the_minimum_is_told_and_can_be_raised(least: ViaMinimum, says: str, raised: ViaSize) -> None:
    assert (least.short(ViaSize()), least.raised(ViaSize())) == (says, raised)


# --- what the fill holds


def fill(layer: str, *boxes: tuple[float, float, float, float], net: str = "GND") -> str:
    pieces = "".join(
        f'(filled_polygon (layer "{layer}") (pts {" ".join(f"(xy {x} {y})" for x, y in rect(*box))}))' for box in boxes
    )
    return f'(zone (net "{net}") (layer "{layer}") {pieces})'


def unheld(*zones: str, on: str = "GND", wanted: str = "GND") -> list[str]:
    text = drawn(via(AT, on, "v"), via((5, 5), "GND", "old"), *zones, pour=False)
    return [one.uuid for one in unheld_vias(text, {"v": wanted})]


BACK = fill("B.Cu", (0, 0, 50, 40))


def test_a_via_in_the_fill_of_both_sides_is_held_and_one_nobody_asked_about_is_not_judged() -> None:
    assert unheld(fill("F.Cu", (20, 15, 30, 25)), BACK) == []


@pytest.mark.parametrize(
    ("front", "held"),
    [
        ((24.99, 19.99, 30, 25), True),  # two of its sides, to the right and down
        ((25.3, 19.9, 30, 25), False),  # one of them
        ((25.37, 15, 30, 25), False),
        ((24.7, 19.7, 25.3, 20.3), False),  # copper under the via alone
    ],
    ids=["two sides", "one side", "beside", "only under it"],
)
def test_a_via_is_held_by_copper_on_two_of_its_sides(front: tuple[float, float, float, float], *, held: bool) -> None:
    assert unheld(fill("F.Cu", front), BACK) == ([] if held else ["v"])


@pytest.mark.parametrize(
    "zones",
    [(BACK,), (fill("F.Cu", (0, 0, 50, 40)),), (fill("F.Cu", (0, 0, 50, 40), net="SIG"), BACK)],
    ids=["no front", "no back", "foreign front"],
)
def test_a_via_needs_the_copper_of_its_own_net_on_both_sides(zones: tuple[str, ...]) -> None:
    assert unheld(*zones) == ["v"]


def test_a_via_kicad_put_on_another_net_is_not_held() -> None:
    both = (fill("F.Cu", (0, 0, 50, 40)), BACK)
    assert (unheld(*both), unheld(*both, on="SIG")) == ([], ["v"])


def test_two_pieces_of_the_fill_hold_a_via_together() -> None:
    assert unheld(fill("F.Cu", (25.3, 19.9, 30, 25), (20, 19.9, 24.7, 25)), BACK) == []


# --- the holes


def test_the_density_counts_vias_and_drilled_pads_on_the_board_without_its_cut_outs() -> None:
    cut = '(gr_rect (start 10 10) (end 20 30) (stroke (width 0.05)) (layer "Edge.Cuts"))'
    holes = part_pad(5, 5, 1, 1, net="GND", more="thru_hole circle")
    count, density = hole_density(read_board(drawn(FREE, holes, part_pad(30, 30, 1, 1), cut)))
    assert (count, density) == (2, pytest.approx(2 / 1800 * 1e6))
