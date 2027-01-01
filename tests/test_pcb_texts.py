"""The boxes of a board text: the box one capital high the lint judges, and the ink with every rise and descent."""

from __future__ import annotations

import pytest
from role_fixtures import board, pad

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.texts import capital_box, ink_box

UNIT = 1 / 21  # KiCad's stroke font is drawn on a grid of 21 units per font height and width
FONT = (1.0, 1.0)
PEN = 0.15
A_UMLAUT, U_UMLAUT, MICRO, CJK = chr(0xC4), chr(0xFC), chr(0xB5), chr(0x4E2D)


def _reach(text: str) -> tuple[float, float]:
    """How far the ink reaches above and below the box one capital high, in grid units."""
    ink, capital = ink_box(text, FONT, PEN), capital_box(text, FONT, PEN)
    return round((capital.y0 - ink.y0) / UNIT, 3), round((ink.y1 - capital.y1) / UNIT, 3)


@pytest.mark.parametrize(
    ("text", "above", "below"),
    [
        ("(J2)", 3, 8),
        ("{X}", 3, 8),
        ("[X]", 2, 7),
        ("A|B", 2, 7),
        ("gjy", 0, 7),
        ("pq", 0, 7),
        ("0/3", 1, 5),
        ("A\\B", 2, 4),
        ("#1", 2, 4),
        ("$5", 3, 3),
        ("A,B", 0, 3),
        ("A;B", 0, 3),
        ("@", 0, 3),
        ("J_2", 0, 2),
        ("A^", 1, 0),
        ("+12-V.:*", 0, 0),
        ("abcdefhiklmnorstuvwxz", 0, 0),
        ("~{RST}", 6, 0),
        ("~{(A)}", 6, 8),
        ("H_{2}", 0, 3),
        ("H^{2}", 2, 0),
        (A_UMLAUT + "B", 7, 0),
        (U_UMLAUT, 0, 0),
        (MICRO + "F", 0, 7),
        (CJK, 8, 8),  # not measured: as far as any measured glyph reaches
        ("", 0, 0),
    ],
)
def test_a_glyph_past_the_capitals_grows_the_box_by_its_rise_and_descent(text: str, above: float, below: float) -> None:
    assert _reach(text) == (above, below)


@pytest.mark.parametrize("text", ["R1", "C10", "HHH", "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "0123456789", "Q4"])
@pytest.mark.parametrize("justify", [(), ("left", "top"), ("right", "bottom"), ("left", "mirror")])
def test_capitals_and_digits_keep_the_box_one_capital_high(text: str, justify: tuple[str, ...]) -> None:
    assert ink_box(text, (1.2, 0.9), 0.2, justify) == capital_box(text, (1.2, 0.9), 0.2, justify)


def test_the_rise_and_descent_scale_with_the_height_alone() -> None:
    ink, capital = ink_box("(J2)", (2.0, 1.0), 0.3), capital_box("(J2)", (2.0, 1.0), 0.3)
    assert capital.y0 - ink.y0 == pytest.approx(3 * UNIT * 2.0)
    assert ink.y1 - capital.y1 == pytest.approx(8 * UNIT * 2.0)


def test_the_side_overhang_scales_with_the_width_alone() -> None:
    ink, capital = ink_box("_", (1.0, 2.0), 0.3), capital_box("_", (1.0, 2.0), 0.3)
    assert capital.x0 - ink.x0 == pytest.approx(4 * UNIT * 2.0)
    assert ink.x1 - capital.x1 == pytest.approx(4 * UNIT * 2.0)


@pytest.mark.parametrize(
    ("text", "before", "after"),
    [
        ("_A", 4, 0),
        ("A_", 0, 4),
        ("jA", 3, 0),
        (")A(", 1, 1),
        ("(A)", 0, 0),
        ("/A", 2, 0),
        ("A\\", 0, 6),
        ("~{RST}", 2, 2),
    ],
)
def test_a_glyph_that_starts_or_ends_past_the_usual_bearing_widens_the_box(
    text: str, before: float, after: float
) -> None:
    ink, capital = ink_box(text, FONT, PEN), capital_box(text, FONT, PEN)
    assert (capital.x0 - ink.x0) / UNIT == pytest.approx(before, abs=1e-6)
    assert (ink.x1 - capital.x1) / UNIT == pytest.approx(after, abs=1e-6)
    mirrored, plain = ink_box(text, FONT, PEN, ["mirror"]), capital_box(text, FONT, PEN, ["mirror"])
    assert (plain.x0 - mirrored.x0) / UNIT == pytest.approx(after, abs=1e-6)
    assert (mirrored.x1 - plain.x1) / UNIT == pytest.approx(before, abs=1e-6)


def _lettered(ref: str, at: str) -> str:
    """A part whose shown reference stands ``at`` a spot over its small pad 0.75 mm below the origin."""
    return (
        f'\t(footprint "Lib:X" (layer "F.Cu") (at 25 20) (property "Reference" "{ref}" (at {at}) (layer "F.SilkS")'
        f" (effects (font (size 1 1) (thickness 0.15)))) (attr smd) {pad('1', 0, 0.75, 'A', w=0.3, h=0.3)})"
    )


def test_a_footprint_text_holds_its_ink_beside_the_box_one_capital_high() -> None:
    (fp,) = read_board(board(_lettered("(J2)", "0 0 90"))).footprints
    text = fp.reference_text
    assert text is not None
    # Turned a quarter, reading from the right: the tops of the glyphs point to the left.
    assert text.outline.box.x0 - text.ink.box.x0 == pytest.approx(3 * UNIT, abs=1e-5)
    assert text.ink.box.x1 - text.outline.box.x1 == pytest.approx(8 * UNIT, abs=1e-5)


@pytest.mark.parametrize(("ref", "at"), [("(J2)", "0 0 0"), ("Rg1", "1 0 0")])
def test_the_lint_does_not_report_a_pad_in_the_gap_beside_a_descender(ref: str, at: str) -> None:
    # KiCad 10.0.8 reports nothing here: the pad lies below the capitals, beside the glyph that reaches further down.
    geometry = read_board(board(_lettered(ref, at)))
    text, only = geometry.footprints[0].reference_text, geometry.footprints[0].pads[0]
    assert text is not None
    assert text.ink.box.overlaps(only.outline.box), "the case needs a pad the whole ink box covers"
    assert [f for f in lint_board(geometry) if f.rule == "reference-over-pad"] == []
