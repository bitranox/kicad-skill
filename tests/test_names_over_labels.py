"""Which labels go for the names of pins, on boards given as a table: what finds no place with which labels hidden."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from role_fixtures import board
from text_fixtures import row, silk_all_but, tht

from kicad_skill.domain.pcb.board_texts import HeldLabel, LabelInTheWay, NotPlaced, TextKind, TextPlacer, TextPlan
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.names_over_labels import names_first
from kicad_skill.domain.pcb.silk import RELAXED_LIMITS, LabelPlaces, SilkLimits
from kicad_skill.domain.pcb.text_request import PinText, ResolvedTexts, TextSide, TextsRequest
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

NO_TEXTS = ResolvedTexts((), ())


@dataclass(frozen=True)
class Placed:
    """A board with its texts placed."""

    plan: TextPlan


@dataclass
class Board:
    """What finds no place, by the labels hidden; every other choice leaves what the first one leaves."""

    left: Mapping[frozenset[str], Sequence[NotPlaced]]
    placed: list[frozenset[str]] = field(default_factory=list[frozenset[str]])

    def place(self, hidden: frozenset[str]) -> Placed:
        self.placed.append(hidden)
        return Placed(TextPlan(NO_TEXTS, not_placed=tuple(self.left.get(hidden, self.left[frozenset()]))))

    def hidden(self) -> set[str]:
        return {label.of for label in names_first(self.place).hidden}


def _name(pad: str, *ways: str, far: str = "") -> NotPlaced:
    """The name of ``pad`` without a place, and for each of ``ways`` the labels in it, ``R1 R2``, all as near but
    ``far``."""
    found = tuple(tuple(LabelInTheWay(ref, 9.0 if ref == far else 1.0) for ref in way.split()) for way in ways)
    return NotPlaced(TextKind.PIN, pad, "IN", TextSide.FRONT, "no place", other_side_has_room=False, ways=found)


def _set(*refs: str) -> frozenset[str]:
    return frozenset(refs)


TEXT = NotPlaced(TextKind.PART, "D1", "POWER", TextSide.FRONT, "no place", other_side_has_room=False)


def test_nothing_is_tried_when_every_name_has_a_place() -> None:
    table = Board({_set(): [TEXT]})
    assert (table.hidden(), table.placed) == (set(), [_set()])


def test_a_choice_that_costs_another_text_its_place_is_not_taken() -> None:
    table = Board({_set(): [_name("J1.1", "R1", "R2")], _set("R1"): [TEXT], _set("R2"): []})
    assert table.hidden() == {"R2"}
    table = Board({_set(): [_name("J1.1", "R1")], _set("R1"): [TEXT]})
    assert table.hidden() == set()


def test_a_label_is_told_with_the_name_that_got_a_place_by_it() -> None:
    # R1 is in the way of the first name, but once it is gone the second one takes the room.
    first, second = _name("J1.1", "R1"), _name("J1.2")
    (hidden,) = names_first(Board({_set(): [first, second], _set("R1"): [first]}).place).hidden
    assert (hidden.of, hidden.pad) == ("R1", "J1.2")


def test_no_label_goes_when_only_the_text_of_a_part_gains_a_place() -> None:
    name = _name("J1.1", "R1")
    assert Board({_set(): [name, TEXT], _set("R1"): [name]}).hidden() == set()


def test_one_label_far_off_goes_before_two_near_the_pin() -> None:
    name = _name("J1.1", "R1 R2", "R3", far="R3")
    assert Board({_set(): [name], _set("R1", "R2"): [], _set("R3"): []}).hidden() == {"R3"}


def test_the_label_of_a_part_a_person_looks_for_goes_last_of_all() -> None:
    ways = Board({_set(): [_name("J1.1", "CN1", "R1 R2")], _set("CN1"): [], _set("R1", "R2"): []})
    assert ways.hidden() == {"CN1"}
    assert {label.of for label in names_first(ways.place, looked_for={"CN1"}).hidden} == {"R1", "R2"}


def test_a_name_with_no_room_even_without_the_labels_gives_no_choice_of_them() -> None:
    gap = silk_all_but((18.4, 27, 21.6, 29))
    text = board(tht("J1", 20, 24, row(1, 0), (4, 5.8)), tht("R1", 20, 30, row(1, 0), (4, 2)), *gap)
    ways = {}
    for says in ("IN", "TOO LONG A NAME"):
        asked = TextsRequest(pins=(PinText("J1.1", says, TextSide.FRONT),))
        held = LabelPlaces(text, relaxed=RELAXED_LIMITS).places("R1")
        (left,) = (
            TextPlacer(read_board(text), spans(text), asked, SilkLimits()).plan([HeldLabel("R1", held)]).not_placed
        )
        ways[says] = [[label.of for label in way] for way in left.ways]
    assert ways == {"IN": [["R1"]], "TOO LONG A NAME": []}


def test_a_name_whose_only_room_holds_another_name_gives_no_choice_of_labels() -> None:
    text = board(tht("J1", 20, 24, row(2, 1), (4, 5.8)), *silk_all_but((18.4, 27, 21.6, 29)))
    asked = TextsRequest(pins=tuple(PinText(f"J1.{n}", "INP", TextSide.FRONT) for n in (1, 2)))
    plan = TextPlacer(read_board(text), spans(text), asked, SilkLimits()).plan()
    assert (len(plan.texts), [left.ways for left in plan.not_placed]) == (1, [()])


def test_a_name_that_only_trades_places_with_another_is_no_gain_but_the_search_goes_on_from_there() -> None:
    traded = [_name("J1.2", "R2")]
    table = Board({_set(): [_name("J1.1", "R1")], _set("R1"): traded, _set("R1", "R2"): []})
    assert table.hidden() == {"R1", "R2"}


def test_one_of_two_pads_with_the_same_name_is_a_gain() -> None:
    twice = _name("J1.1", "R1")
    assert Board({_set(): [twice, twice], _set("R1"): [twice]}).hidden() == {"R1"}


def test_a_label_the_last_one_made_needless_is_shown_again() -> None:
    # R1 goes for the first name, then R2 for the second, and R2 alone would have made room for both.
    first, second = _name("J1.1", "R1"), _name("J1.2", "R2")
    left = {_set(): [first, second], _set("R1"): [second], _set("R1", "R2"): [], _set("R2"): []}
    assert Board(left).hidden() == {"R2"}


def test_the_search_ends_and_leaves_the_board_when_no_choice_helps() -> None:
    table = Board({_set(): [_name("J1.1", *(f"R{n}" for n in range(1, 40)))]})
    assert table.hidden() == set()
    assert len(table.placed) == 13
