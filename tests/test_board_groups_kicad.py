"""A block group through KiCad's own reader: KiCad keeps the group kicad-skill writes, minus a member naming nothing."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from board_fixtures import footprint_uuid, needs_cli_and_footprints, resaved, ring_board

from kicad_skill.domain.pcb.board_groups import (
    BoardGroup,
    GroupFinding,
    GroupFindingKind,
    block_groups,
    board_groups,
    may_hold_block_groups,
    render_group,
)
from kicad_skill.domain.pcb.copper_lock import lock_copper
from kicad_skill.domain.pcb.kept_blocks import kept_blocks
from kicad_skill.domain.pcb.replaced_copper import CopperSwap, replace_copper
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

_BLOCKS = {"R1": "left", "R2": "left", "R3": "right", "R4": "right"}
_GROUP_UUID = "6b0c0000-0000-4000-8000-000000000001"
_STALE = "6b0c0000-0000-4000-8000-00000000dead"


def test_kicad_keeps_a_written_block_group_and_drops_only_the_member_that_names_nothing(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    group = BoardGroup("block:left", _GROUP_UUID, (footprint_uuid("R2"), _STALE, footprint_uuid("R1")))
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [render_group(group)]), encoding="utf-8")
    written = board.read_text(encoding="utf-8")
    assert block_groups(written, _BLOCKS).findings == (
        GroupFinding(GroupFindingKind.MEMBER_NAMES_NOTHING, "left", _STALE, _GROUP_UUID),
    )

    saved = resaved(board).read_text(encoding="utf-8")

    (kept,) = board_groups(saved)
    assert (kept.name, kept.uuid) == (group.name, group.uuid)
    assert sorted(kept.members) == sorted((footprint_uuid("R1"), footprint_uuid("R2")))
    assert block_groups(saved, _BLOCKS).findings == ()
    assert block_groups(saved, _BLOCKS).blocks[0].footprints in (("R1", "R2"), ("R2", "R1"))


_SEGMENT = "6b0c0000-0000-4000-8000-0000000000a1"
_TRACK = f'\t(segment (start 10 10) (end 10 5) (width 0.25) (layer "F.Cu") (net "D") (uuid "{_SEGMENT}"))\n'


@pytest.mark.parametrize("block_first", [True, False], ids=["block group first", "user group first"])
def test_kicad_keeps_a_member_two_groups_list_only_in_the_group_written_later(
    tmp_path: Path, block_first: bool
) -> None:
    # each group keeps a footprint of its own, so neither is left empty (and dropped) when KiCad moves the segment
    block = BoardGroup("block:left", _GROUP_UUID, (_SEGMENT, footprint_uuid("R1")))
    mine = BoardGroup("mine", "6b0c0000-0000-4000-8000-000000000002", (_SEGMENT, footprint_uuid("R3")))
    first, later = (block, mine) if block_first else (mine, block)
    board = ring_board(tmp_path / "ring.kicad_pcb")
    text = insert_items(board.read_text(encoding="utf-8"), [_TRACK, render_group(first), render_group(later)])
    board.write_text(text, encoding="utf-8")

    kept = {group.name: group.members for group in board_groups(resaved(board).read_text(encoding="utf-8"))}

    assert _SEGMENT in kept[later.name]
    assert _SEGMENT not in kept[first.name]


@pytest.mark.parametrize(
    "name",
    ["block:a/b", "block:a{slash}b", 'block:\u00e4 "q" \\x', "block:"],
    ids=["slash", "KiCad's", "signs", "bare"],
)
def test_kicad_writes_the_prefix_of_a_block_group_plainly(tmp_path: Path, name: str) -> None:
    # may_hold_block_groups looks for it in the text, without a parse
    board = ring_board(tmp_path / "ring.kicad_pcb")
    group = render_group(BoardGroup(name, _GROUP_UUID, (footprint_uuid("R1"),)))
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [group]), encoding="utf-8")
    saved = resaved(board).read_text(encoding="utf-8")
    assert [kept.name for kept in board_groups(saved)] == [name]
    assert '(group "block:' in saved


def test_kicad_reads_a_prefix_written_in_character_codes_as_a_block_group(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    group = render_group(BoardGroup("block:left", _GROUP_UUID, (footprint_uuid("R1"),)))
    coded = group.replace('"block:', r'"\x62lock:')
    text = insert_items(board.read_text(encoding="utf-8"), [coded])
    board.write_text(text, encoding="utf-8")
    assert may_hold_block_groups(text)
    assert [kept.name for kept in board_groups(resaved(board).read_text(encoding="utf-8"))] == ["block:left"]


_TURNS = {"R1": 90, "R2": -90, "R3": 180, "R4": 33.3}


def test_a_board_kicad_saves_again_keeps_its_blocks(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    text = board.read_text(encoding="utf-8")
    for reference, turn in _TURNS.items():
        place = re.search(rf'\(uuid "{footprint_uuid(reference)}"\)\s*\(at [-\d.]+ [-\d.]+', text)
        assert place is not None
        text = f"{text[: place.end()]} {turn}{text[place.end() :]}"
    # the later UUID first, so KiCad has something to sort
    tracks = [_TRACK.replace(_SEGMENT, ident) for ident in (_SEGMENT[:-1] + "9", _SEGMENT)]
    text = insert_items(text, tracks)
    members = {
        "block:right": (footprint_uuid("R4"), footprint_uuid("R3"), _SEGMENT[:-1] + "9"),
        "block:left": (footprint_uuid("R2"), footprint_uuid("R1"), _SEGMENT),
    }
    groups = [BoardGroup(name, f"{_GROUP_UUID[:-1]}{9 - i}", held) for i, (name, held) in enumerate(members.items())]
    text = lock_copper(insert_items(text, [render_group(group) for group in groups]), [_SEGMENT])
    board.write_text(text, encoding="utf-8")

    saved = resaved(board).read_text(encoding="utf-8")

    assert [group.name for group in board_groups(saved)] != [group.name for group in groups], "KiCad sorts the groups"
    assert kept_blocks(text, saved, ()) == ()
    assert [loss.block for loss in kept_blocks(text, saved.replace("(locked yes)", ""), ())] == ["left"]


def test_kicad_keeps_a_replaced_track_in_its_group_and_locked(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    group = render_group(BoardGroup("block:left", _GROUP_UUID, (footprint_uuid("R1"), _SEGMENT)))
    before = lock_copper(insert_items(board.read_text(encoding="utf-8"), [_TRACK, group]), [_SEGMENT])
    bare = _TRACK.replace(f' (uuid "{_SEGMENT}")', "")
    done = replace_copper(before, [CopperSwap(bare, old=(0,))])
    board.write_text(done.text, encoding="utf-8")
    assert kept_blocks(before, resaved(board).read_text(encoding="utf-8"), done.replaced) == ()
