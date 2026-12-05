"""The placer on hand-written boards: each method's result read back from the text it wrote."""

from __future__ import annotations

import math
from itertools import combinations, pairwise

import pytest
from role_fixtures import board, cap, ic, pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.placer import (
    Away,
    Decouple,
    Fill,
    Mate,
    PlacementSpec,
    Placer,
    Region,
    RegionFullError,
    Spot,
)
from kicad_skill.domain.pcb.polygon import Box, Point, polygons_overlap
from kicad_skill.domain.placement import PlacementError


def _box(text: str, ref: str) -> Box:
    return read_board(text).footprint(ref).courtyard_box


def _pad_centre(text: str, ref: str, number: str) -> Point:
    """The pad's centre on the board (the reader gives pads in board coordinates)."""
    return next(p for p in read_board(text).footprint(ref).pads if p.number == number).centre


def _pad_box(text: str, ref: str, number: str) -> Box:
    fp = read_board(text).footprint(ref)
    found = next(p for p in fp.pads if p.number == number)
    return Box.around(found.outline.points)


def _gap(a: Box, b: Box) -> float:
    dx = max(a.x0 - b.x1, 0.0, b.x0 - a.x1)
    dy = max(a.y0 - b.y1, 0.0, b.y0 - a.y1)
    return math.hypot(dx, dy)


def _close(a: Box, b: Box) -> bool:
    return all(
        math.isclose(p, q, abs_tol=1e-6)
        for p, q in zip((a.x0, a.y0, a.x1, a.y1), (b.x0, b.y0, b.x1, b.y1), strict=True)
    )


OFFSET_PART = (
    '\t(footprint "Lib:X" (layer "F.Cu") (at 5 5) (property "Reference" "R1" (at 0 -2.5) (layer "F.Fab"))'
    ' (fp_rect (start 0 -1) (end 4 1) (layer "F.CrtYd")) (pad "1" smd rect (at 1 0) (size 1 1) (layers "F.Cu")'
    ' (net "A")))'
)


# --- place ---------------------------------------------------------------------------------


def test_place_puts_the_courtyard_centre_at_the_target_whatever_the_origin() -> None:
    placer = Placer(board(OFFSET_PART))
    placer.place("R1", Point(20, 15), 90)
    box = _box(placer.text(), "R1")
    assert (box.centre.x, box.centre.y) == pytest.approx((20, 15))
    assert (box.width, box.height) == pytest.approx((2, 4))
    assert read_board(placer.text()).footprint("R1").angle == pytest.approx(90)


def test_place_depends_on_the_target_only_not_on_earlier_placements() -> None:
    once = Placer(board(OFFSET_PART))
    once.place("R1", Point(20, 15), 0)
    twice = Placer(board(OFFSET_PART))
    twice.place("R1", Point(30, 30), 270)
    twice.place("R1", Point(20, 15), 0)
    assert _close(_box(once.text(), "R1"), _box(twice.text(), "R1"))
    assert _pad_centre(once.text(), "R1", "1") == pytest.approx(_pad_centre(twice.text(), "R1", "1"))


def test_place_keeps_the_angle_when_none_is_given() -> None:
    text = board(OFFSET_PART.replace("(at 5 5)", "(at 5 5 90)"))
    placer = Placer(text)
    placer.place("R1", Point(20, 15))
    assert read_board(placer.text()).footprint("R1").angle == pytest.approx(90)
    assert placer.rotation("R1") == pytest.approx(90)
    assert placer.centre("R1") == Point(20, 15)


def test_place_refuses_a_locked_part_and_leaves_the_text_alone() -> None:
    text = board(part("R1", 5, 5).replace('(layer "F.Cu") (at', '(layer "F.Cu") (locked yes) (at'))
    placer = Placer(text)
    with pytest.raises(PlacementError, match="locked"):
        placer.place("R1", Point(20, 15))
    assert placer.text() == text
    assert placer.unplaced(["R1"]) == ("R1",)


def test_place_refuses_a_part_the_board_lacks() -> None:
    with pytest.raises(PlacementError, match="R9"):
        Placer(board(part("R1", 5, 5))).place("R9", Point(1, 1))


def test_place_never_flips_a_bottom_part() -> None:
    bottom = part("R1", 5, 5).replace('(layer "F.Cu") (at', '(layer "B.Cu") (at').replace("F.CrtYd", "B.CrtYd")
    placer = Placer(board(bottom))
    placer.place("R1", Point(20, 15), 90)
    assert read_board(placer.text()).footprint("R1").side == read_board(board(bottom)).footprint("R1").side


def test_text_is_the_input_until_something_is_placed() -> None:
    text = board(part("R1", 5, 5))
    assert Placer(text).text() == text


# --- pack ----------------------------------------------------------------------------------


def test_pack_fills_rows_left_to_right_a_part_gap_apart() -> None:
    placer = Placer(board(part("R1", 40, 30), part("R2", 40, 30), part("R3", 40, 30)))
    placer.pack(Box(10, 10, 30, 30), ["R1", "R2", "R3"])
    centres = [placer.centre(ref) for ref in ("R1", "R2", "R3")]
    assert centres == [Point(12, 11), Point(17, 11), Point(22, 11)]


def test_pack_starts_a_new_row_when_the_row_is_full() -> None:
    placer = Placer(board(part("R1", 40, 30), part("R2", 40, 30), part("R3", 40, 30)))
    placer.pack(Box(10, 10, 20, 30), ["R1", "R2", "R3"])
    assert [placer.centre(ref) for ref in ("R1", "R2", "R3")] == [Point(12, 11), Point(17, 11), Point(12, 14)]


def test_pack_steps_around_a_part_already_in_the_region() -> None:
    placer = Placer(board(part("R9", 12, 11), part("R1", 40, 30)))
    placer.pack(Box(10, 10, 30, 30), ["R1"])
    assert placer.centre("R1") == Point(17, 11)


def test_pack_ignores_the_old_spots_of_parts_it_is_about_to_place() -> None:
    placer = Placer(board(part("R1", 17, 11), part("R2", 12, 11)))
    placer.pack(Box(10, 10, 30, 30), ["R1", "R2"])
    assert [placer.centre("R1"), placer.centre("R2")] == [Point(12, 11), Point(17, 11)]


def test_pack_names_every_part_that_did_not_fit_and_places_the_rest() -> None:
    placer = Placer(board(part("R1", 40, 30), part("R2", 40, 30), part("R3", 40, 30)))
    with pytest.raises(RegionFullError) as caught:
        placer.pack(Box(10, 10, 15, 13), ["R1", "R2", "R3"])
    assert caught.value.refs == ("R2", "R3")
    assert "R2, R3" in str(caught.value)
    assert placer.unplaced(["R1", "R2", "R3"]) == ("R2", "R3")


def test_pack_keeps_the_edge_margin() -> None:
    placer = Placer(board(part("R1", 40, 30)))
    placer.pack(Box(0, 0, 20, 20), ["R1"])
    box = _box(placer.text(), "R1")
    assert (box.x0, box.y0) == pytest.approx((1.5, 1.5))


def test_pack_keeps_clear_of_a_mounting_hole_centre() -> None:
    hole = (
        '\t(footprint "MountingHole:MountingHole_3.2mm_M3" (layer "F.Cu") (at 10 10)'
        ' (property "Reference" "H1" (at 0 -3) (layer "F.Fab"))'
        ' (pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu")))'
    )
    placer = Placer(board(hole, part("R1", 40, 30)))
    placer.pack(Box(5, 5, 30, 30), ["R1"])
    box = _box(placer.text(), "R1")
    assert _gap(box, Box(10, 10, 10, 10)) >= 4.5 - 1e-9


def test_pack_turns_a_part_a_quarter_only_when_it_fits_no_other_way() -> None:
    placer = Placer(board(part("R1", 40, 30), part("R2", 40, 30)))
    placer.pack(Box(10, 10, 13, 30), ["R1"])
    placer.pack(Box(20, 10, 30, 30), ["R2"])
    assert placer.rotation("R1") == pytest.approx(90)
    assert placer.rotation("R2") == pytest.approx(0)


# --- fill ----------------------------------------------------------------------------------


def test_fill_puts_a_part_nearest_the_placed_parts_on_its_signal_nets() -> None:
    near = part("U1", 30, 20, pad("1", 0, 0, "SIG"))
    mover = part("R1", 5, 5, pad("1", -1, 0, "SIG"), pad("2", 1, 0, "+5V"))
    other = part("R2", 10, 30, pad("1", 0, 0, "+5V"))
    placer = Placer(board(near, mover, other))
    placer.apply(PlacementSpec(regions=(Region(Box(2, 2, 48, 38), ("R1",), Fill.NETS),), quiet_nets=frozenset({"+5V"})))
    assert _gap(_box(placer.text(), "R1"), _box(placer.text(), "U1")) == pytest.approx(1.0)


def test_fill_spills_to_its_overflow_area_and_says_so() -> None:
    placer = Placer(board(part("R1", 40, 30), part("R2", 40, 30)))
    placer.fill(Box(10, 10, 15, 13), ["R1", "R2"], overflow=Box(2, 2, 48, 38))
    assert placer.unplaced(["R1", "R2"]) == ()
    assert any("R2" in note and "outside" in note for note in placer.notes)


def test_fill_without_overflow_raises_for_the_part_that_did_not_fit() -> None:
    placer = Placer(board(part("R1", 40, 30), part("R2", 40, 30)))
    with pytest.raises(RegionFullError) as caught:
        placer.fill(Box(10, 10, 15, 13), ["R1", "R2"])
    assert len(caught.value.refs) == 1


# --- mate ----------------------------------------------------------------------------------


def test_mate_puts_the_pad_at_the_offset_from_the_anchor_pad() -> None:
    placer = Placer(board(ic("U1", 20, 20), part("NT1", 5, 5, pad("1", -1, 0, "GND"), pad("2", 1, 0, "GNDA"))))
    placer.mate("NT1", "1", "U1.4", (0, 2), rotation=90)
    assert _pad_centre(placer.text(), "NT1", "1") == pytest.approx(Point(21.5, 22))
    assert placer.rotation("NT1") == pytest.approx(90)


def test_mate_refuses_an_anchor_not_written_ref_dot_pad() -> None:
    placer = Placer(board(ic("U1", 20, 20), part("NT1", 5, 5, pad("1", 0, 0, "GND"))))
    with pytest.raises(PlacementError, match=r"REF\.PAD"):
        placer.mate("NT1", "1", "U1")


# --- decouple ------------------------------------------------------------------------------


def _decoupled(*items: str, pin: str = "U1.8", gap: float = 2.0) -> str:
    placer = Placer(board(ic("U1", 25, 20), cap("C1", 40, 32, "100n"), *items))
    placer.decouple("C1", pin, gap)
    return placer.text()


def test_decouple_faces_the_supply_pad_to_the_pin_at_the_gap() -> None:
    text = _decoupled()
    supply, ground, pin = _pad_box(text, "C1", "1"), _pad_box(text, "C1", "2"), _pad_box(text, "U1", "8")
    assert _gap(supply, pin) == pytest.approx(2.0)
    assert _gap(ground, pin) > _gap(supply, pin)


def test_decouple_goes_out_from_the_ic_through_the_pin() -> None:
    text = _decoupled()
    assert _pad_centre(text, "C1", "1").x < _pad_centre(text, "U1", "8").x


def test_decouple_takes_a_side_beside_the_pin_when_the_outward_spot_is_taken() -> None:
    text = _decoupled(part("R9", 18, 20))
    supply, pin = _pad_box(text, "C1", "1"), _pad_box(text, "U1", "8")
    assert _gap(supply, pin) == pytest.approx(2.0)
    assert not math.isclose(_pad_centre(text, "C1", "1").y, _pad_centre(text, "U1", "8").y)


def test_decouple_widens_the_gap_before_giving_up_the_facing() -> None:
    # A thin wall between the pin and the 2 mm spot, tall enough to block both spots beside the pin.
    wall = (
        '\t(footprint "Lib:X" (layer "F.Cu") (at 22.2 20) (property "Reference" "R9" (at 0 -7) (layer "F.Fab"))'
        ' (fp_rect (start -0.3 -6) (end 0.3 6) (layer "F.CrtYd")))'
    )
    text = _decoupled(wall)
    assert _gap(_pad_box(text, "C1", "1"), _pad_box(text, "U1", "8")) == pytest.approx(2.5)
    assert _pad_centre(text, "C1", "1").x < _pad_centre(text, "U1", "8").x


def test_decouple_refuses_a_cap_with_no_pad_on_the_pins_net() -> None:
    placer = Placer(board(ic("U1", 25, 20), cap("C1", 40, 32, "100n", supply="+3V3")))
    with pytest.raises(PlacementError, match=r"C1 has no pad on U1\.8's net \+5V"):
        placer.decouple("C1", "U1.8")


def test_decouple_falls_back_to_the_nearest_free_spot_with_a_note() -> None:
    placer = Placer(board(ic("U1", 25, 20), cap("C1", 40, 32, "100n")))
    placer.decouple("C1", "U1.8", region=Box(30, 25, 48, 38))
    box = _box(placer.text(), "C1")
    assert Box(30, 25, 48, 38).contains(box.centre)
    assert any("C1" in note and "U1.8" in note for note in placer.notes)


# --- apply ---------------------------------------------------------------------------------


def test_apply_places_fixed_regions_mates_and_decoupling_in_order() -> None:
    nt = part("NT1", 45, 35, pad("1", -1, 0, "GND"), pad("2", 1, 0, "GNDA"))
    placer = Placer(board(ic("U1", 5, 5), cap("C1", 40, 32, "100n"), part("R1", 40, 30), nt))
    spec = PlacementSpec(
        fixed={"U1": Spot(25, 20, 0)},
        regions=(Region(Box(2, 2, 20, 12), ("R1",)),),
        mates=(Mate("NT1", "1", "U1.4", (0, 3)),),
        decouple=(Decouple("C1", "U1.8"),),
    )
    placer.apply(spec)
    assert placer.unplaced(spec.refs()) == ()
    assert placer.centre("U1") == Point(25, 20)
    assert _pad_centre(placer.text(), "NT1", "1") == pytest.approx(Point(26.5, 23))
    assert _gap(_pad_box(placer.text(), "C1", "1"), _pad_box(placer.text(), "U1", "8")) == pytest.approx(2.0)


def test_apply_decouples_an_ic_right_after_a_nets_region_places_it() -> None:
    crowd = tuple(part(f"R{i}", 45, 35, pad("1", 0, 0, "SIG")) for i in range(1, 9))
    placer = Placer(board(ic("U1", 5, 5), cap("C1", 40, 32, "100n"), *crowd))
    refs = ("U1", *(f"R{i}" for i in range(1, 9)))
    spec = PlacementSpec(
        regions=(Region(Box(10, 10, 40, 30), refs, Fill.NETS),),
        decouple=(Decouple("C1", "U1.8"),),
        quiet_nets=frozenset({"+5V", "GND"}),
    )
    placer.apply(spec)
    assert _gap(_pad_box(placer.text(), "C1", "1"), _pad_box(placer.text(), "U1", "8")) == pytest.approx(2.0)


def test_apply_refuses_a_spec_naming_parts_the_board_lacks_before_moving_anything() -> None:
    text = board(part("R1", 5, 5))
    placer = Placer(text)
    with pytest.raises(PlacementError, match="R7, R8"):
        placer.apply(
            PlacementSpec(fixed={"R1": Spot(9, 9), "R8": Spot(1, 1)}, regions=(Region(Box(0, 0, 9, 9), ("R7",)),))
        )
    assert placer.text() == text


def test_near_puts_a_part_nearest_its_pin() -> None:
    placer = Placer(board(ic("U1", 25, 20), cap("C9", 5, 5, "47u")))
    spec = PlacementSpec(regions=(Region(Box(2, 2, 48, 38), ("C9",), Fill.NETS),), near={"C9": "U1.8"})
    placer.apply(spec)
    assert _gap(_box(placer.text(), "C9"), _box(placer.text(), "U1")) == pytest.approx(1.0)
    assert placer.centre("C9").x < 25


def test_a_part_may_sit_exactly_a_part_gap_left_of_another() -> None:
    placer = Placer(board(part("R9", 17, 11), part("R1", 40, 30)))
    placer.pack(Box(10, 10, 30, 30), ["R1"])
    assert placer.centre("R1") == Point(12, 11)


def test_fill_tries_again_biggest_first_when_small_parts_split_the_room() -> None:
    anchor = part("U1", 5, 11.5, pad("1", 0, 0, "SIG"))
    small = part("R1", 40, 30)
    long_part = (
        '\t(footprint "Lib:X" (layer "F.Cu") (at 40 20) (property "Reference" "R2" (at 0 -2.5) (layer "F.Fab"))'
        ' (fp_rect (start -4.5 -1) (end 4.5 1) (layer "F.CrtYd")) (pad "1" smd rect (at 0 0) (size 1 1)'
        ' (layers "F.Cu") (net "SIG")))'
    )
    placer = Placer(board(anchor, small, long_part))
    placer.fill(Box(10, 10, 25, 13), ["R1", "R2"])
    assert placer.unplaced(["R1", "R2"]) == ()
    assert any("biggest first" in note for note in placer.notes)


def test_the_power_entry_chain_keeps_its_order_from_the_connector() -> None:
    connector = part("J1", 5, 20, pad("1", 0, 0, "A"))
    near_connector = part("U9", 5, 30, pad("1", 0, 0, "C"))
    fuse = part("F1", 40, 35, pad("1", -1, 0, "A"), pad("2", 1, 0, "B"))
    diode = part("D1", 40, 35, pad("1", -1, 0, "B"), pad("2", 1, 0, "C"))
    placer = Placer(board(connector, near_connector, fuse, diode))
    region = Region(Box(2, 2, 48, 38), ("D1",), Fill.NETS)
    placer.apply(PlacementSpec(fixed={"F1": Spot(35, 20)}, regions=(region,), chain=("J1", "F1", "D1")))
    j1, f1, d1 = (placer.centre(ref) for ref in ("J1", "F1", "D1"))
    assert math.hypot(d1.x - j1.x, d1.y - j1.y) >= math.hypot(f1.x - j1.x, f1.y - j1.y)


def test_a_part_kept_away_from_a_hot_part_keeps_its_distance_where_room_allows() -> None:
    hot = part("U1", 25, 20, pad("1", 0, 0, "SIG"))
    cool = part("C5", 5, 5, pad("1", 0, 0, "SIG"))
    placer = Placer(board(hot, cool))
    region = Region(Box(2, 2, 48, 38), ("C5",), Fill.NETS)
    placer.apply(PlacementSpec(regions=(region,), away=(Away("C5", "U1", 10.0),)))
    assert _gap(_box(placer.text(), "C5"), _box(placer.text(), "U1")) >= 10.0


def _chain_parts(start: tuple[float, float]) -> tuple[str, ...]:
    """A power entry chain J1 > F1 > D1 > C1 > U1 on nets A, B, C; every part but J1 starts at ``start``."""
    x, y = start
    return (
        part("F1", x, y, pad("1", -1, 0, "A"), pad("2", 1, 0, "B")),
        part("D1", x, y, pad("1", -1, 0, "B"), pad("2", 1, 0, "C")),
        cap("C1", x, y, "47u", supply="C"),
        part("U1", x, y, pad("1", -1, 0, "C"), pad("2", 1, 0, "+5V")),
    )


CHAIN = ("J1", "F1", "D1", "C1", "U1")


def _chain_gaps(text: str) -> list[float]:
    return [_gap(_box(text, a), _box(text, b)) for a, b in pairwise(CHAIN)]


def test_a_chain_on_an_open_board_lands_as_a_compact_path() -> None:
    placer = Placer(board(part("J1", 5, 20, pad("1", 0, 0, "A")), *_chain_parts((45, 35))))
    region = Region(Box(2, 2, 48, 38), CHAIN[1:], Fill.NETS)
    placer.apply(PlacementSpec(regions=(region,), chain=CHAIN, quiet_nets=frozenset({"GND", "+5V"})))
    assert _chain_gaps(placer.text()) == pytest.approx([1.0] * 4)
    j1 = placer.centre("J1")
    reach = [math.hypot(placer.centre(r).x - j1.x, placer.centre(r).y - j1.y) for r in CHAIN[1:]]
    assert reach == sorted(reach)


def test_a_bulk_cap_in_the_chain_sits_on_the_path_not_by_its_regulators_old_spot() -> None:
    # The regulator starts in the far corner, and the bulk cap is asked to sit near the regulator's pin:
    # the chain path decides, so the cap follows the diode and the regulator follows the cap.
    parts = _chain_parts((25, 20))
    parts = (*parts[:3], parts[3].replace("(at 25 20)", "(at 45 4)"))
    placer = Placer(board(part("J1", 5, 35, pad("1", 0, 0, "A")), *parts))
    region = Region(Box(2, 2, 48, 38), CHAIN[1:], Fill.NETS)
    spec = PlacementSpec(regions=(region,), chain=CHAIN, near={"C1": "U1.1"}, quiet_nets=frozenset({"GND", "+5V"}))
    placer.apply(spec)
    assert _chain_gaps(placer.text()) == pytest.approx([1.0] * 4)


def _big(ref: str, x: float, y: float, *, w: float, h: float, net: str) -> str:
    """A part with a ``2 * w`` by ``2 * h`` courtyard and one pad on ``net``."""
    return (
        f'\t(footprint "Lib:B" (layer "F.Cu") (at {x} {y}) (property "Reference" "{ref}" (at 0 -2.5) (layer "F.Fab"))'
        f' (attr smd) (fp_rect (start -{w} -{h}) (end {w} {h}) (layer "F.CrtYd")) {pad("1", 0, 0, net)})'
    )


@pytest.mark.parametrize("region", [Box(2, 2, 22, 14), Box(2, 2, 24, 16)])
def test_a_refill_biggest_first_seats_the_decoupling_cap_again(region: Box) -> None:
    # The small parts split the room so X1 does not fit; the refill places X1 first, over the spot the
    # cap had: the cap must follow its IC again, not stay behind under X1.
    parts = (
        ic("U1", 40, 30),
        cap("C1", 40, 34, "100n"),
        part("R1", 44, 30, pad("1", 0, 0, "SIG")),
        part("R2", 44, 34, pad("1", 0, 0, "SIG")),
        _big("X1", 30, 30, w=region.width / 2 - 3, h=region.height / 2 - 2.5, net="SIG"),
    )
    placer = Placer(board(*parts))
    filled = Region(region, ("U1", "R1", "R2", "X1"), Fill.NETS)
    placer.apply(
        PlacementSpec(regions=(filled,), decouple=(Decouple("C1", "U1.8"),), quiet_nets=frozenset({"GND", "+5V"}))
    )
    assert any("biggest first" in note for note in placer.notes)
    fps = read_board(placer.text()).footprints
    assert not [
        (a.reference, b.reference)
        for a, b in combinations(fps, 2)
        if any(polygons_overlap(x, y) for x in a.courtyards for y in b.courtyards)
    ]
