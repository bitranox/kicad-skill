"""Reference designators put beside their parts (rule 30): text in, text out.

:func:`place_references` moves each shown silkscreen reference of a board text to the first free spot
beside its part's courtyard. A spot is free when the text's ink (:func:`~kicad_skill.domain.pcb.texts.ink_box`)

* keeps ``clearance`` from every pad, every via the solder mask leaves open and every other opening of the mask on
  its side (the fab clips silkscreen off open copper; KiCad's ``silk_over_copper`` reports only an overlap),
* overlaps no courtyard on its side, the part's own included (after assembly a part hides it),
* keeps ``clearance`` from every reference already placed and from all other silkscreen (``silk_overlap``): the texts
  and drawings of the board itself, and every footprint's drawings and other shown texts, such as a diode's ``K``,
* lies on the board, ``edge`` clear of the outline and of every cut-out (``silk_edge_clearance``).

A free spot must also read as this part's label, not a neighbour's:

* it is near the part: its ink at most ``offsets[-1]`` (1 mm, one text height) from the courtyard,
  and its centre within the span of the part's own pad centres along that side (0.5 mm either way).
  A courtyard far bigger than the pads (a potentiometer hanging over the edge, a terminal block's
  body) would otherwise carry the label to its far end, beside some other part;
* it belongs to the part: its centre is at least ``own_margin`` nearer this part's courtyard than
  any other part's, so a label wedged between two parts is not taken. The centre is that of the text's
  capitals (:func:`~kicad_skill.domain.pcb.texts.capital_box`), which the lint judges it by too;
* it stands apart from every other reference by at least a text height (the larger of the two)
  where the two would read as one line, so they never run together into one word (``R9H2``), and by
  a third of that between parallel lines of text;
* from a text ``board place-texts`` printed it stands :data:`~kicad_skill.domain.pcb.silk_label.TEXT_GAP` of a text
  height apart along a reading line, and never inside its table (a text of the user's own counts as a drawing).

Texts are only ever upright (0 degrees) or turned a quarter (90 degrees, read from the right), so the
board reads from at most two directions. What is in the way is read by :mod:`kicad_skill.domain.pcb.board_ink`, and
:mod:`kicad_skill.domain.pcb.silk_room` tells a free spot from a taken one.

Candidates, in order: 0.25 mm from the courtyard, then 0.5 mm, then 1 mm; at each, upright before turned; then on each
side of the courtyard (above, below, left, right) at the middle of the pad span, then sliding 0.5 mm steps outwards
along it. A connector tries the side facing the board's interior first: its label then sits on the board side of it,
where the cable is not. The first free one wins; at each distance, spots over a via the mask covers come after all the
others (the print may break at the via's rim). When none is free at the text's own size, it is tried again smaller, in
steps of 0.1 mm, down to the fab's minimum height (and the stroke down to its minimum width); a text that finds no
spot even then keeps its place and size, and a ``reference-no-spot`` finding names it (``across`` lists those of them
that lie on other silkscreen). It never travels further out to find room. A text the font size was not written for (no
``(font (size ...))``) is never shrunk.

On a packed board the strict ``own_margin`` leaves many parts without a spot. A caller may name limits to fall
back on (:data:`RELAXED_LIMITS`): a reference is tried under them only once the strict ones gave it nothing.

Parts are taken in reference order, so a board places its references the same way every time. A reference whose
every spot is taken by labels already placed pushes them to other spots of their own, when they have any.

Labels are told apart by their part, not by the reference: KiCad allows several parts of one reference, or of none, and
each gets its own label placed. Where a name stands for more than one part, it is told with the part's place
(:func:`~kicad_skill.domain.pcb.lint_support.part_names`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kicad_skill.domain.finding import Finding
from kicad_skill.domain.pcb.connectors import is_connector
from kicad_skill.domain.pcb.frame import FootprintFrame, child, turn
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.lint_support import at, natural, part_names
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.silk_label import Printed, SilkLabel, crowded, standing, text_side, texts_printed
from kicad_skill.domain.pcb.silk_room import apart, read_room
from kicad_skill.domain.pcb.texts import capital_box, ink_box, reference_item
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.texts import TextView
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "LABEL_SIDES",
    "RELAXED_LIMITS",
    "LabelPlaces",
    "LabelSpot",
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
_MOST_PUSHES = 2  # a label pushed on may push one more; measured on a packed 46-part board, 1 to 3 gave the same result
_EPSILON = 1e-6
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


#: What a packed board falls back on, in order: a label only has to be nearer its own part than any other, by less and
#: less, and at last may stand up to 1.5 mm off. The size, the clearances and the edge stay those of the first limits.
RELAXED_LIMITS = (
    SilkLimits(own_margin=0.25),
    SilkLimits(own_margin=0.05, offsets=(0.1, 0.25, 0.5, 1.0, 1.5)),
)


@dataclass(frozen=True)
class ReferencePlacement:
    """The board text with the references placed, which ones moved or shrank, and the findings.

    Attributes:
        text: the board text.
        moved: the references that got a spot, by the names of :func:`~kicad_skill.domain.pcb.lint_support.part_names`.
        shrunk: those of them made smaller for it.
        findings: a ``reference-no-spot`` for each reference that got none.
        across: the references without a spot whose label lies across other silkscreen: a text or line of the board or
            of any part, or another label. The caller may hide them. One that only stands nearer than the clearance
            is still readable and is not among them.
        not_read: silkscreen and mask items whose ink this module cannot tell, one entry per kind and layer; labels may
            lie on them.
        left: the references that got no spot, named as ``moved`` names them, one for each of ``findings``.
    """

    text: str
    moved: tuple[str, ...]
    shrunk: tuple[str, ...]
    findings: tuple[Finding, ...]
    across: tuple[str, ...] = ()
    not_read: tuple[str, ...] = ()
    left: tuple[str, ...] = ()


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
class LabelSpot:
    """A spot a reference may take: clear of everything but the other references, and the label it makes there.

    Attributes:
        spot: the anchor, angle and size there.
        label: its ink there.
    """

    spot: _Spot
    label: SilkLabel


def shown_reference(fp: FootprintView) -> TextView | None:
    text = fp.reference_text
    return text if text is not None and not text.hidden and "Silk" in text.layer else None


class _Board:
    """The room the board has, and each part's courtyard box by its name, to tell whose label a spot reads as.

    ``names`` holds one name for each part, in file order (:func:`~kicad_skill.domain.pcb.lint_support.part_names`).
    """

    def __init__(self, board: BoardGeometry, names: Sequence[str], root: Span, limits: SilkLimits) -> None:
        self.board = board
        self.limits = limits
        self.room = read_room(board, root, clearance=limits.clearance, edge=limits.edge)
        self.bodies: dict[Side, list[tuple[str, Box]]] = {side: [] for side in Side}
        for name, fp in zip(names, board.footprints, strict=True):
            if fp.courtyards:
                self.bodies[fp.side].append((name, fp.courtyard_box))

    def clash(self, label: SilkLabel, other: SilkLabel) -> bool:
        """The two references stand too close to each other to read as two."""
        return crowded(label, other, clearance=self.limits.clearance)

    def owned(self, centre: Point, name: str, side: Side, margin: float) -> bool:
        """A text's ``centre`` is ``margin`` nearer the courtyard of the part ``name`` than any other part's.

        The centre, not the ink's edge: a label wider than a narrow part reaches towards the
        neighbours beside it while plainly reading as the part it is centred on.
        """
        bodies = self.bodies[side]
        point = Box(centre.x, centre.y, centre.x, centre.y)
        own = min((_gap(point, box) for other, box in bodies if other == name), default=0.0)
        return all(_gap(point, box) >= own + margin - _EPSILON for other, box in bodies if other != name)

    def interior(self) -> Point:
        outline = self.board.outline
        return outline.box.centre if outline is not None else Point(0.0, 0.0)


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


def _choices(area: _Board, one: _Shown, limits: SilkLimits) -> Iterator[LabelSpot]:
    """Every spot of ``one``'s reference under ``limits`` that only another reference could take, best first.

    At each distance from the part the spots over a covered via come after all the others.
    """
    text = one.text
    side = text_side(text)
    for size in _sizes(_Style(text.size, text.pen, text.justify), limits, written=_font_written(one.item)):
        for offset in limits.offsets:
            over_via: list[LabelSpot] = []
            for choice, reads_at in _spots(area, one.fp, _Try(text.text, size, offset, side)):
                ink = choice.label.box
                if not area.owned(reads_at, one.name, side, limits.own_margin) or not area.room.free(ink, side):
                    continue
                if area.room.over_via(ink, side):
                    over_via.append(choice)
                else:
                    yield choice
            yield from over_via


@dataclass(frozen=True)
class _Try:
    """A label tried at one size and one distance from its part."""

    says: str
    style: _Style
    offset: float
    side: Side


def _spots(area: _Board, fp: FootprintView, tried: _Try) -> Iterator[tuple[LabelSpot, Point]]:
    """Every spot round ``fp`` at one size and distance, free or not, with the middle of the label's capitals there."""
    size, courtyard, span = tried.style, fp.courtyard_box, pad_span(fp)
    sides = sides_toward(courtyard, area.interior()) if is_connector(fp) else LABEL_SIDES
    own = ink_box(tried.says, size.size, size.pen, size.justify)
    capitals = capital_box(tried.says, size.size, size.pen, size.justify)
    for angle in (0.0, 90.0):
        turned, read_at = turned_box(own, angle), turned_box(capitals, angle).centre
        for _, centre in label_centres(courtyard, turned, tried.offset, sides, span):
            ink = Box(
                centre.x - turned.width / 2,
                centre.y - turned.height / 2,
                centre.x + turned.width / 2,
                centre.y + turned.height / 2,
            )
            anchor = Point(centre.x - turned.centre.x, centre.y - turned.centre.y)
            label = SilkLabel(ink, size.size[0], angle == 0.0, tried.side)
            yield LabelSpot(_Spot(anchor, angle, size), label), Point(anchor.x + read_at.x, anchor.y + read_at.y)


@dataclass
class _Chooser:
    """Gives each reference one of its spots so that no two stand too close, pushing labels on where that helps.

    A reference is a part's name here, which no other part has.

    Attributes:
        area: the board the labels stand on.
        held: labels that stay where they are.
        choices: each reference's spots so far, best first; those of relaxed limits follow the strict ones.
        taken: the spot each reference has now.
    """

    area: _Board
    held: list[SilkLabel]
    choices: dict[str, list[LabelSpot]]
    taken: dict[str, LabelSpot]

    def settle(self, ref: str, pushed_by: frozenset[str] = frozenset()) -> bool:
        """Give ``ref`` its best free spot, or else one whose labels can all move to another spot of theirs."""
        open_spots = [c for c in self.choices[ref] if not any(self.area.clash(c.label, h) for h in self.held)]
        in_the_way = [self._in_the_way(c, ref) for c in open_spots]
        for choice, others in zip(open_spots, in_the_way, strict=True):
            if not others:
                self.taken[ref] = choice
                return True
        if len(pushed_by) >= _MOST_PUSHES:
            return False
        return any(
            self._push(ref, choice, others, pushed_by | {ref})
            for choice, others in zip(open_spots, in_the_way, strict=True)
            if not pushed_by.intersection(others)
        )

    def _in_the_way(self, choice: LabelSpot, ref: str) -> tuple[str, ...]:
        return tuple(r for r, other in self.taken.items() if r != ref and self.area.clash(choice.label, other.label))

    def _push(self, ref: str, choice: LabelSpot, others: tuple[str, ...], pushed_by: frozenset[str]) -> bool:
        before = dict(self.taken)
        for other in others:
            del self.taken[other]
        self.taken[ref] = choice
        if all(self.settle(other, pushed_by) for other in others):
            return True
        self.taken = before
        return False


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


def place_references(
    text: str,
    *,
    limits: SilkLimits | None = None,
    relaxed: Sequence[SilkLimits] = (),
    refs: Collection[str] | None = None,
) -> ReferencePlacement:
    """Every shown silkscreen reference of ``text`` moved beside its part (see the module text).

    Args:
        text: a ``.kicad_pcb`` text.
        limits: the clearances and the fab minimum; :class:`SilkLimits` by default.
        relaxed: limits tried in order for the references ``limits`` leave without a spot (:data:`RELAXED_LIMITS`).
            Only their ``own_margin`` and ``offsets`` count: the smallest height and stroke, the clearance and the
            edge are what the fab and the board ask for, and stay those of ``limits``.
        refs: the references to place; ``None`` places all. The others stay, and the placed ones keep clear of them. A
            reference several parts have means all of them; the name ``moved`` gives such a part means that one.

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
    labels = LabelPlaces(text, limits=limits, relaxed=relaxed, refs=refs)
    return labels.placed(labels.spots(texts_printed(labels.root)))


class LabelPlaces:
    """The reference labels of one board text and the spots each may take, asked for as often as texts are tried.

    Every spot is looked for once; :meth:`spots` then chooses among them for whatever is printed on the board.
    A label to place goes by its part's name, which is the reference unless several parts share it
    (:func:`~kicad_skill.domain.pcb.lint_support.part_names`).

    Attributes:
        root: the board's text, read.
        limits: the strict limits.
        standing: every label to place, where it stands, by its part's name.
        fixed: every other label with its reference, kept clear of where it stands.
    """

    def __init__(
        self,
        text: str,
        *,
        limits: SilkLimits | None = None,
        relaxed: Sequence[SilkLimits] = (),
        refs: Collection[str] | None = None,
    ) -> None:
        board = read_board(text)
        self.root = spans(text)
        names = part_names(board)
        items = (item for item in self.root.items if item.head == "footprint")
        self._shown: list[_Shown] = []
        self.fixed: list[tuple[str, SilkLabel]] = []
        # Both lists are the footprints in file order; a reference may stand for several of them.
        parts = zip(names, board.footprints, items, strict=True)
        for name, fp, item in sorted(parts, key=lambda part: natural(part[1].reference)):
            label, found = shown_reference(fp), reference_item(item)
            if label is None or found is None:
                continue
            if refs is None or not {name, fp.reference}.isdisjoint(refs):
                self._shown.append(_Shown(name, fp, label, found[0]))
            else:
                self.fixed.append((fp.reference, standing(label)))
        self.limits = strict = limits or SilkLimits()
        self._text = text
        self._tiers = (strict, *(replace(strict, own_margin=r.own_margin, offsets=r.offsets) for r in relaxed))
        self._area = _Board(board, names, self.root, strict)
        self._found: dict[tuple[int, str], tuple[LabelSpot, ...]] = {}
        self.standing = {one.name: standing(one.text) for one in self._shown}

    def spots(self, printed: Printed, *, smallest: bool = False) -> dict[str, LabelSpot]:
        """The spot each label gets with ``printed`` on the board; one that gets none is missing.

        Args:
            printed: the texts to keep off, where the board's own text does not hold them yet.
            smallest: every label at the smallest size it may be shrunk to, whatever size it has now.
        """
        # A reference with no spot keeps its place, so one placed before it may sit on it: run again with
        # the stuck ones held from the start until no new one gets stuck (the set only grows, within the
        # board's references, so this ends).
        stuck: frozenset[str] = frozenset()
        taken = self._take_spots(printed, stuck, smallest=smallest)
        while not (now := frozenset(ref for ref in self.standing if ref not in taken)) <= stuck:
            stuck |= now
            taken = self._take_spots(printed, stuck, smallest=smallest)
        return taken

    def without_spot(self, printed: Printed) -> list[str]:
        """The labels that get no spot with ``printed`` on the board; none when :meth:`spots` gives each one.

        Unlike :meth:`spots` it does not hold those labels where they stand while the others choose, so what it says
        does not follow from where any label stands now.
        """
        taken = self._take_spots(printed, frozenset(), smallest=False)
        return [ref for ref in self.standing if ref not in taken]

    def places(self, ref: str) -> tuple[SilkLabel, ...]:
        """Every place ``ref``'s label could stand at when it is at its smallest, the other labels left out."""
        (one,) = (one for one in self._shown if one.name == ref)
        least = _least(one, self._area.limits)
        choices = (choice for tier in range(len(self._tiers)) for choice in self._choices(tier, one))
        return tuple(choice.label for choice in choices if choice.spot.style == least)

    def placed(self, spots: Mapping[str, LabelSpot]) -> ReferencePlacement:
        """The board text with the labels at ``spots``, and what is to say about those without one."""
        placed = _written(self._text, self._shown, spots, self._tiers[-1])
        across = _across(self._area, self._shown, spots, [label for _, label in self.fixed])
        return replace(placed, across=across, not_read=self._area.room.not_read)

    def _take_spots(self, printed: Printed, stuck: frozenset[str], *, smallest: bool) -> dict[str, LabelSpot]:
        """The spot each reference gets; the ``stuck`` ones get none and are kept clear of where they stand."""
        held = [*(label for _, label in self.fixed), *(label for ref, label in self.standing.items() if ref in stuck)]
        chooser = _Chooser(self._area, held, {ref: [] for ref in self.standing}, {})
        clearance = self._area.limits.clearance
        for tier in range(len(self._tiers)):
            for one in self._shown:
                ref = one.name
                if ref in stuck or ref in chooser.taken:
                    continue
                free = (c for c in self._choices(tier, one) if not printed.crowds(c.label, clearance=clearance))
                least = _least(one, self._area.limits) if smallest else None
                chooser.choices[ref].extend(c for c in free if least is None or c.spot.style == least)
                chooser.settle(ref)
        return chooser.taken

    def _choices(self, tier: int, one: _Shown) -> tuple[LabelSpot, ...]:
        key = tier, one.name
        if key not in self._found:
            self._found[key] = tuple(_choices(self._area, one, self._tiers[tier]))
        return self._found[key]


@dataclass(frozen=True)
class _Shown:
    """A part whose reference shows: its name, the part, the text as it stands and the item that holds it."""

    name: str
    fp: FootprintView
    text: TextView
    item: Span


def _least(one: _Shown, limits: SilkLimits) -> _Style:
    """The smallest size ``one``'s label may have."""
    text = one.text
    *_, least = _sizes(_Style(text.size, text.pen, text.justify), limits, written=_font_written(one.item))
    return least


def _across(
    area: _Board, shown: Sequence[_Shown], taken: Mapping[str, LabelSpot], others: Sequence[SilkLabel]
) -> tuple[str, ...]:
    """The references without a spot whose ink, where it stays, lies on other silkscreen or another label."""
    stuck = {s.name: s.text for s in shown if s.name not in taken}
    labels = [("", label.box, label.side) for label in (*others, *(c.label for c in taken.values()))]
    labels += [(ref, text.ink.box, text_side(text)) for ref, text in stuck.items()]
    return tuple(
        ref
        for ref, text in stuck.items()
        if area.room.across_ink(text.ink, text_side(text))
        or any(r != ref and side is text_side(text) and not apart(text.ink.box, box) for r, box, side in labels)
    )


def _written(
    text: str, shown: Sequence[_Shown], taken: Mapping[str, LabelSpot], last: SilkLimits
) -> ReferencePlacement:
    edits: list[tuple[int, int, str]] = []
    moved: list[str] = []
    shrunk: list[str] = []
    left: list[str] = []
    findings: list[Finding] = []
    for one in shown:
        choice = taken.get(one.name)
        if choice is None:
            left.append(one.name)
            findings.append(_no_spot(one, last))
            continue
        edits.extend(_edits(one.item, one.fp, choice.spot))
        moved.append(one.name)
        if choice.spot.style.size != one.text.size:
            shrunk.append(one.name)
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return ReferencePlacement(text, tuple(moved), tuple(shrunk), tuple(findings), left=tuple(left))


def _no_spot(one: _Shown, limits: SilkLimits) -> Finding:
    return Finding(
        "reference-no-spot",
        "warning",
        f"{one.name}'s reference found no free spot within {limits.offsets[-1]:g} mm of the part that reads as "
        f"its own, even {limits.min_height:g} mm high; it stays where it was: make room next to the part or place "
        "it by hand (rule 30)",
        at(one.text.position),
        (one.fp.reference,),
    )
