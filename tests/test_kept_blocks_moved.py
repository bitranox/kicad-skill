"""The block check after a move: a carried block moved as one rigid piece, a block routed again is whole again."""

from __future__ import annotations

import pytest
from block_fixtures import BLOCKS, ident
from routed_block_fixtures import LEFT, group, routed_blocks_board, track

from kicad_skill.domain.pcb.board_groups import GroupFinding, GroupFindingKind
from kicad_skill.domain.pcb.kept_blocks import BlockLoss, BlockLossKind, MovedBlocks, kept_blocks, moved_blocks
from kicad_skill.domain.pcb.moves import BlockMove, PartMove, apply_moves

_CARRIED = MovedBlocks(carried=frozenset({"left"}))
_AGAIN = MovedBlocks(again=frozenset({"left"}))
_BEFORE = routed_blocks_board()
_AFTER = apply_moves(_BEFORE, [BlockMove(block="left", rotate=30.5, shift=(3, 4))], caps={}, blocks=BLOCKS).text


def _changed(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1
    return text.replace(old, new)


def test_a_block_carried_as_one_piece_lost_nothing() -> None:
    assert kept_blocks(_BEFORE, _AFTER, (), moved=_CARRIED) == ()


def test_a_block_that_moved_without_being_named_is_a_loss() -> None:
    assert {loss.kind for loss in kept_blocks(_BEFORE, _AFTER, ())} == {BlockLossKind.PART_MOVED}


def test_copper_that_stayed_while_its_block_moved_is_told() -> None:
    after = _changed(_AFTER, _via_line(_AFTER), _via_line(_BEFORE))
    assert kept_blocks(_BEFORE, after, (), moved=_CARRIED) == (
        BlockLoss(BlockLossKind.COPPER_LEFT_BEHIND, "left", ident("a-via"), net="A"),
    )


def _via_line(text: str) -> str:
    return next(line for line in text.splitlines() if ident("a-via") in line and "(via" in line)


def test_a_part_that_moved_otherwise_than_its_block_is_told() -> None:
    after = apply_moves(_BEFORE, [BlockMove(block="left", shift=(3, 4))], caps={}, blocks=BLOCKS).text
    after = _changed(after, "(at 13 18", "(at 13 19")
    assert kept_blocks(_BEFORE, after, (), moved=_CARRIED) == (BlockLoss(BlockLossKind.PART_MOVED, "left", "R2"),)


def test_another_block_that_moved_along_is_a_loss() -> None:
    after = apply_moves(_AFTER, [BlockMove(block="right", shift=(0, 4))], caps={}, blocks=BLOCKS).text
    assert {(loss.kind, loss.block) for loss in kept_blocks(_BEFORE, after, (), moved=_CARRIED)} == {
        (BlockLossKind.PART_MOVED, "right")
    }


def test_a_track_of_a_block_on_another_net_is_a_loss_and_an_escaped_name_is_the_same_net() -> None:
    old = '(net "B") (uuid'
    renamed = _changed(_BEFORE, old, '(net "LINK") (uuid')
    assert kept_blocks(_BEFORE, renamed, ()) == (
        BlockLoss(BlockLossKind.COPPER_RENETTED, "right", ident("b"), net="B"),
    )
    slashed, escaped = _changed(_BEFORE, old, '(net "a/B") (uuid'), _changed(_BEFORE, old, '(net "a{slash}B") (uuid')
    assert kept_blocks(slashed, escaped, ()) == ()


def _again(*items: str) -> str:
    """The board with the copper and the group of ``left`` replaced by ``items``."""
    kept = [line for line in _BEFORE.splitlines() if not any(ident(name) in line for name in ("a", "a-arc", "a-via"))]
    text = "\n".join(kept)
    start = text.index('\t(group "block:left"')
    end = text.index('\t(group "block:right"')
    return _changed(text, text[start:end], "".join(f"{item}\n" for item in items))


_NEW = track("new", "A", (9, 10), (9, 14), locked=True)


@pytest.mark.parametrize(
    ("after", "losses"),
    [
        pytest.param(_again(_NEW, group("left", ident("new"))), (), id="whole"),
        pytest.param(_again(_NEW), (BlockLossKind.GROUP_GONE,), id="no-group"),
        pytest.param(_again(group("left")), (BlockLossKind.NOT_ROUTED_AGAIN,), id="no-copper"),
        pytest.param(_BEFORE, (BlockLossKind.NOT_ROUTED_AGAIN,), id="the-old-copper"),
        pytest.param(
            _again(_NEW.replace(" (locked yes)", ""), group("left", ident("new"))),
            (BlockLossKind.COPPER_UNLOCKED,),
            id="unlocked",
        ),
        pytest.param(
            _again(_NEW, group("left", ident("new")).replace(f'"{ident("R2")}"', "")),
            (BlockLossKind.PART_OUT_OF_GROUP,),
            id="a-part-left-out",
        ),
    ],
)
def test_a_block_routed_again_holds_its_parts_and_new_locked_copper(
    after: str, losses: tuple[BlockLossKind, ...]
) -> None:
    assert tuple(loss.kind for loss in kept_blocks(_BEFORE, after, (), moved=_AGAIN)) == losses


@pytest.mark.parametrize(
    ("after", "found"),
    [
        pytest.param(_BEFORE, MovedBlocks(), id="nothing-moved"),
        pytest.param(_AFTER, _CARRIED, id="carried"),
        pytest.param(_again(_NEW, group("left", ident("new"))), _AGAIN, id="routed-again"),
    ],
)
def test_the_blocks_a_board_moved_are_read_from_the_two_boards(after: str, found: MovedBlocks) -> None:
    assert moved_blocks(_BEFORE, after) == found


_BARE = _BEFORE.replace(group("left", *LEFT), group("left"))
_PART_MOVED = apply_moves(_BARE, [PartMove("R1", shift=(1, 0))], caps={}).text
_UNROUTED = MovedBlocks(unrouted=frozenset({"left"}))


def test_a_part_of_a_group_without_copper_may_move_when_the_command_names_the_block() -> None:
    assert moved_blocks(_BARE, _PART_MOVED) == _UNROUTED
    assert kept_blocks(_BARE, _PART_MOVED, (), moved=_UNROUTED) == ()
    assert kept_blocks(_BARE, _PART_MOVED, ()) == (BlockLoss(BlockLossKind.PART_MOVED, "left", "R1"),)


def test_a_group_without_copper_still_has_to_be_there_and_list_its_parts() -> None:
    ungrouped = _changed(_PART_MOVED, group("left"), "")
    assert [loss.kind for loss in kept_blocks(_BARE, ungrouped, (), moved=_UNROUTED)] == [BlockLossKind.GROUP_GONE]
    shorter = _changed(_PART_MOVED, group("left"), group("left").replace(f'"{ident("R2")}"', ""))
    assert kept_blocks(_BARE, shorter, (), moved=_UNROUTED) == (
        BlockLoss(BlockLossKind.PART_OUT_OF_GROUP, "left", "R2"),
    )


def test_a_part_moved_out_of_its_routed_block_reads_as_carried_and_its_copper_as_left_behind() -> None:
    """What a proposal judged by a version that knew no routed blocks holds."""
    after = apply_moves(_BEFORE.replace("block:left", "mine"), [PartMove("R1", shift=(1, 0))], caps={}).text
    after = after.replace('"mine"', '"block:left"')
    losses = kept_blocks(_BEFORE, after, (), moved=moved_blocks(_BEFORE, after))
    assert BlockLossKind.COPPER_LEFT_BEHIND in {loss.kind for loss in losses}


@pytest.mark.parametrize(
    "said",
    [
        pytest.param(BlockLoss(BlockLossKind.GROUP_GONE, "a\nb", "g1").message, id="a-loss"),
        pytest.param(GroupFinding(GroupFindingKind.GROUP_IN_GROUP, "a\nb", "g2", "g1").message, id="a-finding"),
    ],
)
def test_a_line_break_in_a_block_name_never_breaks_a_message(said: str) -> None:
    assert "\n" not in said
    assert "a\\nb" in said
