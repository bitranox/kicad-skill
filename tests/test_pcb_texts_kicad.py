"""The ink box of a board text against KiCad: its DRC beside silk lines and pads, and the ink of its SVG export."""

from __future__ import annotations

import json
import re
import string
from itertools import product
from typing import TYPE_CHECKING, NamedTuple

import pytest
from kicad_fixtures import kicad_cli, needs_kicad_cli
from role_fixtures import OUTLINE, pad

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.domain.pcb.frame import turn
from kicad_skill.domain.pcb.silk import SilkLimits
from kicad_skill.domain.pcb.texts import INK_SLACK, ink_box

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from kicad_skill.domain.pcb.polygon import Box

pytestmark = needs_kicad_cli

CLEARANCE = SilkLimits().clearance
LINE = 0.12  # the silk lines' width
LAYERS = (
    '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user) (7 "B.SilkS" user) (1 "F.Mask" user)'
    ' (3 "B.Mask" user) (25 "Edge.Cuts" user))'
)


class Style(NamedTuple):
    """A text's font height, width and pen, its angle, and whether it lies mirrored on the back."""

    height: float
    width: float
    pen: float
    angle: int = 0
    back: bool = False

    @property
    def side(self) -> str:
        return "B" if self.back else "F"

    @property
    def justify(self) -> tuple[str, ...]:
        return ("mirror",) if self.back else ()

    def box(self, text: str) -> Box:
        return ink_box(text, (self.height, self.width), self.pen, self.justify)


WORDS = ("(J2)", "gjy", "0/4", "A,B", "HHH", "J_2", "~{RST}", "[A]|", "#$@;")
STYLES = (Style(1, 1, 0.15), Style(2, 1.2, 0.3), Style(1, 1, 0.15, 90), Style(1.27, 1, 0.2, 0, back=True))


def _uuid(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012d}"


def _text(text: str, at: tuple[float, float], style: Style, number: int) -> str:
    written = text.replace("\\", "\\\\").replace('"', '\\"')
    justify = f" (justify {' '.join(style.justify)})" if style.justify else ""
    return (
        f'(gr_text "{written}" (at {at[0]} {at[1]} {style.angle}) (layer "{style.side}.SilkS") (uuid "{_uuid(number)}")'
        f" (effects (font (size {style.height} {style.width}) (thickness {style.pen})){justify}))"
    )


def _board(path: Path, items: Iterable[str], outline: str) -> Path:
    path.write_text(
        '(kicad_pcb (version 20260206) (generator "kicad_skill_tests") (general (thickness 1.6)) (paper "A2")\n'
        + "\n".join((LAYERS, "(setup)", outline, *items, ")\n")),
        encoding="utf-8",
    )
    rules = {"board": {"design_settings": {"rules": {"min_silk_clearance": CLEARANCE}}}}
    path.with_suffix(".kicad_pro").write_text(json.dumps(rules), encoding="utf-8")
    return path


def _reported(board: Path, kind: str) -> set[str]:
    found = [v for v in drc(board, schematic_parity=False).violations if v.type == kind]
    return {item.uuid for violation in found for item in violation.items}


def _lined(path: Path, gap: float) -> tuple[Path, dict[str, tuple[str, Style, str]]]:
    """Each word in each style twice, a silk line ``gap`` from its ink box: above it, and below it."""
    items: list[str] = []
    cases: dict[str, tuple[str, Style, str]] = {}
    for n, (word, style, where) in enumerate(product(WORDS, STYLES, ("above", "below"))):
        at = (20.0 + 25 * (n % 8), 20.0 + 15 * (n // 8))
        box = style.box(word)
        across = box.y0 - gap - LINE / 2 if where == "above" else box.y1 + gap + LINE / 2
        (x0, y0), (x1, y1) = (turn((x, across), style.angle) for x in (box.x0 - 1, box.x1 + 1))
        items.append(_text(word, at, style, n))
        items.append(
            f"(gr_line (start {at[0] + x0:.6f} {at[1] + y0:.6f}) (end {at[0] + x1:.6f} {at[1] + y1:.6f})"
            f' (stroke (width {LINE}) (type solid)) (layer "{style.side}.SilkS"))'
        )
        cases[_uuid(n)] = (word, style, where)
    return _board(path, items, '(gr_rect (start 0 0) (end 230 180) (layer "Edge.Cuts"))'), cases


def test_a_silk_line_at_the_clearance_from_the_ink_box_passes_drc(tmp_path: Path) -> None:
    board, cases = _lined(tmp_path / "clear.kicad_pcb", CLEARANCE + INK_SLACK)
    assert [cases[uuid] for uuid in _reported(board, "silk_overlap") if uuid in cases] == []


def test_control_a_silk_line_two_hundredths_nearer_is_reported_for_every_text(tmp_path: Path) -> None:
    board, cases = _lined(tmp_path / "near.kicad_pcb", CLEARANCE - 0.02)
    assert set(cases) - _reported(board, "silk_overlap") == set()


_SVG_TEXT = re.compile(r'<g class="stroked-text"><desc>[^<]*</desc>(.*?)</g>', re.DOTALL)
_SVG_POINT = re.compile(r"(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)")
#: Every printable ASCII character but the space, and the letters and signs beyond ASCII whose reach is listed.
DRAWN = [c for c in string.printable if c.isprintable() and c != " "] + [
    chr(code) for code in (0xC4, 0xD6, 0xDC, 0xE4, 0xF6, 0xFC, 0xDF, 0xB0, 0xB5, 0x3BC, 0x3A9, 0x2126)
]


def _strokes(tmp_path: Path, words: Sequence[str]) -> list[list[tuple[float, float]]]:
    """Every point of each word's strokes from its anchor, as kicad-cli's SVG export draws them."""
    anchors = [(20.0 + 15 * (n % 12), 20.0 + 8 * (n // 12)) for n in range(len(words))]
    items = [_text(word, at, Style(1, 1, 0.15), n) for n, (word, at) in enumerate(zip(words, anchors, strict=True))]
    board = _board(tmp_path / "glyphs.kicad_pcb", items, OUTLINE)
    out = tmp_path / "glyphs.svg"
    layers = ("--layers", "F.SilkS", "--exclude-drawing-sheet")
    kicad_cli("pcb", "export", "svg", "--mode-single", *layers, "-o", str(out), str(board))
    drawn = _SVG_TEXT.findall(out.read_text(encoding="utf-8"))
    assert len(drawn) == len(words)
    return [
        [(float(x) - ax, float(y) - ay) for x, y in _SVG_POINT.findall(body)]
        for body, (ax, ay) in zip(drawn, anchors, strict=True)
    ]


def test_the_ink_box_reaches_as_far_up_and_down_as_every_glyph(tmp_path: Path) -> None:
    words = [f"H{char}H" for char in DRAWN]
    missed: dict[str, tuple[float, float]] = {}
    for word, points in zip(words, _strokes(tmp_path, words), strict=True):
        box = ink_box(word, (1.0, 1.0), 0.15)
        above = min(y for _, y in points) - 0.075 - box.y0
        below = box.y1 - max(y for _, y in points) - 0.075
        if abs(above) > 0.002 or abs(below) > 0.002:
            missed[word[1]] = (round(above * 21), round(below * 21))
    # A plain reference keeps the box it always had: these two reach past it by so many 1/21 of the font height.
    assert missed == {"Q": (0, -2), "4": (-1, 0)}


def test_the_ink_box_holds_every_glyph_that_starts_or_ends_a_text(tmp_path: Path) -> None:
    words = [*(f"{char}H" for char in DRAWN), *(f"H{char}" for char in DRAWN), "~{RST}", "H~{B}"]
    outside: dict[str, tuple[float, float]] = {}
    for word, points in zip(words, _strokes(tmp_path, words), strict=True):
        box = ink_box(word, (1.0, 1.0), 0.15)
        left = min(x for x, _ in points) - 0.075 - box.x0
        right = box.x1 - max(x for x, _ in points) - 0.075
        # Half of what the advance width is out (it is taken wide for a character beyond ASCII) shifts a centred text.
        if min(left, right) < -0.006:
            outside[word] = (round(left, 3), round(right, 3))
    assert outside == {}


@pytest.mark.parametrize(("ref", "at"), [("(J2)", (0, 0)), ("Rg1", (1, 0))])
def test_kicad_reports_no_pad_in_the_gap_beside_a_descender(tmp_path: Path, ref: str, at: tuple[int, int]) -> None:
    """The two cases ``test_pcb_texts`` keeps the lint quiet on, with a pad under a glyph as the control."""

    def lettered(number: int, y: float) -> str:
        return (
            f'(footprint "Lib:X" (layer "F.Cu") (at {15 + 15 * number} 20) (property "Reference" "{ref}"'
            f' (at {at[0]} {at[1]} 0) (layer "F.SilkS") (uuid "{_uuid(number)}") (effects (font (size 1 1)'
            f" (thickness 0.15)))) (attr smd) {pad('1', 0, y, 'A', w=0.3, h=0.3)})"
        ).replace('(layers "F.Cu")', '(layers "F.Cu" "F.Mask")')

    board = _board(tmp_path / "pads.kicad_pcb", (lettered(0, 0.75), lettered(1, 0.3)), OUTLINE)
    assert _reported(board, "silk_over_copper") & {_uuid(0), _uuid(1)} == {_uuid(1)}
