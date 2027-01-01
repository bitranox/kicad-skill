"""New tracks widened into their room: necks at the tight spots, what joins them, and what the ground pours allow."""

from __future__ import annotations

import math
from itertools import pairwise
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad

from kicad_skill.domain.pcb.redraw_necks import PourLimit, WidenedCopper, widen_copper, widen_within_pours
from kicad_skill.domain.pcb.redraw_problem import (
    NetCopper,
    RedrawProblem,
    RedrawRequest,
    RedrawRules,
    Way,
    drawn_copper,
    redraw_problem,
    with_copper,
)
from kicad_skill.domain.pcb.widen_tracks import PourState

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

XY = tuple[float, float]
STEP = 0.1
LAYERS = '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'


def part(ref: str, x: float, y: float, net: str, size: float = 0.6) -> str:
    one = pad("1", 0, 0, net, w=size, h=size)
    return (
        f'\t(footprint "L:P" (layer "F.Cu") (at {x} {y}) (property "Reference" "{ref}" (at 0 0) (layer "F.Fab")) {one})'
    )


#: VIN from (5, 10) to (45, 10), and +5V 1.6 mm below it.
VIN = (part("J1", 5, 10, "VIN"), part("U1", 45, 10, "VIN"))
V5 = (part("U2", 5, 11.6, "+5V"), part("U3", 45, 11.6, "+5V"))


def problem(*items: str, **widths: float) -> RedrawProblem:
    return redraw_problem(board(LAYERS, *items), None, RedrawRules(), RedrawRequest(widths=widths))


def way(*lines: Sequence[XY], vias: Sequence[XY] = (), back: Sequence[Sequence[XY]] = ()) -> Way:
    return Way(True, 1.0, [*((0, line) for line in lines), *((1, line) for line in back)], vias)


def widened(at: RedrawProblem, one: Way, wanted: float) -> WidenedCopper:
    """The only net of ``at`` drawn as ``one`` and widened; it is written too, so its clearances are checked."""
    (drawn,) = drawn_copper(at, [one])
    done = widen_copper(at, drawn, [], wanted=wanted)
    with_copper(at.kept.text, at, [done.copper])
    return done


def shape(done: WidenedCopper) -> list[tuple[float, float, float]]:
    """The first run, level from left to right, as start, end and width of each piece, equal neighbours joined."""
    pieces: list[tuple[float, float, float]] = []
    for track in done.copper.tracks:
        if pieces and pieces[-1][2] == track.width:
            pieces[-1] = (pieces[-1][0], track.end.x, track.width)
        else:
            pieces.append((track.start.x, track.end.x, track.width))
    return pieces


def test_a_net_with_room_all_along_gets_the_width_it_should_have() -> None:
    done = widened(problem(*VIN, VIN=0.4), way([(5, 10), (45, 10)]), 1.2)
    assert (shape(done), done.necks, done.reached) == ([(5, 45, 1.2)], (), 1.2)


def test_a_net_drawn_as_wide_as_it_should_be_is_left_as_it_is() -> None:
    at = problem(*VIN, VIN=1.2)
    (drawn,) = drawn_copper(at, [way([(5, 10), (45, 10)])])
    assert widen_copper(at, drawn, [], wanted=1.0) == WidenedCopper(drawn)


def test_a_tight_spot_in_the_middle_is_a_neck_with_the_width_of_the_spot() -> None:
    # the pad's edge is 0.7 mm from the middle of the track: 0.5 mm are left on that side
    done = widened(problem(*VIN, part("R1", 25, 11, "B"), VIN=0.4), way([(5, 10), (45, 10)]), 2.0)
    (neck,) = done.necks
    (left, narrow, right) = shape(done)
    assert (left[2], narrow[2], right[2]) == (2.0, 1.0, 2.0)
    assert (neck.layer, neck.width, neck.obstacle) == ("F.Cu", 1.0, "pad R1.1 (B)")
    # where the wide track ends, its round end just clears the pad's corner
    reach = 0.3 + math.sqrt(1.2**2 - 0.7**2)
    assert 25 - reach - STEP <= narrow[0] <= 25 - reach
    assert 25 + reach <= narrow[1] <= 25 + reach + STEP
    assert (neck.start.x, neck.end.x) == narrow[:2]
    assert neck.length == pytest.approx(narrow[1] - narrow[0])


def test_a_neck_is_never_narrower_than_the_track_was_drawn() -> None:
    done = widened(problem(*VIN, part("R1", 25, 10.72, "B"), VIN=0.43), way([(5, 10), (45, 10)]), 1.2)
    assert [neck.width for neck in done.necks] == [0.43]  # 0.44 mm of room is 0.4 on the grid of widths


@pytest.mark.parametrize(("apart", "necks"), [(5.0, 1), (6.0, 2)])
def test_two_necks_close_to_each_other_are_one(apart: float, necks: int) -> None:
    walls = (part("R1", 20, 11, "B"), part("R2", 20 + apart, 11.1, "C"))
    done = widened(problem(*VIN, *walls, VIN=0.4), way([(5, 10), (45, 10)]), 2.0)
    assert [neck.width for neck in done.necks] == ([1.0] if necks == 1 else [1.0, 1.2])


def test_a_neck_beside_a_pad_reaches_to_the_pad() -> None:
    done = widened(problem(*VIN, part("R1", 7, 11, "B"), VIN=0.4), way([(5, 10), (45, 10)]), 2.0)
    assert [one[2] for one in shape(done)] == [1.0, 2.0]
    assert done.necks[0].start.x == 5


def test_a_neck_that_ends_near_a_corner_goes_a_track_width_past_it() -> None:
    run = [(5, 10), (30, 10), (30, 30)]
    pads = (part("J1", 5, 10, "VIN"), part("U1", 30, 30, "VIN"), part("R1", 27.5, 11, "B"))
    done = widened(problem(*pads, VIN=0.4), way(run), 2.0)
    (neck,) = done.necks
    assert (neck.end.x, neck.end.y) == pytest.approx((30, 12))
    at_corner = [track.width for track in done.copper.tracks if (30, 10) in {
        (track.start.x, track.start.y), (track.end.x, track.end.y)}]  # fmt: skip
    assert at_corner == [1.0, 1.0]


@pytest.mark.parametrize("side", [-1, 1], ids=["behind it", "before it"])
def test_a_neck_that_ends_near_a_branch_goes_a_track_width_past_it(side: int) -> None:
    pads = (*VIN, part("C1", 25, 4, "VIN"), part("R1", 25 + side * 2.5, 11, "B"))
    done = widened(problem(*pads, VIN=0.4), way([(5, 10), (45, 10)], [(25, 10), (25, 4)]), 2.0)
    (neck,) = done.necks
    assert (neck.start.x if side > 0 else neck.end.x) == pytest.approx(25 - side * 2.0)


def test_a_neck_near_the_start_of_a_branch_reaches_to_the_track_it_leaves() -> None:
    pads = (*VIN, part("C1", 25, 30, "VIN"), part("R1", 26, 13, "B"))
    done = widened(problem(*pads, VIN=0.4), way([(5, 10), (45, 10)], [(25, 10), (25, 30)]), 2.0)
    (neck,) = done.necks
    assert (neck.start.x, neck.start.y) == (25, 10)


def test_a_net_without_a_neck_at_a_little_less_gets_that() -> None:
    # 0.95 mm to the pad less the clearance are 0.55 mm at each side: 1.1 mm all along, or 1.2 with a neck
    level = problem(*VIN, part("R1", 25, 11.05, "B"), VIN=0.4)
    done = widened(level, way([(5, 10), (45, 10)]), 1.2)
    assert (shape(done), done.necks, done.reached) == ([(5, 45, 1.1)], (), 1.1)
    assert len(widened(level, way([(5, 10), (45, 10)]), 1.3).necks) == 1


def test_the_back_is_measured_on_its_own_and_a_keep_out_for_vias_bars_no_track() -> None:
    box = "(polygon (pts (xy 20 8) (xy 30 8) (xy 30 12) (xy 20 12)))"
    words = "(tracks allowed) (vias not_allowed) (pads allowed) (copperpour allowed) (footprints allowed)"
    keepout = f'\t(zone (net "") (layers "F.Cu" "B.Cu") (keepout {words}) {box})'
    at = problem(*VIN, part("R1", 25, 11, "B"), keepout, VIN=0.4)
    done = widened(at, way([(5, 10), (10, 10)], [(40, 10), (45, 10)], back=[[(10, 10), (40, 10)]],
                           vias=[(10, 10), (40, 10)]), 1.2)  # fmt: skip
    assert done.necks == ()


# --- several nets, and the ground pours


BOTH: dict[str, float] = {"VIN": 1.6, "+5V": 1.4}


def two_nets() -> tuple[RedrawProblem, tuple[NetCopper, ...]]:
    at = redraw_problem(board(LAYERS, *VIN, *V5), None, RedrawRules(), RedrawRequest(widths={"VIN": 0.6, "+5V": 0.4}))
    return at, drawn_copper(at, [way([(5, 11.6), (45, 11.6)]), way([(5, 10), (45, 10)])])


class Pours:
    """Ground pours that lose ``each`` mm2 per millimetre a net grew, and how often they were asked for."""

    def __init__(self, **each: float) -> None:
        self.each = {name.replace("V5", "+5V"): loss for name, loss in each.items()}
        self.asked = 0

    def __call__(self, copper: Sequence[NetCopper]) -> Mapping[str, PourState]:
        self.asked += 1
        lost = sum(self.each.get(one.net.name, 0.0) * (max(max(run.widths) for run in one.runs) - one.net.width)
                   for one in copper)  # fmt: skip
        return {"GND": PourState(1, 100.0 - lost), "GNDA": PourState(1, 100.0)}


BOARD = {"GND": PourState(1, 100.0), "GNDA": PourState(1, 100.0)}


def grown(pours: Pours, had: Mapping[str, PourState] = BOARD) -> tuple[dict[str, float], Mapping[str, str], int]:
    at, copper = two_nets()
    done = widen_within_pours(at, copper, BOTH, limit=PourLimit(had, 0.95), pours=pours)
    with_copper(at.kept.text, at, [one.copper for one in done.nets])
    assert [one.copper.net.name for one in done.nets] == ["+5V", "VIN"]
    assert done.fills == pours.asked
    return {one.copper.net.name: one.reached for one in done.nets}, done.given_back, done.fills


def test_the_widest_net_grows_first_and_the_next_gets_the_room_it_leaves() -> None:
    # 1.6 mm between their middles: VIN takes 1.6 of them beside a +5V of 0.4 and leaves 2 * (1.6 - 0.8 - 0.2)
    assert grown(Pours()) == ({"VIN": 1.6, "+5V": 1.2}, {}, 2)


def test_the_net_widened_last_goes_back_while_a_pour_has_lost_too_much() -> None:
    reached, given_back, fills = grown(Pours(V5=10.0, VIN=1.0))
    assert (reached, fills) == ({"VIN": 1.6, "+5V": 0.4}, 3)
    assert given_back == {"+5V": "GND's pour keeps 91.0% of the 100.0 mm2 the drawing left it, 95% is the least"}


def test_every_net_goes_back_when_none_leaves_enough_and_the_pours_are_filled_once_a_net() -> None:
    reached, given_back, fills = grown(Pours(V5=10.0, VIN=10.0))
    assert (reached, set(given_back), fills) == ({"VIN": 0.6, "+5V": 0.4}, {"VIN", "+5V"}, 3)


def test_all_pours_together_are_held_to_what_the_board_had() -> None:
    # each keeps its share of this drawing, but the board had 212 mm2 and the wide tracks leave 198
    had = {"GND": PourState(2, 110.0), "GNDA": PourState(1, 102.0)}
    _, given_back, _ = grown(Pours(V5=2.5), had)
    assert given_back.get("+5V") == "the ground pours keep 93.4% of the 212.0 mm2 they had, 95% is the least"


def test_the_pours_are_not_filled_when_no_net_can_grow() -> None:
    at, copper = two_nets()
    pours = Pours()
    done = widen_within_pours(at, copper, {"VIN": 0.6}, limit=PourLimit(BOARD, 0.95), pours=pours)
    assert ([one.copper for one in done.nets], pours.asked) == (list(copper), 0)


def test_every_piece_is_joined_to_the_next() -> None:
    done = widened(problem(*VIN, part("R1", 25, 11, "B"), VIN=0.4), way([(5, 10), (45, 10)]), 2.0)
    assert all(a.end == b.start for a, b in pairwise(done.copper.tracks))
