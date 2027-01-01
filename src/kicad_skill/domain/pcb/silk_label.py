"""When two texts on the silkscreen read as two, and what ``board place-texts`` printed that a label must stay off.

:func:`crowded` is the one rule for how close two texts may stand: a gap across the line they are read along, and a
third of a text height between lines above one another. Two reference labels, or two texts of one run, keep a whole
text height across; a label and a text keep :data:`TEXT_GAP` of one, whichever of the two is placed.

:func:`texts_printed` finds those texts by their KiCad group (:data:`TEXTS_GROUP`). A text of the user's own is in no
such group: a label keeps the silk clearance from it, as from any drawing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_ink import grown
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.frame import FootprintFrame, child, floats, layer, shape_points
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.owned_groups import group_members
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.silk_room import apart
from kicad_skill.domain.pcb.texts import INK_SLACK, read_text

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.texts import TextView
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "TEXTS_GROUP",
    "TEXT_GAP",
    "Printed",
    "SilkLabel",
    "crowded",
    "crowds_text",
    "standing",
    "text_side",
    "texts_printed",
]

#: The name of the KiCad group everything ``board place-texts`` printed is in.
TEXTS_GROUP = "kicad_skill:texts"
#: What a reference label and a printed text keep apart along a reading line, in text heights (of the larger): a gap
#: between two letters is a fifth of one and a space three quarters, so at 0.6 the two read as two words.
TEXT_GAP = 0.6
_LINE_GAP = 1 / 3  # texts above one another: a third of a text height apart, as lines of text are


@dataclass(frozen=True)
class SilkLabel:
    """A text's ink on the board, its side, its text height and whether it reads upright (else turned)."""

    box: Box
    height: float
    upright: bool
    side: Side


@dataclass(frozen=True)
class Printed:
    """What ``board place-texts`` printed.

    Attributes:
        texts: every text, those of the table included.
        tables: the side of a table and the box round its lines: a label does not stand in an empty cell of it either.
    """

    texts: tuple[SilkLabel, ...] = ()
    tables: tuple[tuple[Side, Box], ...] = ()

    def crowds(self, label: SilkLabel, *, clearance: float) -> bool:
        """``label`` stands on one of the texts, in the table or too close to tell them apart."""
        edge = clearance + INK_SLACK
        if any(side is label.side and not apart(label.box, grown(box, edge)) for side, box in self.tables):
            return True
        return any(crowds_text(label, text, clearance=clearance) for text in self.texts)


def crowds_text(label: SilkLabel, text: SilkLabel, *, clearance: float) -> bool:
    """A reference label and a printed text stand on each other or too close to read as two.

    They keep :data:`TEXT_GAP` across, and the silk ``clearance`` where a board asks for more than that.
    """
    least = (clearance + INK_SLACK) / max(label.height, text.height)
    return crowded(label, text, clearance=clearance, beside=max(TEXT_GAP, least))


def crowded(label: SilkLabel, other: SilkLabel, *, clearance: float, beside: float = 1.0) -> bool:
    """The two texts stand too close to each other to read as two.

    Two side by side across a reading line keep ``beside`` text heights (of the larger) apart, so
    they never run together into one word: beside each other horizontally unless both are turned,
    above each other unless both are upright. Parallel lines of text (two upright ones above
    each other, two turned ones side by side) keep a third of one, at least the silk ``clearance``.

    Example:
        >>> def label(x0, y0):
        ...     return SilkLabel(Box(x0, y0, x0 + 3, y0 + 1), 1.0, True, Side.FRONT)
        >>> crowded(label(0, 0), label(3.9, 0), clearance=0.15), crowded(label(0, 0), label(0, 1.4), clearance=0.15)
        (True, False)
        >>> crowded(label(0, 0), label(3.9, 0), clearance=0.15, beside=TEXT_GAP)
        False
    """
    if label.side is not other.side:
        return False
    tall = max(other.height, label.height)
    across, lines = tall * beside, max(clearance + INK_SLACK, tall * _LINE_GAP)
    gx = lines if not other.upright and not label.upright else across
    gy = lines if other.upright and label.upright else across
    box = other.box
    return not apart(label.box, Box(box.x0 - gx, box.y0 - gy, box.x1 + gx, box.y1 + gy))


def text_side(text: TextView) -> Side:
    """The side ``text`` is on."""
    return Side.BACK if text.on_back else Side.FRONT


def standing(text: TextView) -> SilkLabel:
    """``text`` where it stands."""
    return SilkLabel(text.ink.box, text.size[0], text.angle % 180 == 0, text_side(text))


def texts_printed(root: Span) -> Printed:
    """What ``board place-texts`` printed on the board whose text ``root`` is.

    Example:
        >>> from kicad_skill.domain.sexpr import spans
        >>> says = '(gr_text "IN" (at 5 5 0) (layer "B.SilkS") (uuid "a"))'
        >>> printed = texts_printed(spans(f'(kicad_pcb {says} (group "kicad_skill:texts" (members "a")))'))
        >>> [label.side.name for label in printed.texts], texts_printed(spans(f"(kicad_pcb {says})")).texts
        (['BACK'], ())
    """
    members = group_members(root, TEXTS_GROUP)
    if not members:
        return Printed()
    here = [item for item in root.items if item.is_list and item_id(item) in members]
    whole = FootprintFrame(origin=(0.0, 0.0), angle=0.0)
    said = [(item, item.items[1].text) for item in here if item.head == "gr_text" and len(item.items) > 1]
    views = [read_text(item, says, whole) for item, says in said]
    pen = max((width for item in here if item.head == "gr_line" for width in floats(_stroke(item))), default=0.0)
    corners: dict[Side, list[Point]] = {side: [] for side in Side}
    for item in here:
        side = next((side for side in Side if layer(item) == f"{side.value}.SilkS"), None)
        if item.head == "gr_line" and side is not None:
            corners[side] += (Point(*corner) for corner in shape_points(item))
    tables = tuple((side, grown(Box.around(points), pen / 2)) for side, points in corners.items() if points)
    return Printed(tuple(standing(view) for view in views if "Silk" in view.layer), tables)


def _stroke(line: Span) -> Span | None:
    stroke = child(line, "stroke")
    return child(stroke, "width") if stroke is not None else None
