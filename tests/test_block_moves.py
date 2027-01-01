"""A move on a board with routed blocks carries a whole block's copper, and takes away what it would leave behind."""

from __future__ import annotations

from dataclasses import replace
from functools import partial

import pytest
from block_fixtures import BLOCKS, grouped_part, ident
from read_count import reads
from role_fixtures import board, pad, part
from routed_block_fixtures import LEFT, LINK, group, places, routed_blocks_board, track, via

from kicad_skill.domain.pcb.block_moves import MoveRules, move_on_board, parts_moved, settled, unmoved_board
from kicad_skill.domain.pcb.board_groups import BoardGroup, block_groups, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.kept_blocks import MovedBlocks, kept_blocks
from kicad_skill.domain.pcb.moves import BlockMove, PartMove

RULES = MoveRules(caps={}, blocks=BLOCKS, overhang=(), grounds=("GND",), via_gap=0.2)


def _uuids(text: str) -> set[str]:
    return {item.uuid for item in copper_items(text)}


def _at(text: str, reference: str) -> tuple[float, float, float]:
    part = read_board(text).footprint(reference)
    return (part.position.x, part.position.y, part.angle)


@pytest.mark.parametrize(
    "move",
    [
        pytest.param(BlockMove(block="left", rotate=90, shift=(1, 2)), id="by-name"),
        pytest.param(BlockMove(parts=("R2", "R1"), rotate=90, shift=(1, 2)), id="by-its-parts"),
    ],
)
def test_a_block_moved_whole_takes_its_copper_along_locked_and_grouped(move: BlockMove) -> None:
    """The two courtyards make the box (8, 9) to (12, 15): the turn is about (10, 12)."""
    text = routed_blocks_board()
    moved = move_on_board(text, [move], RULES)
    assert (moved.carried, dict(moved.again), moved.misfits, moved.copper_misfits) == (("left",), {}, (), ())
    assert [_at(moved.text, ref) for ref in ("R1", "R2")] == [(9, 14, 90), (13, 14, 90)]
    now = places(moved.text)
    assert [now[ident] for ident in LEFT] == [
        ((9, 15), (12, 15)),
        ((12, 15), (12.5, 15.5), (13, 15)),
        ((11, 16),),
    ]
    assert now[ident("b")] == places(text)[ident("b")]
    assert block_groups(moved.text, BLOCKS).blocks == block_groups(text, BLOCKS).blocks
    assert {item.uuid for item in copper_items(moved.text) if item.locked} == {*LEFT, ident("b")}
    assert kept_blocks(text, moved.text, (), moved=MovedBlocks(carried=frozenset({"left"}))) == ()


def test_a_cap_that_goes_along_moves_the_point_the_copper_turns_about_too() -> None:
    """With R3 as a cap of R1 the box is (8, 9) to (37, 15), the turn about (22.5, 12); R3's own block is torn."""
    moved = move_on_board(
        routed_blocks_board(), [BlockMove(block="left", rotate=180)], replace(RULES, caps={"R1": ("R3",)})
    )
    assert places(moved.text)[ident("a")] == ((36, 14), (36, 11))
    assert (moved.carried, dict(moved.again)) == (("left",), {"right": ("R3", "R4")})


def test_a_part_whose_caps_make_up_its_block_carries_the_copper_about_its_own_centre() -> None:
    moved = move_on_board(routed_blocks_board(), [PartMove("R1", rotate=180)], replace(RULES, caps={"R1": ("R2",)}))
    assert places(moved.text)[ident("a")] == ((11, 10), (11, 7))
    assert moved.carried == ("left",)


def test_a_part_of_a_block_moved_alone_takes_the_blocks_copper_and_group_away() -> None:
    moved = move_on_board(routed_blocks_board(), [PartMove("R1", shift=(0, -1))], RULES)
    assert (moved.carried, dict(moved.again)) == ((), {"left": ("R1", "R2")})
    assert _uuids(moved.text) == {ident("b")}
    assert [block.block for block in block_groups(moved.text, BLOCKS).blocks] == ["right"]


@pytest.mark.parametrize("whole_first", [True, False])
def test_a_block_moved_whole_and_in_part_by_one_list_is_routed_again(*, whole_first: bool) -> None:
    moves = [BlockMove(block="left", shift=(3, 0)), PartMove("R1", shift=(0, -1))]
    moved = move_on_board(routed_blocks_board(), moves if whole_first else moves[::-1], RULES)
    assert (moved.carried, set(moved.again)) == ((), {"left"})
    assert _uuids(moved.text) == {ident("b")}
    assert _at(moved.text, "R1") == (13, 9, 0)


def test_two_moves_of_one_block_carry_its_copper_twice() -> None:
    moves = [BlockMove(block="left", rotate=90), BlockMove(block="left", rotate=-90, shift=(5, 0))]
    text = routed_blocks_board()
    now, before = places(move_on_board(text, moves, RULES).text), places(text)
    assert [now[ident] for ident in LEFT] == [tuple((x + 5, y) for x, y in before[ident]) for ident in LEFT]


def test_loose_copper_of_the_blocks_nets_goes_but_what_the_user_locked_and_what_another_block_holds() -> None:
    text = routed_blocks_board(track("mine", "LINK", (11, 10), (11, 7), locked=True), via("free", "B", 40, 30))
    moved = move_on_board(text, [BlockMove(block="left", shift=(0, 5))], RULES)
    assert LINK in _uuids(text)
    assert _uuids(moved.text) == {*LEFT, ident("b"), ident("mine"), ident("free")}
    assert moved.left == ("LINK",)


def test_loose_copper_is_found_under_the_name_the_file_escapes() -> None:
    text = routed_blocks_board().replace('"LINK"', '"/a{slash}LINK"')
    assert LINK not in _uuids(move_on_board(text, [BlockMove(block="left", shift=(0, 5))], RULES).text)


def test_the_users_group_loses_the_track_that_goes_and_keeps_the_rest() -> None:
    mine = render_group(BoardGroup("mine", ident("mine"), (LINK, ident("free"))))
    text = routed_blocks_board(via("free", "B", 40, 30), mine)
    moved = move_on_board(text, [BlockMove(block="left", shift=(0, 5))], RULES)
    assert f'(group "mine"\n\t\t(uuid "{ident("mine")}")\n\t\t(members "{ident("free")}")' in moved.text


@pytest.mark.parametrize("locked", [False, True])
def test_the_ground_track_at_a_moved_parts_old_place_goes_or_is_named(*, locked: bool) -> None:
    """R1.3 is on GND at (10, 10.5). Searched for after the move, the track would be found at no pad and stay."""
    text = routed_blocks_board(track("gnd", "GND", (10, 10.5), (10, 8), locked=locked))
    moved = move_on_board(text, [BlockMove(block="left", shift=(0, 5))], RULES)
    assert (ident("gnd") in _uuids(moved.text), moved.left) == (locked, ("GND",) * locked)


def test_copper_that_lands_on_other_copper_is_a_misfit() -> None:
    text = routed_blocks_board(track("x", "B", (4, 25), (20, 25)))
    moved = move_on_board(text, [BlockMove(block="left", shift=(0, 13))], RULES)
    assert moved.misfits == ()
    assert "the track of net A at (9, 23) lies on the track of net B at (4, 25)" in [
        misfit.message for misfit in moved.copper_misfits
    ]


@pytest.mark.parametrize("at", [(9, 24), (8, 25)], ids=["under its track", "under its via, far from every pad"])
def test_a_loose_ground_via_gives_way_to_a_carried_block(at: tuple[float, float]) -> None:
    text = routed_blocks_board(via("g", "GND", *at))
    carried = move_on_board(text, [BlockMove(block="left", shift=(0, 13))], RULES)
    assert ([one.uuid for one in carried.vias], carried.copper_misfits) == ([ident("g")], ())
    assert ident("g") not in _uuids(carried.text)


@pytest.mark.parametrize(
    ("x", "locked", "stays"),
    [(9, False, False), (8.1, False, False), (7.95, False, True), (9, True, True)],
    ids=["under the pad", "nearer than the gap", "far enough", "locked"],
)
def test_a_loose_ground_via_gives_way_to_a_pad_of_a_part_moved_alone(x: float, *, locked: bool, stays: bool) -> None:
    """R1.1, on A, comes to lie from 8.5 to 9.5 across; the via has a radius of 0.3 and the gap is 0.2."""
    text = routed_blocks_board(via("g", "GND", x, 24, locked=locked))
    moved = move_on_board(text, [PartMove("R1", shift=(0, 14))], RULES)
    assert (ident("g") in _uuids(moved.text), [one.uuid for one in moved.vias]) == (stays, [ident("g")] * (not stays))


def test_without_a_routed_block_the_copper_of_other_nets_is_left_to_the_router() -> None:
    text = routed_blocks_board().replace("block:", "mine:")
    moved = move_on_board(text, [PartMove("R1", shift=(0, -1))], RULES)
    assert (_uuids(moved.text), moved.carried, dict(moved.again)) == (_uuids(text), (), {})


def test_a_block_group_without_copper_is_neither_carried_nor_torn_and_two_calls_name_it_once() -> None:
    text = routed_blocks_board().replace(group("left", *LEFT), group("left"))
    first = move_on_board(text, [PartMove("R1", shift=(0, -1))], RULES)
    second = move_on_board(first.text, [BlockMove(block="left", shift=(1, 0))], RULES)
    assert first.touched == MovedBlocks(unrouted=frozenset({"left"}))
    joined = first.followed_by(second)
    assert (joined.carried, dict(joined.again), joined.unrouted) == ((), {}, ("left",))
    assert group("left").strip() in joined.text
    assert kept_blocks(text, joined.text, (), moved=joined.touched) == ()


def test_moves_of_two_calls_join_into_one_board() -> None:
    """The first call carries both blocks; the second takes one part of ``left``, then routed again for good."""
    text = routed_blocks_board(
        track("mine", "LINK", (11, 10), (11, 7), locked=True), track("gnd", "GND", (10, 10.5), (10, 8), locked=True)
    )
    first = move_on_board(text, [BlockMove(block="left", shift=(0, 5)), BlockMove(block="right", shift=(0, 5))], RULES)
    second = move_on_board(first.text, [PartMove("R1", shift=(0, -1))], RULES)
    third = move_on_board(second.text, [BlockMove(block="left", shift=(1, 0))], RULES)
    joined = first.followed_by(second).followed_by(third)
    assert (joined.text, joined.moved, joined.to_route) == (
        third.text,
        ("R1", "R2", "R3", "R4"),
        ("R1", "R2", "R3", "R4"),
    )
    assert (joined.carried, dict(joined.again), joined.left) == (("right",), {"left": ("R1", "R2")}, ("GND", "LINK"))


def test_a_block_torn_by_one_call_and_moved_whole_by_the_next_is_routed_again() -> None:
    """The torn block's group and copper are gone, so nothing of it could go along with the second call."""
    text = routed_blocks_board()
    first = move_on_board(text, [PartMove("R1", shift=(0, -1))], RULES)
    second = move_on_board(first.text, [BlockMove(block="left", shift=(1, 0))], RULES)
    joined = first.followed_by(second)
    assert (joined.carried, dict(joined.again), joined.unrouted) == ((), {"left": ("R1", "R2")}, ())
    assert joined.moved == ("R1", "R2")
    assert not set(LEFT) & {item.uuid for item in copper_items(joined.text)}


#: ``right`` with a track from R4.1 at (36, 14) to (20, 14): these moves put R2 of ``left`` on it.
_TOWARDS = (BlockMove(block="left", shift=(12.5, 0)), BlockMove(block="right", shift=(0, -1.5)))


def _reaching_out() -> str:
    return routed_blocks_board().replace("(start 36 10) (end 36 14)", "(start 36 14) (end 20 14)")


def test_two_blocks_carried_by_one_list_are_judged_against_each_other() -> None:
    """Each clash is told once, though it is one for either block."""
    moved = move_on_board(_reaching_out(), _TOWARDS, RULES)
    messages = [misfit.message for misfit in moved.copper_misfits]
    assert (moved.carried, moved.misfits) == (("left", "right"), ())
    assert "the track of net A at (21.5, 10) lies on the track of net B at (36, 12.5)" in messages
    assert len(messages) == len({frozenset(message.split(" lies on ")) for message in messages})


def test_the_second_block_of_a_list_is_judged_against_what_stands_too() -> None:
    text = routed_blocks_board(track("x", "OTHER", (30, 25), (40, 25)))
    moves = [BlockMove(block="left", shift=(0, 1)), BlockMove(block="right", shift=(0, 13))]
    assert "the track of net B at (36, 23) lies on the track of net OTHER at (30, 25)" in [
        misfit.message for misfit in move_on_board(text, moves, RULES).copper_misfits
    ]


def test_a_clash_of_two_blocks_carried_by_two_calls_stays_a_misfit() -> None:
    text = _reaching_out()
    first = move_on_board(text, _TOWARDS[1:], RULES)
    second = parts_moved(first.text, _TOWARDS[:1], RULES)
    joined = settled(
        first.followed_by(second), via_gap=RULES.via_gap, clearances=RULES.clearances, hole_gaps=RULES.hole_gaps
    )
    assert first.copper_misfits == ()
    assert "the track of net A at (21.5, 10) lies on the track of net B at (36, 12.5)" in [
        misfit.message for misfit in joined.copper_misfits
    ]


def test_a_clash_one_call_leaves_and_a_later_one_clears_is_no_misfit_of_the_joined_board() -> None:
    first = move_on_board(_reaching_out(), _TOWARDS, RULES)
    second = parts_moved(first.text, [BlockMove(block="left", shift=(-12.5, 0))], RULES)
    assert first.copper_misfits != ()
    assert (
        settled(
            first.followed_by(second), via_gap=RULES.via_gap, clearances=RULES.clearances, hole_gaps=RULES.hole_gaps
        ).copper_misfits
        == ()
    )


def test_a_block_carried_over_a_ground_via_and_then_torn_leaves_it() -> None:
    text = routed_blocks_board(via("passed", "GND", 9, 24))
    down, apart = BlockMove(block="left", shift=(0, 12)), PartMove("R2", shift=(0, 1))
    assert move_on_board(text, [down], RULES).vias, "the premise"
    first = parts_moved(text, [down], RULES)
    joined = settled(
        first.followed_by(parts_moved(first.text, [apart], RULES)),
        via_gap=RULES.via_gap,
        clearances=RULES.clearances,
        hole_gaps=RULES.hole_gaps,
    )
    assert (joined.vias, list(joined.again)) == ((), ["left"])
    assert ident("passed") in _uuids(joined.text)


def test_a_ground_track_at_a_place_an_earlier_call_only_passed_stays() -> None:
    """R9 comes to stand on the end of a ground track that never was its own, and goes on in the next call."""
    own, passed = track("own", "GND", (10, 40), (12, 40)), track("passed", "GND", (10, 45), (30, 45))
    text = routed_blocks_board(part("R9", 10, 40, pad("1", 0, 0, "GND")), own, passed)
    first = parts_moved(text, [PartMove("R9", shift=(0, 5))], RULES)
    joined = first.followed_by(parts_moved(first.text, [PartMove("R9", shift=(5, 5))], RULES, before=first.moved))
    in_one = move_on_board(text, [PartMove("R9", shift=(0, 5)), PartMove("R9", shift=(5, 5))], RULES)
    assert {ident("own"), ident("passed")} & _uuids(joined.text) == {ident("passed")}
    assert _uuids(joined.text) == _uuids(in_one.text)


def _block_of(parts: int) -> tuple[str, tuple[str, ...]]:
    """A board whose one routed block has ``parts`` parts, 5 in a row, and those parts.

    Every part has a ground track at its pad, and ``N0`` a track outside the block, so a move deletes both kinds.
    """
    names = tuple(f"P{i}" for i in range(parts))
    spots = [(5 + i % 5 * 5, 5 + i // 5 * 5) for i in range(parts)]
    held = tuple(map(ident, (*names, "own")))
    text = board(
        *(
            grouped_part(name, x, y, pad("1", -1, 0, f"N{i}"), pad("2", 1, 0, "GND"))
            for i, (name, (x, y)) in enumerate(zip(names, spots, strict=True))
        ),
        *(track(f"gnd-{name}", "GND", (x + 1, y), (x + 1, y + 1.5)) for name, (x, y) in zip(names, spots, strict=True)),
        track("own", "N0", (4, 5), (4, 6), locked=True),
        track("outside", "N0", (4, 5), (4, 3)),
        render_group(BoardGroup("block:big", ident("group-big"), held)),
    )
    return text, names


def test_a_block_move_reads_the_board_as_often_for_twenty_parts_as_for_two() -> None:
    counts: list[int] = []
    for parts in (2, 20):
        text, names = _block_of(parts)
        rules = replace(RULES, blocks=dict.fromkeys(names, "big"))
        move = BlockMove(block="big", rotate=90, shift=(1, 1))
        moved = move_on_board(text, [move], rules)
        assert (moved.carried, moved.moved, _uuids(moved.text)) == (("big",), names, {ident("own")})
        counts.append(reads(partial(move_on_board, text, [move], rules)))
    assert counts[0] == counts[1]


def test_the_unmoved_board_loses_the_copper_of_a_torn_block_and_moves_no_part() -> None:
    text = routed_blocks_board(track("loose", "LINK", (11, 10), (11, 8)))
    moved = move_on_board(text, [PartMove("R1", shift=(0, -1))], RULES)
    still = unmoved_board(text, moved, RULES.grounds)
    assert [_at(still.text, ref) for ref in BLOCKS] == [_at(text, ref) for ref in BLOCKS]
    assert _uuids(still.text) == _uuids(moved.text) == {ident("b")}
    assert (still.moved, still.again, still.to_route) == (moved.moved, moved.again, moved.to_route)


def test_the_unmoved_board_keeps_a_carried_block_where_it_lies() -> None:
    """The move takes ``left`` onto other copper and past a ground via; none of that is the unmoved board's."""
    text = routed_blocks_board(
        track("x", "OTHER", (5, 25), (12, 25), locked=True),
        via("near", "GND", 9, 23),
        track("on", "LINK", (11, 10), (11, 8)),
    )
    moved = move_on_board(text, [BlockMove(block="left", shift=(0, 12))], RULES)
    assert moved.carried and moved.copper_misfits and moved.vias, "the premise"
    still = unmoved_board(text, moved, RULES.grounds)
    now, was = places(still.text), places(text)
    assert {name: now[name] for name in (*LEFT, ident("near"))} == {name: was[name] for name in (*LEFT, ident("near"))}
    assert _uuids(still.text) == _uuids(moved.text) | {ident("near")}, "the loose LINK copper is gone from both"
    assert (still.carried, still.vias, still.misfits, still.copper_misfits) == ((), (), (), ())
    assert kept_blocks(text, still.text, (), moved=still.touched) == ()


def test_the_unmoved_board_of_a_joined_list_names_every_part_and_block_of_it() -> None:
    text = routed_blocks_board()
    first = move_on_board(text, [PartMove("R1", shift=(0, -1))], RULES)
    second = move_on_board(first.text, [BlockMove(block="right", shift=(2, 0))], RULES)
    joined = first.followed_by(second)
    still = unmoved_board(text, joined, RULES.grounds)
    assert (still.to_route, set(still.again)) == (joined.to_route, {"left"})
    assert _uuids(still.text) == {ident("b")} and places(still.text)[ident("b")] == places(text)[ident("b")]
