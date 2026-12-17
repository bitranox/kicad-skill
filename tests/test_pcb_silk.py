"""Reference designators put beside their parts: free spots, the fab minimum, the finding (rule 30)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from role_fixtures import board, pad, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import polygon_inside, polygons_overlap
from kicad_skill.domain.pcb.silk import RELAXED_LIMITS, SilkLimits, place_references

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


def test_a_reference_keeps_clear_of_a_via_outside_every_courtyard() -> None:
    alone = reference_of(place_references(board(silk_part("R1", 25, 20))).text, "R1")
    spot = alone.outline.box.centre
    placed = place_references(board(silk_part("R1", 25, 20), via(spot.x, spot.y, "A")))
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
