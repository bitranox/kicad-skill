"""``board place-texts`` where two things want one place: the one with no other gets it, in any order."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board
from text_fixtures import header, pin, row, silk_all_but, silk_block, tht

from kicad_skill.adapters.operations.board_texts import TextsData, TextsInput, place_board_texts
from kicad_skill.domain.pcb.board_texts import HeldLabel, TextPlacer
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.silk import SilkLimits
from kicad_skill.domain.pcb.silk_label import TEXT_GAP, SilkLabel, crowds_text
from kicad_skill.domain.pcb.silk_room import Side, apart
from kicad_skill.domain.pcb.text_holes import lettering
from kicad_skill.domain.pcb.text_request import PinText, TableGroup, TextSide, TextsRequest, TextTable
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.domain.pcb.board_texts import TextPlan


def _room(*free: tuple[float, float, float, float]) -> list[str]:
    """Silkscreen over x 16 to 24 of the front but on the free boxes, which all have that width."""
    edges = [0.0, *(y for box in free for y in (box[1], box[3])), 40.0]
    strips = [silk_block(16, y0, 24, y1) for y0, y1 in list(pairwise(edges))[::2]]
    return [silk_block(0, 0, 16, 40), silk_block(24, 0, 50, 40), *strips]


@pytest.mark.parametrize("kind", ["pins", "parts"])
@pytest.mark.parametrize("order", [("J1", "J2"), ("J2", "J1")], ids=["wide-first", "narrow-first"])
def test_what_has_one_place_gets_it_from_what_has_two(tmp_path: Path, kind: str, order: tuple[str, str]) -> None:
    # Between J1 and J2 there is room for one text, and it is J2's only place; J1 has a second one above itself.
    pcb = tmp_path / "p.kicad_pcb"
    parts = [tht(ref, 20, y, row(1, 0), (4, 2)) for ref, y in (("J1", 18), ("J2", 24))]
    slots = _room((16, 13, 24, 14.8), (16, 19.9, 24, 22.1))
    pcb.write_text(board(*parts, *slots), encoding="utf-8")
    words = [{"pad": f"{ref}.1", "text": "GND"} if kind == "pins" else {"ref": ref, "text": "GND"} for ref in order]
    request = {kind: [{**word, "side": "front"} for word in words], "hide": ["J1", "J2"]}
    data = place_board_texts(pcb, TextsInput.model_validate(request)).data
    assert isinstance(data, TextsData)
    assert data.not_placed == []
    assert {text.of.partition(".")[0]: text.at[1] < 18 for text in data.texts} == {"J1": True, "J2": False}


def test_a_pin_with_one_place_gets_it_from_its_neighbour(tmp_path: Path) -> None:
    # Right of J1 there is room for one name, the only place of pin 2; pin 1 has a second one on the left.
    pads = [pin("1", 0, -2), pin("2", 0, 2)]
    free = ((26.3, 18.9, 32, 21.1), (17, 16.9, 22.7, 19.1))
    walls = [
        silk_block(0, 0, 50, 16.9),
        silk_block(0, 16.9, 17, 40),
        silk_block(17, 19.1, 26.3, 40),
        silk_block(26.3, 21.1, 50, 40),
        silk_block(32, 16.9, 50, 21.1),
        silk_block(22.7, 16.9, 32, 18.9),
        silk_block(22.7, 18.9, 26.3, 19.1),
    ]
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(board(tht("J1", 25, 20, pads, (2, 7)), *walls), encoding="utf-8")
    request = {"pins": [{"pad": f"J1.{n}", "text": "GND", "side": "front"} for n in (1, 2)], "hide": ["J1"]}
    data = place_board_texts(pcb, TextsInput.model_validate(request)).data
    assert isinstance(data, TextsData)
    assert {text.of: text.at[0] > free[0][0] for text in data.texts} == {"J1.1": False, "J1.2": True}


# --- the places a label holds ---


def _placer(text: str, request: TextsRequest) -> TextPlacer:
    return TextPlacer(read_board(text), spans(text), request, SilkLimits())


def _as_labels(plan: TextPlan) -> tuple[SilkLabel, ...]:
    return tuple(SilkLabel(text.ink, 1.0, text.angle == 0, text.side) for text in plan.texts)


ONE_PART = (tht("J1", 25, 20, header(), (5.2, 7.7)),), [("J1", n) for n in range(1, 7)]
TWO_PARTS = tuple(tht(ref, x, 20, row(1, 0), (4, 4)) for ref, x in (("J1", 15), ("J2", 35))), [("J1", 1), ("J2", 1)]


@pytest.mark.parametrize(("parts", "pads"), [ONE_PART, TWO_PARTS], ids=["one-part", "two-parts"])
def test_the_texts_together_leave_a_label_one_of_its_places(
    parts: tuple[str, ...], pads: Sequence[tuple[str, int]]
) -> None:
    # The label can go to every place the texts take when there is no label: one text alone never takes them all.
    text = board(*parts)
    placer = _placer(text, TextsRequest(pins=tuple(PinText(f"{ref}.{n}", "GND", TextSide.FRONT) for ref, n in pads)))
    places = _as_labels(placer.plan())
    assert len(places) == len(pads)
    held = placer.plan([HeldLabel("R1", places)])
    assert len(held.texts) == len(pads)
    assert any(not any(crowds_text(place, own, clearance=0.15) for own in _as_labels(held)) for place in places)


def test_the_names_of_a_part_share_a_row_with_a_label_when_all_of_them_fit() -> None:
    # One row above J1, just wide enough: every name has to leave the place nearest its own pad for the others.
    pads = [pin(str(n), x, 0) for n, x in enumerate((-5, 0, 3.5), 1)]
    text = board(tht("J1", 25, 20, pads, (16, 8)), *silk_all_but((17.3, 14.2, 31.5, 15.9)))
    pins = tuple(PinText(f"J1.{n}", says, TextSide.FRONT) for n, says in enumerate(("0-10V", "mA", "GND"), 1))
    middles = (26.0, 26.5, 27.0, 27.5, 28.0)
    places = tuple(SilkLabel(Box(x - 0.86, 14.5, x + 0.86, 15.65), 1.0, upright=True, side=Side.FRONT) for x in middles)
    plan = _placer(text, TextsRequest(pins=pins)).plan([HeldLabel("R1", places)])
    assert [t.text for t in plan.texts] == ["0-10V", "mA", "GND"]
    assert any(not any(crowds_text(place, own, clearance=0.15) for own in _as_labels(plan)) for place in places)


def test_the_table_leaves_a_label_one_of_its_places() -> None:
    # The label has a place at either end of the table: no square of it takes both.
    groups = (TableGroup("JP1", (("1-2", "POT"), ("3-4", "0-10V"))),)
    placer = _placer(board(), TextsRequest(table=TextTable(groups, TextSide.FRONT)))
    table = placer.plan().table
    assert table is not None
    box = table.box
    ends = (Box(box.x0, box.y0, box.x0 + 2, box.y0 + 1), Box(box.x1 - 2, box.y1 - 1, box.x1, box.y1))
    places = tuple(SilkLabel(end, 1.0, upright=True, side=Side.FRONT) for end in ends)
    moved = placer.plan([HeldLabel("R1", places)]).table
    assert moved is not None
    assert any(apart(moved.box, end) for end in ends)


@pytest.mark.parametrize("clearance", [0.15, 0.8])
def test_a_label_and_a_text_keep_the_gap_or_the_clearance_whichever_is_more(clearance: float) -> None:
    def reads(gap: float) -> bool:
        label, text = (SilkLabel(Box(x, 0, x + 3, 1), 1.0, upright=True, side=Side.FRONT) for x in (0, 3 + gap))
        return crowds_text(label, text, clearance=clearance)

    least = max(TEXT_GAP, clearance)
    assert (reads(least - 0.02), reads(least + 0.02)) == (True, False)


# --- the holes under a text ---


@pytest.mark.parametrize(
    "word", ["0-10V", "+5V", "a.b", chr(0x416) + "-1"], ids=["minus", "plus", "dot", "unknown-glyph"]
)
def test_the_squares_of_a_table_say_what_the_letters_say(word: str) -> None:
    says, at, width = lettering(word, 1.0, 0.15, {"left"}, angle=0.0), Point(3.02, 7.01), 0.05
    squares = says.squares(at, 0.15, width)
    seen = [
        ((x, y), says.hit(Point(x * width - at.x, y * width - at.y), 0.15))
        for x in range(20, 260)
        for y in range(100, 180)
    ]
    assert {square: hit for square, hit in seen if hit.holes} == squares
    assert {hit.sign for hit in squares.values()} == ({True} if not says.strokes else {True, False})
