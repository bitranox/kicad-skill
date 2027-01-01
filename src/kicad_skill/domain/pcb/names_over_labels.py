"""Which reference labels are hidden so that the name of a pin gets a place.

A person at the board needs the name of a pin; the reference of a part also stands on the fabrication drawing. So where
neither the name nor a label can go anywhere else, the label is hidden. Only the name of a pin does that: the text of a
part and the table stay off instead, and the label of the part whose pin is named always stays.

**Which ones.** First those of parts nobody looks for on the finished board: the label of a connector, jumper or switch
(:func:`~kicad_skill.domain.pcb.connectors.is_looked_for`), or of another part with a named pin, goes only when hiding
others does not make the room, even when that hides more of them. Then as few as possible, then those that can stand
nearest to the pin.

Hiding a label lets every text choose again, and a choice may cost another text its place. So each choice of labels is
tried on the whole board, and taken only when the name of one more pin has a place and no text lost its own. A further
search from the result finds nothing more, so a second run on the board changes nothing: it starts with those labels
hidden, and where the others stand by then does not count (:mod:`kicad_skill.domain.pcb.texts_and_labels`).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from heapq import heappop, heappush
from itertools import islice
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar

from kicad_skill.domain.pcb.text_area import TextKind
from kicad_skill.domain.pcb.text_request import TextSide

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.board_texts import NotPlaced, TextPlan

__all__ = ["HiddenLabel", "NamesFirst", "Planned", "names_first"]

#: The most choices of labels tried before a board is left as it is. Each places every text again.
_TRIES = 12


class Planned(Protocol):
    """A board with its texts placed."""

    @property
    def plan(self) -> TextPlan:
        """The places of the texts."""
        ...


_Board = TypeVar("_Board", bound=Planned)


@dataclass(frozen=True)
class HiddenLabel:
    """A reference label hidden for the name of a pin: the pad, the name, and the side the name asked for."""

    of: str
    pad: str
    text: str
    side: TextSide


@dataclass(frozen=True)
class NamesFirst(Generic[_Board]):
    """The board with the names of pins placed, and the labels hidden for them in the order of their references."""

    board: _Board
    hidden: tuple[HiddenLabel, ...]


@dataclass(frozen=True)
class _Cause:
    """The name a label is hidden for, and how near to its pad the label can stand."""

    name: NotPlaced
    gap: float


_Hidden = dict[str, _Cause]
_Cost = tuple[int, int, float, tuple[str, ...]]
_Which = tuple[TextKind, str, str, TextSide]


def names_first(
    place: Callable[[frozenset[str]], _Board], *, never: Collection[str] = (), looked_for: Collection[str] = ()
) -> NamesFirst[_Board]:
    """The texts placed by ``place``, with labels hidden where a pin's name finds no place otherwise.

    Args:
        place: places every text on the board with the labels of these references hidden; the same for the same ones.
        never: references whose label is not hidden.
        looked_for: references of the parts a person looks for, whose label is hidden last.
    """
    return _Search(place, frozenset(never), frozenset(looked_for)).run()


class _Search(Generic[_Board]):
    """The boards tried so far, each placed once."""

    def __init__(
        self, place: Callable[[frozenset[str]], _Board], never: frozenset[str], looked_for: frozenset[str]
    ) -> None:
        self._place, self._never, self._looked_for = place, never, looked_for
        self._tried: dict[frozenset[str], _Board] = {}

    def run(self) -> NamesFirst[_Board]:
        """Hides until no choice of labels gives one more name a place, then shows those not needed after all."""
        hidden: _Hidden = {}
        # Each round places a name more, and _needed only drops labels, so this ends.
        while (better := next(self._better(hidden), None)) is not None:
            hidden = self._needed(better)
        board = self._on(hidden)
        labels = (HiddenLabel(ref, one.name.of, one.name.text, one.name.side) for ref, one in hidden.items())
        return NamesFirst(board, tuple(sorted(labels, key=lambda label: label.of)))

    def _on(self, hidden: Collection[str]) -> _Board:
        key = frozenset(hidden)
        if key not in self._tried:
            self._tried[key] = self._place(key)
        return self._tried[key]

    def _better(self, hidden: _Hidden) -> Iterator[_Hidden]:
        """The choices of labels that place the name of one more pin than ``hidden``, the best first."""
        before = self._on(hidden).plan
        for tried in islice(self._choices(hidden), _TRIES):
            if gained := _gained(before, self._on(tried).plan):
                yield {**{ref: _told(cause, gained) for ref, cause in tried.items()}, **hidden}

    def _choices(self, hidden: _Hidden) -> Iterator[_Hidden]:
        """Every choice of labels to hide besides ``hidden``, the best first, each going on from one tried before."""
        seen = {frozenset(hidden)}
        waiting: list[tuple[_Cost, _Hidden]] = []
        dear = self._dear()
        tried = hidden
        while True:
            for more in self._ways_on(tried):
                if (key := frozenset(more)) not in seen:
                    seen.add(key)
                    heappush(waiting, (_cost(more, dear), more))
            if not waiting:
                return
            _, tried = heappop(waiting)
            yield tried

    def _ways_on(self, hidden: _Hidden) -> Iterator[_Hidden]:
        """``hidden`` with the labels in the way of one more name."""
        for name in self._on(hidden).plan.not_placed:
            for way in name.ways:
                if not self._never.intersection(label.of for label in way):
                    yield {**{label.of: _Cause(name, label.gap) for label in way}, **hidden}

    def _dear(self) -> frozenset[str]:
        """The parts a person looks for, and those whose pins the request names."""
        return self._looked_for | {pin.part.reference for pin in self._on(()).plan.resolved.pins}

    def _needed(self, hidden: _Hidden) -> _Hidden:
        """``hidden`` without the labels whose room no text needed in the end; the dearest to hide are shown first."""
        missing, dear = _missing(self._on(hidden).plan), self._dear()
        for ref in sorted(hidden, key=lambda ref: _cost({ref: hidden[ref]}, dear), reverse=True):
            fewer = {other: cause for other, cause in hidden.items() if other != ref}
            if fewer and _missing(self._on(fewer).plan) <= missing:
                hidden = fewer
        return hidden


def _cost(hidden: Mapping[str, _Cause], dear: Collection[str]) -> _Cost:
    """How dear ``hidden`` is: the parts a person looks for in it, how many it holds, and how far they are."""
    looked_for = sum(ref in dear for ref in hidden)
    return looked_for, len(hidden), sum(cause.gap for cause in hidden.values()), tuple(sorted(hidden))


def _gained(before: TextPlan, after: TextPlan) -> list[NotPlaced]:
    """The names of pins without a place in ``before`` that have one in ``after``; none when a text lost its own."""
    was, left = _missing(before), _missing(after)
    if not left <= was:
        return []
    return [one for one in before.not_placed if one.kind is TextKind.PIN and left[_which(one)] < was[_which(one)]]


def _told(cause: _Cause, gained: Sequence[NotPlaced]) -> _Cause:
    """``cause``, or the first name of ``gained`` when its own got no place: that one took the room instead."""
    return cause if _which(cause.name) in map(_which, gained) else replace(cause, name=gained[0])


def _missing(plan: TextPlan) -> Counter[_Which]:
    """What found no place, counted: two pads of a part may share a number and a name."""
    return Counter(map(_which, plan.not_placed))


def _which(one: NotPlaced) -> _Which:
    return one.kind, one.of, one.text, one.side
