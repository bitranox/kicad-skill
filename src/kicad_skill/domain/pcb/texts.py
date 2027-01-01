"""A footprint's reference text as board geometry: where it is, how it is turned, and the boxes its glyphs fill.

The text's ``(at x y angle)`` is relative to the footprint with an absolute angle, like a pad's.
A text has two boxes. :func:`capital_box` is the ink KiCad draws for capitals and digits, from its stroke font: the
advance width
(:func:`kicad_skill.domain.schematic.lint.text_width`, measured at 1.27 mm and scaled by the font's
width) less a side bearing at each end, glyphs a font height tall, widened by half the pen all
round, placed by the text's justification and turned by its angle. The offsets and the side bearings
of capitals and digits were measured on kicad-cli 10's SVG export (the oracle test checks them); any other
first or last glyph takes the common bearing.

:func:`ink_box` is that box grown by what the text's other glyphs draw past it: the rise and descent of glyphs such
as ``(``, ``/``, ``,``, ``g`` and ``_``, an overbar, and the glyphs that start or end nearer the text's ends. It
holds all the ink of a one-line text in KiCad's stroke font (``Q`` and ``4`` excepted, see :data:`_DESCENT`), so silk
that keeps the clearance from it passes DRC. It is a box: between its deepest glyphs, KiCad sees free room that it
covers. What looks for room reads the ink box; what reports a text as standing wrong reads the box one capital high,
or it would report a pad beside a descender, which KiCad does not.

KiCad turns a text that would read upside down when it saves a board; the boxes are the same either way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import XY, child, floats, layer, turn
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon
from kicad_skill.domain.schematic.lint import drawn_text, text_width

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.frame import FootprintFrame
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "DEFAULT_FONT",
    "DEFAULT_PEN",
    "INK_SLACK",
    "LEFT_START",
    "PEN_RISE",
    "TextView",
    "capital_box",
    "ink_box",
    "is_hidden",
    "read_reference_text",
    "read_text",
    "reference_item",
    "text_block",
]

#: KiCad's default board text size, height and width in mm, for a text that names none.
DEFAULT_FONT = (1.0, 1.0)
#: KiCad's pen for a text that names none, as a share of its height.
DEFAULT_PEN = 0.15
#: How far a text's true ink may reach past its box, mm: the offsets below are measured to four decimals, and KiCad
#: rounds each stroke to a nanometre. At exactly the silk clearance from the box KiCad reported half of the texts
#: tried, at 0.0002 mm more none.
INK_SLACK = 0.0005
#: The font size :func:`text_width` measures at.
_MEASURED_AT = 1.27
# Measured on kicad-cli 10's SVG export, in font heights (h), widths (w) and pens (t):
_GLYPH_UNIT = 1 / 21  # w: the stroke font's grid; every side bearing is a whole number of these
_BEARING_UNITS = 4  # from the advance's end to the glyph's stroke, for a glyph not listed below
_LEFT_BEARING = {**dict.fromkeys("ATVY", 2), **dict.fromkeys("237JWXZ", 3), **dict.fromkeys("BDEFHIKLMNPRU", 5)}
_RIGHT_BEARING = {**dict.fromkeys("ALTVY", 2), **dict.fromkeys("47FQWXZ", 3), **dict.fromkeys("HIJMNU", 5)}
# What a glyph draws past the box one capital high, in units of 1/21 of the font height, every printable ASCII
# character measured; one that is not listed stays inside. "Q" (descent 2) and "4" (rise 1) are left out on purpose:
# a plain reference keeps the box, and so the place, it always had. Beyond ASCII the letters and signs German board
# texts use are measured too: umlauts, sharp s, degree, ohm (Greek and sign) and micro (sign and Greek).
_CAPITAL_UMLAUTS, _MICROS = "\u00c4\u00d6\u00dc", "\u00b5\u03bc"
_INSIDE = dict.fromkeys("\u00e4\u00f6\u00fc\u00df\u00b0\u03a9\u2126", 0)
_RISE = {
    **_INSIDE,
    **dict.fromkeys(_MICROS, 0),
    **dict.fromkeys("/^`", 1),
    **dict.fromkeys("#[\\]|", 2),
    **dict.fromkeys("$(){}", 3),
    **dict.fromkeys(_CAPITAL_UMLAUTS, 7),
}
_DESCENT = {
    **_INSIDE,
    **dict.fromkeys(_CAPITAL_UMLAUTS, 0),
    **{"_": 2, "/": 5},
    **dict.fromkeys("$,;@", 3),
    **dict.fromkeys("#\\", 4),
    **dict.fromkeys("[]gjpqy|" + _MICROS, 7),
    **dict.fromkeys("(){}", 8),
}
_UNMEASURED = 8  # any other character: as far as the furthest of the measured ones, Latin-1 included
_OVERBAR_RISE = 6
_SUPERSCRIPT_RISE, _SUBSCRIPT_DESCENT = 2, 3  # added to the glyph's own: it is drawn smaller, but further out
# How much nearer the text's start or end than the bearing taken above a glyph draws, in units of 1/21 of the width.
_BEFORE = {**{"_": 4, "j": 3, "\\": 6}, **dict.fromkeys("#/^`ft~", 2), **dict.fromkeys(")*]vwxyz}", 1)}
_AFTER = {**{"_": 4, "\\": 6}, **dict.fromkeys("#/^frt", 2), **dict.fromkeys("(*[`lvwxyz{~", 1)}
_OVERBAR_ENDS = 2
LEFT_START = (0.0335, 0.438)  # (h, t): where a left-justified text's advance starts, past the anchor
PEN_RISE = 0.0347  # t: the glyphs sit this much higher for every unit of pen
# Measured the same way: the lines of a text stand this far apart, whatever its line_spacing says; an italic glyph leans
# at most this far out of its box; the filled box a knocked-out text is cut from reaches this far past the ink.
_LINE_PITCH, _LEAN, _KNOCKOUT = 1.61, 1 / 8, 1 / 9  # h
_TOP = {"top": 0.045, "bottom": -1.125}  # h: the glyph tops below the anchor; centred is their middle


@dataclass(frozen=True)
class TextView:
    """One footprint text as it lies on the board.

    Attributes:
        text: what it says, as written (``R1``).
        position: its anchor on the board, mm.
        angle: its absolute angle, degrees.
        size: the font's height and width, mm.
        layer: the layer it is on (``F.SilkS``).
        hidden: KiCad does not draw it.
        outline: the box its glyphs fill as if all were capitals or digits (:func:`capital_box`), turned with it.
        ink: the box around all its ink (:func:`ink_box`), turned with it.
        pen: the stroke width, mm.
        justify: its justification words (``left``, ``top``, ``mirror``), empty when centred.
    """

    text: str
    position: Point
    angle: float
    size: tuple[float, float]
    layer: str
    hidden: bool
    outline: Polygon
    ink: Polygon
    pen: float = DEFAULT_PEN
    justify: frozenset[str] = frozenset()

    @property
    def on_back(self) -> bool:
        """Whether it lies on a back layer (``B.SilkS``, ``B.Fab``)."""
        return self.layer.startswith("B.")


def _yes(span: Span | None) -> bool:
    return span is not None and [i.text for i in span.items[1:]] == ["yes"]


def is_hidden(item: Span) -> bool:
    """``(hide yes)`` on the text (KiCad 8 and later), or ``hide`` / ``(hide yes)`` in its effects (older)."""
    effects = child(item, "effects")
    words = [i.text for i in item.items if not i.is_list and not i.quoted]
    in_effects = effects is not None and (
        any(not i.is_list and not i.quoted and i.text == "hide" for i in effects.items) or _yes(child(effects, "hide"))
    )
    return "hide" in words or _yes(child(item, "hide")) or in_effects


def _font(item: Span) -> tuple[float, float]:
    effects = child(item, "effects")
    font = child(effects, "font") if effects is not None else None
    match floats(child(font, "size")) if font is not None else []:
        case [height, width, *_]:
            return (height, width)
        case _:
            return DEFAULT_FONT


def _pen(item: Span, height: float) -> float:
    effects = child(item, "effects")
    font = child(effects, "font") if effects is not None else None
    thickness = floats(child(font, "thickness")) if font is not None else []
    return thickness[0] if thickness else DEFAULT_PEN * height


def _justify(item: Span) -> set[str]:
    effects = child(item, "effects")
    found = child(effects, "justify") if effects is not None else None
    return {i.text for i in found.items[1:]} if found is not None else set()


def capital_box(text: str, size: tuple[float, float], pen: float, justify: Collection[str] = ()) -> Box:
    """The box of a text of capitals and digits, in its own frame, its anchor at the origin, before it is turned.

    Example:
        >>> box = capital_box("R1", (1.0, 1.0), 0.15)
        >>> round(box.height, 2), box.centre.x < 0.1
        (1.15, True)
    """
    justify = set(justify)
    height, width = size
    advance = text_width(text) * width / _MEASURED_AT
    first = _LEFT_BEARING.get(text[:1], _BEARING_UNITS) * _GLYPH_UNIT * width
    last = _RIGHT_BEARING.get(text[-1:], _BEARING_UNITS) * _GLYPH_UNIT * width
    strokes = max(advance - first - last, 0.0)  # first stroke to last, pen centres
    start = LEFT_START[0] * height + LEFT_START[1] * pen  # where the advance starts when left-justified
    left = {"left": start + first, "right": -start - last - strokes}.get(
        next(iter(justify & {"left", "right"}), ""), first - advance / 2
    )
    if "mirror" in justify:
        left = -left - strokes
    middle = (_TOP["top"] + _TOP["bottom"]) / 2
    top = _TOP.get(next(iter(justify & {"top", "bottom"}), ""), middle) * height - PEN_RISE * pen
    return Box(left - pen / 2, top - pen / 2, left + strokes + pen / 2, top + height + pen / 2)


def ink_box(text: str, size: tuple[float, float], pen: float, justify: Collection[str] = ()) -> Box:
    """The box around all the ink of the one-line ``text``, in the frame of :func:`capital_box` (see the module text).

    Example:
        >>> plain, deep = ink_box("J2", (1.0, 1.0), 0.15), ink_box("(J2)", (1.0, 1.0), 0.15)
        >>> round(plain.y0 - deep.y0, 3), round(deep.y1 - plain.y1, 3)
        (0.143, 0.381)
    """
    box, drawn = capital_box(text, size, pen, justify), drawn_text(text)
    rise = max((_past(_RISE, c) for c in drawn), default=0) + _SUPERSCRIPT_RISE * ("^{" in text)
    descent = max((_past(_DESCENT, c) for c in drawn), default=0) + _SUBSCRIPT_DESCENT * ("_{" in text)
    before, after = _BEFORE.get(drawn[:1], 0), _AFTER.get(drawn[-1:], 0)
    if "~{" in text:
        rise, before, after = max(rise, _OVERBAR_RISE), max(before, _OVERBAR_ENDS), max(after, _OVERBAR_ENDS)
    if "mirror" in justify:
        before, after = after, before
    high, wide = size[0] * _GLYPH_UNIT, size[1] * _GLYPH_UNIT
    return Box(box.x0 - before * wide, box.y0 - rise * high, box.x1 + after * wide, box.y1 + descent * high)


def text_block(text: TextView, *, italic: bool = False, knockout: bool = False) -> Polygon:
    """All the ink of a text on the board, every line of it, turned with it.

    Example:
        >>> from kicad_skill.domain.pcb.frame import FootprintFrame
        >>> from kicad_skill.domain.sexpr import spans
        >>> item = spans('(gr_text "x" (at 10 10 0) (layer "F.SilkS"))')
        >>> one, two = (read_text(item, says, FootprintFrame((0.0, 0.0), 0.0)) for says in ("A", "A\\nB"))
        >>> round(text_block(one).box.height, 2), round(text_block(two).box.height, 2)
        (1.15, 2.76)
    """
    height = text.size[0]
    lines = text.text.removesuffix("\n").split("\n")
    above = {"top": 0.0, "bottom": 1.0}.get(next(iter(text.justify & {"top", "bottom"}), ""), 0.5)
    first = -above * (len(lines) - 1) * _LINE_PITCH * height
    boxes = [ink_box(line, text.size, text.pen, text.justify) for line in lines]
    grow = _KNOCKOUT * height if knockout else 0.0
    wide = grow + (_LEAN * height if italic else 0.0)
    box = Box(
        min(b.x0 for b in boxes) - wide,
        boxes[0].y0 + first - grow,
        max(b.x1 for b in boxes) + wide,
        boxes[-1].y1 + first + (len(lines) - 1) * _LINE_PITCH * height + grow,
    )
    return _placed(box, text.position, text.angle)


def _placed(box: Box, position: Point, angle: float) -> Polygon:
    """``box``, in a text's own frame, turned and put at its anchor on the board."""
    corners = (turn((p.x, p.y), angle) for p in box.polygon().points)
    return Polygon(tuple(Point(round(position.x + x, 6), round(position.y + y, 6)) for x, y in corners))


def _past(units: dict[str, int], char: str) -> int:
    """How far ``char`` reaches past the capitals as ``units`` lists it; an unlisted ASCII character does not."""
    return units.get(char, 0 if char.isascii() else _UNMEASURED)


def reference_item(footprint: Span) -> tuple[Span, str] | None:
    """The list holding the reference text, and the text."""
    for item in footprint.items:
        match [i.text for i in item.items[1:3] if not i.is_list]:
            case ["Reference", text] if item.head == "property":
                return item, text
            case ["reference", text] if item.head == "fp_text":  # KiCad 7 and older
                return item, text
            case _:
                pass
    return None


def _at(item: Span) -> tuple[XY, float]:
    match floats(child(item, "at")):
        case [x, y, angle, *_]:
            return (x, y), angle
        case [x, y]:
            return (x, y), 0.0
        case _:
            return (0.0, 0.0), 0.0


def read_reference_text(footprint: Span, frame: FootprintFrame) -> TextView | None:
    """The footprint's reference text placed by its ``frame``; ``None`` when it has none.

    Raises:
        FrameError: a number of the text is not a number.
    """
    found = reference_item(footprint)
    if found is None:
        return None
    item, text = found
    return read_text(item, text, frame)


def read_text(item: Span, text: str, frame: FootprintFrame) -> TextView:
    """Any footprint text (a ``property`` or ``fp_text`` list saying ``text``) placed by its ``frame``.

    Raises:
        FrameError: a number of the text is not a number.
    """
    local, angle = _at(item)
    position = Point(*frame.to_board(local))
    size = _font(item)
    pen, justify = _pen(item, size[0]), _justify(item)

    return TextView(
        text=text,
        position=position,
        angle=angle,
        size=size,
        layer=layer(item),
        hidden=is_hidden(item),
        outline=_placed(capital_box(text, size, pen, justify), position, angle),
        ink=_placed(ink_box(text, size, pen, justify), position, angle),
        pen=pen,
        justify=frozenset(justify),
    )
