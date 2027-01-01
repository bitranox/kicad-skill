"""Where the names of pins, the texts of parts and a table go on a board's silkscreen.

:func:`place_texts` takes the words and sides of a :class:`~kicad_skill.domain.pcb.text_request.TextsRequest` and finds
the places. Every text has one size, the smallest the board's rules allow, and lies at 0 or 90 degrees. It stands only
where :mod:`kicad_skill.domain.pcb.silk_room` finds room. Texts keep the distances labels keep from each other
(:func:`~kicad_skill.domain.pcb.silk_label.crowded`): a text height along the line they are read, a third of one between
lines. A reference label gives way: a text only leaves each one the caller names (:class:`HeldLabel`) one of the places
it can go to.

**Holes.** Of the free places of a text, the one with the fewest drilled holes under its strokes wins
(:mod:`kicad_skill.domain.pcb.text_holes`), then the nearest. One with a hole in the middle of a minus, a dot, a plus or
a slash is taken only when no other is free, and is marked (:attr:`PlacedText.cut`). The places tried lie :data:`STEP`
apart. A hole of a common 0.3 mm via blocks a strip 0.45 mm wide for a 0.15 mm pen, vias stand 2 mm and more apart, and
between two strokes of a letter such a hole has a tenth of a millimetre or two to lie in: a coarser raster steps over
that. The search starts at the nearest place and ends at the first without a hole, so it looks at every place within
reach only when each of them has one.

**Whose text it is.** A text's ink is nearer its own part (or the pad it names) than any other part on that side, those
without texts and mounting holes included, or it would read as theirs. A part's body is what it covers on its own side;
on the other side it is the box round its through pads and what the footprint draws there, and a part without either is
not there.

**Never under a part.** What :meth:`~kicad_skill.domain.pcb.geometry.FootprintView.covers` gives hides a text once the
part is fitted, so no text stands there, its own part's included. One that finds no other place is not printed on that
side, and :attr:`NotPlaced.reason` names the part. A plug or a cable hides print only while it is in, and no footprint
says how large it is. So the strip between a connector and the board's edge it stands at is taken only when no other
place is free, and marked (:attr:`PlacedText.at_plug`); a hole in the middle of a sign is worse than that, any other
hole is not.

**Pins** come first. A name's ink is at most :data:`REACH` from its pad's centre, its middle is nearer that pad than
any other of the part. The names of a part stand in one line along one side of it if they all fit there; wide ones slide
along it, each still reaching its pad. Otherwise, or when every such line has a hole under it that single places avoid,
each takes its best place, at whichever of the two angles more of them find one, or each at its own when that places
more.

**Parts** come next: the text stands at most :data:`REACH` from its part, further out than the names of its pins.

**The table** comes last (:mod:`kicad_skill.domain.pcb.table_place`).

**What finds no place** then goes first of its kind, the table before all, and everything is placed again round it. That
result stands when more find a place.

The search is bounded by the number of texts, places and squares, and two runs on one board find the same places.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from itertools import chain, groupby, product
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.connectors import is_connector
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.silk import LABEL_SIDES, sides_toward
from kicad_skill.domain.pcb.table_place import STEP, place_table
from kicad_skill.domain.pcb.text_area import (
    ANGLES,
    REACH,
    HeldLabel,
    PlacedText,
    Taken,
    TextArea,
    TextKind,
    Word,
    body,
    point_box,
    union,
)
from kicad_skill.domain.pcb.text_holes import NO_CUT
from kicad_skill.domain.pcb.text_request import TextSide, TextTable, resolved
from kicad_skill.domain.pcb.text_table import drawn_table

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, PadView
    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.pcb.table_place import PlacedTable
    from kicad_skill.domain.pcb.text_holes import Cut
    from kicad_skill.domain.pcb.text_request import NamedPad, ResolvedTexts, TextsRequest
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "REACH",
    "HeldLabel",
    "LabelInTheWay",
    "NotPlaced",
    "PlacedText",
    "TextKind",
    "TextPlacer",
    "TextPlan",
    "place_texts",
]

_FIRST = 0.25  # how near a text's ink stands to a pad or a part, mm
_BETWEEN = (0.15, 0.05)  # how near it goes to its part where it has no place further off, mm
_EPSILON = 1e-6
_OVER_VIA = 0.25  # what a covered via under a name costs in a line, as the square of a slide, mm
_FLAWLESS = (False, 0, 0)
_ROUNDS = 3  # how often all is placed again with what found no place going first
_Of = tuple[TextKind, str]  # what a text belongs to, and which one
_Cost = tuple["Cut", float]  # of a name in a line: the holes under it, and how far it slid
_Flaw = tuple[bool, int, int]  # a hole in a sign, how many texts stand where a plug goes, how many holes


@dataclass(frozen=True)
class LabelInTheWay:
    """A reference label a text would leave no place, and how near to the text's pad it can stand (mm)."""

    of: str
    gap: float


@dataclass(frozen=True)
class NotPlaced:
    """A text or the table that found no room.

    Attributes:
        kind: what it belongs to.
        of: the pad or part it names; ``table`` for the table.
        text: what it says; empty for the table.
        side: the side asked for (``any``: neither has room).
        reason: why.
        other_side_has_room: there is room for it on the other side, everything else placed.
        labels: the reference labels that would have no place left with it where there is room otherwise.
        ways: of the name of a pin, the labels that would have no place left with it, for each choice of them its places
            offer; none with the label of its own part.
    """

    kind: TextKind
    of: str
    text: str
    side: TextSide
    reason: str
    other_side_has_room: bool
    labels: tuple[str, ...] = ()
    ways: tuple[tuple[LabelInTheWay, ...], ...] = ()


@dataclass(frozen=True)
class TextPlan:
    """Every place found, and what found none.

    Attributes:
        resolved: the pads and parts of the request.
        texts: the names of pins, then the texts of parts.
        table: the table, when it was asked for and found room.
        not_placed: what found no room.
        not_read: silkscreen and mask items whose ink is unknown; a text may lie on one.
    """

    resolved: ResolvedTexts
    texts: tuple[PlacedText, ...] = ()
    table: PlacedTable | None = None
    not_placed: tuple[NotPlaced, ...] = ()
    not_read: tuple[str, ...] = ()


def place_texts(board: BoardGeometry, root: Span, request: TextsRequest, limits: SilkLimits) -> TextPlan:
    """The places for ``request`` on ``board``, whose text ``root`` is, whatever its reference labels lose by it.

    Raises:
        TextsError: the request cannot be done on this board (every reason named), or the board is too large to look
            for the table's place.
        FrameError: a coordinate or a size of a drawing is not a number.
    """
    return TextPlacer(board, root, request, limits).plan()


class TextPlacer:
    """The texts of one request on one board, placed as often as the labels to leave a place for change.

    Raises:
        TextsError, FrameError: as :func:`place_texts`.
    """

    def __init__(self, board: BoardGeometry, root: Span, request: TextsRequest, limits: SilkLimits) -> None:
        self._found, self._table = resolved(request, board), request.table
        self._area = area = TextArea(board, root, limits)
        self._pins = [
            [area.word(pin.asked, part, pin.pad) for pin in pins]
            for part, pins in groupby(self._found.pins, key=lambda pin: pin.part)
        ]
        self._parts = [area.word(asked, part) for asked, part in self._found.parts]

    def plan(self, labels: Iterable[HeldLabel] = ()) -> TextPlan:
        """The places that leave each of ``labels`` one of its own.

        Raises:
            TextsError: the board is too large to look for the table's place.
        """
        held, first = tuple(labels), frozenset[_Of]()
        best = plan = self._placed(self._area.fresh(held), first)
        for _ in range(_ROUNDS):
            lost = {one.which for one in plan.missing}
            if lost <= first:
                break
            first |= lost
            plan = self._placed(self._area.fresh(held), first)
            best = min((best, plan), key=lambda tried: (len(tried.missing), tried.table is None))
        not_placed = tuple(one.named(best.texts) for one in best.missing)
        return TextPlan(self._found, tuple(best.texts), best.table, not_placed, self._area.room.not_read)

    def _placed(self, area: TextArea, first: frozenset[_Of]) -> _Try:
        """The places on ``area``: the table, the parts with names and the texts of parts in ``first`` before others."""
        missing: list[_Missing] = []
        asked, table_first = self._table, (TextKind.TABLE, "table") in first
        table = _table(area, asked, missing) if asked is not None and table_first else None
        if table is not None:
            area.keep(area.block(table.box, table.side))
        names = {
            n: _pin_names(area, self._pins[n], missing)
            for n in _in_turn([any((TextKind.PIN, word.of) in first for word in words) for words in self._pins])
        }
        texts = [text for n in sorted(names) for text in names[n]]
        around = {side: _names_by_part(texts, self._found.pins, side) for side in Side}
        beside = {
            n: _part_text(area, self._parts[n], around, missing)
            for n in _in_turn([(TextKind.PART, word.of) in first for word in self._parts])
        }
        texts += [text for n in sorted(beside) for text in beside[n]]
        if asked is not None and not table_first:
            table = _table(area, asked, missing)
        return _Try(texts, table, missing)


@dataclass(frozen=True)
class _Try:
    """What one order of the texts gives."""

    texts: Sequence[PlacedText]
    table: PlacedTable | None
    missing: Sequence[_Missing]


def _in_turn(first: Sequence[bool]) -> list[int]:
    """The numbers of those marked in ``first``, then of the others, each in their order.

    Example:
        >>> _in_turn([False, True, False, True])
        [1, 3, 0, 2]
    """
    return sorted(range(len(first)), key=lambda n: not first[n])


# --- pins ---


def _pin_names(area: TextArea, words: Sequence[Word], missing: list[_Missing]) -> list[PlacedText]:
    """The names of one part's pins on the front, then on the back with those of ``any`` the front had no room for."""
    placed: list[PlacedText] = []
    left: list[Word] = []
    for side in Side:
        here = [w for w in words if side in w.side.sides and (w.side is not TextSide.ANY or side is Side.FRONT)]
        here += left
        found = _pins_on(area, here, side)
        area.keep(*(area.label(text) for text in found.values()))
        placed += (found[number] for number in sorted(found))
        without = [word for place, word in enumerate(here) if place not in found]
        left = [word for word in without if word.side is TextSide.ANY and side is Side.FRONT]
        missing += [_Missing(area, word, side) for word in without if word not in left]
    return placed


def _pins_on(area: TextArea, words: Sequence[Word], side: Side) -> dict[int, PlacedText]:
    """The places of ``words`` on ``side``, by their number: all in one line, or each its own at one angle.

    A line without a hole under it wins. One with holes gives way to places of their own with fewer.
    """
    if not words:
        return {}
    line = dict(enumerate(_in_line(area, words, side)))
    if line and _flaw(line.values()) == _FLAWLESS:
        return line
    order = range(len(words))
    best = _better([line, *(_each_nearest(area, words, side, (angle,), order) for angle in ANGLES)])
    if len(best) < len(words):  # those without a place choose first now, the others round them
        order = sorted(order, key=lambda number: number in best)
        best = _better([best, *(_each_nearest(area, words, side, (angle,), order) for angle in ANGLES)])
    if len(best) < len(words):
        best = _better([best, _each_nearest(area, words, side, ANGLES, order)])
    return best


def _better(tries: Iterable[dict[int, PlacedText]]) -> dict[int, PlacedText]:
    """The first of ``tries`` with the most names, and among those the least flaws."""
    return min(tries, key=lambda found: (-len(found), _flaw(found.values())))


def _flaw(texts: Iterable[PlacedText]) -> _Flaw:
    """What is wrong with the places of ``texts``. Less is better."""
    at_plug, cut = 0, NO_CUT
    for text in texts:
        at_plug, cut = at_plug + text.at_plug, cut + text.cut
    return cut.sign, at_plug, cut.holes


def _best(area: TextArea, places: Iterable[PlacedText], tried: Taken | None = None) -> PlacedText | None:
    """The first of ``places`` without a flaw that ``area`` takes, else the first of those with the least."""
    best: tuple[_Flaw, PlacedText] | None = None
    for place in places:
        flaw = _flaw((place,))
        if (best is None or flaw < best[0]) and area.takes(place, tried):
            best = flaw, place
            if flaw == _FLAWLESS:
                break
    return best[1] if best is not None else None


def _in_line(area: TextArea, words: Sequence[Word], side: Side) -> tuple[PlacedText, ...]:
    """Every name in one line along one side of the part: the nearest of those with the fewest holes under them.

    Only where there is none from :data:`_FIRST` on may it stand nearer: a narrow row beside the part is free there.
    """
    part = words[0].part
    base = body(part, side)
    ways = _ways(area, part, base)
    best: tuple[_Flaw, tuple[PlacedText, ...]] | None = None
    for offset, angle, way in chain(product(_offsets(), ANGLES, ways), product(_BETWEEN, ANGLES, ways)):
        if best is not None and offset < _FIRST:
            break
        line = _line(area, words, side, (base, offset, way, angle))
        if not line:
            continue
        flaw = _flaw(line)
        if best is None or flaw < best[0]:
            best = flaw, line
        if flaw == _FLAWLESS:
            break
    return best[1] if best is not None else ()


def _ways(area: TextArea, part: FootprintView, base: Box) -> tuple[str, ...]:
    """The sides of the part to try: of a connector the one facing the middle of the board first."""
    if area.outline is None or not is_connector(part):
        return LABEL_SIDES
    return sides_toward(base, area.outline.box.centre)


def _line(
    area: TextArea, words: Sequence[Word], side: Side, where: tuple[Box, float, str, float]
) -> tuple[PlacedText, ...]:
    """The names of ``words`` in the line ``where`` (body, distance, way, angle); empty when they do not all fit in it.

    They stand in the order of their pads, with as few holes under them as they can, then as near to their pads: the
    squares of how far each slid along the line (mm) add up to the least, a covered via under one counting as much as
    sliding it half a millimetre. Names read along the line share its baseline. A line that would leave a reference
    label no place is looked for again with every name leaving them one.
    """
    level = where[2] in {"above", "below"}
    near = _near_edge([word.ink(side, where[3]) for word in words], where[2], shared=level is (where[3] == 0))
    order = sorted(range(len(words)), key=lambda n: _pad(words[n]).centre.x if level else _pad(words[n]).centre.y)
    spots: list[list[tuple[_Cost, PlacedText]]] = []
    for number in order:
        spots.append(list(_along(area, words[number], side, where, near[number])))
        if not spots[-1]:
            return ()
    line = _cheapest(area, spots, heeding=False)
    if _loses_a_label(area, line):
        line = _cheapest(area, spots, heeding=True)
    return tuple(text for _, text in sorted(zip(order, line, strict=False), key=lambda pair: pair[0]))


def _cheapest(
    area: TextArea, spots: Iterable[Sequence[tuple[_Cost, PlacedText]]], *, heeding: bool
) -> tuple[PlacedText, ...]:
    """One of ``spots`` for each name so that no two read as one, at the least cost; empty when there is no such line.

    ``heeding``: the names together leave every reference label a place. Of the lines to one spot only the cheapest is
    kept, so a dearer one that would leave a label more room further on is not found.
    """
    ways: list[tuple[_Cost, tuple[PlacedText, ...]]] = [((NO_CUT, 0.0), ())]
    for places in spots:
        found: list[tuple[_Cost, tuple[PlacedText, ...]]] = []
        for cost, spot in places:
            for before, line in ways:
                if line and area.close(line[-1], spot):
                    continue
                if heeding and _loses_a_label(area, (*line, spot)):
                    continue
                found.append(((before[0] + cost[0], before[1] + cost[1]), (*line, spot)))
                break
        if not found:
            return ()
        ways = sorted(found, key=lambda way: way[0])
    return ways[0][1]


def _loses_a_label(area: TextArea, texts: Iterable[PlacedText]) -> bool:
    """``texts`` together would leave a reference label no place."""
    return bool(area.labels_without_place([area.label(text) for text in texts]))


def _near_edge(inks: Sequence[Box], way: str, *, shared: bool) -> list[float]:
    """From the middle of each ink to its line's edge at the part, ``way`` off it; ``shared``: with one baseline."""
    edges = {
        "above": [ink.y1 for ink in inks],
        "below": [-ink.y0 for ink in inks],
        "left": [ink.x1 for ink in inks],
        "right": [-ink.x0 for ink in inks],
    }[way]
    middles = [ink.centre.y if way in {"above", "below"} else ink.centre.x for ink in inks]
    sign = 1 if way in {"above", "left"} else -1
    return [(max(edges) if shared else edge) - sign * at for edge, at in zip(edges, middles, strict=True)]


def _along(
    area: TextArea, word: Word, side: Side, where: tuple[Box, float, str, float], near: float
) -> Iterator[tuple[_Cost, PlacedText]]:
    """Every place for ``word`` in the line ``where`` that still reaches its pad, each with its cost.

    ``near`` is how far the middle of its ink is from the line's edge at the part.
    """
    base, offset, way, angle = where
    ink, pad, box = word.ink(side, angle), _pad(word).centre, _pad(word).outline.box
    level = way in {"above", "below"}
    x = base.x0 - offset - near if way == "left" else base.x1 + offset + near
    y = base.y0 - offset - near if way == "above" else base.y1 + offset + near
    reach = (ink.width + box.width if level else ink.height + box.height) / 2
    middles = (Point(pad.x + slide, y) if level else Point(x, pad.y + slide) for slide in _slides(reach))
    for place in area.places(word, (where, near, side), ((middle, angle, side) for middle in middles)):
        if area.takes(place):
            slide = place.ink.centre.x - pad.x if level else place.ink.centre.y - pad.y
            yield (place.cut, round(slide * slide + _OVER_VIA * place.over_via, 6)), place


def _pad(word: Word) -> PadView:
    if word.pad is None:
        raise ValueError(f"{word.of} names no pad")
    return word.pad


def _each_nearest(
    area: TextArea, words: Sequence[Word], side: Side, angles: Sequence[float], order: Iterable[int]
) -> dict[int, PlacedText]:
    """Each name's best place at one of ``angles``, one after the other in ``order``, by the number of the word."""
    tried, found = Taken(area.limits), dict[int, PlacedText]()
    for number in order:
        at_each = (_nearest_pin(area, words[number], side, angle, tried) for angle in angles)
        if (text := min(filter(None, at_each), key=lambda one: _flaw((one,)), default=None)) is not None:
            tried.add(area.label(text))
            found[number] = text
    return found


def _nearest_pin(area: TextArea, word: Word, side: Side, angle: float, tried: Taken | None = None) -> PlacedText | None:
    """The best place for one name at ``angle``: of those with the least flaws the nearest."""
    return _best(area, _pin_places(area, word, side, angle), tried)


def _pin_places(area: TextArea, word: Word, side: Side, angle: float) -> Iterable[PlacedText]:
    """The places round its pad for one name at ``angle``, nearest first."""
    base, ink = point_box(_pad(word).centre), word.ink(side, angle)
    tried_at = ((centre, angle, side) for offset in _offsets() for centre in _ring(base, ink, offset))
    return area.places(word, (side, angle), tried_at)


def _offsets() -> Iterator[float]:
    """The distances tried, nearest first, up to :data:`REACH`."""
    return (_FIRST + step * STEP for step in range(int((REACH - _FIRST) / STEP + _EPSILON) + 1))


def _ring(base: Box, ink: Box, offset: float) -> list[Point]:
    """Where the middle of ``ink`` can go ``offset`` off ``base``, on each side the middle first, then further along."""
    centre, wide, high = base.centre, ink.width / 2, ink.height / 2
    across = _slides(base.width / 2 + offset + wide)
    along = _slides(base.height / 2 + offset + high)
    spots = [
        (abs(d), Point(centre.x + d, y)) for y in (base.y0 - offset - high, base.y1 + offset + high) for d in across
    ]
    spots += [
        (abs(d), Point(x, centre.y + d)) for x in (base.x0 - offset - wide, base.x1 + offset + wide) for d in along
    ]
    return [point for _, point in sorted(spots, key=lambda spot: spot[0])]


def _slides(most: float) -> list[float]:
    steps = int(most / STEP)
    return [n * STEP for n in range(-steps, steps + 1)]


# --- parts ---


def _names_by_part(texts: Iterable[PlacedText], pins: Iterable[NamedPad], side: Side) -> dict[int, list[Box]]:
    """The ink of the pin names on ``side``, by the part they belong to."""
    parts = {pin.asked.pad: pin.part for pin in pins}
    found: dict[int, list[Box]] = {}
    for text in texts:
        if text.side is side:
            found.setdefault(id(parts[text.of]), []).append(text.ink)
    return found


def _part_text(
    area: TextArea, word: Word, names: Mapping[Side, Mapping[int, list[Box]]], missing: list[_Missing]
) -> list[PlacedText]:
    """The part's text on each side asked for."""
    placed: list[PlacedText] = []
    for side in word.side.sides:
        found = _nearest_part(area, word, side, names[side].get(id(word.part), []))
        if found is not None:
            area.keep(area.label(found))
            placed.append(found)
            if word.side is TextSide.ANY:
                return placed
        elif word.side is not TextSide.ANY or side is Side.BACK:
            missing.append(_Missing(area, word, side, {on: names[on].get(id(word.part), []) for on in Side}))
    return placed


def _nearest_part(area: TextArea, word: Word, side: Side, names: Sequence[Box]) -> PlacedText | None:
    """The best place beside the part, further out than ``names``: of those with the fewest holes, the nearest.

    Only where there is none from :data:`_FIRST` on may it stand nearer: a narrow gap beside the part is free there.
    """
    base = union((body(word.part, side), *names))
    for near, offsets in ((False, _offsets()), (True, _BETWEEN)):
        places = (
            (centre, angle, side)
            for offset in offsets
            for angle in ANGLES
            for centre in _ring(base, word.ink(side, angle), offset)
        )
        if (found := _best(area, area.places(word, (side, base, near), places))) is not None:
            return found
    return None


# --- the table ---


def _table(area: TextArea, asked: TextTable, missing: list[_Missing]) -> PlacedTable | None:
    for side in asked.side.sides:
        if (found := place_table(area, asked, side)) is not None:
            return found
    missing.append(_Missing(area, asked, asked.side.sides[-1]))
    return None


# --- what found no room ---


@dataclass(frozen=True)
class _Missing:
    """A text or the table that found no place on ``side``, with the pin names its part has on each."""

    area: TextArea
    what: Word | TextTable
    side: Side
    names: Mapping[Side, Sequence[Box]] = field(default_factory=dict[Side, "Sequence[Box]"])

    @property
    def which(self) -> _Of:
        """What it belongs to, and which one."""
        what = self.what
        return (TextKind.TABLE, "table") if isinstance(what, TextTable) else (what.kind, what.of)

    def named(self, placed: Sequence[PlacedText]) -> NotPlaced:
        """What the caller is told, once everything else has its place."""
        what, side = self.what, self.what.side
        where = "either side" if side is TextSide.ANY else f"the {self._word_for(self.side)}"
        asked = side if side is TextSide.ANY else TextSide(self._word_for(self.side))
        if isinstance(what, TextTable):
            reason = self._no_rectangle(what, where)
            elsewhere = side is not TextSide.ANY and self._elsewhere()
            return NotPlaced(TextKind.TABLE, "table", "", asked, reason, elsewhere, self._labels_in_the_way())
        thing = "pad" if what.kind is TextKind.PIN else "part"
        there = any((text.kind, text.of, text.text) == (what.kind, what.of, what.text) for text in placed)
        room = side is not TextSide.ANY and (there or (side is not TextSide.BOTH and self._elsewhere()))
        reason = f"no free place within {REACH:g} mm of {thing} {what.of} on {where}{self._under_what()}"
        ways = self._ways_past_labels(what) if what.kind is TextKind.PIN else ()
        return NotPlaced(what.kind, what.of, what.text, asked, reason, room, self._labels_in_the_way(), ways)

    @staticmethod
    def _word_for(side: Side) -> str:
        return "front" if side is Side.FRONT else "back"

    def _no_rectangle(self, table: TextTable, where: str) -> str:
        if self.area.outline is None:
            return "the board has no closed outline to find the middle of"
        drawing = drawn_table(table.groups, self.area.limits, self.side)
        return f"no free rectangle of {drawing.width:.1f} x {drawing.height:.1f} mm on {where}"

    def _labels_in_the_way(self) -> tuple[str, ...]:
        """The labels that would lose their last place to it; none when there is no place for it either way."""
        bare = replace(self, area=self.area.without_labels())
        if (found := bare._place_on(self.side)) is None:
            return ()
        return self.area.labels_without_place([self.area.label(text) for text in found])

    def _ways_past_labels(self, word: Word) -> tuple[tuple[LabelInTheWay, ...], ...]:
        """Which labels would have to go for the name of a pin: each set of them its places offer, once."""
        area, bare, pad = self.area, self.area.without_labels(), _pad(word).centre
        sides = word.side.sides if word.side is TextSide.ANY else (self.side,)
        ways = dict.fromkeys(
            area.labels_without_place([area.label(place)])
            for side, angle in product(sides, ANGLES)
            for place in _pin_places(area, word, side, angle)
            if bare.takes(place)
        )
        return tuple(
            tuple(LabelInTheWay(ref, area.label_gap(ref, pad)) for ref in way)
            for way in ways
            if word.part.reference not in way
        )

    def _under_what(self) -> str:
        """That the parts leave it no place, and which, where it would have one on the board without them."""
        sides = self.what.side.sides if self.what.side is TextSide.ANY else (self.side,)
        for side in sides:
            if replace(self, area=self.area.without_labels())._place_on(side) is not None:
                return ""  # a label is in the way there, not a part
        bare = replace(self, area=self.area.without_labels().over_parts())
        for side in sides:
            if found := bare._place_on(side):
                over = dict.fromkeys(ref for text in found for ref in self.area.room.parts_over(text.ink, side))
                return f": the only free ones lie under {', '.join(over)}, hidden once the board is fitted"
        return ""

    def _elsewhere(self) -> bool:
        """There is a place on the other side."""
        return self._place_on(Side.BACK if self.side is Side.FRONT else Side.FRONT) is not None

    def _place_on(self, side: Side) -> tuple[PlacedText, ...] | None:
        """A place on ``side`` with everything else placed: its text, or those of the table."""
        area, what = self.area, self.what
        if isinstance(what, TextTable):
            table = place_table(area, what, side)
            return table.texts if table is not None else None
        if what.kind is TextKind.PART:
            found = _nearest_part(area, what, side, self.names[side])
        else:
            found = next(filter(None, (_nearest_pin(area, what, side, angle) for angle in ANGLES)), None)
        return (found,) if found is not None else None
