"""A board without its routing: what goes, what stays for its heat parts and locks, and what is told of it."""

from __future__ import annotations

import pytest
from block_fixtures import ground_via, grouped_part, ident
from cooled_board_fixtures import OUTSIDE, Q1, R1, cooled_board, cooled_tht_board
from role_fixtures import board, filled, pad, part, track, via

from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.cooling import cooling_layout, cooling_zones, keepout_items, via_items
from kicad_skill.domain.pcb.copper_fit import vias_in_the_way
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import heat_parts
from kicad_skill.domain.pcb.moves import PartMove, apply_moves, routed_blocks
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.unrouted import TakenNet, UnroutedBoard, without_routing
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.copper import board_span

_COPPER = {kind.value for kind in CopperKind}
_ARC = '\t(arc (start 30 5) (mid 31 5.4) (end 32 6) (width 0.25) (layer "F.Cu") (net "A") (uuid "arc"))'


def _unrouted(text: str, *, keep_vias_of: tuple[str, ...] = ()) -> UnroutedBoard:
    """``text`` without its routing, its heat parts those the board itself tells, as on a board without roles."""
    geo = read_board(text)
    return without_routing(text, cooling_layout(geo, heat_parts(text, geo)), keep_vias_of=keep_vias_of)


def _places(text: str) -> set[Point]:
    return {view.position for view in read_board(text).vias}


def _kinds(text: str) -> list[str]:
    return sorted({item.kind.value for item in copper_items(text)})


def _ids(text: str) -> list[str]:
    return [item.uuid for item in copper_items(text) if item.uuid]


def _other_items(text: str) -> list[str]:
    """Everything on the board but tracks, arcs and vias, as written."""
    return [text[item.start : item.end] for item in board_span(text).items if item.is_list and item.head not in _COPPER]


def _named(line: str, uuid: str, *, lock: bool = False) -> str:
    return line[: line.rindex(")")] + (" (locked yes)" if lock else "") + f' (uuid "{uuid}"))'


def _on(text: str, *items: str) -> str:
    return insert_items(text, [f"{item}\n" for item in items])


def _teardrop(net: str, uuid: str) -> str:
    return (
        f'\t(zone (net "{net}") (layer "F.Cu") (uuid "{uuid}") (attr (teardrop (type padvia)))'
        " (polygon (pts (xy 38 35) (xy 39 34.5) (xy 39 35.5))))"
    )


# --- what goes and what stays -------------------------------------------------------------------


def test_ground_tracks_and_free_ground_vias_go() -> None:
    routed = _on(cooled_board(), track("GND", (22, 20), (45, 5)), track("A", (39, 35), (30, 5)), _ARC, via(30, 5, "A"))
    bare = _unrouted(routed).text
    assert _kinds(bare) == ["via"]
    assert _places(routed) - _places(bare) == {Point(45, 5), Point(30, 5)}


def test_thermal_vias_and_locked_ground_vias_stay() -> None:
    """Q1 is an SMD part that no roles name and nobody locked; its cooling copper alone says that it is hot."""
    lone = cooled_board()
    thermal = _places(lone) - {Point(45, 5)}
    assert len(thermal) > 3
    assert not any(item.locked for item in copper_items(lone))
    routed = _on(lone, track("GND", (22, 20), (45, 5)), ground_via(5, 35, "held", locked=True))
    assert _places(_unrouted(routed).text) == thermal | {Point(5, 35)}


def test_without_cooling_copper_on_the_board_no_via_is_a_thermal_one() -> None:
    (laid,) = cooling_layout(read_board(board(Q1, R1)), ["Q1"])
    text = insert_items(board(Q1, R1), via_items([laid]))
    assert _places(without_routing(text, [laid]).text) == set()


def test_on_a_tab_off_ground_a_via_a_track_ends_on_stays_only_where_a_thermal_via_belongs() -> None:
    """Read before the tracks go: afterwards nothing tells the router's via in the box from a thermal one."""
    hot = part("Q1", 20, 20, pad("1", -4, 0, "IN"), pad("2", 2, 0, "OUT", w=5, h=5))
    text = board(hot, R1)
    (laid,) = cooling_layout(read_board(text), ["Q1"])
    own, routers = laid.vias[0], Point(laid.box.x1 - 0.4, laid.box.y1 - 0.4)
    assert min(abs(at.x - routers.x) + abs(at.y - routers.y) for at in laid.vias) > 1
    routed = insert_items(text, [*keepout_items([laid]), *via_items([laid]), *cooling_zones([laid])])
    routed = _on(
        routed,
        via(routers.x, routers.y, "OUT"),
        track("OUT", (routers.x, routers.y), (45, 30)),
        track("OUT", (own.x, own.y), (45, 30)),
    )
    assert _places(_unrouted(routed).text) == set(laid.vias)


def test_locked_tracks_and_locked_vias_of_a_signal_go() -> None:
    copper = [_named(track("GND", (5, 5), (9, 5)), "g", lock=True), _named(track("A", (5, 9), (9, 9)), "a", lock=True)]
    text = board(R1, *copper, _named(via(9, 9, "A"), "v", lock=True))
    assert [item.locked for item in copper_items(text)] == [True, True, True]
    assert copper_items(_unrouted(text).text) == ()


def test_the_tht_board_loses_its_tracks_and_keeps_the_cooling_copper_of_u1() -> None:
    """No roles, and U1's vias are pads of its footprint."""
    text = cooled_tht_board()
    bare = _unrouted(text)
    assert copper_items(bare.text) == ()
    assert _other_items(bare.text) == _other_items(text)
    assert heat_parts(bare.text, read_board(bare.text)) == {"U1"}
    assert sum(net.tracks + net.vias for net in bare.taken) == len(copper_items(text)) == 1416


def test_pours_cooling_zones_and_keep_outs_stay_as_written() -> None:
    text = _on(cooled_board(), filled("F.Cu", (0, 0, 50, 40)), track("A", (5, 5), (9, 5)))
    assert _other_items(_unrouted(text).text) == _other_items(text)


def test_a_board_without_routing_comes_back_as_it_is() -> None:
    bare = _unrouted(_on(cooled_board(), track("A", (5, 5), (9, 5)))).text
    assert _unrouted(bare) == UnroutedBoard(bare, ())


# --- teardrops ----------------------------------------------------------------------------------


def test_a_teardrop_goes_with_its_track_and_out_of_its_group() -> None:
    group = render_group(BoardGroup("mine", "g1", ("drop", "s", ident("R1"))))
    text = board(grouped_part("R1", 40, 35), filled("F.Cu", (0, 0, 50, 40)), _teardrop("A", "drop"), _teardrop("B", ""))
    text = _on(text, _named(track("A", (39, 35), (30, 35)), "s"), group.rstrip("\n"))
    bare = _unrouted(text)
    assert [(zone.net, zone.is_teardrop) for zone in read_board(bare.text).zones] == [("GND", False)]
    assert board_groups(bare.text) == (BoardGroup("mine", "g1", (ident("R1"),)),)
    assert bare.taken == (TakenNet("A", tracks=1, vias=0, teardrops=1), TakenNet("B", tracks=0, vias=0, teardrops=1))


# --- groups -------------------------------------------------------------------------------------


def _with_block(*copper: str, members: tuple[str, ...]) -> str:
    group = BoardGroup("block:mcu", "g1", (ident("R1"), *members))
    return _on(board(grouped_part("R1", 40, 35), *copper), render_group(group).rstrip("\n"))


def test_a_blocks_copper_goes_and_its_group_keeps_its_parts_alone() -> None:
    """A group without copper is no routed block: a part of it moves alone, as one in no block does."""
    copper = [_named(track("A", (5, 5), (9, 5)), "s", lock=True), _named(via(9, 5, "A"), "v", lock=True)]
    text = _with_block(*copper, members=("s", "v"))
    assert [block.block for block in routed_blocks(text)] == ["mcu"]
    bare = _unrouted(text).text
    assert board_groups(bare) == (BoardGroup("block:mcu", "g1", (ident("R1"),)),)
    assert routed_blocks(bare) == ()


def test_a_locked_ground_via_of_a_block_stays_in_its_group() -> None:
    held = ground_via(9, 5, "held", locked=True)
    text = _with_block(held, _named(track("GND", (5, 5), (9, 5)), "s", lock=True), members=("s", ident("held")))
    bare = _unrouted(text).text
    assert _ids(bare) == [ident("held")]
    assert board_groups(bare) == (BoardGroup("block:mcu", "g1", (ident("R1"), ident("held"))),)


def test_a_group_that_held_tracks_alone_stays_empty() -> None:
    group = render_group(BoardGroup("mine", "g1", ("s",))).rstrip("\n")
    text = board(R1, _named(track("A", (5, 5), (9, 5)), "s"), group)
    assert board_groups(_unrouted(text).text) == (BoardGroup("mine", "g1", ()),)


# --- what is told -------------------------------------------------------------------------------


def test_what_was_taken_is_told_by_net_and_what_stays_is_not_counted() -> None:
    routed = _on(
        cooled_board(),
        track("SIG{slash}2", (1, 1), (2, 1)),
        track("GND", (22, 20), (45, 5)),
        _ARC,
        track("A", (39, 35), (30, 5)),
        via(30, 5, "A"),
        track("", (1, 9), (2, 9)),
        ground_via(5, 35, "held", locked=True),
    )
    assert _unrouted(routed).taken == (
        TakenNet("", tracks=1, vias=0),
        TakenNet("A", tracks=2, vias=1),
        TakenNet("GND", tracks=1, vias=1),
        TakenNet("SIG/2", tracks=1, vias=0),
    )


# --- ground vias nobody will lay again ----------------------------------------------------------


@pytest.mark.parametrize(("nets", "left"), [(("GND",), {Point(45, 5)}), (("AGND",), {Point(40, 34.4)})])
def test_the_free_vias_of_a_ground_the_caller_names_stay_and_its_tracks_go(
    nets: tuple[str, ...], left: set[Point]
) -> None:
    text = board(R1, OUTSIDE, via(40, 34.4, "AGND"), via(30, 5, "A"), track("GND", (45, 5), (40, 5)))
    bare = _unrouted(text, keep_vias_of=nets).text
    assert (_kinds(bare), _places(bare)) == (["via"], left)


def test_a_signal_the_caller_names_loses_its_vias_all_the_same() -> None:
    assert _places(_unrouted(board(R1, via(30, 5, "A")), keep_vias_of=("A",)).text) == set()


def test_after_the_moves_the_kept_vias_a_moved_pad_touches_are_found() -> None:
    """How a caller gives up those a moved pad of another net lands on, once it knows where the parts are."""
    bare = _unrouted(board(R1, OUTSIDE, ground_via(5, 5, "far")), keep_vias_of=("GND",)).text
    moved = apply_moves(bare, [PartMove("R1", shift=(4, -30), caps_along=False)], caps={}).text
    assert vias_in_the_way(bare, (), gap=0.2, parts=["R1"]) == ()
    assert [found.uuid for found in vias_in_the_way(moved, (), gap=0.2, parts=["R1"])] == ["stitch"]
