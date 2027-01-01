"""What a command's board lost of the block groups the board before it had."""

from __future__ import annotations

import pytest

from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.copper_lock import unlock_copper
from kicad_skill.domain.pcb.kept_blocks import BlockLoss, BlockLossKind, kept_blocks
from kicad_skill.domain.pcb.replaced_copper import CopperSwap, ReplacedItem, replace_copper


def _part(ref: str, *, at: str = "5 5", side: str = "F.Cu") -> str:
    return f'(footprint "R" (layer "{side}") (uuid "{ref.lower()}") (at {at}) (property "Reference" "{ref}"))'


def _seg(ident: str, *, locked: bool = True, net: str = "A") -> str:
    lock = " (locked yes)" if locked else ""
    return f'(segment (start 0 0) (end 5 0) (width 0.25){lock} (layer "F.Cu") (net "{net}") (uuid "{ident}"))'


_ITEMS = {
    "R1": _part("R1"),
    "R2": _part("R2", at="9 5 90"),
    "s1": _seg("s1"),
    "s2": _seg("s2", net="/x{slash}y"),
    "loose": _seg("loose", locked=False),
    "R9": _part("R9"),
}
_MCU = BoardGroup("block:mcu", "g1", ("r1", "r2", "s1", "s2"))


def _board(*groups: BoardGroup, **items: str) -> str:
    held = {**_ITEMS, **items}
    return "(kicad_pcb\n" + "".join(f"\t{i}\n" for i in held.values() if i) + "".join(map(render_group, groups)) + ")\n"


_BEFORE = _board(_MCU)


def _members(*members: str) -> BoardGroup:
    return BoardGroup("block:mcu", "g1", members)


def test_the_same_board_lost_nothing() -> None:
    assert kept_blocks(_BEFORE, _BEFORE, ()) == ()


def test_members_in_another_order_and_changes_outside_the_blocks_are_no_loss() -> None:
    after = _board(_members("s2", "r2", "s1", "r1", "more"), loose="", R9=_part("R9", at="1 1"), more=_seg("more"))
    assert kept_blocks(_BEFORE, after, ()) == ()


@pytest.mark.parametrize(
    ("after", "loss", "said"),
    [
        (
            _board(_members("r1", "r2", "s1"), s2=""),
            BlockLoss(BlockLossKind.COPPER_GONE, "mcu", "s2", net="/x/y"),
            "block mcu: the track or via s2 of net /x/y is gone",
        ),
        (
            _board(_MCU, s1=_seg("s1", locked=False)),
            BlockLoss(BlockLossKind.COPPER_UNLOCKED, "mcu", "s1", net="A"),
            "block mcu: the track or via s1 of net A is no longer locked",
        ),
        (
            _board(_members("r1", "r2", "s2")),
            BlockLoss(BlockLossKind.COPPER_OUT_OF_GROUP, "mcu", "s1", net="A"),
            "block mcu: the track or via s1 of net A is no longer in its group alone",
        ),
        (
            _board(_MCU, BoardGroup("mine", "g2", ("s1",))),
            BlockLoss(BlockLossKind.COPPER_OUT_OF_GROUP, "mcu", "s1", net="A"),
            "block mcu: the track or via s1 of net A is no longer in its group alone",
        ),
        (
            _board(_members("r1", "s1", "s2")),
            BlockLoss(BlockLossKind.PART_OUT_OF_GROUP, "mcu", "R2"),
            "block mcu: R2 is no longer in its group alone",
        ),
        (
            _board(_members("r1", "s1", "s2"), R2=""),
            BlockLoss(BlockLossKind.PART_GONE, "mcu", "R2"),
            "block mcu: R2 is gone",
        ),
        (
            _board(BoardGroup("mcu", "g1", _MCU.members)),
            BlockLoss(BlockLossKind.GROUP_GONE, "mcu", "g1"),
            "block mcu: its group (g1) is gone",
        ),
        (
            _board(_MCU, R1=_part("R1", at="5.001 5")),
            BlockLoss(BlockLossKind.PART_MOVED, "mcu", "R1"),
            "block mcu: R1 has moved",
        ),
    ],
    ids=["gone", "unlocked", "out of group", "in two groups", "part out", "part gone", "group gone", "moved"],
)
def test_each_loss_is_found_and_names_the_block(after: str, loss: BlockLoss, said: str) -> None:
    assert kept_blocks(_BEFORE, after, ()) == (loss,)
    assert loss.message == said


@pytest.mark.parametrize(
    ("ref", "written", "moved"),
    [
        ("R1", _part("R1", at="5 5.001"), True),
        ("R1", _part("R1", side="B.Cu"), True),
        ("R1", _part("R1", at="5 5 1"), True),
        ("R1", _part("R1", at="5.000000 5.0000004 360"), False),
        ("R2", _part("R2", at="9 5 -270"), False),
        ("R2", _part("R2", at="9 5 -90"), True),
    ],
    ids=["down", "other side", "turned", "written otherwise", "the same turn", "half a turn"],
)
def test_a_part_counts_as_moved_by_its_place_its_side_and_its_turn(ref: str, written: str, moved: bool) -> None:
    losses = kept_blocks(_BEFORE, _board(_MCU, **{ref: written}), ())
    assert losses == ((BlockLoss(BlockLossKind.PART_MOVED, "mcu", ref),) if moved else ())


def test_every_loss_of_every_block_is_told_block_by_block() -> None:
    power = BoardGroup("block:power", "g3", ("r9", "p1"))
    before = _board(_MCU, power, p1=_seg("p1", net="B"))
    after = _board(_members("r1", "s2"), s2=_seg("s2", locked=False, net="/x{slash}y"), s1="")
    assert [(loss.block, loss.kind) for loss in kept_blocks(before, after, ())] == [
        ("mcu", BlockLossKind.PART_OUT_OF_GROUP),
        ("mcu", BlockLossKind.COPPER_GONE),
        ("mcu", BlockLossKind.COPPER_UNLOCKED),
        ("power", BlockLossKind.GROUP_GONE),
    ]


def test_a_group_with_the_name_and_another_uuid_is_not_the_blocks_group() -> None:
    after = _board(BoardGroup("block:mcu", "g7", _MCU.members))
    assert kept_blocks(_BEFORE, after, ()) == (BlockLoss(BlockLossKind.GROUP_GONE, "mcu", "g1"),)


def test_a_group_that_had_no_uuid_is_found_by_its_name() -> None:
    before = _BEFORE.replace('(uuid "g1")', "")
    assert kept_blocks(before, _BEFORE, ()) == ()


def test_copper_that_was_not_locked_before_need_not_be_after() -> None:
    board = _board(_MCU, s1=_seg("s1", locked=False))
    assert kept_blocks(board, board, ()) == ()


# --- replaced copper --------------------------------------------------------------------------

_N1 = (ReplacedItem("n1", ("s1", "s2")),)


def test_replaced_tracks_are_kept_when_the_new_one_is_locked_in_the_group() -> None:
    assert kept_blocks(_BEFORE, _board(_members("r1", "r2", "n1"), s1=_seg("n1"), s2=""), _N1) == ()


@pytest.mark.parametrize(
    ("after", "kind"),
    [
        (_board(_members("r1", "r2", "n1"), s1=_seg("n1", locked=False), s2=""), BlockLossKind.COPPER_UNLOCKED),
        (_board(_members("r1", "r2"), s1=_seg("n1"), s2=""), BlockLossKind.COPPER_OUT_OF_GROUP),
        (_board(_members("r1", "r2", "n1"), s1="", s2=""), BlockLossKind.COPPER_GONE),
    ],
    ids=["not locked", "not in the group", "not on the board"],
)
def test_a_new_track_that_is_not_whole_is_one_loss(after: str, kind: BlockLossKind) -> None:
    assert kept_blocks(_BEFORE, after, _N1) == (BlockLoss(kind, "mcu", "n1", net="A"),)


def test_a_track_the_record_does_not_name_is_gone_though_another_was_replaced() -> None:
    after = _board(_members("r1", "r2", "n1"), s1=_seg("n1"), s2="")
    assert kept_blocks(_BEFORE, after, (ReplacedItem("n1", ("s1",)),)) == (
        BlockLoss(BlockLossKind.COPPER_GONE, "mcu", "s2", net="/x/y"),
    )


@pytest.mark.parametrize("unlocked", [(), ("s1",), ("s1", "s2")], ids=["all locked", "one unlocked", "none locked"])
def test_what_replace_copper_writes_is_always_kept(unlocked: tuple[str, ...]) -> None:
    before = unlock_copper(_BEFORE, unlocked)
    done = replace_copper(
        before,
        [
            CopperSwap(_seg("n1", locked=False), (0,)),
            CopperSwap(_seg("", locked=False).replace(' (uuid "")', ""), (0, 1)),
        ],
    )
    assert kept_blocks(before, done.text, done.replaced) == ()


def test_a_new_track_owes_the_lock_of_any_track_it_replaces() -> None:
    before = _board(_MCU, s1=_seg("s1", locked=False))
    after = _board(_members("r1", "r2", "n1"), s1=_seg("n1", locked=False), s2="")
    assert kept_blocks(before, after, _N1) == (BlockLoss(BlockLossKind.COPPER_UNLOCKED, "mcu", "n1", net="A"),)


def test_a_replaced_track_still_on_the_board_is_looked_at_beside_the_new_one() -> None:
    after = _board(_members("r1", "r2", "s2"), n1=_seg("n1"))
    assert kept_blocks(_BEFORE, after, (ReplacedItem("n1", ("s1",)),)) == (
        BlockLoss(BlockLossKind.COPPER_OUT_OF_GROUP, "mcu", "s1", net="A"),
        BlockLoss(BlockLossKind.COPPER_OUT_OF_GROUP, "mcu", "n1", net="A"),
    )


# --- texts it cannot compare ------------------------------------------------------------------


def test_a_board_without_a_block_group_before_has_nothing_to_lose_and_is_not_parsed() -> None:
    assert kept_blocks("no board at all", "nor this", ()) == ()
    assert kept_blocks(_board(loose='(gr_text "block:mcu" (at 1 1))'), "nor this", ()) == ()


@pytest.mark.parametrize(
    ("before", "after"),
    [(_BEFORE, "no board"), (_BEFORE, ""), (_BEFORE, _BEFORE[:-40]), (_BEFORE[:-3], _BEFORE)],
    ids=["no board", "empty", "cut off", "the board before"],
)
def test_a_text_that_cannot_be_read_is_a_loss_not_an_error(before: str, after: str) -> None:
    (loss,) = kept_blocks(before, after, ())
    assert loss.kind is BlockLossKind.BOARD_UNREADABLE
    assert loss.message.startswith("whether the routed blocks are whole cannot be told: ")


def test_a_number_that_is_none_is_a_loss_not_an_error() -> None:
    (loss,) = kept_blocks(_BEFORE, _board(_MCU, R1=_part("R1", at="five 5")), ())
    assert loss.kind is BlockLossKind.BOARD_UNREADABLE
