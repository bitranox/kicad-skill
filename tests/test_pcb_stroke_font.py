"""The strokes of a silkscreen text: what is known without KiCad, and its Gerber plot as the oracle."""

from __future__ import annotations

import re
import string
from itertools import pairwise
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import kicad_cli, needs_kicad_cli

from kicad_skill.domain.pcb.frame import turn
from kicad_skill.domain.pcb.stroke_font import SIGNS, text_strokes

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.stroke_font import Stroke

BEYOND_ASCII = "\u00c4\u00d6\u00dc\u00e4\u00f6\u00fc\u00df\u00b0\u03a9\u2126\u00b5\u03bc"
EVERY = "".join(c for c in string.printable if c.isprintable() and c not in ' \\"^_~{}')
TEXTS = [
    *(EVERY[n : n + 12] for n in range(0, len(EVERY), 12)),
    BEYOND_ASCII,
    "+12-24V",
    "0/4-20mA",
    "~{RST}",
    "A~{B-C}D",
    "J3 PANEL POT 10k",
    "{x}^_~",
]
LAYERS = '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user) (7 "B.SilkS" user) (25 "Edge.Cuts" user))'
_Drawn = tuple[float, float, float, float]
_PLOTTED = re.compile(r"X(-?\d+)Y(-?\d+)D0([12])\*")


def _whole(strokes: tuple[Stroke, ...] | None) -> list[_Drawn]:
    assert strokes is not None
    return [(s.a.x, s.a.y, s.b.x, s.b.y) for s in strokes if not s.sign]


def test_a_sign_has_its_middle_half_listed_beside_its_whole_strokes() -> None:
    strokes = text_strokes("+", (1.0, 1.0), 0.15)
    assert strokes is not None
    level, upright = (s for s in strokes if s.sign)
    assert (level.b.x - level.a.x, abs(upright.b.y - upright.a.y)) == pytest.approx((8 / 21, 8 / 21))
    whole = _whole(strokes)
    assert max(x1 - x0 for x0, _, x1, _ in whole) == pytest.approx(16 / 21)
    assert (level.a.x + level.b.x) / 2 == pytest.approx((whole[0][0] + whole[0][2]) / 2)


def test_only_signs_have_such_a_middle() -> None:
    for char in EVERY:
        strokes = text_strokes(char, (1.0, 1.0), 0.15)
        assert strokes is not None
        assert any(s.sign for s in strokes) is (char in SIGNS), char


@pytest.mark.parametrize("text", ["x^{2}", "x_{2}", "5\u20ac", "\u4e2d"])
def test_a_text_whose_glyphs_were_not_measured_has_no_known_strokes(text: str) -> None:
    assert text_strokes(text, (1.0, 1.0), 0.15) is None


def test_a_mirrored_text_runs_the_other_way() -> None:
    front, back = (_whole(text_strokes("L1", (1.0, 1.0), 0.15, justify)) for justify in ((), ("mirror",)))
    assert back == [(-x0, y0, -x1, y1) for x0, y0, x1, y1 in front]


def test_a_text_set_by_another_word_is_refused() -> None:
    with pytest.raises(ValueError, match="right"):
        text_strokes("A", (1.0, 1.0), 0.15, ("right",))


# -- against KiCad ----------------------------------------------------------------------------------------------


def _item(text: str, at: tuple[float, float, float], size: float, justify: tuple[str, ...]) -> str:
    said = text.replace("\\", "\\\\").replace('"', '\\"')
    layer = "B.SilkS" if "mirror" in justify else "F.SilkS"
    words = f" (justify {' '.join(justify)})" if justify else ""
    return (
        f'(gr_text "{said}" (at {at[0]} {at[1]} {at[2]}) (layer "{layer}")'
        f" (effects (font (size {size} {size}) (thickness 0.15)){words}))"
    )


def _plotted(gerber: Path) -> list[_Drawn]:
    """Every stroke of a Gerber file, y down as on the board."""
    found: list[_Drawn] = []
    pen = (0.0, 0.0)
    for line in gerber.read_text(encoding="utf-8").splitlines():
        if (drawn := _PLOTTED.fullmatch(line)) is not None:
            to = (int(drawn[1]) / 1e6, -int(drawn[2]) / 1e6)
            if drawn[3] == "1":
                found.append((*pen, *to))
            pen = to
    return found


@pytest.mark.parametrize("justify", [(), ("mirror",), ("left",), ("left", "mirror")])
@pytest.mark.parametrize(("size", "angle"), [(1.0, 0.0), (1.0, 90.0), (1.6, 0.0)])
@needs_kicad_cli[0]
@needs_kicad_cli[1]
def test_kicad_plots_the_very_strokes(tmp_path: Path, justify: tuple[str, ...], size: float, angle: float) -> None:
    pcb = tmp_path / "p.kicad_pcb"
    places = [(100.0, 100.0 + 40 * n) for n in range(len(TEXTS))]
    items = [_item(text, (*at, angle), size, justify) for text, at in zip(TEXTS, places, strict=True)]
    head = '(kicad_pcb (version 20260206) (generator "t") (general (thickness 1.6)) (paper "User" 900 900)'
    pcb.write_text("\n".join((head, LAYERS, "(setup)", *items, ")\n")), encoding="utf-8")
    layer = "B.SilkS" if "mirror" in justify else "F.SilkS"
    kicad_cli("pcb", "export", "gerbers", "--layers", layer, "-o", f"{tmp_path}/", str(pcb))
    (gerber,) = tmp_path.glob("p-*.g?o")
    plotted = _plotted(gerber)
    for text, (x, y) in zip(TEXTS, places, strict=True):
        there = [(x0 - x, y0 - y, x1 - x, y1 - y) for x0, y0, x1, y1 in plotted if abs(y0 - y) < 20]
        told = _whole(text_strokes(text, (size, size), 0.15, justify))
        turned = [(*turn((x0, y0), angle), *turn((x1, y1), angle)) for x0, y0, x1, y1 in told]
        assert len(there) == len(turned), text
        off = max(min(_apart(one, other) for other in there) for one in turned)
        assert off <= (0.022 if "left" in justify else 0.002), text


def _apart(first: _Drawn, second: _Drawn) -> float:
    """How far two strokes lie apart, whichever way each was drawn."""
    x0, y0, x1, y1 = second
    return min(max(abs(a - b) for a, b in zip(first, way, strict=True)) for way in ((x0, y0, x1, y1), (x1, y1, x0, y0)))


def test_every_line_of_a_glyph_is_drawn_without_a_gap() -> None:
    strokes = _whole(text_strokes("S", (1.0, 1.0), 0.15))
    assert all(first[2:] == second[:2] for first, second in pairwise(strokes))
