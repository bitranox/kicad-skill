"""Reference designators put beside their parts: free spots, the fab minimum, the finding (rule 30)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from role_fixtures import board, pad, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import polygon_inside, polygons_overlap
from kicad_skill.domain.pcb.silk import SilkLimits, place_references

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
    limits = SilkLimits(offsets=(0.15,))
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
    placed = place_references(board(bare, *ring(1.1)), limits=SilkLimits(offsets=(0.15,)))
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
