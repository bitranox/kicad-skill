"""A footprint's reference text as board geometry: where it is, how it is turned, and the box its glyphs fill.

The text's ``(at x y angle)`` is relative to the footprint with an absolute angle, like a pad's.
The box is an estimate from KiCad's stroke font (:func:`kicad_skill.domain.schematic.lint.text_width`,
measured at 1.27 mm and scaled by the font's width), as high as the font, placed by the text's
justification and turned by its angle. KiCad turns a text that would read upside down when it saves
a board; the box is the same either way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import XY, child, floats, layer, turn
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon
from kicad_skill.domain.schematic.lint import text_width

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.frame import FootprintFrame
    from kicad_skill.domain.sexpr import Span

__all__ = ["DEFAULT_FONT", "TextView", "read_reference_text"]

#: KiCad's default board text size, height and width in mm, for a text that names none.
DEFAULT_FONT = (1.0, 1.0)
#: The font size :func:`text_width` measures at.
_MEASURED_AT = 1.27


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
    """

    text: str
    position: Point
    angle: float
    size: tuple[float, float]
    layer: str
    hidden: bool
    outline: Polygon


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


def _justify(item: Span) -> set[str]:
    effects = child(item, "effects")
    found = child(effects, "justify") if effects is not None else None
    return {i.text for i in found.items[1:]} if found is not None else set()


def _box(text: str, size: tuple[float, float], justify: set[str]) -> Box:
    """The glyph box in the text's own frame, its anchor at the origin."""
    height, width = size[0], text_width(text) * size[1] / _MEASURED_AT
    left = {"left": 0.0, "right": -width}.get(next(iter(justify & {"left", "right"}), ""), -width / 2)
    if "mirror" in justify:
        left = -left - width
    top = {"top": 0.0, "bottom": -height}.get(next(iter(justify & {"top", "bottom"}), ""), -height / 2)
    return Box(left, top, left + width, top + height)


def _reference_item(footprint: Span) -> tuple[Span, str] | None:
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
    found = _reference_item(footprint)
    if found is None:
        return None
    item, text = found
    local, angle = _at(item)
    position = Point(*frame.to_board(local))
    size = _font(item)
    corners = (turn((p.x, p.y), angle) for p in _box(text, size, _justify(item)).polygon().points)
    outline = Polygon(tuple(Point(round(position.x + x, 6), round(position.y + y, 6)) for x, y in corners))
    return TextView(
        text=text,
        position=position,
        angle=angle,
        size=size,
        layer=layer(item),
        hidden=_hidden(item),
        outline=outline,
    )
