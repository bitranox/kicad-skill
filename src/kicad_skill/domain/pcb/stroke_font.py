"""The strokes KiCad draws a silkscreen text with, so that a hole under a letter can be told from one beside it.

KiCad's stroke font puts every corner of a glyph on a grid of 1/21 of the text height. :data:`_GLYPHS` holds those
corners as measured on kicad-cli 10.0.8 (the Gerber plot of each printable ASCII character and of the letters and signs
German board texts use, 21 mm high); the oracle test compares whole texts with a fresh plot. The font is Vladimir
Uryvaev's NewStroke, whose author released its Latin glyphs under CC0.

:func:`text_strokes` lays them out for one line of text. A text with a character that was not measured, a superscript or
a subscript gives ``None``: its strokes are unknown, and the caller takes its whole ink for one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import accumulate, pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.texts import LEFT_START, PEN_RISE
from kicad_skill.domain.schematic.lint import drawn_text, text_width

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

__all__ = ["SIGNS", "Stroke", "text_strokes"]

#: Signs one hole can wipe out or turn into another: a minus with a gap reads as two, a point is gone.
SIGNS = frozenset("-./+")
_GRID = 21  # of the font's units in one text height or width
_MEASURED_AT = 1.27  # the font size text_width measures at
_OVERBAR_INSET, _OVERBAR_LEVEL = 2.1, -26.83  # units: from the ends of what it stands over, and off the baseline
_BASELINE = 0.46  # h: how far below the anchor a vertically centred text stands
_OVERBAR = re.compile(r"~\{([^}]*)\}")
_UNKNOWN = re.compile(r"[\^_]\{")

_Line = tuple[
    tuple[float, float], tuple[float, float], bool
]  # a stroke in font units, and whether it is a sign's middle


@dataclass(frozen=True)
class Stroke:
    """One straight stroke in the text's own frame (its anchor at the origin, y down, not turned): its pen's centre.

    ``sign``: the middle half of one of the :data:`SIGNS`. A hole on it takes the sign away or splits it; one at
    its end leaves it readable. It repeats strokes that are listed whole beside it.
    """

    a: Point
    b: Point
    sign: bool = False


_GLYPHS = {
    "!": "5,-2;6,-1;5,0;4,-1;5,-2;5,0 5,-8;4,-20;5,-21;6,-20;5,-8;5,-21",
    '"': "4,-21;4,-17 12,-21;12,-17",
    "#": "4,-14;19,-14 10,-23;4,4 17,-5;2,-5 11,4;17,-23",
    "$": (
        "4,-1;7,0;12,0;14,-1;15,-2;16,-4;16,-6;15,-8;14,-9;12,-10;8,-11;6,-12;5,-13;4,-15;4,-17;5,-19;6,-20;"
        "8,-21;13,-21;16,-20 10,-24;10,3"
    ),
    "%": (
        "4,0;20,-21 7,-21;9,-20;10,-18;9,-16;7,-15;5,-16;4,-18;5,-20;7,-21 19,-1;20,-3;19,-5;17,-6;15,-5;"
        "14,-3;15,-1;17,0;19,-1"
    ),
    "&": (
        "22,0;21,0;19,-1;16,-4;11,-10;9,-13;8,-16;8,-18;9,-20;11,-21;12,-21;14,-20;15,-18;15,-17;14,-15;"
        "13,-14;7,-10;6,-9;5,-7;5,-4;6,-2;7,-1;9,0;12,0;14,-1;15,-2;18,-6;19,-9;19,-11"
    ),
    "'": "6,-21;4,-17",
    "(": "11,8;10,7;8,4;7,2;6,-1;5,-6;5,-10;6,-15;7,-18;8,-20;10,-23;11,-24",
    ")": "3,8;4,7;6,4;7,2;8,-1;9,-6;9,-10;8,-15;7,-18;6,-20;4,-23;3,-24",
    "*": "8,-21;8,-16 3,-18;8,-16;13,-18 5,-12;8,-16;11,-12",
    "+": "5,-8;21,-8 13,0;13,-16",
    ",": "6,-1;6,0;5,2;4,3",
    "-": "5,-8;21,-8",
    ".": "5,-2;6,-1;5,0;4,-1;5,-2;5,0",
    "/": "20,-22;2,5",
    "0": (
        "9,-21;11,-21;13,-20;14,-19;15,-17;16,-13;16,-8;15,-4;14,-2;13,-1;11,0;9,0;7,-1;6,-2;5,-4;4,-8;4,-13;"
        "5,-17;6,-19;7,-20;9,-21"
    ),
    "1": "16,0;4,0 10,0;10,-21;8,-18;6,-16;4,-15",
    "2": "4,-19;5,-20;7,-21;12,-21;14,-20;15,-19;16,-17;16,-15;15,-12;3,0;16,0",
    "3": "3,-21;16,-21;9,-13;12,-13;14,-12;15,-11;16,-9;16,-4;15,-2;14,-1;12,0;6,0;4,-1;3,-2",
    "4": "14,-14;14,0 9,-22;4,-7;17,-7",
    "5": "15,-21;5,-21;4,-11;5,-12;7,-13;12,-13;14,-12;15,-11;16,-9;16,-4;15,-2;14,-1;12,0;7,0;5,-1;4,-2",
    "6": (
        "14,-21;10,-21;8,-20;7,-19;5,-16;4,-12;4,-4;5,-2;6,-1;8,0;12,0;14,-1;15,-2;16,-4;16,-9;15,-11;14,-12;"
        "12,-13;8,-13;6,-12;5,-11;4,-9"
    ),
    "7": "3,-21;17,-21;8,0",
    "8": (
        "8,-12;6,-13;5,-14;4,-16;4,-17;5,-19;6,-20;8,-21;12,-21;14,-20;15,-19;16,-17;16,-16;15,-14;14,-13;"
        "12,-12;8,-12;6,-11;5,-10;4,-8;4,-4;5,-2;6,-1;8,0;12,0;14,-1;15,-2;16,-4;16,-8;15,-10;14,-11;12,-12"
    ),
    "9": (
        "6,0;10,0;12,-1;13,-2;15,-5;16,-9;16,-17;15,-19;14,-20;12,-21;8,-21;6,-20;5,-19;4,-17;4,-12;5,-10;"
        "6,-9;8,-8;12,-8;14,-9;15,-10;16,-12"
    ),
    ":": "5,-2;6,-1;5,0;4,-1;5,-2;5,0 5,-13;6,-12;5,-11;4,-12;5,-13;5,-11",
    ";": "6,-1;6,0;5,2;4,3 5,-13;6,-12;5,-11;4,-12;5,-13;5,-11",
    "<": "21,-14;5,-8;21,-2",
    "=": "5,-11;21,-11 21,-5;5,-5",
    ">": "5,-14;21,-8;5,-2",
    "?": ("8,-2;9,-1;8,0;7,-1;8,-2;8,0 4,-20;6,-21;11,-21;13,-20;14,-18;14,-16;13,-14;12,-13;10,-12;9,-11;8,-9;8,-8"),
    "@": (
        "18,-10;17,-11;15,-12;13,-12;11,-11;10,-10;9,-8;9,-6;10,-4;11,-3;13,-2;15,-2;17,-3;18,-4 18,-12;"
        "18,-4;19,-3;20,-3;22,-4;23,-6;23,-11;21,-14;18,-16;14,-17;10,-16;7,-14;5,-11;4,-7;5,-3;7,0;10,2;"
        "14,3;18,2;21,0"
    ),
    "A": "4,-6;14,-6 2,0;9,-21;16,0",
    "B": (
        "12,-11;15,-10;16,-9;17,-7;17,-4;16,-2;15,-1;13,0;5,0;5,-21;12,-21;14,-20;15,-19;16,-17;16,-15;"
        "15,-13;14,-12;12,-11;5,-11"
    ),
    "C": "17,-2;16,-1;13,0;11,0;8,-1;6,-3;5,-5;4,-9;4,-12;5,-16;6,-18;8,-20;11,-21;13,-21;16,-20;17,-19",
    "D": "5,0;5,-21;10,-21;13,-20;15,-18;16,-16;17,-12;17,-9;16,-5;15,-3;13,-1;10,0;5,0",
    "E": "5,-11;12,-11 15,0;5,0;5,-21;15,-21",
    "F": "12,-11;5,-11 5,0;5,-21;15,-21",
    "G": "16,-20;14,-21;11,-21;8,-20;6,-18;5,-16;4,-12;4,-9;5,-5;6,-3;8,-1;11,0;13,0;16,-1;17,-2;17,-9;13,-9",
    "H": "5,0;5,-21 5,-11;17,-11 17,0;17,-21",
    "I": "5,0;5,-21",
    "J": "11,-21;11,-6;10,-3;8,-1;5,0;3,0",
    "K": "5,0;5,-21 17,0;8,-12 17,-21;5,-9",
    "L": "15,0;5,0;5,-21",
    "M": "5,0;5,-21;12,-6;19,-21;19,0",
    "N": "5,0;5,-21;17,0;17,-21",
    "O": "9,-21;13,-21;15,-20;17,-18;18,-14;18,-7;17,-3;15,-1;13,0;9,0;7,-1;5,-3;4,-7;4,-14;5,-18;7,-20;9,-21",
    "P": "5,0;5,-21;13,-21;15,-20;16,-19;17,-17;17,-14;16,-12;15,-11;13,-10;5,-10",
    "Q": (
        "19,2;17,1;15,-1;12,-4;10,-5;8,-5 9,0;7,-1;5,-3;4,-7;4,-14;5,-18;7,-20;9,-21;13,-21;15,-20;17,-18;"
        "18,-14;18,-7;17,-3;15,-1;13,0;9,0"
    ),
    "R": "17,0;10,-10 5,0;5,-21;13,-21;15,-20;16,-19;17,-17;17,-14;16,-12;15,-11;13,-10;5,-10",
    "S": (
        "4,-1;7,0;12,0;14,-1;15,-2;16,-4;16,-6;15,-8;14,-9;12,-10;8,-11;6,-12;5,-13;4,-15;4,-17;5,-19;6,-20;"
        "8,-21;13,-21;16,-20"
    ),
    "T": "2,-21;14,-21 8,0;8,-21",
    "U": "5,-21;5,-4;6,-2;7,-1;9,0;13,0;15,-1;16,-2;17,-4;17,-21",
    "V": "2,-21;9,0;16,-21",
    "W": "3,-21;8,0;12,-15;16,0;21,-21",
    "X": "3,-21;17,0 17,-21;3,0",
    "Y": "9,-10;9,0 2,-21;9,-10;16,-21",
    "Z": "3,-21;17,-21;3,0;17,0",
    "[": "11,7;6,7;6,-23;11,-23",
    "\\": "-2,-23;16,4",
    "]": "3,7;8,7;8,-23;3,-23",
    "^": "2,-19;6,-22;10,-19",
    "_": "0,2;16,2",
    "`": "2,-22;5,-19",
    "a": "14,0;14,-11;13,-13;11,-14;7,-14;5,-13 14,-1;12,0;7,0;5,-1;4,-3;4,-5;5,-7;7,-8;12,-8;14,-9",
    "b": "5,0;5,-21 5,-13;7,-14;11,-14;13,-13;14,-12;15,-10;15,-4;14,-2;13,-1;11,0;7,0;5,-1",
    "c": "14,-1;12,0;8,0;6,-1;5,-2;4,-4;4,-10;5,-12;6,-13;8,-14;12,-14;14,-13",
    "d": "14,0;14,-21 14,-1;12,0;8,0;6,-1;5,-2;4,-4;4,-10;5,-12;6,-13;8,-14;12,-14;14,-13",
    "e": "13,-1;11,0;7,0;5,-1;4,-3;4,-11;5,-13;7,-14;11,-14;13,-13;14,-11;14,-9;4,-7",
    "f": "2,-14;10,-14 5,0;5,-18;6,-20;8,-21;10,-21",
    "g": ("14,-14;14,3;13,5;12,6;10,7;7,7;5,6 14,-1;12,0;8,0;6,-1;5,-2;4,-4;4,-10;5,-12;6,-13;8,-14;12,-14;14,-13"),
    "h": "5,0;5,-21 14,0;14,-11;13,-13;11,-14;8,-14;6,-13;5,-12",
    "i": "5,0;5,-14 5,-21;4,-20;5,-19;6,-20;5,-21;5,-19",
    "j": "5,-14;5,4;4,6;2,7;1,7 5,-21;4,-20;5,-19;6,-20;5,-21;5,-19",
    "k": "5,0;5,-21 7,-8;13,0 13,-14;5,-6",
    "l": "8,0;6,-1;5,-3;5,-21",
    "m": "5,0;5,-14 5,-12;6,-13;8,-14;11,-14;13,-13;14,-11;14,0 14,-11;15,-13;17,-14;20,-14;22,-13;23,-11;23,0",
    "n": "5,-14;5,0 5,-12;6,-13;8,-14;11,-14;13,-13;14,-11;14,0",
    "o": "8,0;6,-1;5,-2;4,-4;4,-10;5,-12;6,-13;8,-14;11,-14;13,-13;14,-12;15,-10;15,-4;14,-2;13,-1;11,0;8,0",
    "p": "5,-14;5,7 5,-13;7,-14;11,-14;13,-13;14,-12;15,-10;15,-4;14,-2;13,-1;11,0;7,0;5,-1",
    "q": "14,-14;14,7 14,-1;12,0;8,0;6,-1;5,-2;4,-4;4,-10;5,-12;6,-13;8,-14;12,-14;14,-13",
    "r": "5,0;5,-14 5,-10;6,-12;7,-13;9,-14;11,-14",
    "s": "4,-1;6,0;10,0;12,-1;13,-3;13,-4;12,-6;10,-7;7,-7;5,-8;4,-10;4,-11;5,-13;7,-14;10,-14;12,-13",
    "t": "2,-14;10,-14 5,-21;5,-3;6,-1;8,0;10,0",
    "u": "14,-14;14,0 5,-14;5,-3;6,-1;8,0;11,0;13,-1;14,-2",
    "v": "3,-14;8,0;13,-14",
    "w": "3,-14;7,0;11,-10;15,0;19,-14",
    "x": "3,0;14,-14 3,-14;14,0",
    "y": "3,-14;8,0 13,-14;8,0;6,5;5,6;3,7",
    "z": "3,-14;14,-14;3,0;14,0",
    "{": "11,8;10,8;8,7;7,5;7,-5;6,-7;4,-8;6,-9;7,-11;7,-21;8,-23;10,-24;11,-24",
    "|": "10,7;10,-23",
    "}": "3,8;4,8;6,7;7,5;7,-5;8,-7;10,-8;8,-9;7,-11;7,-21;6,-23;4,-24;3,-24",
    "~": "2,-8;3,-9;5,-10;9,-8;11,-9;12,-10",
    "\u00c4": (
        "4,-6;14,-6 2,0;9,-21;16,0 5,-28;6,-27;5,-26;4,-27;5,-28;5,-26 13,-28;14,-27;13,-26;12,-27;13,-28;13,-26"
    ),
    "\u00d6": (
        "9,-21;13,-21;15,-20;17,-18;18,-14;18,-7;17,-3;15,-1;13,0;9,0;7,-1;5,-3;4,-7;4,-14;5,-18;7,-20;9,-21 "
        "7,-28;8,-27;7,-26;6,-27;7,-28;7,-26 15,-28;16,-27;15,-26;14,-27;15,-28;15,-26"
    ),
    "\u00dc": (
        "5,-21;5,-4;6,-2;7,-1;9,0;13,0;15,-1;16,-2;17,-4;17,-21 7,-28;8,-27;7,-26;6,-27;7,-28;7,-26 15,-28;"
        "16,-27;15,-26;14,-27;15,-28;15,-26"
    ),
    "\u00e4": (
        "14,0;14,-11;13,-13;11,-14;7,-14;5,-13 14,-1;12,0;7,0;5,-1;4,-3;4,-5;5,-7;7,-8;12,-8;14,-9 5,-21;"
        "6,-20;5,-19;4,-20;5,-21;5,-19 13,-21;14,-20;13,-19;12,-20;13,-21;13,-19"
    ),
    "\u00f6": (
        "8,0;6,-1;5,-2;4,-4;4,-10;5,-12;6,-13;8,-14;11,-14;13,-13;14,-12;15,-10;15,-4;14,-2;13,-1;11,0;8,0 "
        "6,-21;7,-20;6,-19;5,-20;6,-21;6,-19 14,-21;15,-20;14,-19;13,-20;14,-21;14,-19"
    ),
    "\u00fc": (
        "14,-14;14,0 5,-14;5,-3;6,-1;8,0;11,0;13,-1;14,-2 6,-21;7,-20;6,-19;5,-20;6,-21;6,-19 14,-21;15,-20;"
        "14,-19;13,-20;14,-21;14,-19"
    ),
    "\u00df": (
        "5,0;5,-17;6,-19;7,-20;9,-21;12,-21;14,-20;15,-19;16,-17;16,-14;13,-14;11,-13;10,-11;10,-10;11,-8;"
        "13,-7;16,-7;18,-6;19,-4;19,-3;18,-1;16,0;12,0;10,-1"
    ),
    "\u00b0": "8,-21;6,-20;5,-18;6,-16;8,-15;10,-16;11,-18;10,-20;8,-21",
    "\u03a9": (
        "4,0;9,0;9,-4;7,-5;5,-7;4,-10;4,-15;5,-18;7,-20;10,-21;14,-21;17,-20;19,-18;20,-15;20,-10;19,-7;"
        "17,-5;15,-4;15,0;20,0"
    ),
    "\u2126": (
        "4,0;9,0;9,-4;7,-5;5,-7;4,-10;4,-15;5,-18;7,-20;10,-21;14,-21;17,-20;19,-18;20,-15;20,-10;19,-7;"
        "17,-5;15,-4;15,0;20,0"
    ),
    "\u00b5": "5,-14;5,7 15,-3;16,-1;18,0 5,-3;6,-1;8,0;12,0;14,-1;15,-3;15,-14",
    "\u03bc": "5,-14;5,7 15,-3;16,-1;18,0 5,-3;6,-1;8,0;12,0;14,-1;15,-3;15,-14",
}
#: How far a character past ASCII moves the next one, units.
_ADVANCE_BEYOND_ASCII = {
    "\u00c4": 18,
    "\u00d6": 22,
    "\u00dc": 22,
    "\u00e4": 19,
    "\u00f6": 19,
    "\u00fc": 19,
    "\u00df": 23,
    "\u00b0": 16,
    "\u03a9": 24,
    "\u2126": 24,
    "\u00b5": 22,
    "\u03bc": 22,
}


@lru_cache(maxsize=256)
def _corners(char: str) -> tuple[tuple[tuple[int, int], ...], ...]:
    """The lines of a glyph, each as its corners, in font units from its start on the baseline."""
    lines = (line.split(";") for line in _GLYPHS[char].split())
    return tuple(tuple((int(x), int(y)) for x, y in (corner.split(",") for corner in line)) for line in lines)


def _advance(char: str) -> float:
    return _ADVANCE_BEYOND_ASCII.get(char) or text_width(char) / _MEASURED_AT * _GRID


def text_strokes(
    text: str, size: tuple[float, float], pen: float, justify: Collection[str] = ()
) -> tuple[Stroke, ...] | None:
    """The strokes of the one-line ``text``, its lines' middle on its anchor; ``None`` when they are not known.

    Args:
        text: what it says; the markup of an overbar (``~{RST}``) is drawn as one.
        size: the font's height and width, mm.
        pen: the stroke width, mm.
        justify: ``left`` for a text that starts at its anchor, ``mirror`` for one on the back.

    Raises:
        ValueError: ``justify`` holds another word than those two.

    Example:
        >>> minus, middle = text_strokes("-", (1.0, 1.0), 0.15)
        >>> round(minus.b.x - minus.a.x, 3), round(middle.b.x - middle.a.x, 3), middle.sign
        (0.762, 0.381, True)
        >>> text_strokes("x^{2}", (1.0, 1.0), 0.15) is None
        True
    """
    if others := set(justify) - {"left", "mirror"}:
        raise ValueError(f"a text can be laid out centred, left or mirrored, not {', '.join(sorted(others))}")
    drawn = drawn_text(text)
    if _UNKNOWN.search(text) or any(c != " " and c not in _GLYPHS for c in drawn):
        return None
    height, width = size
    starts = list(accumulate((_advance(char) for char in drawn), initial=0.0))
    lines = [line for char, start in zip(drawn, starts, strict=False) for line in _glyph_lines(char, start)]
    lines += [
        ((starts[a] + _OVERBAR_INSET, _OVERBAR_LEVEL), (starts[b] - _OVERBAR_INSET, _OVERBAR_LEVEL), False)
        for a, b in _overbars(text)
    ]
    left = LEFT_START[0] * height + LEFT_START[1] * pen if "left" in justify else -starts[-1] / _GRID * width / 2
    baseline = _BASELINE * height - PEN_RISE * pen
    way = -1.0 if "mirror" in justify else 1.0

    def placed(x: float, y: float) -> Point:
        return Point(way * (left + x / _GRID * width), baseline + y / _GRID * height)

    return tuple(Stroke(placed(*a), placed(*b), sign) for a, b, sign in lines)


def _glyph_lines(char: str, start: float) -> Iterator[_Line]:
    """The strokes of ``char`` whose advance begins at ``start``; those of a sign once more, half as long."""
    if char == " ":
        return
    lines = [pair for line in _corners(char) for pair in pairwise(line)]
    yield from (((start + a[0], a[1]), (start + b[0], b[1]), False) for a, b in lines)
    if char in SIGNS:
        corners = [corner for pair in lines for corner in pair]
        (x0, x1), (y0, y1) = ((min(axis), max(axis)) for axis in zip(*corners, strict=True))
        middle = ((x0 + x1) / 2, (y0 + y1) / 2)
        halved = [tuple((c + m) / 2 for c, m in zip(corner, middle, strict=True)) for corner in corners]
        yield from (
            ((start + a[0], a[1]), (start + b[0], b[1]), True) for a, b in zip(halved[::2], halved[1::2], strict=True)
        )


def _overbars(text: str) -> Iterator[tuple[int, int]]:
    """The first drawn character under each overbar and the one after its last, by their number."""
    taken = 0
    for found in _OVERBAR.finditer(text):
        first = found.start() - taken
        yield first, first + len(found[1])
        taken += len(found[0]) - len(found[1])
