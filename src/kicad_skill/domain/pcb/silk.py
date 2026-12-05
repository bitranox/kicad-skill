"""Reference designators put beside their parts (rule 30): text in, text out.

:func:`place_references` moves each shown silkscreen reference of a board text to the first free spot
beside its part's courtyard. A spot is free when the text's ink (:func:`~kicad_skill.domain.pcb.texts.ink_box`)

* lies over no pad copper and no via on its side, ``clearance`` clear of them (what KiCad's
  ``silk_over_copper`` checks; the fab clips silkscreen off copper),
* overlaps no courtyard on its side, the part's own included (after assembly a part hides it),
* keeps ``clearance`` from every reference already placed, and from every footprint's other silkscreen:
  its drawings and its other shown texts, such as a diode's ``K`` (``silk_overlap``),
* lies on the board, ``edge`` clear of the outline and of every cut-out (``silk_edge_clearance``).

Texts are only ever upright (0 degrees) or turned a quarter (90 degrees, read from the right), so the
board reads from at most two directions. Candidates, in order: centred above and below the
courtyard, upright; centred left and right, turned; left and right, upright; then the same flush with
either end of that side; then all of it again further out. The first free one wins. When none is
free at the text's own size, it is tried again smaller, in steps of 0.1 mm, down to the fab's minimum
height (and the stroke down to its minimum width); a text that finds no spot even then keeps its
place and size, and a ``reference-no-spot`` finding names it. A text the font size was not written
for (no ``(font (size ...))``) is never shrunk.

Parts are taken in reference order, so a board places its references the same way every time.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.finding import Finding
from kicad_skill.domain.pcb.frame import SHAPES, FootprintFrame, child, floats, layer, reference, turn
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.lint_support import at, natural, pad_sides
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, boundary_distance, polygon_inside, polygons_overlap
from kicad_skill.domain.pcb.shapes import drawing_piece
from kicad_skill.domain.pcb.texts import ink_box, read_text, reference_item
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Iterator

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.texts import TextView
    from kicad_skill.domain.sexpr import Span

__all__ = ["ReferencePlacement", "SilkLimits", "place_references"]

_SHRINK_STEP = 0.1
_NAMED = 2  # a text list's leading atoms: its name or kind, then what it says
_DEFAULT_STROKE = 0.12  # KiCad's silkscreen line width for a drawing that names none
_EPSILON = 1e-6


@dataclass(frozen=True)
class SilkLimits:
    """What :func:`place_references` keeps to, mm.

    Attributes:
        min_height: the smallest text height the fab prints legibly (JLCPCB and the placement research
            give 1.0 mm); a text is shrunk no further.
        min_pen: the thinnest stroke the fab prints (0.15 mm).
        clearance: silk to copper and silk to silk (KiCad's minimum silk clearance on these boards).
        edge: silk to the board edge.
        offsets: how far from its courtyard the text's ink is tried, nearest first.
    """

    min_height: float = 1.0
    min_pen: float = 0.15
    clearance: float = 0.15
    edge: float = 0.3
    offsets: tuple[float, ...] = (0.25, 1.0, 2.0)


@dataclass(frozen=True)
class ReferencePlacement:
    """The board text with the references placed, which ones moved or shrank, and the findings."""

    text: str
    moved: tuple[str, ...]
    shrunk: tuple[str, ...]
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class _Style:
    """A text's size, stroke and justification."""

    size: tuple[float, float]
    pen: float
    justify: frozenset[str]


@dataclass(frozen=True)
class _Spot:
    """A free spot found: the anchor on the board, the angle and the style it fits at."""

    anchor: Point
    angle: float
    style: _Style


@dataclass(frozen=True)
class _Field:
    """What a reference on one side keeps clear of: copper and other silk grown by the clearance, courtyards."""

    copper: tuple[Box, ...]
    courtyards: tuple[Polygon, ...]
    silk: tuple[Box, ...] = ()


def _text_side(text: TextView) -> Side:
    return Side.BACK if text.layer.startswith("B.") else Side.FRONT


def _shown(fp: FootprintView) -> TextView | None:
    text = fp.reference_text
    return text if text is not None and not text.hidden and "Silk" in text.layer else None


def _grown(box: Box, by: float) -> Box:
    return Box(box.x0 - by, box.y0 - by, box.x1 + by, box.y1 + by)


def _stroke(shape: Span) -> float:
    stroke = child(shape, "stroke")
    width = floats(child(stroke, "width")) if stroke is not None else floats(child(shape, "width"))
    return width[0] if width else _DEFAULT_STROKE


def _silk_side(name: str) -> Side | None:
    return {"F.SilkS": Side.FRONT, "B.SilkS": Side.BACK}.get(name)


def _footprint_silk(footprint: Span, frame: FootprintFrame, clearance: float) -> Iterator[tuple[Side, Box]]:
    """Every silkscreen drawing segment and every shown text other than the reference, as grown boxes."""

    def place(local: tuple[float, float]) -> Point:
        return Point(*frame.to_board(local))

    for item in footprint.items:
        side = _silk_side(layer(item))
        if side is None:
            continue
        if item.head in SHAPES and (piece := drawing_piece(item, place)) is not None:
            reach = _stroke(item) / 2 + clearance
            points = (*piece.points, piece.points[0]) if piece.closed else piece.points
            for a, b in pairwise(points):
                yield side, _grown(Box.around((a, b)), reach)
        elif item.head in {"fp_text", "property"} and (words := _user_text(item)) is not None:
            shown = read_text(item, words, frame)
            if not shown.hidden:
                yield side, _grown(shown.outline.box, clearance)


def _user_text(item: Span) -> str | None:
    """What a silkscreen text other than the reference says, or ``None`` for the reference."""
    atoms = [i.text for i in item.items[1:3] if not i.is_list]
    if item.head == "property":
        return atoms[1] if len(atoms) == _NAMED and atoms[0] != "Reference" else None
    if item.head == "fp_text" and len(atoms) == _NAMED and atoms[0] != "reference":
        return atoms[1]
    return None


def _fields(board: BoardGeometry, text: str, clearance: float) -> dict[Side, _Field]:
    silk: dict[Side, list[Box]] = {side: [] for side in Side}
    for item in spans(text).items:
        if item.head == "footprint":
            fp = board.footprint(reference(item))
            frame = FootprintFrame(origin=(fp.position.x, fp.position.y), angle=fp.angle)
            for side, box in _footprint_silk(item, frame, clearance):
                silk[side].append(box)
    copper: dict[Side, list[Box]] = {side: [] for side in Side}
    courtyards: dict[Side, list[Polygon]] = {side: [] for side in Side}
    for fp in board.footprints:
        courtyards[fp.side].extend(fp.courtyards)
        for pad in fp.pads:
            for side in pad_sides(pad):
                copper[side].append(_grown(pad.outline.box, clearance))
    for via in board.vias:
        reach = via.size / 2 + clearance
        box = Box(via.position.x - reach, via.position.y - reach, via.position.x + reach, via.position.y + reach)
        for side in Side:
            copper[side].append(box)
    return {side: _Field(tuple(copper[side]), tuple(courtyards[side]), tuple(silk[side])) for side in Side}


def _apart(first: Box, second: Box) -> bool:
    return (
        first.x1 <= second.x0 + _EPSILON
        or second.x1 <= first.x0 + _EPSILON
        or first.y1 <= second.y0 + _EPSILON
        or second.y1 <= first.y0 + _EPSILON
    )


class _Board:
    """The board's outline, cut-outs and the fields both sides keep clear of, plus the texts placed."""

    def __init__(self, board: BoardGeometry, text: str, limits: SilkLimits) -> None:
        self.board = board
        self.limits = limits
        self.fields = _fields(board, text, limits.clearance)
        self.placed: dict[Side, list[Box]] = {side: [] for side in Side}

    def free(self, ink: Box, side: Side) -> bool:
        field, polygon = self.fields[side], ink.polygon()
        if any(not _apart(ink, box) for box in (*field.copper, *field.silk)):
            return False
        if any(not _apart(ink, _grown(box, self.limits.clearance)) for box in self.placed[side]):
            return False
        if any(ink.overlaps(piece.box) and polygons_overlap(polygon, piece) for piece in field.courtyards):
            return False
        return self._on_board(polygon)

    def _on_board(self, polygon: Polygon) -> bool:
        outline, edge = self.board.outline, self.limits.edge
        if outline is None:
            return True
        if not polygon_inside(polygon, outline) or boundary_distance(polygon, outline) < edge - _EPSILON:
            return False
        return all(
            not polygons_overlap(polygon, cut) and boundary_distance(polygon, cut) >= edge - _EPSILON
            for cut in self.board.cutouts
        )


def _turned(box: Box, angle: float) -> Box:
    """The board-axis box of ``box`` turned by ``angle`` about the origin."""
    return Box.around(Point(*turn((p.x, p.y), angle)) for p in box.polygon().points)


def _candidates(courtyard: Box, ink: Box, offset: float) -> Iterator[Point]:
    """Where the turned ink box's centre goes, per side of the courtyard, centred then flush with each end."""
    width, height = ink.width, ink.height
    above = courtyard.y0 - offset - height / 2
    below = courtyard.y1 + offset + height / 2
    left = courtyard.x0 - offset - width / 2
    right = courtyard.x1 + offset + width / 2
    across = (courtyard.width - width) / 2
    along = (courtyard.height - height) / 2
    cx, cy = courtyard.centre.x, courtyard.centre.y
    for shift in (0.0, -1.0, 1.0):
        yield Point(cx + shift * max(across, 0.0), above)
        yield Point(cx + shift * max(across, 0.0), below)
        yield Point(left, cy + shift * max(along, 0.0))
        yield Point(right, cy + shift * max(along, 0.0))


def _sizes(style: _Style, limits: SilkLimits, *, written: bool) -> Iterator[_Style]:
    """The text's own style, then (only when its size is written) smaller ones down to the fab minimum."""
    yield style
    height, width = style.size
    if not written:
        return
    steps = int((height - limits.min_height) / _SHRINK_STEP + _EPSILON)
    for step in range(1, steps + 1):
        scale = (height - step * _SHRINK_STEP) / height
        pen = max(style.pen * scale, min(limits.min_pen, style.pen))
        yield _Style((round(height * scale, 6), round(width * scale, 6)), round(pen, 6), style.justify)


def _find_spot(area: _Board, fp: FootprintView, text: TextView, *, written: bool) -> _Spot | None:
    courtyard = fp.courtyard_box
    side = _text_side(text)
    style = _Style(text.size, text.pen, text.justify)
    for size in _sizes(style, area.limits, written=written):
        own = ink_box(text.text, size.size, size.pen, size.justify)
        for offset in area.limits.offsets:
            for angle in (0.0, 90.0):
                turned = _turned(own, angle)
                for centre in _candidates(courtyard, turned, offset):
                    ink = Box(
                        centre.x - turned.width / 2,
                        centre.y - turned.height / 2,
                        centre.x + turned.width / 2,
                        centre.y + turned.height / 2,
                    )
                    if area.free(ink, side):
                        anchor = Point(centre.x - turned.centre.x, centre.y - turned.centre.y)
                        return _Spot(anchor, angle, size)
    return None


def _number(value: float) -> str:
    text = f"{round(value, 6):.6f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def _edits(item: Span, fp: FootprintView, spot: _Spot) -> list[tuple[int, int, str]]:
    """Text replacements that move the reference item to ``spot`` and give it the spot's size."""
    frame = FootprintFrame(origin=(fp.position.x, fp.position.y), angle=fp.angle)
    x, y = frame.to_local((spot.anchor.x, spot.anchor.y))
    at = child(item, "at")
    edits: list[tuple[int, int, str]] = []
    if at is not None:
        edits.append((at.start, at.end, f"(at {_number(x)} {_number(y)} {_number(spot.angle)})"))
    effects = child(item, "effects")
    font = child(effects, "font") if effects is not None else None
    size = child(font, "size") if font is not None else None
    thickness = child(font, "thickness") if font is not None else None
    if size is not None:
        edits.append((size.start, size.end, f"(size {_number(spot.style.size[0])} {_number(spot.style.size[1])})"))
    if thickness is not None:
        edits.append((thickness.start, thickness.end, f"(thickness {_number(spot.style.pen)})"))
    return edits


def _font_written(item: Span) -> bool:
    effects = child(item, "effects")
    font = child(effects, "font") if effects is not None else None
    return font is not None and child(font, "size") is not None


def place_references(text: str, *, limits: SilkLimits | None = None) -> ReferencePlacement:
    """Every shown silkscreen reference of ``text`` moved beside its part (see the module text).

    Args:
        text: a ``.kicad_pcb`` text.
        limits: the clearances and the fab minimum; :class:`SilkLimits` by default.

    Returns:
        The new text, the references moved and shrunk, and a ``reference-no-spot`` finding for each
        reference that found no free spot, even at the fab minimum (it keeps its place).

    Example:
        >>> board = '''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
        ...   (footprint "R" (layer "F.Cu") (at 15 10) (property "Reference" "R1" (at 0 0 0) (layer "F.SilkS"))
        ...     (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd"))))'''
        >>> placed = place_references(board)
        >>> placed.moved, placed.findings
        (('R1',), ())
    """
    chosen = limits or SilkLimits()
    board = read_board(text)
    area = _Board(board, text, chosen)
    items = {reference(item): item for item in spans(text).items if item.head == "footprint"}
    edits: list[tuple[int, int, str]] = []
    moved: list[str] = []
    shrunk: list[str] = []
    findings: list[Finding] = []
    for fp in sorted(board.footprints, key=lambda f: natural(f.reference)):
        shown = _shown(fp)
        found = reference_item(items[fp.reference]) if fp.reference in items else None
        if shown is None or found is None:
            continue
        item = found[0]
        spot = _find_spot(area, fp, shown, written=_font_written(item))
        if spot is None:
            findings.append(_no_spot(fp, shown, chosen))
            area.placed[_text_side(shown)].append(shown.outline.box)
            continue
        own = ink_box(shown.text, spot.style.size, spot.style.pen, spot.style.justify)
        turned = _turned(own, spot.angle)
        area.placed[_text_side(shown)].append(
            Box(
                spot.anchor.x + turned.x0,
                spot.anchor.y + turned.y0,
                spot.anchor.x + turned.x1,
                spot.anchor.y + turned.y1,
            )
        )
        edits.extend(_edits(item, fp, spot))
        moved.append(fp.reference)
        if spot.style.size != shown.size:
            shrunk.append(fp.reference)
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return ReferencePlacement(text, tuple(moved), tuple(shrunk), tuple(findings))


def _no_spot(fp: FootprintView, text: TextView, limits: SilkLimits) -> Finding:
    return Finding(
        "reference-no-spot",
        "warning",
        f"{fp.reference}'s reference found no free spot beside the part, even {limits.min_height:g} mm high; "
        "it stays where it was: make room next to the part or place it by hand (rule 30)",
        at(text.position),
        (fp.reference,),
    )
