"""A block's tracks, arcs and vias are turned and shifted with its parts: hand-computed points, nothing else changed.

Coordinates are mm with y down; a positive turn is counter-clockwise on screen, so (1, 0) turned by 90 degrees about
the origin is (0, -1).
"""

from __future__ import annotations

import pytest
from block_fixtures import BLOCKS, ident
from routed_block_fixtures import places, routed_blocks_board, track, via

from kicad_skill.domain.pcb.moved_copper import carried_copper
from kicad_skill.domain.pcb.moves import BlockMove, PartMove, apply_moves
from kicad_skill.domain.placement import PlacementError, RigidMotion

_BOARD = "\n".join(
    (
        "(kicad_pcb",
        track("s", "A", (11, 20), (13, 20), locked=True),
        track("r", "A", (13, 20), (14, 21), (13, 22), locked=True),
        via("v", "A", 10, 22, locked=True),
        track("other", "B", (11, 20), (13, 20)),
        ")",
    )
)


@pytest.mark.parametrize(
    ("angle", "segment", "arc", "centre"),
    [
        pytest.param(
            90, "(start 10 19) (end 10 17)", "(start 10 17) (mid 11 16) (end 12 17)", "(at 12 20)", id="quarter"
        ),
        pytest.param(180, "(start 9 20) (end 7 20)", "(start 7 20) (mid 6 19) (end 7 18)", "(at 10 18)", id="half"),
        pytest.param(
            270, "(start 10 21) (end 10 23)", "(start 10 23) (mid 9 24) (end 8 23)", "(at 8 20)", id="three-quarters"
        ),
        pytest.param(
            45,
            "(start 10.707107 19.292893) (end 12.12132 17.87868)",
            "(start 12.12132 17.87868) (mid 13.535534 17.87868) (end 13.535534 19.292893)",
            "(at 11.414214 21.414214)",
            id="eighth",
        ),
    ],
)
def test_a_turn_about_a_point_moves_every_point_of_the_copper_named(
    angle: float, segment: str, arc: str, centre: str
) -> None:
    board = _BOARD
    named = [line.split('(uuid "')[1].split('"')[0] for line in board.splitlines()[1:4]]
    moved = carried_copper(board, named, RigidMotion(angle=angle, pivot=(10, 20), shift=(0, 0)))
    expected = board.splitlines()
    expected[1] = expected[1].replace("(start 11 20) (end 13 20)", segment)
    expected[2] = expected[2].replace("(start 13 20) (mid 14 21) (end 13 22)", arc)
    expected[3] = expected[3].replace("(at 10 22)", centre)
    assert moved.splitlines() == expected


def test_the_shift_comes_after_the_turn() -> None:
    named = [_BOARD.splitlines()[3].split('(uuid "')[1].split('"')[0]]
    moved = carried_copper(_BOARD, named, RigidMotion(angle=90, pivot=(10, 20), shift=(1, -2)))
    assert "(via (at 13 18) (size 0.6)" in moved


def test_a_uuid_that_names_no_copper_is_refused() -> None:
    with pytest.raises(PlacementError, match="the board has no track or via nothing"):
        carried_copper(_BOARD, ["nothing"], RigidMotion(angle=90, pivot=(0, 0), shift=(0, 0)))


def test_a_point_that_is_no_number_is_refused_with_the_item_named() -> None:
    board = '(kicad_pcb (segment (start 1 x) (end 2 0) (uuid "s1")))'
    with pytest.raises(PlacementError, match=r"the segment s1: .*not a number"):
        carried_copper(board, ["s1"], RigidMotion(angle=0, pivot=(0, 0), shift=(1, 0)))


def test_a_move_of_a_whole_routed_block_carries_its_copper_and_no_other() -> None:
    """The courtyards of R1 and R2 make the box (8, 9) to (12, 15), so the turn is about (10, 12)."""
    text = routed_blocks_board()
    moved = apply_moves(text, [BlockMove(block="left", rotate=90, shift=(1, 2))], caps={}, blocks=BLOCKS)
    now, before = places(moved.text), places(text)
    assert (now[ident("a")], now[ident("a-via")]) == (((9, 15), (12, 15)), ((11, 16),))
    assert [now[ident(name)] == before[ident(name)] for name in ("b", "link")] == [True, True]


def test_a_move_that_would_tear_a_routed_block_is_refused() -> None:
    with pytest.raises(PlacementError, match="some parts of the routed block left and not the others"):
        apply_moves(routed_blocks_board(), [PartMove("R1", shift=(0, -1))], caps={})
