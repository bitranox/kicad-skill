"""One text at one place: whether it can stand there, whose it reads as, and what the holes of the board do to it.

:class:`TextArea` is a board with everything a text has to look at. :meth:`TextArea.places` gives the places where a
word can stand on the board alone: it reads as its own part's or pad's and keeps clear of copper, silkscreen, parts and
the board's edge. :meth:`TextArea.takes` tells whether it can stand there with what is printed so far: it keeps
clear of that, and leaves each reference label (:class:`HeldLabel`) one of the places it can go to.
:mod:`kicad_skill.domain.pcb.board_texts` looks for the places, :mod:`kicad_skill.domain.pcb.table_place` for that of
the table.
"""

from __future__ import annotations

import math
from collections import defaultdict
from copy import copy
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Generic, TypeVar

from kicad_skill.domain.pcb.board_ink import grown
from kicad_skill.domain.pcb.connectors import is_edge_connector
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.lint_support import CONNECTOR_EDGE_DISTANCE, pad_sides
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.silk_label import TEXT_GAP, SilkLabel, crowded, crowds_text
from kicad_skill.domain.pcb.silk_room import Grid, apart, read_room
from kicad_skill.domain.pcb.text_holes import NO_CUT, Cut, Holes, lettering
from kicad_skill.domain.pcb.text_request import PinText
from kicad_skill.domain.pcb.texts import INK_SLACK

if TYPE_CHECKING:
    from collections.abc import Hashable, Iterable, Iterator, Mapping

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, PadView
    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.pcb.text_holes import Lettering
    from kicad_skill.domain.pcb.text_request import PartText, TextSide
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "ANGLES",
    "REACH",
    "HeldLabel",
    "PlacedText",
    "Taken",
    "TextArea",
    "TextKind",
    "Where",
    "Word",
    "body",
    "box_gap",
    "point_box",
    "union",
]

#: How far a text may stand from its pad's centre or its part, mm.
REACH = 12.0
#: The angles a text may lie at.
ANGLES = (0.0, 90.0)
_NEARER = 0.05  # how much nearer its own pad or part than any other a text has to be
_EPSILON = 1e-6
_DECIMALS = 4  # of a millimetre, in a written position

Where = tuple[Point, float, Side]
"""Where a text is tried: the middle of its ink, its angle and its side."""
_Item = TypeVar("_Item")


class TextKind(str, Enum):
    """What a text belongs to."""

    PIN = "pin"
    PART = "part"
    TABLE = "table"


@dataclass(frozen=True)
class PlacedText:
    """A text with its place.

    Attributes:
        kind: what it belongs to.
        of: the pad (``J1.1``) or part it names; ``table`` for a table's.
        text: what it says.
        side: the side it is on.
        anchor: its middle, or in a table where it starts, mm.
        angle: 0 or 90 degrees.
        ink: the box round its ink.
        over_via: it lies over a via the mask covers, whose rim may break the print.
        cut: the holes under its strokes.
        at_plug: it stands between its connector and the board's edge, where the plug or the cable hides it.
        pad: the centre of the pad it names; two pads of a part may share a number and a text.
    """

    kind: TextKind
    of: str
    text: str
    side: Side
    anchor: Point
    angle: float
    ink: Box
    over_via: bool = False
    at_plug: bool = False
    pad: Point | None = None
    cut: Cut = NO_CUT


@dataclass(frozen=True)
class HeldLabel:
    """A reference label and the places it can go to: the texts leave it one."""

    of: str
    places: tuple[SilkLabel, ...]


def box_gap(first: Box, second: Box) -> float:
    """How far two boxes are apart, 0 when they meet.

    Example:
        >>> box_gap(Box(0, 0, 1, 1), Box(4, 5, 6, 6)), box_gap(Box(0, 0, 2, 2), Box(1, 1, 3, 3))
        (5.0, 0.0)
    """
    dx = max(first.x0 - second.x1, 0.0, second.x0 - first.x1)
    dy = max(first.y0 - second.y1, 0.0, second.y0 - first.y1)
    return math.hypot(dx, dy)


def point_box(point: Point) -> Box:
    """The box that is only ``point``."""
    return Box(point.x, point.y, point.x, point.y)


def union(boxes: Iterable[Box]) -> Box:
    """The box round ``boxes``."""
    return Box.around(corner for box in boxes for corner in (Point(box.x0, box.y0), Point(box.x1, box.y1)))


@dataclass(frozen=True)
class Word:
    """A text to place: what it is, its part, its pad if it names one, and its strokes on each side at both angles."""

    kind: TextKind
    of: str
    text: str
    side: TextSide
    part: FootprintView
    pad: PadView | None
    strokes: Mapping[Side, tuple[Lettering, Lettering]]

    def ink(self, side: Side, angle: float) -> Box:
        """Its ink about its anchor."""
        return self.strokes[side][angle != 0].ink


class Taken:
    """What is printed so far, found by where it is."""

    def __init__(self, limits: SilkLimits) -> None:
        self._limits = limits
        self._reach = limits.clearance + INK_SLACK
        self._beside = max(1.0, self._reach / limits.min_height)
        self._grid: Grid[SilkLabel] = Grid()
        self.texts: list[SilkLabel] = []

    def add(self, *labels: SilkLabel) -> None:
        """``labels`` stand there from now on."""
        for label in labels:
            self._grid.add(label.box, label)
            self.texts.append(label)

    def crowd(self, label: SilkLabel) -> bool:
        """``label`` would read as one with something already there."""
        near = self._grid.near(grown(label.box, max(self._limits.min_height, self._reach)))
        return any(crowded(label, other, clearance=self._limits.clearance, beside=self._beside) for other in near)

    def meet(self, box: Box, side: Side) -> bool:
        """Something already there is nearer to ``box`` than the silk clearance."""
        return any(label.side is side for label in self._grid.near(grown(box, self._reach)))


class _Labels:
    """The places left for each reference label, found by where they are."""

    def __init__(self, held: Iterable[HeldLabel], limits: SilkLimits) -> None:
        self._clearance = limits.clearance
        self._held = tuple(held)
        self._places: Grid[tuple[int, int, SilkLabel]] = Grid()
        self._left: list[set[int]] = []
        self._of: list[str] = []
        self._reach = 0.0
        for number, one in enumerate(self._held):
            self._of.append(one.of)
            self._left.append(set(range(len(one.places))))
            for place, label in enumerate(one.places):
                self._places.add(label.box, (number, place, label))
                self._reach = max(self._reach, TEXT_GAP * label.height, limits.clearance + INK_SLACK)

    def without(self, texts: Iterable[SilkLabel]) -> tuple[str, ...]:
        """The labels ``texts`` would leave no place."""
        met = self._met(texts)
        return tuple(dict.fromkeys(self._of[number] for number, places in met.items() if places >= self._left[number]))

    def gap(self, of: str, box: Box) -> float:
        """How far the nearest place label ``of`` can go to is from ``box``, on whichever side it is."""
        return min(box_gap(place.box, box) for one in self._held if one.of == of for place in one.places)

    def give_way(self, texts: Iterable[SilkLabel]) -> None:
        """``texts`` stand there from now on."""
        for number, places in self._met(texts).items():
            self._left[number] -= places

    def _met(self, texts: Iterable[SilkLabel]) -> dict[int, set[int]]:
        met: defaultdict[int, set[int]] = defaultdict(set)
        for text in texts:
            for number, place, label in self._places.near(grown(text.box, max(self._reach, TEXT_GAP * text.height))):
                if place in self._left[number] and crowds_text(label, text, clearance=self._clearance):
                    met[number].add(place)
        return met


@dataclass(frozen=True)
class _Owner:
    """What a word's ink is measured against on one side.

    Attributes:
        reach_from: what the ink is at most :data:`REACH` from.
        pad: the centre of the pad named.
        rivals: the centres of the part's other pads.
        own: the part's body and the pad: the ink is nearer to one of them
        others: than to any of these, the bodies of the other parts.
        plug: where the plug or the cable of the part goes, if it is a connector at the board's edge.
    """

    reach_from: Box
    pad: Point | None
    rivals: tuple[Point, ...]
    own: tuple[Box, ...]
    others: tuple[Box, ...]
    plug: Box | None = None

    def has(self, ink: Box) -> bool:
        """A text with this ink reads as the word's own."""
        if box_gap(self.reach_from, ink) > REACH + _EPSILON:
            return False
        if self.pad is not None:
            x, y = ink.centre.x, ink.centre.y
            off = math.hypot(self.pad.x - x, self.pad.y - y) + _NEARER
            if any(math.hypot(rival.x - x, rival.y - y) < off for rival in self.rivals):
                return False
        off = min(box_gap(ink, box) for box in self.own) + _NEARER
        near = Box(ink.x0 - off, ink.y0 - off, ink.x1 + off, ink.y1 + off)
        return not any(
            box.x0 < near.x1 and near.x0 < box.x1 and box.y0 < near.y1 and near.y0 < box.y1 and box_gap(ink, box) < off
            for box in self.others
        )


class Replay(Generic[_Item]):
    """The items of ``source``, each worked out once, when it is first asked for, and given again after that.

    Example:
        >>> squares = Replay(print(n) or n * n for n in range(1, 4))
        >>> next(iter(squares)), [square for square in squares if square > 1]
        1
        2
        3
        (1, [4, 9])
    """

    def __init__(self, source: Iterator[_Item]) -> None:
        self._source, self._known = source, list[_Item]()

    def __iter__(self) -> Iterator[_Item]:
        yield from self._known
        at = len(self._known)
        while True:
            for item in self._known[at:]:  # another reader went on meanwhile
                at += 1
                yield item
            if at == len(self._known):
                try:
                    self._known.append(next(self._source))
                except StopIteration:
                    return


class TextArea:
    """The board with everything a text has to look at, each found by where it is.

    What the board itself says about a place never changes, so it is kept (:attr:`known`) for every :meth:`fresh` area.

    Attributes:
        outline: the board's edge; ``None`` when it has no closed one.
        limits: the board's silkscreen rules.
        room: what is on the board.
        holes: its drilled holes.
        known: the places worked out on the bare board, by what they were asked for with.
        taken: what is printed so far.
    """

    def __init__(self, board: BoardGeometry, root: Span, limits: SilkLimits) -> None:
        self.outline, self.limits = board.outline, limits
        self.room = read_room(board, root, clearance=limits.clearance, edge=limits.edge)
        self.holes = Holes(board)
        self.known: dict[Hashable, Replay[PlacedText]] = {}
        self._bodies: dict[Side, Grid[tuple[FootprintView, Box]]] = {side: Grid() for side in Side}
        for part in board.footprints:
            for side in Side:
                for box in _bodies(part, side):
                    self._bodies[side].add(box, (part, box))
        self._owners: dict[tuple[int, Side], _Owner] = {}
        self.taken = Taken(limits)
        self._labels = _Labels((), limits)
        self._over_parts = False

    def fresh(self, labels: Iterable[HeldLabel]) -> TextArea:
        """The board with nothing printed yet, and a place to leave for each of ``labels``."""
        area = copy(self)
        area.taken, area._labels = Taken(self.limits), _Labels(labels, self.limits)
        return area

    def without_labels(self) -> TextArea:
        """This area with no label to leave a place for."""
        area = copy(self)
        area._labels = _Labels((), self.limits)
        return area

    def over_parts(self) -> TextArea:
        """This area as if a text could stand under a part: to tell whether it is the parts that leave it no place."""
        area = copy(self)
        area._over_parts = True
        return area

    def word(self, asked: PinText | PartText, part: FootprintView, pad: PadView | None = None) -> Word:
        """The name of a ``pad`` of ``part``, or a text of the part itself, as a text to place."""
        kind, of = (TextKind.PIN, asked.pad) if isinstance(asked, PinText) else (TextKind.PART, asked.reference)
        size, pen = self.limits.min_height, self.limits.min_pen
        strokes: dict[Side, tuple[Lettering, Lettering]] = {}
        for side, justify in ((Side.FRONT, ()), (Side.BACK, ("mirror",))):
            level, turned = (lettering(asked.text, size, pen, justify, angle=angle) for angle in ANGLES)
            strokes[side] = (level, turned)
        return Word(kind, of, asked.text, asked.side, part, pad, strokes)

    def places(self, word: Word, asked: Hashable, tried: Iterable[Where]) -> Iterable[PlacedText]:
        """Those of ``tried`` where ``word`` can stand on the bare board; ``asked`` tells them from others tried for it.

        ``word`` has to live as long as the area.
        """
        key = id(word), asked, self._over_parts
        if key not in self.known:
            found = (self._on_the_board(word, where) for where in tried)
            self.known[key] = Replay(place for place in found if place is not None)
        return self.known[key]

    def _on_the_board(self, word: Word, where: Where) -> PlacedText | None:
        """``word`` with the middle of its ink at a place, and what is to say about it there.

        ``None`` when it cannot stand there whatever else is printed.
        """
        centre, angle, side = where
        strokes = word.strokes[side][angle != 0]
        own_ink = strokes.ink
        x = round(centre.x - (own_ink.x0 + own_ink.x1) / 2, _DECIMALS)
        y = round(centre.y - (own_ink.y0 + own_ink.y1) / 2, _DECIMALS)
        ink = Box(own_ink.x0 + x, own_ink.y0 + y, own_ink.x1 + x, own_ink.y1 + y)
        owner = self._owner(word, side)
        if not owner.has(ink) or not self.room.clear(ink, side):
            return None
        if not (self._over_parts or self.room.off_parts(ink, side)) or not self.room.on_board(ink):
            return None
        return PlacedText(
            *(word.kind, word.of, word.text, side, Point(x, y), angle, ink),
            over_via=self.room.over_via(ink, side),
            at_plug=owner.plug is not None and not apart(ink, owner.plug),
            pad=word.pad.centre if word.pad is not None else None,
            cut=self.holes.under(strokes, Point(x, y), side),
        )

    def takes(self, text: PlacedText, tried: Taken | None = None) -> bool:
        """``text`` stands clear of what is printed, and of ``tried``, and leaves each label a place."""
        label = self.label(text)
        if self.taken.crowd(label) or (tried is not None and tried.crowd(label)):
            return False
        return not self._labels.without((label, *(tried.texts if tried is not None else ())))

    def close(self, text: PlacedText, other: PlacedText) -> bool:
        """The two would read as one."""
        beside = Taken(self.limits)
        beside.add(self.label(other))
        return beside.crowd(self.label(text))

    def label(self, text: PlacedText) -> SilkLabel:
        """``text`` as the rule for two texts takes it."""
        return SilkLabel(text.ink, self.limits.min_height, text.angle == 0, text.side)

    def block(self, box: Box, side: Side) -> SilkLabel:
        """A piece of the table as the rule for two texts takes it."""
        return SilkLabel(box, self.limits.min_height, upright=True, side=side)

    def _owner(self, word: Word, side: Side) -> _Owner:
        key = id(word), side
        if key not in self._owners:
            self._owners[key] = self._measured(word, side)
        return self._owners[key]

    def _measured(self, word: Word, side: Side) -> _Owner:
        own = _bodies(word.part, side) or (word.part.courtyard_box,)
        whole = union(own) if word.pad is None else point_box(word.pad.centre)
        # A part further off than this is never nearer: the ink ends within its own length past REACH.
        ink = word.ink(side, 0.0)
        near = self._bodies[side].near(grown(whole, 2 * REACH + ink.width + ink.height + 1))
        others = tuple(dict.fromkeys(box for part, box in near if part is not word.part))
        plug = _plug_room(word.part, side, self.outline.box) if self.outline is not None else None
        if (pad := word.pad) is None:
            return _Owner(whole, None, (), own, others, plug)
        rivals = [rival.centre for rival in word.part.pads if rival.is_copper]
        rivals = [rival for rival in rivals if _far(rival, pad.centre) > _EPSILON]
        return _Owner(
            reach_from=whole,
            pad=pad.centre,
            rivals=tuple(sorted(rivals, key=lambda rival: _far(rival, pad.centre))),
            own=(*own, pad.outline.box),
            others=others,
            plug=plug,
        )

    def free(self, square: Box, side: Side) -> bool:
        """There is room for a piece of the table on ``square``."""
        return self.room.free(square, side) and not self.taken.meet(square, side)

    def labels_without_place(self, texts: Iterable[SilkLabel]) -> tuple[str, ...]:
        """The reference labels that would have no place left with ``texts`` on the board."""
        return self._labels.without(texts)

    def label_gap(self, of: str, point: Point) -> float:
        """How near to ``point`` the reference label ``of`` can stand, mm."""
        return self._labels.gap(of, point_box(point))

    def keep(self, *labels: SilkLabel) -> None:
        """``labels`` stand there from now on."""
        self.taken.add(*labels)
        self._labels.give_way(labels)


def _far(first: Point, second: Point) -> float:
    return math.hypot(first.x - second.x, first.y - second.y)


def _bodies(part: FootprintView, side: Side) -> tuple[Box, ...]:
    """What of ``part`` is on ``side``: what it covers there, on the other side also the box round its through pads."""
    covers = tuple(outline.box for outline in part.covers(side))
    if part.side is side:
        return covers
    through = [pad.outline.box for pad in part.pads if pad.drill is not None and side in pad_sides(pad)]
    return (*covers, union(through)) if through else covers


def _plug_room(part: FootprintView, side: Side, board: Box) -> Box | None:
    """The strip between a connector and the edge it stands at, on its own side: its plug or cable goes there.

    ``None`` for a part that takes none from outside the board, or stands further off. The edge is the one the row of
    pads lies along, else the nearest. ``board`` is the box round the board: an edge cut back from it is not seen.
    """
    if part.side is not side or not is_edge_connector(part):
        return None
    own, pads = body(part, side), Box.around(pad.centre for pad in part.pads) if part.pads else part.courtyard_box
    level = pads.width > pads.height
    strips = {
        (not level, own.y0 - board.y0): Box(own.x0, board.y0, own.x1, own.y0),
        (not level, board.y1 - own.y1): Box(own.x0, own.y1, own.x1, board.y1),
        (level, own.x0 - board.x0): Box(board.x0, own.y0, own.x0, own.y1),
        (level, board.x1 - own.x1): Box(own.x1, own.y0, board.x1, own.y1),
    }
    near = [key for key in strips if key[1] <= CONNECTOR_EDGE_DISTANCE]
    return strips[min(near)] if near else None


def body(part: FootprintView, side: Side) -> Box:
    """The box round what of ``part`` is on ``side``; round its courtyard when nothing is."""
    return union(_bodies(part, side) or (part.courtyard_box,))
