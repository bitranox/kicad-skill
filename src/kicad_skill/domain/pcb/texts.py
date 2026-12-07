"""A footprint's reference text as board geometry: where it is, how it is turned, and the box its glyphs fill.

The text's ``(at x y angle)`` is relative to the footprint with an absolute angle, like a pad's.
The box is the ink KiCad draws, estimated from its stroke font: the advance width
(:func:`kicad_skill.domain.schematic.lint.text_width`, measured at 1.27 mm and scaled by the font's
width) less a side bearing at each end, glyphs a font height tall, widened by half the pen all
round, placed by the text's justification and turned by its angle. The offsets and the side bearings
of capitals and digits were measured on kicad-cli 10's SVG export (the oracle test checks them); a
first or last glyph not measured (a lower-case letter) takes the common bearing and may be off by a
twentieth of the font width. KiCad turns a text
that would read upside down when it saves a board; the box is the same either way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import XY, child, floats, layer, turn
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon
from kicad_skill.domain.schematic.lint import text_width

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.frame import FootprintFrame
    from kicad_skill.domain.sexpr import Span

__all__ = ["DEFAULT_FONT", "DEFAULT_PEN", "TextView", "ink_box", "read_reference_text", "read_text", "reference_item"]

#: KiCad's default board text size, height and width in mm, for a text that names none.
DEFAULT_FONT = (1.0, 1.0)
#: KiCad's pen for a text that names none, as a share of its height.
DEFAULT_PEN = 0.15
#: The font size :func:`text_width` measures at.
_MEASURED_AT = 1.27
# Measured on kicad-cli 10's SVG export, in font heights (h), widths (w) and pens (t):
_GLYPH_UNIT = 1 / 21  # w: the stroke font's grid; every side bearing is a whole number of these
_BEARING_UNITS = 4  # from the advance's end to the glyph's stroke, for a glyph not listed below
_LEFT_BEARING = {**dict.fromkeys("ATVY", 2), **dict.fromkeys("237JWXZ", 3), **dict.fromkeys("BDEFHIKLMNPRU", 5)}
_RIGHT_BEARING = {**dict.fromkeys("ALTVY", 2), **dict.fromkeys("47FQWXZ", 3), **dict.fromkeys("HIJMNU", 5)}
_LEFT_START = (0.0335, 0.438)  # (h, t): where a left-justified text's advance starts, past the anchor
_PEN_RISE = 0.0347  # t: the glyphs sit this much higher for every unit of pen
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
        outline: the estimated box its glyphs fill, turned with it.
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
    pen: float = DEFAULT_PEN
    justify: frozenset[str] = frozenset()

    @property
    def on_back(self) -> bool:
        """Whether it lies on a back layer (``B.SilkS``, ``B.Fab``)."""
        return self.layer.startswith("B.")


def _yes(span: Span | None) -> bool:
    return span is not None and [i.text for i in span.items[1:]] == ["yes"]


def _hidden(item: Span) -> bool:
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


def ink_box(text: str, size: tuple[float, float], pen: float, justify: Collection[str] = ()) -> Box:
    """The ink box in the text's own frame, its anchor at the origin, before it is turned (see the module text).

    Example:
        >>> box = ink_box("R1", (1.0, 1.0), 0.15)
        >>> round(box.height, 2), box.centre.x < 0.1
        (1.15, True)
    """
    justify = set(justify)
    height, width = size
    advance = text_width(text) * width / _MEASURED_AT
    first = _LEFT_BEARING.get(text[:1], _BEARING_UNITS) * _GLYPH_UNIT * width
    last = _RIGHT_BEARING.get(text[-1:], _BEARING_UNITS) * _GLYPH_UNIT * width
    strokes = max(advance - first - last, 0.0)  # first stroke to last, pen centres
    start = _LEFT_START[0] * height + _LEFT_START[1] * pen  # where the advance starts when left-justified
    left = {"left": start + first, "right": -start - last - strokes}.get(
        next(iter(justify & {"left", "right"}), ""), first - advance / 2
    )
    if "mirror" in justify:
        left = -left - strokes
    middle = (_TOP["top"] + _TOP["bottom"]) / 2
    top = _TOP.get(next(iter(justify & {"top", "bottom"}), ""), middle) * height - _PEN_RISE * pen
    return Box(left - pen / 2, top - pen / 2, left + strokes + pen / 2, top + height + pen / 2)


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
    box = ink_box(text, size, pen, justify)
    corners = (turn((p.x, p.y), angle) for p in box.polygon().points)
    outline = Polygon(tuple(Point(round(position.x + x, 6), round(position.y + y, 6)) for x, y in corners))
    return TextView(
        text=text,
        position=position,
        angle=angle,
        size=size,
        layer=layer(item),
        hidden=_hidden(item),
        outline=outline,
        pen=pen,
        justify=frozenset(justify),
    )
