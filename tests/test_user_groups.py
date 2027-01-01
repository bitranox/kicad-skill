"""What a write does to the user's own KiCad groups: no member left that names nothing, and each loss told."""

from __future__ import annotations

import pytest

from kicad_skill.domain.pcb.replaced_copper import ReplacedItem
from kicad_skill.domain.pcb.user_groups import GroupLeft, GroupLoss, with_whole_groups

pytestmark = pytest.mark.os_agnostic

_ITEMS = {
    "s1": '(segment (start 0 0) (end 5 0) (layer "F.Cu") (net "A") (uuid "s1"))',
    "a1": '(arc (start 0 0) (mid 1 1) (end 5 0) (layer "F.Cu") (net "A") (tstamp "a1"))',
    "v1": '(via (at 0 0) (net "A") (uuid "v1"))',
    "t1": '(gr_text "note" (at 0 0) (layer "F.SilkS") (uuid "t1"))',
    "n1": '(segment (start 0 0) (end 9 0) (layer "F.Cu") (net "A") (uuid "n1"))',
    "f1": '(footprint "R" (layer "F.Cu") (uuid "f1") (at 0 0) (pad "1" smd rect (at 0 0) (uuid "p1")))',
}


def _group(name: str, *members: str, uuid: str | None = None) -> str:
    held = " ".join(f'"{member}"' for member in members)
    return f'(group "{name}" (uuid "{uuid or f"g-{name}"}") (members {held}))'


def _board(items: str, *groups: str) -> str:
    return "(kicad_pcb\n\t" + "\n\t".join([*(_ITEMS[item] for item in items.split()), *groups]) + "\n)\n"


def _loss(name: str = "mine", left: GroupLeft = GroupLeft.WITH_MEMBERS, **lost: int) -> GroupLoss:
    counts = {"tracks": 0, "vias": 0, "groups": 0, "others": 0, **lost}
    return GroupLoss(name=name, uuid=f"g-{name}", left=left, **counts)


def test_a_deleted_member_goes_out_of_the_group_and_is_counted_by_kind() -> None:
    before = _board("s1 a1 v1 t1 f1", _group("mine", "s1", "a1", "v1", "t1", "f1"))
    after = _board("f1", _group("mine", "s1", "a1", "v1", "t1", "f1"))
    done = with_whole_groups(before, after)
    assert done.text == _board("f1", '(group "mine" (uuid "g-mine") (members "f1"))')
    assert done.lost == (_loss(tracks=2, vias=1, others=1),)


def test_a_board_that_lost_nothing_comes_out_as_it_went_in() -> None:
    board = _board("s1 f1", _group("mine", "s1", "f1"))
    assert with_whole_groups(board, board) == (board, ())


def test_a_member_kicad_dropped_while_the_command_ran_is_told_too() -> None:
    before, after = _board("s1 f1", _group("mine", "s1", "f1")), _board("f1", _group("mine", "f1"))
    assert with_whole_groups(before, after) == (after, (_loss(tracks=1),))


def test_an_item_that_is_still_there_but_in_the_group_no_longer_is_lost_to_it() -> None:
    before, after = _board("s1 f1", _group("mine", "s1", "f1")), _board("s1 f1", _group("mine", "f1"))
    assert with_whole_groups(before, after).lost == (_loss(tracks=1),)


def test_a_member_that_named_nothing_before_goes_and_is_no_loss() -> None:
    before = _board("f1", _group("mine", "dead", "f1"))
    assert with_whole_groups(before, before) == (_board("f1", _group("mine", "f1")), ())


def test_a_member_inside_a_footprint_names_something() -> None:
    board = _board("f1", _group("mine", "p1"))
    assert with_whole_groups(board, board) == (board, ())


@pytest.mark.parametrize(
    ("groups", "left"), [((_group("mine", "s1"),), GroupLeft.EMPTY), ((), GroupLeft.GONE)], ids=["empty", "gone"]
)
def test_what_is_left_of_a_group_that_lost_everything_is_told(groups: tuple[str, ...], left: GroupLeft) -> None:
    before = _board("s1 f1", _group("mine", "s1"))
    assert with_whole_groups(before, _board("f1", *groups)).lost == (_loss(left=left, tracks=1),)


def test_a_group_inside_the_users_that_is_deleted_is_a_lost_group() -> None:
    outer = _group("mine", "g-block:mcu", "f1")
    before = _board("s1 f1", _group("block:mcu", "s1"), outer)
    done = with_whole_groups(before, _board("f1", outer))
    assert (done.text, done.lost) == (_board("f1", _group("mine", "f1")), (_loss(groups=1),))


def test_a_new_track_the_group_lists_stands_for_the_old_ones() -> None:
    before = _board("s1 a1 v1", _group("mine", "s1", "a1", "v1"))
    replaced = (ReplacedItem("n1", ("s1", "a1")),)
    listed = with_whole_groups(before, _board("n1 v1", _group("mine", "n1", "v1")), replaced)
    assert listed.lost == ()
    outside = with_whole_groups(before, _board("n1 v1", _group("mine", "v1")), replaced)
    assert outside.lost == (_loss(tracks=2),), "the new track is not in the group"


def test_a_block_group_is_left_as_it_is() -> None:
    before = _board("s1 f1", _group("block:mcu", "s1", "f1"), _group("mine", "f1"))
    after = _board("f1", _group("block:mcu", "s1", "f1"), _group("mine", "f1"))
    assert with_whole_groups(before, after) == (after, ())


def test_two_groups_of_one_name_are_told_apart_by_their_ids() -> None:
    first, second = _group("mine", "s1", "f1", uuid="g-1"), _group("mine", "v1", "f1", uuid="g-2")
    before, after = _board("s1 v1 f1", first, second), _board("s1 f1", second, first)
    assert [(loss.uuid, loss.vias, loss.tracks) for loss in with_whole_groups(before, after).lost] == [("g-2", 1, 0)]


def test_a_group_that_is_gone_is_not_taken_for_another_of_its_name() -> None:
    first, second = _group("mine", "s1", uuid="g-1"), _group("mine", "f1", uuid="g-2")
    (loss,) = with_whole_groups(_board("s1 f1", first, second), _board("f1", second)).lost
    assert (loss.uuid, loss.left, loss.tracks) == ("g-1", GroupLeft.GONE, 1)


def test_a_group_kicad_gave_a_new_id_is_found_by_its_name() -> None:
    before = _board("s1 f1", _group("mine", "s1", "f1"))
    assert with_whole_groups(before, _board("s1 f1", _group("mine", "s1", "f1", uuid="new"))).lost == ()


def test_a_board_without_a_group_of_the_users_is_not_parsed() -> None:
    text = f"no board {_group('block:mcu', 's1')}"
    assert with_whole_groups(text, text) == (text, ())
