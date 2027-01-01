"""The items of printed texts, the group that holds them and hidden reference labels, on a board's text."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, part
from text_fixtures import row, tht

from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.board_texts import TextPlan, place_texts
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.frame import FootprintFrame
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.silk import SilkLimits
from kicad_skill.domain.pcb.text_print import TEXTS_GROUP, cleared, holds_texts, printed, with_hidden_references
from kicad_skill.domain.pcb.text_request import PartText, TableGroup, TextSide, TextsRequest, TextTable
from kicad_skill.domain.pcb.texts import read_text
from kicad_skill.domain.sexpr import Span, spans

if TYPE_CHECKING:
    from collections.abc import Iterable

    from kicad_skill.domain.pcb.polygon import Box

LIMITS = SilkLimits()
REQUEST = TextsRequest(
    parts=(PartText("J1", "SUPPLY", TextSide.BOTH),),
    table=TextTable((TableGroup("JP1", (("1-2", "POT"),)),), TextSide.BACK),
)
USER = '\t(gr_text "MINE"\n\t\t(at 5 5 0)\n\t\t(layer "F.SilkS")\n\t\t(uuid "user")\n\t)'
ON_BOARD = FootprintFrame(origin=(0, 0), angle=0)


def _board(*items: str) -> str:
    return board(tht("J1", 25, 20, row(2, 5), (12, 8)), *items)


def _plan(text: str, request: TextsRequest = REQUEST) -> TextPlan:
    return place_texts(read_board(text), spans(text), request, LIMITS)


def _run(text: str, request: TextsRequest = REQUEST) -> str:
    bare = cleared(text).text
    return printed(bare, _plan(bare, request), LIMITS)


def _items(text: str, head: str) -> dict[str, Span]:
    return {item_id(item): item for item in spans(text).items if item.is_list and item.head == head}


def _texts_group(text: str) -> BoardGroup:
    (group,) = [group for group in board_groups(text) if group.name == TEXTS_GROUP]
    return group


def _edges(boxes: Iterable[Box]) -> list[float]:
    return [edge for box in sorted((b.x0, b.y0, b.x1, b.y1) for b in boxes) for edge in box]


def test_what_is_printed_reads_back_where_the_plan_puts_it() -> None:
    text = _board()
    plan = _plan(text)
    after = printed(text, plan, LIMITS)
    views = [read_text(item, item.items[1].text, ON_BOARD) for item in _items(after, "gr_text").values()]
    assert plan.table is not None
    wanted = [*plan.texts, *plan.table.texts]
    assert sorted((v.text, v.layer, v.angle, v.size) for v in views) == sorted(
        (t.text, f"{t.side.value}.SilkS", t.angle, (1.0, 1.0)) for t in wanted
    )
    assert _edges(v.ink.box for v in views) == pytest.approx(_edges(t.ink for t in wanted), abs=1e-3)
    assert len(_items(after, "gr_line")) == len(plan.table.lines)


def test_everything_printed_is_in_the_group_and_nothing_else_changes() -> None:
    text = _board(USER)
    after = _run(text)
    assert set(_texts_group(after).members) == {*_items(after, "gr_text"), *_items(after, "gr_line")} - {"user"}
    assert USER in after
    empty = render_group(BoardGroup(TEXTS_GROUP, _texts_group(after).uuid, ())).replace("(members )", "(members)")
    assert cleared(after).text.replace(empty, "") == text


def test_printing_again_gives_the_same_text() -> None:
    once = _run(_board(USER))
    assert _run(once) == once


def test_a_second_run_keeps_the_group_itself_its_lock_and_its_place_in_another() -> None:
    once = _run(_board())
    uuid = _texts_group(once).uuid
    outer = render_group(BoardGroup("mine", "outer", (uuid, "part-J1")))
    nested = once.replace(f'(uuid "{uuid}")', f'(uuid "{uuid}")\n\t\t(locked yes)').rstrip()[:-1] + outer + ")\n"
    again = _run(nested, TextsRequest(parts=(PartText("J1", "NEW", TextSide.FRONT),)))
    group = _texts_group(again)
    assert group.uuid == uuid
    assert len(group.members) == 1
    assert "(locked yes)" in again
    assert outer in again
    assert '"SUPPLY"' not in again


def test_what_the_user_put_in_the_group_stays_on_the_board_and_leaves_it() -> None:
    once = _run(_board())
    copper = '\t(gr_text "TOP"\n\t\t(at 5 35 0)\n\t\t(layer "F.Cu")\n\t\t(uuid "cu")\n\t)\n'
    first = _texts_group(once).members[0]
    mixed = once.replace(f'(members "{first}"', f'(members "part-J1" "cu" "gone" "{first}"')
    mixed = mixed.rstrip()[:-1] + copper + ")\n"
    bare = cleared(mixed)
    assert bare.left_group == ("J1", 'gr_text "TOP"')
    assert copper in bare.text
    after = _run(mixed)
    assert not {"part-J1", "cu", "gone"} & set(_texts_group(after).members)


def test_of_two_groups_of_the_name_one_is_left() -> None:
    once = _run(_board())
    copy = '\t(gr_text "SUPPLY"\n\t\t(at 5 35 0)\n\t\t(layer "F.SilkS")\n\t\t(uuid "copied")\n\t)\n'
    group = render_group(BoardGroup(TEXTS_GROUP, "second", ("copied",)))
    outer = render_group(BoardGroup("mine", "outer", ("second", "part-J1")))
    twice = once.rstrip()[:-1] + copy + group + outer + ")\n"
    after = _run(twice)
    assert _texts_group(after).uuid == _texts_group(once).uuid
    assert "copied" not in after and '"second"' not in after


def test_a_group_nothing_is_printed_into_is_taken_away_everywhere() -> None:
    once = _run(_board())
    outer = render_group(BoardGroup("mine", "outer", (_texts_group(once).uuid, "part-J1")))
    after = _run(once.rstrip()[:-1] + outer + ")\n", TextsRequest())
    assert board_groups(after) == (BoardGroup("mine", "outer", ("part-J1",)),)
    assert not holds_texts(after)


def test_a_routed_block_s_group_and_its_members_stay_as_they_are() -> None:
    block = render_group(BoardGroup("block:supply", "blk", ("part-J1", "seg")))
    segment = '\t(segment (start 1 1) (end 2 2) (width 0.2) (layer "F.Cu") (net "N1") (uuid "seg"))\n'
    after = _run(_run(_board(segment.rstrip("\n"), block.rstrip("\n"))))
    assert block in after and segment in after


@pytest.mark.parametrize("says", ['a "b"', "C:\\x\\n", "\u00dcber 5\u03a9", "~{RST}"])
def test_a_text_reads_back_as_it_was_asked(says: str) -> None:
    after = _run(_board(), TextsRequest(parts=(PartText("J1", says, TextSide.FRONT),)))
    (item,) = _items(after, "gr_text").values()
    assert item.items[1].text == says


def test_a_uuid_the_board_already_has_is_not_used_again() -> None:
    once = _run(_board())
    taken = next(iter(_items(once, "gr_text")))
    user = f'\t(gr_text "MINE"\n\t\t(at 5 5 0)\n\t\t(layer "F.SilkS")\n\t\t(uuid "{taken}")\n\t)\n'
    after = _run(_board(user.rstrip("\n")))
    ids = re.findall(r'\(uuid "([^"]+)"\)', after)
    assert len(ids) == len(set(ids))


def test_pens_and_heights_are_the_boards_own() -> None:
    limits = SilkLimits(min_height=1.5, min_pen=0.2)
    text = _board()
    after = printed(text, place_texts(read_board(text), spans(text), REQUEST, limits), limits)
    assert after.count("(size 1.5 1.5)") == len(_items(after, "gr_text"))
    assert after.count("(width 0.2)") == len(_items(after, "gr_line"))
    assert after.count("(thickness 0.2)") == len(_items(after, "gr_text"))


@pytest.mark.parametrize(
    ("item", "hidden"),
    [
        ('(property "Reference" "R1" (at 0 0) (layer "F.SilkS") (uuid "r") (effects))', '(layer "F.SilkS") (hide yes)'),
        ('(property "Reference" "R1" (at 0 0) (layer "F.SilkS") (hide no) (uuid "r"))', '(layer "F.SilkS") (hide yes)'),
        ('(fp_text reference "R1" (at 0 0) (layer "F.SilkS") (effects))', '(layer "F.SilkS") hide (effects)'),
        ('(property "Reference" "R1"\n\t\t\t(at 0 0)\n\t\t\t(layer "F.SilkS"))', '(layer "F.SilkS")\n\t\t\t(hide yes)'),
    ],
)
def test_a_reference_label_is_hidden_where_kicad_writes_it(item: str, hidden: str) -> None:
    other = '(footprint "R" (at 9 9) (property "Reference" "R2" (at 0 0) (layer "F.SilkS")))'
    text = f'(kicad_pcb (footprint "R" (layer "F.Cu") (at 5 5) {item}) {other})'
    after = with_hidden_references(text, {"R1"})
    assert hidden in after
    shown = {fp.reference: fp.reference_text for fp in read_board(after).footprints}
    first, second = shown["R1"], shown["R2"]
    assert first is not None and second is not None
    assert (first.hidden, second.hidden) == (True, False)
    assert with_hidden_references(after, {"R1"}) == after


def test_a_part_without_a_label_has_none_to_hide() -> None:
    text = board(part("R1", 5, 5)).replace('(property "Reference" "R1" (at 0 -2.5) (layer "F.Fab"))', "")
    assert with_hidden_references(text, {"R1", ""}) == text
