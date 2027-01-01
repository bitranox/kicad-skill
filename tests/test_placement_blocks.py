"""Moves on a board with block groups: which parts and which copper they take, and what each move command refuses.

The two-block board with both blocks routed; R5 and R6 are in no block. No case gets as far as the router or KiCad.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, grouped_part, ident, segment, two_blocks
from role_fixtures import cap, ic, netlist_file, pad

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_judge import judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesRequest, applied_moves, apply_board_moves
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome
    from kicad_skill.domain.pcb.block_moves import MovedBoard

#: Settings no router can be built from: a request that got as far as the build fails with another error.
_NO_ROUTER = KrtSettings(repository="")
_UP = (0.0, -1.0)


def _group(name: str, *members: str) -> str:
    return render_group(BoardGroup(name, ident(name), tuple(ident(member) for member in members)))


_BLOCKS = (_group("block:left", "R1", "R2", "a", "link"), _group("block:right", "R3", "R4", "b"))


def _routed(*extra: str, link: str = "LINK") -> str:
    """``link`` has copper in block ``left`` only; R5 is on it, R6 on ``FREE`` and on ground."""
    parts = (
        grouped_part("R5", 22, 30, pad("1", -1, 0, link), pad("2", 1, 0, "OTHER")),
        grouped_part("R6", 30, 30, pad("1", -1, 0, "FREE"), pad("2", 1, 0, "GND")),
    )
    copper = (segment("A", "a"), segment(link, "link"), segment("B", "b"))
    return two_blocks(*parts, *copper, *_BLOCKS, *extra)


def _moved(text: str, *moves: PartMove | BlockMove) -> MovedBoard:
    return applied_moves(text, moves, derive_roles(read_board(text)), project=None)


# --- a part of a block -----------------------------------------------------------------------


def test_a_block_moved_by_the_name_a_netlist_gives_it_goes_with_its_copper_or_without_any(tmp_path: Path) -> None:
    order = order_request(RouteRules(), roles_file=None, netlist_file=str(netlist_file(tmp_path / "b.net", BLOCKS)))
    move = [BlockMove(block="left", shift=_UP)]
    moved = applied_moves(_routed(), move, order.roles(read_board(_routed())), project=None)
    assert (moved.carried, moved.moved) == (("left",), ("R1", "R2"))
    bare = applied_moves(_UNROUTED, move, order.roles(read_board(_UNROUTED)), project=None)
    assert (bare.carried, bare.moved, bare.unrouted) == ((), ("R1", "R2"), ("left",))
    assert _BLOCK_LEFT.strip() in bare.text, "the group stays"


def test_a_part_in_a_group_of_the_users_moves() -> None:
    assert _moved(_routed(_group("mine", "R6")), PartMove("R6", shift=_UP)).moved == ("R6",)


def _with_id(item: str, name: str) -> str:
    return item.replace('(layer "F.Cu")', f'(layer "F.Cu") (uuid "{ident(name)}")', 1)


def _capped() -> str:
    """U1 in no block; its decoupling capacitor C1 is in the routed block ``cap``."""
    return _routed(
        _with_id(ic("U1", 20, 20), "U1"), _with_id(cap("C1", 14.5, 20, "100n"), "C1"), _group("block:cap", "C1")
    )


def test_a_block_whose_capacitor_goes_along_with_its_part_is_taken_whole() -> None:
    text = _routed(
        _with_id(ic("U1", 20, 20), "U1"),
        _with_id(cap("C1", 14.5, 20, "100n"), "C1"),
        segment("+5V", "supply"),
        _group("block:mcu", "U1", "C1", "supply"),
    )
    assert _moved(text, PartMove("U1", shift=_UP)).carried == ("mcu",)
    alone = _moved(text, PartMove("U1", shift=_UP, caps_along=False))
    assert (alone.carried, dict(alone.again)) == ((), {"mcu": ("U1", "C1")})


def test_the_part_moves_when_its_capacitor_is_left_where_it_is() -> None:
    assert _moved(_capped(), PartMove("U1", shift=_UP, caps_along=False)).moved == ("U1",)


def test_a_capacitor_of_a_block_goes_along_with_a_part_outside_and_leaves_its_block_to_be_routed_again() -> None:
    """U1 stands in no block; C1 is in one with R7. Left where it is, C1 and all copper of its block stay."""
    text = _routed(
        _with_id(ic("U1", 20, 20), "U1"),
        _with_id(cap("C1", 14.5, 20, "100n"), "C1"),
        grouped_part("R7", 14.5, 24, pad("1", -1, 0, "+5V"), pad("2", 1, 0, "X")),
        segment("+5V", "supply"),
        _group("block:cap", "C1", "R7", "supply"),
    )
    along = _moved(text, PartMove("U1", shift=_UP))
    assert (along.moved, dict(along.again)) == (("U1", "C1"), {"cap": ("C1", "R7")})
    assert ident("supply") not in along.text
    alone = _moved(text, PartMove("U1", shift=_UP, caps_along=False))
    assert (alone.moved, alone.carried, dict(alone.again)) == (("U1",), (), {})
    assert ident("supply") in alone.text


# --- a part outside the blocks ---------------------------------------------------------------

_LOOSE = segment("LINK", "loose")


@pytest.mark.parametrize("link", ["LINK", "/x/A{slash}1"])
def test_a_part_on_a_net_all_of_whose_copper_is_in_blocks_moves(link: str) -> None:
    assert _moved(_routed(link=link), PartMove("R5", shift=_UP)).moved == ("R5",)


@pytest.mark.parametrize(("link", "shown"), [("LINK", "LINK"), ("/x/A{slash}1", "/x/A/1")])
def test_a_part_on_a_net_with_copper_in_a_block_and_beside_it_moves_and_the_loose_copper_goes(
    link: str, shown: str
) -> None:
    text = _routed(segment(link, "loose"), segment("OTHER", "o"), segment("B", "b2"), link=link)
    moved = _moved(text, PartMove("R5", shift=_UP))
    assert (moved.moved, moved.to_route, moved.left) == (("R5",), ("R5",), ())
    left = {item.uuid for item in copper_items(moved.text)}
    assert left == {ident(name) for name in ("a", "link", "b", "b2")}, "the block's copper and that of other nets"
    assert shown in {pad.net for fp in read_board(moved.text).footprints for pad in fp.pads if fp.reference == "R5"}


def test_loose_copper_of_other_nets_and_of_ground_holds_no_part_back() -> None:
    ground = (segment("GND", "g1"), segment("GND", "g2"), _group("block:cap", "g1"))
    text = _routed(segment("OTHER", "o"), segment("FREE", "f"), *ground)
    assert _moved(text, PartMove("R5", shift=_UP), PartMove("R6", shift=_UP)).moved == ("R5", "R6")


def test_a_capacitor_that_goes_along_takes_the_loose_copper_of_its_nets_away_too() -> None:
    text = _routed(
        _with_id(ic("U1", 20, 20), "U1"),
        _with_id(cap("C1", 14.5, 20, "100n"), "C1"),
        segment("+5V", "held"),
        segment("+5V", "stray"),
        _group("block:cap", "held"),
    )
    moved = _moved(text, PartMove("U1", shift=_UP))
    assert moved.moved == ("U1", "C1")
    assert ident("held") in moved.text and ident("stray") not in moved.text


# --- each command ----------------------------------------------------------------------------


def _file(tmp_path: Path, text: str) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    return pcb


#: The blocks with their parts alone: a board whose tracks were never drawn, which judge-moves takes as unrouted.
_BLOCK_LEFT = _group("block:left", "R1", "R2")
_UNROUTED = two_blocks(_BLOCK_LEFT, _group("block:right", "R3", "R4"))
_BROKEN = _group("block:cap", "gone")


@pytest.mark.parametrize("command", ["apply-moves", "judge-moves routed", "judge-moves unrouted"])
def test_the_move_commands_refuse_a_broken_group_before_anything_runs(tmp_path: Path, command: str) -> None:
    whole = _UNROUTED if command == "judge-moves unrouted" else _routed()
    pcb = _file(tmp_path, whole.rstrip()[:-1] + _BROKEN + "\n)\n")
    before = pcb.read_bytes()
    request = MovesRequest(moves=(PartMove("R1", shift=_UP),), order=OrderRequest())
    run = apply_board_moves if command == "apply-moves" else judge_board_moves
    with pytest.raises(InputError, match=r"broken block groups: .*names nothing"):
        run(pcb, request, settings=_NO_ROUTER)
    assert pcb.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == [pcb.name]


def test_a_part_of_a_block_without_copper_is_judged_on_an_unrouted_copy_and_the_group_stays(tmp_path: Path) -> None:
    """R1 and R2 stand on each other; R2 moved off is better."""
    text = two_blocks(_BLOCK_LEFT).replace("(at 10 14)", "(at 10 10.5)", 1)
    pcb = _file(tmp_path, text)
    request = MovesRequest(moves=(PartMove("R2", shift=(0, 4)),), order=OrderRequest())
    outcome = judge_board_moves(pcb, request, settings=_NO_ROUTER)
    assert outcome.answer is Answer.YES, outcome.data
    assert _BLOCK_LEFT.strip() in pcb.read_text(encoding="utf-8")


@pytest.mark.parametrize("run", [apply_board_moves, judge_board_moves])
def test_a_netlist_that_puts_another_part_in_the_block_refuses_the_moves(
    tmp_path: Path, run: Callable[..., Outcome]
) -> None:
    pcb = _file(tmp_path, _UNROUTED)
    netlist = str(netlist_file(tmp_path / "b.net", {**BLOCKS, "R4": "left"}))
    order = order_request(RouteRules(), roles_file=None, netlist_file=netlist)
    with pytest.raises(InputError, match="R4 is in the block but not in its group"):
        run(pcb, MovesRequest(moves=(PartMove("R9", shift=_UP),), order=order), settings=_NO_ROUTER)


def test_an_unrouted_judgement_says_that_the_blocks_parts_were_not_checked(tmp_path: Path) -> None:
    text = two_blocks(grouped_part("R5", 22, 30, pad("1", -1, 0, "LINK")), _group("block:left", "R1", "R2"))
    request = MovesRequest(moves=(PartMove("R5", shift=(0, -18)),), order=OrderRequest())
    outcome = judge_board_moves(_file(tmp_path, text), request, settings=_NO_ROUTER)
    assert (outcome.answer, [entry.what for entry in outcome.skipped]) == (Answer.YES, ["block groups"])


def test_board_move_moves_a_part_on_a_net_with_loose_copper_since_it_routes_nothing(tmp_path: Path) -> None:
    pcb = _file(tmp_path, _routed(_LOOSE))
    outcome = move_board_footprint(pcb, move=FootprintMove("R5", rotate=90))
    assert (outcome.answer, [entry.what for entry in outcome.skipped]) == (Answer.YES, ["block groups"])


def test_board_move_refuses_a_broken_group(tmp_path: Path) -> None:
    text = _routed(_BROKEN)
    pcb = _file(tmp_path, text)
    with pytest.raises(InputError, match="broken block groups"):
        move_board_footprint(pcb, move=FootprintMove("R1", rotate=90))
    assert pcb.read_text(encoding="utf-8") == text and [p.name for p in tmp_path.iterdir()] == [pcb.name]


def test_board_move_moves_a_part_of_a_block_without_copper_and_its_group_stays(tmp_path: Path) -> None:
    pcb = _file(tmp_path, _UNROUTED)
    assert move_board_footprint(pcb, move=FootprintMove("R1", to=(20, 20))).answer is Answer.YES
    text = pcb.read_text(encoding="utf-8")
    moved = read_board(text).footprint("R1").position
    assert (moved.x, moved.y) == (20, 20)
    assert _BLOCK_LEFT.strip() in text
