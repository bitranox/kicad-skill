"""Reference designators put beside their parts: free spots, the fab minimum, the finding (rule 30)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.polygon import polygon_inside, polygons_overlap
from kicad_skill.domain.pcb.silk import RELAXED_LIMITS, SilkLimits, place_references
from kicad_skill.domain.pcb.texts import INK_SLACK

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.texts import TextView


def silk_part(ref: str, x: float, y: float, *pads: str, size: float = 1.0, w: float = 2.0, h: float = 2.0) -> str:
    """A part whose reference shows on F.SilkS, centred on it, over a courtyard ``2 * w`` by ``2 * h``."""
    return (
        f'\t(footprint "Lib:X" (layer "F.Cu") (at {x} {y})'
        f' (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS")'
        f" (effects (font (size {size} {size}) (thickness 0.15))))"
        f' (attr smd) (fp_rect (start -{w} -{h}) (end {w} {h}) (layer "F.CrtYd")) {" ".join(pads)})'
    )


def wall(ref: str, x0: float, y0: float, x1: float, y1: float) -> str:
    """A part that is only a courtyard from (x0, y0) to (x1, y1), its reference hidden on F.Fab."""
    cx, cy, w, h = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    return (
        f'\t(footprint "Lib:W" (layer "F.Cu") (at {cx} {cy}) (property "Reference" "{ref}" (at 0 0) (layer "F.Fab"))'
        f' (attr smd) (fp_rect (start -{w} -{h}) (end {w} {h}) (layer "F.CrtYd")))'
    )


def open_via(x: float, y: float) -> str:
    """A through via the solder mask leaves open on both sides."""
    return via(x, y, "A").replace("(net", "(tenting (front no) (back no)) (net")


def ring(gap: float) -> tuple[str, ...]:
    """Four walls round the courtyard 23..27 x 18..22, ``gap`` clear of it on every side."""
    return (
        wall("W1", 10, 2, 40, 18 - gap),
        wall("W2", 10, 22 + gap, 40, 38),
        wall("W3", 10, 18 - gap, 23 - gap, 22 + gap),
        wall("W4", 27 + gap, 18 - gap, 40, 22 + gap),
    )


def reference_of(text: str, ref: str) -> TextView:
    found = next(fp.reference_text for fp in read_board(text).footprints if fp.reference == ref)
    assert found is not None
    return found


def test_a_reference_on_its_part_moves_beside_it_clear_of_courtyards_and_copper() -> None:
    parts = (silk_part("R1", 25, 20, pad("1", -1, 0, "A"), pad("2", 1, 0, "B")), silk_part("R2", 25, 15))
    placed = place_references(board(*parts))
    assert placed.moved == ("R1", "R2")
    assert placed.findings == ()
    geometry = read_board(placed.text)
    assert geometry.outline is not None
    pads = [p for fp in geometry.footprints for p in fp.pads]
    shown = [reference_of(placed.text, ref) for ref in ("R1", "R2")]
    for text in shown:
        assert text.angle in {0.0, 90.0}
        assert polygon_inside(text.outline, geometry.outline)
        assert not any(polygons_overlap(text.outline, c) for fp in geometry.footprints for c in fp.courtyards)
        assert not any(polygons_overlap(text.outline, p.outline) for p in pads)
    assert not polygons_overlap(shown[0].outline, shown[1].outline)


def test_a_reference_takes_the_spot_above_its_part_first_and_keeps_its_size() -> None:
    placed = place_references(board(silk_part("R1", 25, 20)))
    text = reference_of(placed.text, "R1")
    assert text.outline.box.y1 <= 18.0
    assert abs(text.outline.box.centre.x - 25) < 0.01
    assert text.size == (1.0, 1.0)
    assert placed.shrunk == ()


def test_a_crowded_part_shrinks_its_reference_to_the_fab_minimum_and_no_further() -> None:
    # A 1.6 mm text's ink (1.75 mm) plus the 0.15 mm offset does not fit a 1.45 mm gap; 1.1 mm (1.25 mm) does.
    limits = SilkLimits(offsets=(0.15,), own_margin=0.0)  # the walls test the size, not whose label it is
    placed = place_references(board(silk_part("R1", 25, 20, size=1.6), *ring(1.45)), limits=limits)
    assert placed.shrunk == ("R1",)
    assert placed.findings == ()
    assert limits.min_height <= reference_of(placed.text, "R1").size[0] < 1.6
    # At 1.1 mm the gap is too small even for the 1.0 mm minimum (1.15 mm ink plus 0.15 mm).
    squeezed = place_references(board(silk_part("R1", 25, 20, size=1.6), *ring(1.1)), limits=limits)
    assert [f.items for f in squeezed.findings] == [("R1",)]
    assert squeezed.shrunk == ()


def test_a_reference_with_no_free_spot_stays_and_is_named() -> None:
    filling = board(silk_part("R1", 25, 20, w=24.8, h=19.8))
    placed = place_references(filling)
    (finding,) = placed.findings
    assert finding.rule == "reference-no-spot"
    assert finding.items == ("R1",)
    assert placed.moved == ()
    assert placed.text == filling


def test_a_text_without_a_written_font_size_is_never_shrunk() -> None:
    bare = (
        '\t(footprint "Lib:X" (layer "F.Cu") (at 25 20) (property "Reference" "R1" (at 0 0 0) (layer "F.SilkS"))'
        ' (attr smd) (fp_rect (start -2 -2) (end 2 2) (layer "F.CrtYd")))'
    )
    placed = place_references(board(bare, *ring(1.1)), limits=SilkLimits(offsets=(0.15,), own_margin=0.0))
    assert placed.shrunk == ()
    assert [f.items for f in placed.findings] == [("R1",)]


def test_a_reference_keeps_clear_of_another_parts_silk_drawing() -> None:
    # The neighbour's silk line runs right above R1's courtyard, where the first candidate would go.
    line = '(fp_line (start -3 0) (end 3 0) (stroke (width 0.12)) (layer "F.SilkS"))'
    neighbour = (
        f'\t(footprint "Lib:L" (layer "F.Cu") (at 25 17.4) (property "Reference" "L1" (at 0 0) (layer "F.Fab"))'
        f' (attr smd) {line} (fp_rect (start -1 8) (end 1 9) (layer "F.CrtYd")))'
    )
    placed = place_references(board(silk_part("R1", 25, 20), neighbour))
    text = reference_of(placed.text, "R1")
    assert not (text.outline.box.y0 < 17.6 and text.outline.box.y1 > 17.2)
    alone = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1")
    assert alone.outline.box.y0 < 17.6 and alone.outline.box.y1 > 17.2


def test_the_new_position_is_written_relative_to_a_turned_part() -> None:
    turned = silk_part("R1", 25, 20).replace("(at 25 20)", "(at 25 20 90)")
    placed = place_references(board(turned))
    text = reference_of(placed.text, "R1")
    assert text.angle in {0.0, 90.0}
    assert text.outline.box.y1 <= 18.0
    assert abs(text.outline.box.centre.x - 25) < 0.01


def test_a_reference_keeps_clear_of_an_open_via_outside_every_courtyard() -> None:
    alone = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1")
    spot = alone.outline.box.centre
    placed = place_references(board(silk_part("R1", 25, 20), open_via(spot.x, spot.y)))
    text = reference_of(placed.text, "R1")
    reach = 0.3 + SilkLimits().clearance
    box = text.outline.box
    assert box.x1 <= spot.x - reach or box.x0 >= spot.x + reach or box.y1 <= spot.y - reach or box.y0 >= spot.y + reach


def test_a_reference_near_the_board_edge_keeps_the_edge_clearance() -> None:
    # Above the part the text would lie on the board but 0.2 mm from its edge, under the 0.3 mm
    # clearance: it goes below the part instead.
    placed = place_references(board(silk_part("R1", 25, 3.6)))
    text = reference_of(placed.text, "R1")
    assert text.outline.box.y0 >= 5.6
    assert placed.findings == ()


def test_a_label_stays_within_its_pads_span_under_a_wide_overhanging_courtyard() -> None:
    # A pot hanging over the top edge: courtyard 5..35 mm wide, pads only at x 10, 15, 20. A wall
    # blocks the middle below it; the label slides along beside the pads, never to the courtyard's far end.
    pads = (pad("1", -10, 0, "A"), pad("2", -5, 0, "B"), pad("3", 0, 0, "C"))
    pot = silk_part("RV1", 20, 2, *pads, w=15, h=5).replace("(start -15 -5)", "(start -15 -10)")
    placed = place_references(board(pot, wall("W1", 17, 7.5, 23, 10)))
    text = reference_of(placed.text, "RV1")
    assert placed.findings == ()
    assert 9.5 <= text.outline.box.centre.x <= 20.5


def test_two_labels_on_one_line_keep_a_text_height_apart() -> None:
    # Centred above their parts the two 1.53 mm wide labels would stand 0.5 mm apart: clear of each other
    # as silk, but read as one word "R1R2".
    parts = (
        silk_part("R1", 20, 20, pad("1", 0, 0, "A"), w=0.5),
        silk_part("R2", 22.03, 20, pad("1", 0, 0, "B"), w=0.5),
    )
    placed = place_references(board(*parts))
    first, second = reference_of(placed.text, "R1"), reference_of(placed.text, "R2")
    a, b = first.outline.box, second.outline.box
    same_line = a.y0 < b.y1 and b.y0 < a.y1
    assert not same_line or max(b.x0 - a.x1, a.x0 - b.x1) >= 1.0 - 1e-6


def test_a_connector_label_goes_on_the_board_side_of_it() -> None:
    terminal = silk_part("J1", 4, 20, pad("1", 0, -2, "A"), pad("2", 0, 2, "B"), w=2, h=4)
    text = reference_of(place_references(board(terminal)).text, "J1")
    assert text.outline.box.x0 >= 6.0


def test_a_label_wedged_between_two_parts_is_not_taken() -> None:
    terminal = silk_part("J1", 25, 37.5, pad("1", -2, 0, "A"), pad("2", 2, 0, "B"), w=4, h=2)
    neighbour = silk_part("R1", 25, 32.9, pad("1", 0, 0, "C"), w=2, h=1)
    placed = place_references(board(terminal, neighbour))
    text = reference_of(placed.text, "J1")
    centre = text.outline.box.centre
    to_j1 = max(35.5 - centre.y, centre.y - 39.5, 21 - centre.x, centre.x - 29, 0.0)
    to_r1 = max(31.9 - centre.y, centre.y - 33.9, 23 - centre.x, centre.x - 27, 0.0)
    assert to_r1 >= to_j1 + 0.5 - 1e-6


def test_a_label_never_travels_past_the_bound_to_find_room() -> None:
    # A 1.5 mm wide silk band rings the part (another footprint's drawing, its courtyard far off in a
    # corner): free room starts 1.65 mm out, past the 1 mm bound, so there is no spot.
    lines = " ".join(
        f'(fp_line (start {x0} {y0}) (end {x1} {y1}) (stroke (width 1.5)) (layer "F.SilkS"))'
        for x0, y0, x1, y1 in (
            (-3.5, -2.75, 3.5, -2.75),
            (-3.5, 2.75, 3.5, 2.75),
            (-2.75, -3.5, -2.75, 3.5),
            (2.75, -3.5, 2.75, 3.5),
        )
    )
    band = (
        '\t(footprint "Lib:L" (layer "F.Cu") (at 25 20) (property "Reference" "L1" (at 0 0) (layer "F.Fab"))'
        f' (attr smd) {lines} (fp_rect (start -23 -18) (end -22 -17) (layer "F.CrtYd")))'
    )
    placed = place_references(board(silk_part("R1", 25, 20), band))
    assert [f.items for f in placed.findings] == [("R1",)]
    assert placed.moved == ()


def test_a_label_placed_earlier_keeps_off_one_that_found_no_spot_and_stays() -> None:
    # R1 is walled in, so its label stays where it was (centred at y 4.4). C1 comes first in reference
    # order; right below it is the spot that label still holds.
    walls = (
        wall("W1", 21.5, 5.5, 28.5, 7),
        wall("W2", 21.5, 11, 28.5, 12.5),
        wall("W3", 21.5, 7, 23, 11),
        wall("W4", 27, 7, 28.5, 11),
    )
    stuck = silk_part("R1", 25, 9).replace(
        '(property "Reference" "R1" (at 0 0 0)', '(property "Reference" "R1" (at 0 -4.6 0)'
    )
    first = silk_part("C1", 25, 1.6, pad("1", 0, 0, "A"), w=2, h=0.8)
    placed = place_references(board(first, stuck, *walls))
    assert [f.items for f in placed.findings] == [("R1",)]
    c1, r1 = reference_of(placed.text, "C1").outline.box, reference_of(placed.text, "R1").outline.box
    assert c1.y1 <= r1.y0 - 1 / 3 + 1e-6 or c1.x1 <= r1.x0 - 1.0 + 1e-6 or c1.x0 >= r1.x1 + 1.0 - 1e-6


def _one_spot_for_r2() -> str:
    """R2 boxed in but for the gap R1's reference takes first; R1 is free on its other sides."""
    return board(
        silk_part("R1", 25, 14, w=1.2, h=1.0),
        silk_part("R2", 25, 18.5, w=1.2, h=1.0),
        wall("W1", 10, 19.7, 40, 30),
        wall("W2", 10, 16.6, 23.6, 19.7),
        wall("W3", 26.4, 16.6, 40, 19.7),
        wall("W4", 10, 2, 40, 12.8),
    )


def test_a_reference_with_one_spot_left_pushes_the_one_standing_there_to_another_spot() -> None:
    limits = SilkLimits(own_margin=0.0)
    placed = place_references(_one_spot_for_r2(), limits=limits)
    assert placed.findings == ()
    assert set(placed.moved) == {"R1", "R2"}
    first, second = (reference_of(placed.text, ref).outline for ref in ("R1", "R2"))
    assert not polygons_overlap(first, second)
    assert 15.0 < second.box.centre.y < 17.5  # the gap between the two parts, R2's only side


def _wedged() -> str:
    """R1 between two walls: above it a spot 0.2 mm nearer R1 than the wall, under the strict half millimetre."""
    return board(silk_part("R1", 25, 20), *ring(1.9))


def test_a_spot_only_just_nearer_its_own_part_is_taken_only_under_the_relaxed_limits() -> None:
    text = _wedged()
    assert [f.items for f in place_references(text).findings] == [("R1",)]
    placed = place_references(text, relaxed=RELAXED_LIMITS)
    assert placed.findings == ()
    centre = reference_of(placed.text, "R1").outline.box.centre
    own = read_board(text).footprint("R1").courtyard_box
    to_own = max(own.y0 - centre.y, centre.y - own.y1, own.x0 - centre.x, centre.x - own.x1)
    assert to_own < 1.9 - to_own  # the wall stands 1.9 mm off the courtyard


def test_the_relaxed_limits_never_move_a_reference_that_has_a_strict_spot() -> None:
    text = board(silk_part("R1", 25, 20), silk_part("R2", 25, 10))
    assert place_references(text, relaxed=RELAXED_LIMITS).text == place_references(text).text


def test_only_the_named_references_move_and_the_others_are_kept_clear_of() -> None:
    # R2 stands far off, its label right above R1, where R1's own would go first
    away = silk_part("R2", 10, 10).replace('"R2" (at 0 0 0)', '"R2" (at 15 7.2 0)')
    text = board(silk_part("R1", 25, 20), away)
    before = reference_of(text, "R2").outline.box
    placed = place_references(text, refs=("R1",))
    assert "R2" not in placed.moved
    assert reference_of(placed.text, "R2").outline.box == before
    assert not polygons_overlap(reference_of(placed.text, "R1").outline, reference_of(placed.text, "R2").outline)
    assert all(f.items != ("R2",) for f in placed.findings)


def _silk_line(y: float, *, x: float = 25) -> str:
    """Another part's silk line 6 mm long and 0.12 mm wide, its middle at (x, y), its courtyard far off."""
    return (
        f'\t(footprint "Lib:L" (layer "F.Cu") (at {x} {y}) (property "Reference" "L1" (at 0 0) (layer "F.Fab"))'
        ' (attr smd) (fp_line (start -3 0) (end 3 0) (stroke (width 0.12)) (layer "F.SilkS"))'
        f' (fp_rect (start -23 {36 - y}) (end -22 {37 - y}) (layer "F.CrtYd")))'
    )


def test_a_reference_with_a_descender_keeps_its_whole_ink_off_the_silk_below_it() -> None:
    # The only spots are above the part; the line runs 0.2 mm below the capitals of a label at the first one.
    capital = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1").outline.box
    line = capital.y1 + 0.2 + 0.06
    plain = reference_of(place_references(board(silk_part("R1", 25, 20), _silk_line(line))).text, "R1")
    assert plain.outline.box.y1 == pytest.approx(capital.y1), "a plain reference stands 0.2 mm above the line"
    deep = reference_of(place_references(board(silk_part("(R1)", 25, 20), _silk_line(line))).text, "(R1)")
    clearance = SilkLimits().clearance
    assert deep.ink.box.y1 <= line - 0.06 - clearance or deep.ink.box.y0 >= line + 0.06 + clearance


def test_a_reference_keeps_clear_of_the_whole_ink_of_another_parts_text() -> None:
    # A part's "(K)" stands above R1's first spot, its capitals 0.2 mm clear of the label, its brackets not.
    spot = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1").outline.box

    def marked(word: str) -> str:
        mark = (
            f'(fp_text user "{word}" (at 0 0 0) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))'
            f' (fp_rect (start -23 -8) (end -22 -7) (layer "F.CrtYd"))'
        )
        return (
            f'\t(footprint "Lib:M" (layer "F.Cu") (at 25 {spot.y0 - 0.2 - 0.5298}) (property "Reference" "D1" (at 0 0)'
            f' (layer "F.Fab")) (attr smd) {mark})'
        )

    beside_k = reference_of(place_references(board(silk_part("R1", 25, 20), marked("K"))).text, "R1")
    assert beside_k.outline.box.y0 == pytest.approx(spot.y0)
    beside_brackets = reference_of(place_references(board(silk_part("R1", 25, 20), marked("(K)"))).text, "R1")
    assert beside_brackets.outline.box.centre != spot.centre


def test_a_reference_keeps_clear_of_the_whole_ink_of_a_label_that_stays() -> None:
    # "(R2)" stays above R1's first spot, a third of a text height and a little more over it by its capitals.
    spot = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1").outline.box

    def staying(ref: str) -> str:
        y = spot.y0 - 0.45 - 0.5298
        return silk_part(ref, 10, 10).replace(f'"{ref}" (at 0 0 0)', f'"{ref}" (at 15 {y - 10} 0)')

    clear = place_references(board(silk_part("R1", 25, 20), staying("R2")), refs=("R1",))
    assert reference_of(clear.text, "R1").outline.box.y0 == pytest.approx(spot.y0)
    pushed = place_references(board(silk_part("R1", 25, 20), staying("(R2)")), refs=("R1",))
    assert reference_of(pushed.text, "R1").outline.box.centre != spot.centre


def test_whose_label_a_spot_reads_as_is_told_by_its_capitals() -> None:
    # The walls stand 2.3 mm off. Above the part the middle of the whole ink is nearer R1 (1.09 mm) than the wall, the
    # middle of the capitals, which the brackets lift off the part, is not (1.21 mm). Below, both are nearer R1.
    text = board(silk_part("(R1)", 25, 20), *ring(2.3))
    placed = place_references(text, limits=SilkLimits(own_margin=0.05, offsets=(0.25,)))
    assert placed.moved == ("(R1)",)
    assert [f for f in lint_board(read_board(placed.text)) if f.rule == "reference-nearer-other"] == []


def test_the_board_minimums_hold_under_the_relaxed_limits_too() -> None:
    # Only the relaxed limits give R1 a spot, and only for a text under 1.3 mm.
    text = board(silk_part("R1", 25, 20, size=1.6), *ring(1.7))
    placed = place_references(text, relaxed=RELAXED_LIMITS)
    assert placed.shrunk == ("R1",)
    small = reference_of(placed.text, "R1").size[0]
    kept = place_references(text, limits=SilkLimits(min_height=round(small + 0.1, 1)), relaxed=RELAXED_LIMITS)
    assert [f.items for f in kept.findings] == [("R1",)]
    assert f"{small + 0.1:g} mm high" in kept.findings[0].message


def test_the_thinnest_stroke_of_the_board_holds_under_the_relaxed_limits_too() -> None:
    thick = silk_part("R1", 25, 20, size=1.6).replace("(thickness 0.15)", "(thickness 0.24)")
    placed = place_references(board(thick, *ring(1.7)), limits=SilkLimits(min_pen=0.22), relaxed=RELAXED_LIMITS)
    assert placed.shrunk == ("R1",)
    assert reference_of(placed.text, "R1").pen >= 0.22


@pytest.mark.parametrize(("short", "stays"), [(0.0, False), (INK_SLACK, True)])
def test_a_label_stands_far_enough_from_silk_for_the_rounding_of_its_strokes(short: float, *, stays: bool) -> None:
    # KiCad reports half of the texts whose ink box stands at exactly the clearance, and none half a micrometre on.
    first = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1").outline.box
    line = first.y0 - SilkLimits().clearance - short - 0.06
    placed = reference_of(place_references(board(silk_part("R1", 25, 20), _silk_line(line))).text, "R1").outline.box
    assert (placed.centre == first.centre) is stays


@pytest.mark.parametrize("copper", ["via", "pad"])
def test_a_label_may_stand_at_exactly_the_clearance_from_copper(copper: str) -> None:
    # Parts and vias on one grid put many labels there, and KiCad reports silk only where it lies on copper.
    first = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1").outline.box
    far = '(fp_rect (start -23 -8) (end -22 -7) (layer "F.CrtYd"))'  # so that the label still reads as R1's
    at = (first.centre.x, first.y0 - SilkLimits().clearance - 0.3)  # either is 0.6 mm across
    padded = f'\t(footprint "Lib:P" (layer "F.Cu") (at {at[0]} {at[1]}) {pad("1", 0, 0, "A", w=0.6, h=0.6)}{far})'
    beside = open_via(*at) if copper == "via" else padded
    placed = reference_of(place_references(board(silk_part("R1", 25, 20), beside)).text, "R1").outline.box
    assert placed.centre == first.centre


@pytest.mark.parametrize(("short", "stays"), [(0.0, False), (INK_SLACK, True)])
def test_a_label_keeps_a_wide_silk_clearance_from_another_label_for_that_rounding_too(
    short: float, *, stays: bool
) -> None:
    # 0.4 mm is more than the third of a text height two lines of labels keep apart anyway.
    limits = SilkLimits(clearance=0.4, edge=0.4)
    first = reference_of(place_references(board(silk_part("R1", 25, 20)), limits=limits).text, "R1").outline.box
    bottom = first.y0 - 0.4 - short
    probe = reference_of(board(silk_part("R2", 25, 20)), "R2").outline.box  # its anchor stands at y = 20
    other = silk_part("R2", 10, 10).replace('"R2" (at 0 0 0)', f'"R2" (at 15 {bottom - (probe.y1 - 20) - 10} 0)')
    text = board(silk_part("R1", 25, 20), other)
    placed = reference_of(place_references(text, limits=limits, refs=("R1",)).text, "R1").outline.box
    assert (placed.centre == first.centre) is stays


# R1 at (25, 20) takes the spot above it first; its 1.15 mm high ink then has its middle at y = 17.175.
SPOT = (25.0, 17.175)
STROKE = "(stroke (width 0.12) (type solid))"
SILK = '(layer "F.SilkS")'
MASK = '(layer "F.Mask")'
EFFECTS = "(effects (font (size 1 1) (thickness 0.15)))"


def _first_spot() -> tuple[float, float]:
    box = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1").outline.box
    return (round(box.centre.x, 6), round(box.centre.y, 6))


def _spot_with(*items: str, setup: str = "") -> tuple[float, float]:
    """Where the middle of R1's label goes on a board that also holds ``items``."""
    text = board(silk_part("R1", 25, 20), *items).replace("(version 20260206)", f"(version 20260206) {setup}")
    placed = place_references(text)
    assert placed.findings == ()
    box = reference_of(placed.text, "R1").outline.box
    return (round(box.centre.x, 6), round(box.centre.y, 6))


def _corners(x0: float, y0: float, x1: float, y1: float) -> str:
    return f"(pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))"


#: An L whose lines all run at least 2 mm off the first spot, which its upright holds, and off the spot below.
L_SHAPE = "(pts (xy 5 5) (xy 30 5) (xy 30 19) (xy 22 19) (xy 22 8) (xy 5 8))"

#: One drawing of each kind the board itself can hold, on the spot R1's label takes first.
ON_THE_SPOT = {
    "text": f'(gr_text "GND" (at 25 17.2 0) {SILK} {EFFECTS})',
    "hidden text": f'(gr_text "GND" (at 25 17.2 0) {SILK} (effects (font (size 1 1) (thickness 0.15)) (hide yes)))',
    "second line of a text": f'(gr_text "A\\nGND" (at 25 15.85 0) {SILK} {EFFECTS})',
    "line": f"(gr_line (start 20 17.2) (end 30 17.2) {STROKE} {SILK})",
    "diagonal": f"(gr_line (start 5 1) (end 45 33.4) {STROKE} {SILK})",
    "rectangle": f"(gr_rect (start 10 17.2) (end 40 39) {STROKE} (fill no) {SILK})",
    "circle": f"(gr_circle (center 25 10) (end 25 17.2) {STROKE} (fill no) {SILK})",
    "arc": f"(gr_arc (start 18 10) (mid 25 17.2) (end 32 10) {STROKE} {SILK})",
    "polygon": f"(gr_poly {_corners(10, 17.2, 40, 39)} {STROKE} (fill no) {SILK})",
    "curve": f"(gr_curve (pts (xy 20 14) (xy 20 18.2) (xy 30 18.2) (xy 30 14)) {STROKE} {SILK})",
    "text box": f'(gr_text_box "A" (start 20 10) (end 30 19) (margins 1 1 1 1) {SILK} {EFFECTS} (border no) {STROKE})',
    "table": f'(table (column_count 1) {SILK} (cells (table_cell "A" (start 20 10) (end 30 19) {SILK} {EFFECTS})))',
    "dimension": f"(dimension (type orthogonal) {SILK} (pts (xy 15 10) (xy 35 10)) (height 7.2) (orientation 0)"
    " (style (thickness 0.1) (arrow_length 1.27) (extension_height 0.5) (extension_offset 0)))",
    "zone": f"(zone {SILK} (polygon {_corners(20, 10, 30, 19)}))",
    "filled L": f"(gr_poly {L_SHAPE} {STROKE} (fill yes) {SILK})",
    "L that names no fill": f"(gr_poly {L_SHAPE} {STROKE} {SILK})",
    "mask circle": f"(gr_circle (center 25 17.2) (end 25.6 17.2) (stroke (width 0) (type solid)) (fill yes) {MASK})",
    "mask line": f"(gr_line (start 20 17.2) (end 30 17.2) {STROKE} {MASK})",
    "filled mask L": f"(gr_poly {L_SHAPE} {STROKE} (fill yes) {MASK})",
    "mask zone": f"(zone {MASK} (polygon {_corners(20, 10, 30, 19)}))",
    "zone on both masks": f'(zone (layers "*.Mask") (polygon {_corners(20, 10, 30, 19)}))',
    "copper with its mask": f'(gr_rect (start 20 10) (end 30 19) {STROKE} (fill yes) (layers "F.Cu" "F.Mask"))',
    "track with its mask": '(segment (start 20 17.2) (end 30 17.2) (width 0.5) (layers "F.Cu" "F.Mask") (net "A"))',
}


@pytest.mark.parametrize("kind", ON_THE_SPOT)
def test_what_the_board_itself_draws_on_the_first_spot_moves_the_label_to_the_next(kind: str) -> None:
    assert _first_spot() == SPOT
    assert _spot_with(ON_THE_SPOT[kind]) != SPOT


@pytest.mark.parametrize("kind", ["text", "line", "text box", "zone", "filled L", "mask circle", "mask zone"])
def test_what_is_drawn_on_the_back_does_not_block_the_front(kind: str) -> None:
    assert _spot_with(ON_THE_SPOT[kind].replace('"F.', '"B.')) == SPOT


#: Drawings that leave the first spot free: they run round it, past it, or are not printed.
OFF_THE_SPOT = {
    "inside a large outline": f"(gr_rect (start 5 5) (end 45 35) {STROKE} (fill no) {SILK})",
    "inside a mask ring": f"(gr_circle (center 25 20) (end 40 20) {STROKE} (fill no) {MASK})",
    "beside a long diagonal": f"(gr_line (start 1 39) (end 49 1) {STROKE} {SILK})",
    "in the notch of an L": f"(gr_poly (pts (xy 5 5) (xy 40 5) (xy 40 8) (xy 8 8) (xy 8 35) (xy 5 35)) {STROKE}"
    f" (fill yes) {SILK})",
    "on copper": f'(gr_line (start 20 17.2) (end 30 17.2) {STROKE} (layer "F.Cu"))',
    "rule area": f"(zone {MASK} (keepout (tracks allowed)) (polygon {_corners(20, 10, 30, 19)}))",
    "picture": f'(image (at 25 17.2) {SILK} (data "AA=="))',
}


@pytest.mark.parametrize("kind", OFF_THE_SPOT)
def test_a_drawing_that_does_not_touch_the_first_spot_leaves_it_to_the_label(kind: str) -> None:
    assert _spot_with(OFF_THE_SPOT[kind]) == SPOT


@pytest.mark.parametrize(("short", "stays"), [(0.0, False), (INK_SLACK, True)])
def test_a_label_keeps_the_silk_clearance_and_its_rounding_from_a_line_of_the_board(
    short: float, *, stays: bool
) -> None:
    line = SPOT[1] - 1.15 / 2 - SilkLimits().clearance - short - 0.06
    assert (_spot_with(f"(gr_line (start 20 {line}) (end 30 {line}) {STROKE} {SILK})") == SPOT) is stays


def test_the_distance_to_a_slanted_line_is_measured_to_the_line() -> None:
    # The line passes the ink's upper right corner (25.8369, 16.6) at 0.2 mm, and at 0.1 mm.
    def slanted(gap: float) -> str:
        reach = (gap + 0.06) * 2**0.5
        x, y = 25.8369 + reach, 16.6
        return f"(gr_line (start {x - 10} {y - 10}) (end {x + 10} {y + 10}) {STROKE} {SILK})"

    assert _spot_with(slanted(0.2)) == SPOT
    assert _spot_with(slanted(0.1)) != SPOT


def _walled_but_above(*items: str, setup: str = "", back: bool = False) -> str:
    """R1 with room for its label only above it, where a via of ``items`` lies under every spot."""
    walls = (wall("W2", 10, 22.1, 40, 38), wall("W3", 10, 17.9, 22.9, 22.1), wall("W4", 27.1, 17.9, 40, 22.1))
    parts = (silk_part("R1", 25, 20), *walls)
    sided = (part.replace('"F.', '"B.') for part in parts) if back else parts
    return board(*sided, *items).replace("(version 20260206)", f"(version 20260206) (setup {setup})")


FRONT_ONLY = "(tenting (front yes) (back no))"
BOTH, NEITHER = "(tenting (front yes) (back yes))", "(tenting (front no) (back no))"
#: Board setup, the via's own tenting, and the sides KiCad 10.0.8 reports text over the via on.
VIA_TABLE = [
    ("", "", ""),
    (BOTH, "", ""),
    (NEITHER, "", "FB"),
    ("(tenting none)", "", "FB"),
    (FRONT_ONLY, "", "B"),
    ("(tenting front)", "", "B"),
    ("(tenting front back)", "", ""),
    ("(tenting (front no))", "", "FB"),
    (NEITHER, BOTH, ""),
    (BOTH, NEITHER, "FB"),
    (BOTH, "(tenting (front no))", "F"),
    (NEITHER, "(tenting (front yes))", "B"),
    (FRONT_ONLY, "(tenting none)", "B"),
    (BOTH, "(tenting (front none) (back no))", "B"),
    ("(pcbplotparams (viasonmask yes))", "", "FB"),
    ("(pcbplotparams (viasonmask no))", "", ""),
    (f"{BOTH} (pcbplotparams (viasonmask yes))", "", "FB"),
]


@pytest.mark.parametrize("side", ["F", "B"])
@pytest.mark.parametrize(("setup", "own", "reported"), VIA_TABLE)
def test_a_via_blocks_a_label_only_where_the_mask_leaves_it_open(
    setup: str, own: str, reported: str, side: str
) -> None:
    under = via(*SPOT, "A").replace("(net", f"{own} (net")
    placed = place_references(_walled_but_above(under, setup=setup, back=side == "B"))
    assert (placed.moved == ()) is (side in reported)


@pytest.mark.parametrize(("layers", "reported"), [('"F.Cu" "In1.Cu"', "F"), ('"In1.Cu" "B.Cu"', "B"), ('"*.Cu"', "FB")])
def test_a_via_blocks_only_on_the_outer_layers_it_reaches(layers: str, reported: str) -> None:
    under = open_via(*SPOT).replace('"F.Cu" "B.Cu"', layers)
    blocked = [s for s in "FB" if place_references(_walled_but_above(under, back=s == "B")).moved == ()]
    assert blocked == list(reported)


def test_a_spot_without_a_via_comes_before_one_over_a_tented_via_at_the_same_distance() -> None:
    x, y = _spot_with(via(*SPOT, "A"))
    assert (x, y) == (25.0, 22.825), "below the part, as near to it as the spot above"


def test_a_near_spot_over_a_tented_via_comes_before_a_farther_one_without() -> None:
    # The via covers the lower half of the two nearest offsets' spots above, and not the farthest one's.
    placed = place_references(_walled_but_above(via(25, 17.7, "A").replace("(size 0.6)", "(size 0.5)")))
    box = reference_of(placed.text, "R1").outline.box
    assert box.y1 == pytest.approx(17.75, abs=0.001)


def test_a_label_without_a_spot_that_lies_across_silk_is_named_apart_from_the_rest() -> None:
    def full(*items: str) -> str:
        return board(silk_part("R1", 25, 20, w=24.8, h=19.8), *items)

    assert place_references(full()).across == ()
    away = f"(gr_line (start 20 22) (end 30 22) {STROKE} {SILK})"
    assert place_references(full(away)).across == ()
    through = f"(gr_line (start 20 20) (end 30 20) {STROKE} {SILK})"
    crossed = place_references(full(through))
    assert ([f.items for f in crossed.findings], crossed.across) == ([("R1",)], ("R1",))
    assert place_references(full(through.replace("F.SilkS", "B.SilkS"))).across == ()
    assert place_references(full(through.replace("F.SilkS", "F.Mask"))).across == ()


def test_a_label_without_a_spot_across_another_label_is_named_too() -> None:
    # Neither has a spot; R2's label stands on R1's.
    over = silk_part("R2", 25, 20, w=24.8, h=19.8)
    placed = place_references(board(silk_part("R1", 25, 20, w=24.8, h=19.8), over))
    assert placed.across == ("R1", "R2")


def test_silk_that_cannot_be_read_is_named_once_for_each_kind() -> None:
    code = f'(barcode (at 10 30 0) {SILK} (size 6 6) (text "AB"))'
    placed = place_references(board(silk_part("R1", 25, 20), code, code, ON_THE_SPOT["line"]))
    assert placed.not_read == ("2 x barcode on F.SilkS",)
    assert place_references(board(silk_part("R1", 25, 20), code.replace("F.SilkS", "F.Fab"))).not_read == ()
