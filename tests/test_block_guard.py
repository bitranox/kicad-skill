"""The guard for block groups before a command: what it refuses, in which words, and what it leaves unchecked."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ident, segment, two_blocks
from role_fixtures import netlist_file
from routed_block_fixtures import routed_blocks_board
from shell_fixtures import UNPRINTABLE, needs_bash, needs_dash, read_by

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.block_guard import (
    blocks_not_whole,
    refuse_nested,
    require_intact_groups,
    require_whole_blocks,
)
from kicad_skill.adapters.operations.block_request import read_block_request
from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
from kicad_skill.domain.pcb.board_groups import BlockReading, remove_options
from kicad_skill.domain.pcb.kept_blocks import MovedBlocks
from kicad_skill.domain.pcb.moves import BlockMove, apply_moves

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic


def _group(name: str, *members: str, uuid: str = "") -> str:
    held = " ".join(f'"{ident(member)}"' for member in members)
    return f'\t(group "{name}" (uuid "{ident(uuid or name)}") (members {held}))'


_LEFT = _group("block:left", "R1", "R2", "a")
_RIGHT = _group("block:right", "R3", "R4", "b")
_TRACKS = (segment("A", "a"), segment("B", "b"))


def _named(name: str) -> str:
    return f"group {name} ({ident(name)})"


# --- the words of the refusals ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("groups", "said"),
    [
        (
            (_group("block:left", "R1", "R2", "inner", "nameless"), _group("inner", "a"), _group("", uuid="nameless")),
            f"{_named('block:left')} holds {_named('inner')}; {_named('block:left')} holds an unnamed group "
            f"({ident('nameless')}); which tracks belong to the block cannot be told then: ungroup the inner group in "
            "KiCad, save the board and run the command again",
        ),
        (
            (_group("block:", "R1", uuid="one"), _group("block:", "R2", uuid="two")),
            f"a group named only block: ({ident('one')}, {ident('two')}) names no block; ungroup it in KiCad and save "
            "the board; tracks and vias it held are then deleted by route-blocks --clear-loose",
        ),
        (
            (_group("block:left", "R1", "gone"), _RIGHT),
            f"broken block groups: {_named('block:left')}: member {ident('gone')} names nothing on the board; "
            f"{_named('block:left')}: R2 is in the block but not in its group; route-blocks --remove BLOCK takes a "
            "block's group and copper away",
        ),
    ],
    ids=["a group inside", "named only the prefix", "broken"],
)
def test_route_blocks_refuses_a_broken_group_in_these_words(tmp_path: Path, groups: tuple[str, ...], said: str) -> None:
    net = str(netlist_file(tmp_path / "b.net", BLOCKS))
    with pytest.raises(InputError) as refused:
        read_block_request(two_blocks(*_TRACKS, *groups), RouteBlocksInput(netlist=net))
    assert str(refused.value) == said


# --- the guard, with and without the parts' blocks -------------------------------------------

_NETLIST = BlockReading(BLOCKS, from_netlist=True)
_ONE_OVERRIDE = BlockReading({"R1": "left"}, from_netlist=False)
_READINGS = pytest.mark.parametrize("reading", [None, _ONE_OVERRIDE, _NETLIST], ids=["none", "one part", "netlist"])


def _whole(*extra: str, left: str = _LEFT) -> str:
    return two_blocks(*_TRACKS, left, _RIGHT, *extra)


_HOLDS_A_GROUP = _whole(_group("inner", "a"), left=_group("block:left", "R1", "R2", "inner"))


@_READINGS
@pytest.mark.parametrize(
    ("text", "said"),
    [
        (_HOLDS_A_GROUP, "ungroup the inner"),
        (_whole(_group("block:")), "names no block; ungroup it"),
        (_whole(left=_group("block:left", "R1", "R2", "gone")), "names nothing on the board.*--remove BLOCK"),
        (_whole(_group("mine", "a")), "is also in group mine .*--remove BLOCK"),
        (_whole(_group("block:left", uuid="twin")), "more than one group.*--remove BLOCK"),
    ],
    ids=["a group inside", "named only the prefix", "names nothing", "in another group", "two groups"],
)
def test_a_structural_fault_is_refused_whatever_names_the_blocks(
    text: str, said: str, reading: BlockReading | None
) -> None:
    with pytest.raises(InputError, match=said):
        require_intact_groups(text, reading)


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (_whole(left=_group("block:left", "R1", "a")), "R2 is in the block but not in"),
        (
            _whole(_group("block:ghost", "g"), segment("GND", "g")),
            "ghost is not a block of the roles reading",
        ),
        (
            two_blocks(*_TRACKS, _group("block:left", "R1", "R2", "R4", "a"), _group("block:right", "R3", "b")),
            "R4 is in the group but its block is another",
        ),
    ],
    ids=["a part missing", "no such block", "a part of another block"],
)
def test_a_membership_fault_is_refused_only_where_the_reading_can_tell_it(text: str, said: str) -> None:
    every_part = BlockReading(BLOCKS, from_netlist=False)
    for reading in (_NETLIST, every_part):
        with pytest.raises(InputError, match=f"broken block groups: .*{said}.*--remove BLOCK"):
            require_intact_groups(text, reading)
    for reading in (None, _ONE_OVERRIDE):
        assert len(require_intact_groups(text, reading)) == 1


@_READINGS
def test_whole_blocks_pass_and_only_a_reading_that_cannot_tell_leaves_a_word(reading: BlockReading | None) -> None:
    told = require_intact_groups(_whole(), reading)
    if reading is _NETLIST:
        assert told == ()
        return
    (entry,) = told
    assert entry.what == "block groups"
    assert "not checked" in entry.reason
    assert "board route-blocks with the netlist" in entry.reason


@pytest.mark.parametrize("text", ["no board at all", '(kicad_pcb (group "mine"'], ids=["no board", "cut off"])
def test_a_text_without_a_block_group_is_not_even_parsed(text: str) -> None:
    # parsing either would raise BoardFileError
    assert require_intact_groups(text, None) == ()
    refuse_nested(text)


def test_a_board_that_only_mentions_a_block_group_passes_without_a_word() -> None:
    assert require_intact_groups(two_blocks('\t(gr_text "block:left" (at 1 1) (layer "F.SilkS"))'), None) == ()


def test_only_the_group_inside_bars_a_command_that_takes_broken_blocks_away() -> None:
    refuse_nested(_whole(_group("block:"), _group("mine", "a")))
    with pytest.raises(InputError, match="ungroup the inner group"):
        refuse_nested(_HOLDS_A_GROUP)


# --- route-blocks reads its request by the same guard ----------------------------------------


def _roles(folder: Path, **blocks: str) -> str:
    path = folder / "roles.toml"
    path.write_text("[blocks]\n" + "".join(f'{ref} = "{name}"\n' for ref, name in blocks.items()), encoding="utf-8")
    return str(path)


def test_a_roles_file_for_one_block_leaves_the_routed_one_whole_and_says_so(tmp_path: Path) -> None:
    roles = _roles(tmp_path, R3="right", R4="right")
    request = read_block_request(two_blocks(segment("A", "a"), _LEFT), RouteBlocksInput(roles=roles))
    assert request.names == ("right",)
    assert [entry.what for entry in request.skipped] == ["block left", "block groups"]
    assert request.earlier == {"left": ("LINK",)}, "its nets are read off its group, which the roles file leaves out"


def _with_sheets(text: str, **sheets: str) -> str:
    """The board ``text`` with the sheet name of each named part written on it, as KiCad's netlist import does."""
    for ref, sheet in sheets.items():
        named = f'(property "Reference" "{ref}"'
        assert text.count(named) == 1
        text = text.replace(named, f'(sheetname "{sheet}") {named}')
    return text


def test_a_board_where_only_some_parts_carry_a_sheet_name_keeps_its_routed_block() -> None:
    text = _with_sheets(two_blocks(segment("A", "a"), _LEFT), R1="left", R3="right", R4="right")
    request = read_block_request(text, RouteBlocksInput())
    assert request.names == ("right",)
    assert [entry.what for entry in request.skipped] == ["block left", "block groups"]
    assert request.earlier == {"left": ("LINK",)}


def test_a_board_whose_held_parts_all_carry_a_sheet_name_is_checked_without_a_netlist() -> None:
    text = _with_sheets(two_blocks(segment("A", "a"), _LEFT), R1="left", R2="right", R3="right", R4="right")
    with pytest.raises(InputError, match="R2 is in the group but its block is another"):
        read_block_request(text, RouteBlocksInput())


def test_the_option_that_takes_blocks_away_is_repeated_and_a_name_is_quoted_for_the_shell() -> None:
    """A block's name comes from the board file, and the way out is a command the reader copies."""
    assert remove_options(["right", "left"]) == "--remove left --remove right"
    assert remove_options(["a b; rm -r x"]) == "--remove 'a b; rm -r x'"


@pytest.mark.parametrize("name", UNPRINTABLE)
def test_a_block_name_that_does_not_print_is_one_quoted_word_of_plain_text_and_hex_escapes(name: str) -> None:
    options = remove_options([name])
    assert options.isprintable()
    assert options.startswith("--remove $'") and options.endswith("'") and options.count("'") == 2
    assert "\\" not in re.sub(r"\\x[0-9a-f]{2}", "", options)


@needs_bash
@pytest.mark.parametrize("name", [*UNPRINTABLE, "plain name", "it's", "a'; echo INJECTED #"])
def test_bash_reads_the_option_that_takes_a_block_away_as_the_blocks_name(name: str) -> None:
    assert read_by("bash", remove_options([name])) == f"--remove|{name}|"


@needs_dash
@pytest.mark.parametrize("name", UNPRINTABLE)
def test_a_shell_that_knows_no_escape_quotes_reads_one_word_and_runs_nothing(name: str) -> None:
    """``dash`` takes the dollar sign and what stands between the quotes as they are."""
    options = remove_options([name])
    assert read_by("dash", options) == "--remove|$" + options.removeprefix("--remove $'")[:-1] + "|"


# --- after the command: a block it carried -----------------------------------------------------

_CARRIED = MovedBlocks(carried=frozenset({"left"}))


def _carried() -> tuple[str, str]:
    """The board with two routed blocks, and with ``left`` turned and shifted whole."""
    before = routed_blocks_board()
    move = BlockMove(block="left", rotate=90, shift=(1, 2))
    return before, apply_moves(before, [move], caps={}, blocks=BLOCKS).text


def test_a_block_named_as_carried_keeps_no_board_from_being_written_and_one_not_named_does() -> None:
    before, after = _carried()
    assert blocks_not_whole(before, after, moved=_CARRIED) == ""
    assert blocks_not_whole(before, after).startswith("a routed block would not stay whole: block left: R1 has moved")


def test_a_command_without_a_report_refuses_a_moved_block_unless_it_is_named_as_carried() -> None:
    before, after = _carried()
    require_whole_blocks(before, after, moved=_CARRIED)
    with pytest.raises(InputError, match=r"block left: R1 has moved.*; nothing was written$"):
        require_whole_blocks(before, after)
