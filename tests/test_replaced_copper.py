"""New copper in place of old: it takes over the group and the lock, and the old ids leave the member lists."""

from __future__ import annotations

import pytest

from kicad_skill.domain.pcb.block_copper import BlockCopperError
from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.replaced_copper import CopperSwap, ReplacedItem, joined_record, replace_copper


def _seg(ident: str = "", *, x: int = 0, locked: bool = False) -> str:
    lock, named = " (locked yes)" if locked else "", f' (uuid "{ident}")' if ident else ""
    return f'(segment (start {x} 0) (end {x + 5} 0) (width 0.25){lock} (layer "F.Cu") (net "A"){named})'


_VIA = '(via (at 5 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A") (uuid "v1"))'


def _board(*items: str, groups: tuple[BoardGroup, ...] = ()) -> str:
    return "(kicad_pcb\n" + "".join(f"\t{i}\n" for i in items) + "".join(map(render_group, groups)) + ")\n"


def _by_id(text: str) -> dict[str, bool]:
    return {item.uuid: item.locked for item in copper_items(text)}


def test_a_new_track_is_locked_and_grouped_like_the_two_it_replaces() -> None:
    block, mine = BoardGroup("block:mcu", "g1", ("f1", "s1", "v1", "s2")), BoardGroup("mine", "g2", ("s3",))
    board = _board(_seg("s1", locked=True), _seg("s2", x=5, locked=True), _VIA, _seg("s3"), groups=(block, mine))
    done = replace_copper(board, [CopperSwap(_seg("n1", x=2), old=(0, 1))])
    assert _by_id(done.text) == {"v1": False, "s3": False, "n1": True}
    assert board_groups(done.text) == (BoardGroup("block:mcu", "g1", ("f1", "v1", "n1")), mine)
    assert done.replaced == (ReplacedItem(new="n1", old=("s1", "s2")),)


def test_a_place_counts_the_vias_too() -> None:
    done = replace_copper(_board(_VIA, _seg("s1"), _seg("s2")), [CopperSwap(_seg("n1"), old=(1,))])
    assert list(_by_id(done.text)) == ["v1", "s2", "n1"]


def test_one_old_track_gives_its_group_to_every_new_one_it_is_named_for() -> None:
    board = _board(_seg("s1", locked=True), _seg("s2", locked=True), groups=(BoardGroup("mine", "g1", ("s1", "s2")),))
    swaps = [CopperSwap(_seg("n1"), old=(0,)), CopperSwap(_seg("n2", x=9), old=(0, 1))]
    done = replace_copper(board, swaps)
    assert board_groups(done.text)[0].members == ("n1", "n2")
    assert _by_id(done.text) == {"n1": True, "n2": True}
    assert done.replaced == (ReplacedItem("n1", ("s1",)), ReplacedItem("n2", ("s1", "s2")))


@pytest.mark.parametrize(
    ("locks", "locked"), [((True, False), True), ((False, True), True), ((False, False), False)], ids=str
)
def test_one_locked_track_among_the_replaced_locks_the_new_one(locks: tuple[bool, bool], locked: bool) -> None:
    board = _board(*(_seg(f"s{i}", locked=lock) for i, lock in enumerate(locks)))
    assert _by_id(replace_copper(board, [CopperSwap(_seg("n1"), old=(0, 1))]).text) == {"n1": locked}


def test_a_new_track_that_brings_its_lock_is_written_with_one() -> None:
    done = replace_copper(_board(_seg("s1", locked=True)), [CopperSwap(_seg("n1", locked=True), old=(0,))])
    assert done.text.count("(locked yes)") == 1


def test_a_new_via_is_locked_where_kicad_writes_a_vias_lock() -> None:
    old = _VIA.replace('"B.Cu")', '"B.Cu") (locked yes)')
    done = replace_copper(_board(old), [CopperSwap(_VIA.replace("v1", "n1"), old=(0,))])
    assert '(layers "F.Cu" "B.Cu") (locked yes) (net "A") (uuid "n1"))' in done.text


def test_a_new_track_without_a_uuid_gets_one_where_a_group_has_to_name_it() -> None:
    board = _board(_seg("s1"), _seg("s2"), groups=(BoardGroup("block:mcu", "g1", ("s1", "s2")),))
    swaps = [CopperSwap(_seg(), old=(0,)), CopperSwap(_seg(), old=(1,))]
    done = replace_copper(board, swaps)
    members = board_groups(done.text)[0].members
    assert len(set(members)) == 2 and set(members) == set(_by_id(done.text))
    assert [item.new for item in done.replaced] == list(members)
    assert replace_copper(board, swaps) == done, "the same board and copper give the same text"


def test_a_group_keeps_a_member_whose_uuid_an_item_that_stays_has_too() -> None:
    board = _board(_seg("s1"), _seg("s1", x=9), groups=(BoardGroup("mine", "g1", ("s1",)),))
    done = replace_copper(board, [CopperSwap(_seg("n1"), old=(0,))])
    assert board_groups(done.text)[0].members == ("s1", "n1")


def test_two_new_tracks_written_alike_get_uuids_of_their_own() -> None:
    board = _board(_seg("s1"), groups=(BoardGroup("block:mcu", "g1", ("s1",)),))
    done = replace_copper(board, [CopperSwap(_seg(), old=(0,))] * 2)
    assert len(set(board_groups(done.text)[0].members)) == 2


def test_a_track_in_no_group_is_replaced_as_written_and_leaves_no_record() -> None:
    board = "(kicad_pcb\n\t" + _seg("s1") + "\n\t" + _VIA + "\n)\n"
    done = replace_copper(board, [CopperSwap(f"\t{_seg(x=3)}\n", old=(0,))])
    assert done.text == "(kicad_pcb\n\t\n\t" + _VIA + "\n\t" + _seg(x=3) + "\n)\n"
    assert done.replaced == ()


def test_an_old_track_without_a_uuid_still_hands_on_its_lock() -> None:
    done = replace_copper(_board(_seg(locked=True)), [CopperSwap(_seg("n1"), old=(0,))])
    assert _by_id(done.text) == {"n1": True}
    assert done.replaced == (ReplacedItem("n1", ()),)


def test_the_record_of_two_steps_names_the_first_boards_copper_and_keeps_what_the_second_left_alone() -> None:
    first = (ReplacedItem("a", ("1", "2")), ReplacedItem("b", ("3",)))
    second = (ReplacedItem("x", ("a", "9")), ReplacedItem("y", ("a",)))
    assert set(joined_record(first, second)) == {
        ReplacedItem("x", ("1", "2", "9")),
        ReplacedItem("y", ("1", "2")),
        ReplacedItem("b", ("3",)),
    }


def test_nothing_to_replace_leaves_the_board_as_it_is() -> None:
    board = _board(_seg("s1")) + "\n\n"
    done = replace_copper(board, [])
    assert (done.text, done.replaced) == (board, ())


@pytest.mark.parametrize(
    ("swaps", "said"),
    [
        ([CopperSwap(_seg("n1"), old=(0, 1))], "of block:mcu and of mine"),
        ([CopperSwap(_seg("n1"), old=(0, 2))], "of block:mcu and of no group"),
        ([CopperSwap(_seg("n1"), old=())], "replaces nothing"),
        ([CopperSwap(_seg("n1"), old=(7,))], "no track, arc or via at place 7"),
        ([CopperSwap(_seg("n1"), old=(-1,))], "no track, arc or via at place -1"),
        ([CopperSwap(_seg("s3"), old=(0,))], "already on the board or given twice: s3"),
        ([CopperSwap(_seg("n1"), old=(0,)), CopperSwap(_seg("n1"), old=(1,))], "already on the board or given twice"),
        ([CopperSwap("(gr_line)", old=(0,))], "not one track, arc or via"),
        ([CopperSwap(_seg("n1") + _seg("n2"), old=(0,))], "not one track, arc or via"),
    ],
    ids=["two groups", "a group and none", "nothing", "no such place", "negative", "taken", "twice", "a line", "two"],
)
def test_a_swap_that_would_lose_or_mix_copper_is_refused(swaps: list[CopperSwap], said: str) -> None:
    groups = (BoardGroup("block:mcu", "g1", ("s1",)), BoardGroup("mine", "g2", ("s2",)))
    with pytest.raises(BlockCopperError, match=said):
        replace_copper(_board(_seg("s1"), _seg("s2"), _seg("s3"), groups=groups), swaps)
