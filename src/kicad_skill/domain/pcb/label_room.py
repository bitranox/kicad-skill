"""Room for a part's reference label, kept free while the placer packs and fills (rule 30).

Parts packed a courtyard gap apart leave no room for their references: the label of a part
wedged between neighbours finds no spot that reads as its own. So a part takes, besides its
courtyard, the box its reference will need: the text's ink at its own size, upright, at the first
offset :func:`~kicad_skill.domain.pcb.silk.place_references` tries (0.25 mm out from the courtyard),
centred on the part's pad span, on the first side that is free, in the order the label placement
tries them (above, below, left, right; a connector's side facing the board's interior first), then
the same turned a quarter. That box is the first spot the label placement takes when it is still
free, so a free one means the label will find a spot. That holds for a reference that reaches no further below its
capitals than above them, as every one of capitals and digits does; ``(J2)`` or ``J_2`` may still find none beside a
close neighbour: such a glyph lifts the capitals off the part, and a label belongs to the part nearest the middle of
its capitals.

A label box keeps clear of what would cost it the spot:

* from every other courtyard, :func:`label_gap` (the offset plus the label placement's
  ``own_margin``): nearer, the label's centre would no longer be nearer its own part than the other;
* from every other label, the larger text height: two labels side by side read as one word nearer;
* on the board, the silkscreen edge clearance from the outline and every cut-out.

And no courtyard may come within :func:`label_gap` of another part's label box.

Example:
    >>> from kicad_skill.domain.pcb.polygon import Box
    >>> ink = Box(-1.0, -0.5, 1.0, 0.5)
    >>> next(label_boxes(ink, Box(0, 0, 4, 2), Box(0.5, 0.5, 3.5, 1.5), ("above",), 0.25))
    Box(x0=1.0, y0=-1.25, x1=3.0, y1=-0.25)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.polygon import Box, boundary_distance, polygon_inside, polygons_overlap
from kicad_skill.domain.pcb.silk import SilkLimits, label_centres, shown_reference, turned_box
from kicad_skill.domain.pcb.texts import ink_box

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import FootprintView
    from kicad_skill.domain.pcb.polygon import Polygon

__all__ = ["Label", "LabelInk", "label_boxes", "label_clear", "label_gap", "label_ink", "label_on_board"]

_EPSILON = 1e-6


@dataclass(frozen=True)
class LabelInk:
    """A reference's ink box in its own frame (upright, anchor at the origin) and its text height."""

    box: Box
    height: float


@dataclass(frozen=True)
class Label:
    """A label box kept for a part on the board, and its text height."""

    box: Box
    height: float


def label_ink(fp: FootprintView) -> LabelInk | None:
    """The part's shown silkscreen reference as ink, or ``None`` when it shows none."""
    text = shown_reference(fp)
    if text is None:
        return None
    return LabelInk(ink_box(text.text, text.size, text.pen, text.justify), text.size[0])


def label_gap(limits: SilkLimits | None = None) -> float:
    """How far a label box keeps from another courtyard: the first offset plus ``own_margin``.

    The label's centre sits the offset plus half a text height from its own courtyard, and must be
    ``own_margin`` nearer it than any other; half a text height lies between the centre and the box edge.

    Example:
        >>> label_gap()
        0.75
    """
    chosen = limits or SilkLimits()
    return chosen.offsets[0] + chosen.own_margin


def label_boxes(ink: Box, courtyard: Box, span: Box, sides: Sequence[str], offset: float) -> Iterator[Box]:
    """Every label box tried, in the label placement's order: upright on each side, then turned.

    Args:
        ink: the reference's ink box in its own frame.
        courtyard: the part's courtyard box where it stands.
        span: the part's pad centres where it stands, grown by the slide tolerance
            (:func:`~kicad_skill.domain.pcb.silk.span_of`); a box sits at the middle of it.
        sides: the sides in the order tried.
        offset: how far out from the courtyard.
    """
    middle = Box(span.centre.x, span.centre.y, span.centre.x, span.centre.y)
    for angle in (0.0, 90.0):
        turned = turned_box(ink, angle)
        for _, centre in label_centres(courtyard, turned, offset, tuple(sides), middle):
            half_w, half_h = turned.width / 2, turned.height / 2
            yield Box(centre.x - half_w, centre.y - half_h, centre.x + half_w, centre.y + half_h)


def _apart(first: Box, second: Box, gap: float) -> bool:
    return (
        first.x1 + gap <= second.x0 + _EPSILON
        or second.x1 + gap <= first.x0 + _EPSILON
        or first.y1 + gap <= second.y0 + _EPSILON
        or second.y1 + gap <= first.y0 + _EPSILON
    )


def label_clear(label: Label, *, courtyards: Sequence[Box], labels: Sequence[Label], gap: float) -> bool:
    """The label box keeps ``gap`` from every courtyard and the larger text height from every other label."""
    if not all(_apart(label.box, box, gap) for box in courtyards):
        return False
    return all(_apart(label.box, other.box, max(label.height, other.height)) for other in labels)


def label_on_board(box: Box, outline: Polygon | None, cutouts: Sequence[Polygon], edge: float) -> bool:
    """The box lies on the board, ``edge`` clear of the outline and of every cut-out."""
    if outline is None:
        return True
    polygon = box.polygon()
    if not polygon_inside(polygon, outline) or boundary_distance(polygon, outline) < edge - _EPSILON:
        return False
    return all(
        not polygons_overlap(polygon, cut) and boundary_distance(polygon, cut) >= edge - _EPSILON for cut in cutouts
    )
