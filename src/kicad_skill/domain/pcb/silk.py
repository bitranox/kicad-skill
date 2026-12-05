"""Reference designators put beside their parts (rule 30): text in, text out.

:func:`place_references` moves each shown silkscreen reference of a board text to the first free spot
beside its part's courtyard. A spot is free when the text's ink (:func:`~kicad_skill.domain.pcb.texts.ink_box`)

* lies over no pad copper and no via on its side, ``clearance`` clear of them (what KiCad's
  ``silk_over_copper`` checks; the fab clips silkscreen off copper),
* overlaps no courtyard on its side, the part's own included (after assembly a part hides it),
* keeps ``clearance`` from every reference already placed, and from every footprint's other silkscreen:
  its drawings and its other shown texts, such as a diode's ``K`` (``silk_overlap``),
* lies on the board, ``edge`` clear of the outline and of every cut-out (``silk_edge_clearance``).

A free spot must also read as this part's label, not a neighbour's:

* it is near the part: its ink at most ``offsets[-1]`` (1 mm, one text height) from the courtyard,
  and its centre within the span of the part's own pad centres along that side (0.5 mm either way).
  A courtyard far bigger than the pads (a potentiometer hanging over the edge, a terminal block's
  body) would otherwise carry the label to its far end, beside some other part;
* it belongs to the part: its centre is at least ``own_margin`` nearer this part's courtyard than
  any other part's, so a label wedged between two parts is not taken;
* it stands apart from every other reference by at least a text height (the larger of the two)
  where the two would read as one line, so they never run together into one word (``R9H2``), and by
  a third of that between parallel lines of text.

Texts are only ever upright (0 degrees) or turned a quarter (90 degrees, read from the right), so the
board reads from at most two directions. Candidates, in order: 0.25 mm from the courtyard, then
0.5 mm, then 1 mm; at each, upright before turned; then on each side of the courtyard (above, below,
left, right) at the middle of the pad span, then sliding 0.5 mm steps outwards along it. A connector
tries the side facing the board's interior first: its label then sits on the board side of it, where
the cable is not. The first free one wins. When none is free at the text's own size, it is tried
again smaller, in steps of 0.1 mm, down to the fab's minimum height (and the stroke down to its
minimum width); a text that finds no spot even then keeps its place and size, and a
``reference-no-spot`` finding names it. It never travels further out to find room. A text the font
size was not written for (no ``(font (size ...))``) is never shrunk.

Parts are taken in reference order, so a board places its references the same way every time.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.finding import Finding
from kicad_skill.domain.pcb.frame import SHAPES, FootprintFrame, child, floats, layer, reference, turn
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.lint_support import at, is_connector, natural, pad_sides
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, boundary_distance, polygon_inside, polygons_overlap
from kicad_skill.domain.pcb.shapes import drawing_piece
from kicad_skill.domain.pcb.texts import ink_box, read_text, reference_item
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.texts import TextView
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "LABEL_SIDES",
    "ReferencePlacement",
    "SilkLimits",
    "label_centres",
    "pad_span",
    "place_references",
    "shown_reference",
    "sides_toward",
    "span_of",
    "turned_box",
]

_SHRINK_STEP = 0.1
_NAMED = 2  # a text list's leading atoms: its name or kind, then what it says
_DEFAULT_STROKE = 0.12  # KiCad's silkscreen line width for a drawing that names none
_EPSILON = 1e-6
_LINE_GAP = 1 / 3  # labels above one another: a third of a text height apart, as lines of text are
_SLIDE_STEP = 0.5  # how far apart the spots tried along a side are
_SLIDE_TOLERANCE = 0.5  # how far past its outermost pad centres a label's centre may slide


@dataclass(frozen=True)
class SilkLimits:
    """What :func:`place_references` keeps to, mm.

    Attributes:
        min_height: the smallest text height the fab prints legibly (JLCPCB and the placement research
            give 1.0 mm); a text is shrunk no further.
        min_pen: the thinnest stroke the fab prints (0.15 mm).
        clearance: silk to copper and silk to silk (KiCad's minimum silk clearance on these boards).
        edge: silk to the board edge.
        offsets: how far from its courtyard the text's ink is tried, nearest first; the last is the
            bound, one text height at the fab minimum, so a label is never further from its part than
            a line of text is tall.
        own_margin: how much nearer its own courtyard than any other a label must be. Half the
            minimum text height: at that difference the eye still picks the nearer part.
    """

    min_height: float = 1.0
    min_pen: float = 0.15
    clearance: float = 0.15
    edge: float = 0.3
    offsets: tuple[float, ...] = (0.25, 0.5, 1.0)
    own_margin: float = 0.5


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
class _Label:
    """A reference's ink on the board, its text height and whether it reads upright (else turned)."""

    box: Box
    height: float
    upright: bool


@dataclass(frozen=True)
class _Field:
    """What a reference on one side keeps clear of: copper and other silk grown by the clearance, courtyards.

    ``bodies`` holds each part's courtyard box by reference, to tell whose label a spot reads as.
    """

    copper: tuple[Box, ...]
    courtyards: tuple[Polygon, ...]
    silk: tuple[Box, ...] = ()
    bodies: tuple[tuple[str, Box], ...] = ()


def _text_side(text: TextView) -> Side:
    return Side.BACK if text.layer.startswith("B.") else Side.FRONT


def shown_reference(fp: FootprintView) -> TextView | None:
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
    bodies: dict[Side, list[tuple[str, Box]]] = {side: [] for side in Side}
    for fp in board.footprints:
        courtyards[fp.side].extend(fp.courtyards)
        if fp.courtyards:
            bodies[fp.side].append((fp.reference, fp.courtyard_box))
        for pad in fp.pads:
            for side in pad_sides(pad):
                copper[side].append(_grown(pad.outline.box, clearance))
    for via in board.vias:
        reach = via.size / 2 + clearance
        box = Box(via.position.x - reach, via.position.y - reach, via.position.x + reach, via.position.y + reach)
        for side in Side:
            copper[side].append(box)
    return {
        side: _Field(tuple(copper[side]), tuple(courtyards[side]), tuple(silk[side]), tuple(bodies[side]))
        for side in Side
    }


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
        self.placed: dict[Side, list[_Label]] = {side: [] for side in Side}

    def free(self, ink: Box, side: Side, label: _Label) -> bool:
        field, polygon = self.fields[side], ink.polygon()
        if any(not _apart(ink, box) for box in (*field.copper, *field.silk)):
            return False
        if any(not _apart(ink, self._spaced(other, label)) for other in self.placed[side]):
            return False
        if any(ink.overlaps(piece.box) and polygons_overlap(polygon, piece) for piece in field.courtyards):
            return False
        return self._on_board(polygon)

    def _spaced(self, other: _Label, label: _Label) -> Box:
        """``other``'s ink grown by the gap ``label`` keeps from it.

        Two labels side by side across a reading line keep a whole text height (the larger) apart, so
        they never run together into one word: beside each other horizontally unless both are turned,
        above each other unless both are upright. Parallel lines of text (two upright labels above
        each other, two turned ones side by side) keep a third of that, at least the silk clearance.
        """
        tall = max(other.height, label.height)
        apart = max(self.limits.clearance, tall * _LINE_GAP)
        both_upright = other.upright and label.upright
        both_turned = not other.upright and not label.upright
        gx = apart if both_turned else tall
        gy = apart if both_upright else tall
        box = other.box
        return Box(box.x0 - gx, box.y0 - gy, box.x1 + gx, box.y1 + gy)

    def owned(self, ink: Box, ref: str, side: Side) -> bool:
        """The ink's centre is ``own_margin`` nearer ``ref``'s courtyard than any other part's.

        The centre, not the ink's edge: a label wider than a narrow part reaches towards the
        neighbours beside it while plainly reading as the part it is centred on.
        """
        centre, bodies = ink.centre, self.fields[side].bodies
        point = Box(centre.x, centre.y, centre.x, centre.y)
        own = min((_gap(point, box) for r, box in bodies if r == ref), default=0.0)
        return all(_gap(point, box) >= own + self.limits.own_margin - _EPSILON for r, box in bodies if r != ref)

    def interior(self) -> Point:
        outline = self.board.outline
        return outline.box.centre if outline is not None else Point(0.0, 0.0)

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


def turned_box(box: Box, angle: float) -> Box:
    """The board-axis box of ``box`` turned by ``angle`` about the origin."""
    return Box.around(Point(*turn((p.x, p.y), angle)) for p in box.polygon().points)


LABEL_SIDES = ("above", "below", "left", "right")
_NORMALS = {"above": (0.0, -1.0), "below": (0.0, 1.0), "left": (-1.0, 0.0), "right": (1.0, 0.0)}


def _gap(first: Box, second: Box) -> float:
    dx = max(first.x0 - second.x1, 0.0, second.x0 - first.x1)
    dy = max(first.y0 - second.y1, 0.0, second.y0 - first.y1)
    return (dx * dx + dy * dy) ** 0.5


def sides_toward(courtyard: Box, interior: Point) -> tuple[str, ...]:
    """The four sides, the one facing ``interior`` first (stable for ties)."""
    dx, dy = interior.x - courtyard.centre.x, interior.y - courtyard.centre.y
    return tuple(sorted(LABEL_SIDES, key=lambda s: -(_NORMALS[s][0] * dx + _NORMALS[s][1] * dy)))


def _shifts(low: float, high: float) -> Iterator[float]:
    """Positions from the middle of ``low``..``high`` outwards, alternately each way, a step apart."""
    middle = (low + high) / 2
    yield middle
    step = 1
    while middle + step * _SLIDE_STEP <= high + _EPSILON:
        yield middle - step * _SLIDE_STEP
        yield middle + step * _SLIDE_STEP
        step += 1


def label_centres(
    courtyard: Box, ink: Box, offset: float, sides: tuple[str, ...], span: Box
) -> Iterator[tuple[str, Point]]:
    """Where the turned ink box's centre goes: along each side of the courtyard, ``offset`` out from it.

    Along a side the centre stays within ``span`` (the part's pad centres, grown by the slide
    tolerance), starting at its middle and sliding outwards: the middle of each side first, then a
    step either way on each side, and so on.
    """
    width, height = ink.width, ink.height
    lines = {
        "above": courtyard.y0 - offset - height / 2,
        "below": courtyard.y1 + offset + height / 2,
        "left": courtyard.x0 - offset - width / 2,
        "right": courtyard.x1 + offset + width / 2,
    }
    across = list(_shifts(span.x0, span.x1))
    along = list(_shifts(span.y0, span.y1))
    for index in range(max(len(across), len(along))):
        for side in sides:
            if side in {"above", "below"} and index < len(across):
                yield side, Point(across[index], lines[side])
            elif side in {"left", "right"} and index < len(along):
                yield side, Point(lines[side], along[index])


def pad_span(fp: FootprintView) -> Box:
    """The box of the part's pad centres (its courtyard's centre without pads), grown by the slide tolerance."""
    return span_of([pad.centre for pad in fp.pads] or [fp.courtyard_box.centre])


def span_of(centres: Sequence[Point]) -> Box:
    """The box of ``centres`` (a part's pad centres, wherever the part stands), grown by the slide tolerance.

    Example:
        >>> span_of([Point(0, 0), Point(2, 0)])
        Box(x0=-0.5, y0=-0.5, x1=2.5, y1=0.5)
    """
    grow = _SLIDE_TOLERANCE
    return Box(
        min(c.x for c in centres) - grow,
        min(c.y for c in centres) - grow,
        max(c.x for c in centres) + grow,
        max(c.y for c in centres) + grow,
    )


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
    span = pad_span(fp)
    sides = sides_toward(courtyard, area.interior()) if is_connector(fp) else LABEL_SIDES
    style = _Style(text.size, text.pen, text.justify)
    for size in _sizes(style, area.limits, written=written):
        own = ink_box(text.text, size.size, size.pen, size.justify)
        for offset in area.limits.offsets:
            for angle in (0.0, 90.0):
                turned = turned_box(own, angle)
                for _, centre in label_centres(courtyard, turned, offset, sides, span):
                    ink = Box(
                        centre.x - turned.width / 2,
                        centre.y - turned.height / 2,
                        centre.x + turned.width / 2,
                        centre.y + turned.height / 2,
                    )
                    label = _Label(ink, size.size[0], angle == 0.0)
                    if area.free(ink, side, label) and area.owned(ink, fp.reference, side):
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
    items = {reference(item): item for item in spans(text).items if item.head == "footprint"}
    stuck: frozenset[str] = frozenset()
    # A reference with no spot keeps its place, so one placed before it may sit on it: run again with
    # the stuck ones held from the start until no new one gets stuck (the set only grows, within the
    # board's references, so this ends).
    result = _place_all(text, board, items, chosen, stuck)
    while not (now := frozenset(f.items[0] for f in result.findings)) <= stuck:
        stuck |= now
        result = _place_all(text, board, items, chosen, stuck)
    return result


def _place_all(
    text: str, board: BoardGeometry, items: dict[str, Span], chosen: SilkLimits, stuck: frozenset[str]
) -> ReferencePlacement:
    area = _Board(board, text, chosen)
    order = sorted(board.footprints, key=lambda f: natural(f.reference))
    for fp in order:
        if fp.reference in stuck and (shown := shown_reference(fp)) is not None:
            area.placed[_text_side(shown)].append(_Label(shown.outline.box, shown.size[0], shown.angle % 180 == 0))
    edits: list[tuple[int, int, str]] = []
    moved: list[str] = []
    shrunk: list[str] = []
    findings: list[Finding] = []
    for fp in order:
        shown = shown_reference(fp)
        found = reference_item(items[fp.reference]) if fp.reference in items else None
        if shown is None or found is None:
            continue
        item = found[0]
        spot = None if fp.reference in stuck else _find_spot(area, fp, shown, written=_font_written(item))
        if spot is None:
            findings.append(_no_spot(fp, shown, chosen))
            if fp.reference not in stuck:
                area.placed[_text_side(shown)].append(_Label(shown.outline.box, shown.size[0], shown.angle % 180 == 0))
            continue
        own = ink_box(shown.text, spot.style.size, spot.style.pen, spot.style.justify)
        turned = turned_box(own, spot.angle)
        ink = Box(
            spot.anchor.x + turned.x0, spot.anchor.y + turned.y0, spot.anchor.x + turned.x1, spot.anchor.y + turned.y1
        )
        area.placed[_text_side(shown)].append(_Label(ink, spot.style.size[0], spot.angle == 0.0))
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
        f"{fp.reference}'s reference found no free spot within {limits.offsets[-1]:g} mm of the part that reads as "
        f"its own, even {limits.min_height:g} mm high; it stays where it was: make room next to the part or place "
        "it by hand (rule 30)",
        at(text.position),
        (fp.reference,),
    )
