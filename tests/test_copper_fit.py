"""What the copper of a moved block may not lie on, and which old ground vias give way to it.

On the two-block board the track of ``left`` runs from (9, 10) to (9, 13), 0.25 mm wide.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from routed_block_fixtures import routed_blocks_board, track, via

from kicad_skill.domain.pcb.copper_fit import copper_misfits, vias_in_the_way
from kicad_skill.domain.pcb.moves import routed_blocks

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.board_groups import RoutedBlock


def _left(text: str) -> list[RoutedBlock]:
    return [block for block in routed_blocks(text) if block.block == "left"]


def _found(text: str) -> list[str]:
    return [misfit.message for misfit in copper_misfits(text, _left(text))]


def _messages(*extra: str) -> list[str]:
    return _found(routed_blocks_board(*extra))


def test_a_routed_block_that_lies_clear_has_no_misfit() -> None:
    assert _messages() == []


@pytest.mark.parametrize(
    ("other", "found"),
    [
        pytest.param(
            track("x", "B", (8.6, 12), (12, 12)),
            ["the track of net A at (9, 10) lies on the track of net B at (8.6, 12)"],
            id="crossing-track",
        ),
        pytest.param(
            track("x", "", (8.6, 12), (12, 12)),
            ["the track of net A at (9, 10) lies on the track of no net at (8.6, 12)"],
            id="track-of-no-net",
        ),
        pytest.param(track("x", "A", (8.6, 12), (12, 12)), [], id="its-own-net"),
        pytest.param(track("x", "B", (8.6, 12), (12, 12)).replace("F.Cu", "B.Cu"), [], id="the-other-layer"),
        pytest.param(
            via("x", "B", 9.4, 12), ["the track of net A at (9, 10) lies on the via of net B at (9.4, 12)"], id="via"
        ),
        pytest.param(via("x", "B", 9.5, 12), [], id="via-near-but-clear"),
        pytest.param(
            track("x", "B", (6, 13.221), (8.326, 13.221)),
            ["the track of net A at (9, 13) lies on the track of net B at (6, 13.221)"],
            id="onto-the-bow-of-the-arc",
        ),
        pytest.param(
            track("x", "B", (10, 8), (11, 9.9)), ["R1.2 lies on the track of net B at (10, 8)"], id="a-pad-on-a-track"
        ),
        pytest.param(
            track("x", "B", (11, 10), (11.05, 10)),
            ["R1.2 lies on the track of net B at (11, 10)"],
            id="a-pad-over-a-whole-track",
        ),
    ],
)
def test_copper_of_another_net_that_touches_is_named(other: str, found: list[str]) -> None:
    assert _messages(other) == found


@pytest.mark.parametrize(
    ("start", "end"), [pytest.param((9, 10), (9, -3), id="over"), pytest.param((9, -5), (9, -3), id="past")]
)
def test_copper_over_or_past_the_edge_is_named(start: tuple[int, int], end: tuple[int, int]) -> None:
    text = routed_blocks_board().replace(
        "(start 9 10) (end 9 13)", f"(start {start[0]} {start[1]}) (end {end[0]} {end[1]})"
    )
    assert f"the track of net A at ({start[0]}, {start[1]}) lies on the board's edge or past it" in _found(text)


@pytest.mark.parametrize(
    "hole",
    [
        pytest.param("(start 8 9) (end 10 14.5)", id="round-it"),
        pytest.param("(start 8 11) (end 10 12)", id="across-it"),
    ],
)
def test_copper_over_a_cut_out_is_named(hole: str) -> None:
    found = _messages(f'\t(gr_rect {hole} (layer "Edge.Cuts"))')
    assert "the track of net A at (9, 10) lies on the board's edge or past it" in found


@pytest.mark.parametrize(
    ("start", "end"),
    [pytest.param((9, 10), (34, 10), id="into-it"), pytest.param((34, 10), (34.05, 10), id="whole-within")],
)
def test_copper_on_a_pad_of_a_part_outside_the_block_is_named(start: tuple[int, int], end: tuple[float, int]) -> None:
    text = routed_blocks_board().replace(
        "(start 9 10) (end 9 13)", f"(start {start[0]} {start[1]}) (end {end[0]} {end[1]})"
    )
    assert f"the track of net A at ({start[0]}, {start[1]}) lies on R3.1" in _found(text)


def test_two_pieces_of_no_net_that_touch_are_a_misfit() -> None:
    """No net is no common net: nothing says that the two belong together."""
    text = routed_blocks_board(track("x", "", (8.6, 12), (12, 12)))
    bare = text.replace(f'(net "A") (uuid "{ident("a")}")', f'(net "") (uuid "{ident("a")}")')
    assert "the track of no net at (9, 10) lies on the track of no net at (8.6, 12)" in _found(bare)


@pytest.mark.parametrize(
    ("x", "locked", "gives_way"),
    [
        pytest.param(9.0, False, True, id="touches"),
        pytest.param(9.6, False, True, id="nearer-than-the-gap"),
        pytest.param(9.7, False, False, id="far-enough"),
        pytest.param(9.0, True, False, id="locked"),
    ],
)
def test_a_loose_ground_via_too_close_gives_way(x: float, *, locked: bool, gives_way: bool) -> None:
    """Track edge at 9.125, via radius 0.3: at 9.6 the two are 0.175 mm apart, at 9.7 they are 0.275."""
    text = routed_blocks_board(via("g", "GND", x, 11.9, locked=locked))
    found = vias_in_the_way(text, _left(text), gap=0.2)
    assert [one.uuid for one in found] == [ident("g")] * gives_way


@pytest.mark.parametrize("turned_round", [False, True])
def test_two_moved_blocks_are_judged_against_each_other_and_each_clash_told_once(*, turned_round: bool) -> None:
    """The track of ``right`` runs into the one of ``left``; whichever block comes first names it."""
    text = routed_blocks_board().replace("(start 36 10) (end 36 14)", "(start 36 14) (end 8.7 11)")
    blocks = routed_blocks(text)
    a, b = "the track of net A at (9, 10)", "the track of net B at (36, 14)"
    found = [misfit.message for misfit in copper_misfits(text, blocks[::-1] if turned_round else blocks)]
    clashes = [message for message in found if a in message and b in message]
    assert clashes == [f"{b} lies on {a}" if turned_round else f"{a} lies on {b}"]
