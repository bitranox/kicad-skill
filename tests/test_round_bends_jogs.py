"""Rounded bends and the jogs of a router's grid: a jog goes when a straight beside it can move over, none is tilted."""

from __future__ import annotations

import math
import random
from itertools import pairwise
from typing import TYPE_CHECKING

import pytest
from board_fixtures import REAL_BOARD_DIR
from role_fixtures import board, pad, via

from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import TrackGaps, own_copper
from kicad_skill.domain.pcb.polygon import (
    Point,
    first_crossing,
    flatten_arc,
    point_polygon_distance,
    segment_distance,
)
from kicad_skill.domain.pcb.round_bends import RoundedBends, round_bends

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.geometry import TrackView

GAPS = TrackGaps(copper=0.2, hole=0.25, edge=0.5)
XY = tuple[float, float]

#: What writing a point with four decimals may move a straight's end off its line, mm.
WRITTEN = 2e-4


def line(*points: XY, net: str = "A", width: float = 0.4, locked: tuple[int, ...] = ()) -> str:
    """Tracks from point to point, their UUIDs the net and the place in the row; those in ``locked`` are."""
    return "\n".join(
        f"\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}){' (locked yes)' if i in locked else ''}"
        f' (layer "F.Cu") (net "{net}") (uuid "{net}{i}"))'
        for i, (a, b) in enumerate(pairwise(points))
    )


def part(ref: str, x: float, y: float, net: str, size: float = 1.0) -> str:
    one = pad("1", 0, 0, net, w=size, h=size)
    shown = f'(property "Reference" "{ref}" (at 0 0) (layer "F.Fab"))'
    return f'\t(footprint "Lib:P" (layer "F.Cu") (at {x} {y}) {shown} {one})'


def rounded(*items: str) -> RoundedBends:
    return round_bends(board(*items), gaps=GAPS)


def tracks_of(text: str, net: str = "A") -> list[TrackView]:
    return [track for track in read_board(text).tracks if track.net == net]


def off_line(track: TrackView) -> float:
    """How far one end of a straight lies off the line at 0, 45 or 90 degrees through the other, mm."""
    if track.is_arc:
        return 0.0
    dx, dy = track.end.x - track.start.x, track.end.y - track.start.y
    turn = math.atan2(dy, dx) % (math.pi / 4)
    return math.hypot(dx, dy) * math.sin(min(turn, math.pi / 4 - turn))


def tilted(text: str) -> int:
    """The straights that lie at no multiple of 45 degrees, but for those wholly inside a pad or via of their net."""
    view = read_board(text)
    return sum(
        off_line(track) > WRITTEN
        and not any(o.covers(track.start) and o.covers(track.end) for o in own_copper(view, track.net, track.layer))
        for track in view.tracks
    )


def ends(text: str, net: str = "A") -> set[XY]:
    """The points where only one track ends."""
    count: dict[XY, int] = {}
    for track in tracks_of(text, net):
        for p in (track.start, track.end):
            count[p.x, p.y] = count.get((p.x, p.y), 0) + 1
    assert max(count.values()) <= 2
    return {point for point, times in count.items() if times == 1}


def level(text: str, net: str = "A") -> set[float]:
    """The heights of the upright straights longer than 1 mm: where each stands, x in mm."""
    return {
        track.start.x
        for track in tracks_of(text, net)
        if not track.is_arc and track.start.x == track.end.x and abs(track.end.y - track.start.y) > 1
    }


#: Two upright straights 0.1 mm apart, each between a corner and the jog; the one at x = 20 is the shorter.
STAGGERED = ((10.0, 10.0), (20.0, 10.0), (20.0, 20.0), (20.1, 20.0), (20.1, 32.0), (30.0, 32.0))


#: Beside it to the right, its upright straight at 20.75 across from the first one's at 20, both free to move closer.
FACING = ((30.0, 1.0), (20.65, 1.0), (20.65, 9.0), (20.75, 9.0), (20.75, 18.0), (30.0, 18.0))


class TestAJogThatCanGo:
    def test_the_shorter_straight_beside_it_moves_over_and_none_turns(self) -> None:
        done = rounded(line(*STAGGERED))
        assert tilted(done.text) == 0
        assert level(done.text) == {20.1}
        assert (done.rounded, done.left) == (2, ())
        assert ends(done.text) == {(10, 10), (30, 32)}

    def test_the_other_way_round_the_other_one_is_the_shorter(self) -> None:
        done = rounded(line(*((40 - x, 42 - y) for x, y in STAGGERED)))
        assert (tilted(done.text), level(done.text)) == (0, {19.9})

    def test_a_jog_goes_from_a_line_that_gets_no_arc_and_the_corner_named_is_on_the_board(self) -> None:
        done = rounded(line((20, 10), (20.22, 10), (20.22, 20), (20.17, 20), (20.17, 32)))
        assert (done.rounded, level(done.text), ends(done.text)) == (0, {20.17}, {(20, 10), (20.17, 32)})
        assert [bend.at for bend in done.left] == [Point(20.17, 10)]

    @pytest.mark.parametrize("held", ["via", "branch", "pad off its centre"])
    def test_the_longer_one_moves_when_something_holds_the_shorter(self, held: str) -> None:
        holding = {
            "via": via(20, 15, "A"),
            "branch": line((20, 15), (15, 15)).replace('"A0"', '"b0"'),
            "pad off its centre": part("R1", 19.6, 15, "A"),
        }
        done = rounded(line(*STAGGERED), holding[held])
        assert (tilted(done.text), level(done.text)) == (0, {20.0})

    def test_straights_that_do_not_run_alike_are_led_to_where_they_meet(self) -> None:
        # both ends of the line are the path's own, so neither straight could move over
        done = rounded(line((10, 20), (14.9, 15.1), (15, 15.1), (15, 10)))
        assert tilted(done.text) == 0
        assert (done.rounded, done.left, ends(done.text)) == (1, (), {(10, 20), (15, 10)})

    def test_a_pad_the_line_starts_in_does_not_hold_the_straight_passing_by_it(self) -> None:
        points = ((10, 10), (10.6, 10), (10.6, 20), (10.7, 20), (10.7, 32))
        done = rounded(line(*points), part("R1", 10, 10, "A"), part("R2", 10.7, 32, "A"))
        assert (tilted(done.text), level(done.text), done.left) == (0, {10.7}, ())

    @pytest.mark.parametrize("last", [False, True], ids=["first", "last"])
    def test_a_short_end_piece_goes_and_the_line_still_ends_where_it_did(self, last: bool) -> None:
        points: tuple[XY, ...] = ((14.9, 15), (15, 15), (15, 10), (25, 10))
        arc = '\t(arc (start 30 30) (mid 31 30.41421) (end 31.41421 31.41421) (width 0.4) (layer "F.Cu") (net "A"))'
        done = rounded(line(*(reversed(points) if last else points)), part("R1", 14.9, 15, "A", 0.15), arc)
        assert (tilted(done.text), level(done.text)) == (0, {14.9})
        assert (done.left, ends(done.text) - {(30, 30), (31.41421, 31.41421)}) == ((), {(14.9, 15), (25, 10)})

    def test_a_tilted_run_of_a_drawn_board_is_not_tilted_again(self) -> None:
        # +5V of the real THT board as the engine drew it: 10.3 mm turned by up to 4 degrees
        points = ((20.0, 16.0), (24.0, 16.0), (24.0, 24.6), (24.1, 24.7), (24.1, 26.3), (30.0, 26.3))
        done = rounded(line(*points, width=1.05))
        assert (tilted(done.text), done.left) == (0, ())

    def test_the_moved_straight_and_the_one_it_joins_take_the_locks_of_what_they_stand_for(self) -> None:
        done = rounded(line(*STAGGERED, locked=(1,)))
        upright = [
            item.locked
            for item, track in zip(copper_items(done.text), read_board(done.text).tracks, strict=True)
            if track.start.x == track.end.x and not track.is_arc
        ]
        assert (level(done.text), upright) == ({20.1}, [True])


class TestAJogAtAPad:
    """What the net's own pads ask of a jog that goes: the track still enters them straight."""

    def entry(self, done: RoundedBends, ref: str) -> float:
        """How far off the y axis the track crosses the edge of the pad ``ref``, degrees."""
        outline = read_board(done.text).footprint(ref).pads[0].outline
        ways = [
            math.degrees(math.atan2(abs(b.x - a.x), abs(b.y - a.y)))
            for t in tracks_of(done.text)
            for a, b in pairwise(flatten_arc(t.start, t.mid, t.end, sagitta=1e-6) if t.mid else t.points)
            if first_crossing(a, b, outline) is not None
        ]
        assert ways
        return max(ways)

    def test_stairs_between_two_pads_become_one_diagonal_midway_that_enters_neither(self) -> None:
        # the pads leave 1.5 mm for a step of 1.0; the stairs' own middle straight is a jog for a track this wide
        stairs = line((20, 10), (20, 11.6), (19.9, 11.7), (19.1, 11.7), (19, 11.8), (19, 13.5), width=1.9)
        done = rounded(stairs, part("R1", 20, 10, "A", 1.4), part("R2", 19, 13.5, "A", 2.6))
        assert (done.rounded, done.left) == (2, ())
        assert self.entry(done, "R1") == pytest.approx(self.entry(done, "R2"), abs=0.5)
        assert self.entry(done, "R1") < 10
        (diagonal,) = [t for t in tracks_of(done.text) if not t.is_arc and abs(t.end.x - t.start.x) > 1e-6]
        assert abs(diagonal.end.x - diagonal.start.x) == pytest.approx(abs(diagonal.end.y - diagonal.start.y), abs=1e-3)

    def test_the_diagonal_stays_where_the_stairs_were_when_the_pads_leave_the_room(self) -> None:
        stairs = line((20, 10), (20, 11.0), (19.9, 11.1), (19.1, 11.1), (19, 11.2), (19, 20), width=1.9)
        done = rounded(stairs, part("R1", 20, 10, "A", 1.4), part("R2", 19, 20, "A", 1.4))
        assert self.entry(done, "R1") == pytest.approx(0, abs=0.3)
        arcs = [t for t in tracks_of(done.text) if t.is_arc]
        assert max(p.y for t in arcs for p in (t.start, t.end)) < 13.5

    def test_the_last_short_piece_into_a_pad_stays(self) -> None:
        # the piece from the pad's middle to the corner is shorter than half the width, and a jog anywhere else
        done = rounded(line((10, 10), (10, 10.45), (14.55, 15), (14.55, 20), width=1.0), part("R1", 10, 10, "A", 0.8))
        assert self.entry(done, "R1") < 20


class TestAJogThatStays:
    def test_both_sides_held_leaves_it_and_names_its_corners(self) -> None:
        done = rounded(line(*STAGGERED), via(20, 15, "A"), via(20.1, 26, "A"))
        assert (tilted(done.text), level(done.text)) == (0, {20.0, 20.1})
        assert [bend.at for bend in done.left] == [Point(20, 20), Point(20.1, 20)]

    def test_between_two_pads_nothing_can_move_over(self) -> None:
        points = STAGGERED[1:-1]
        done = rounded(line(*points), part("R1", 20, 10, "A"), part("R2", 20.1, 32, "A"))
        assert (tilted(done.text), done.text) == (
            0,
            board(line(*points), part("R1", 20, 10, "A"), part("R2", 20.1, 32, "A")),
        )
        assert len(done.left) == 2

    def test_a_single_straight_after_a_short_end_piece_does_not_turn(self) -> None:
        text = board(line((14.9, 15), (15, 15), (15, 10)), part("R1", 14.9, 15, "A", 0.15), part("R2", 15, 10, "A"))
        done = round_bends(text, gaps=GAPS)
        assert (done.text, [bend.at for bend in done.left]) == (text, [Point(15, 15)])

    @pytest.mark.parametrize("way", [1, -1])
    def test_a_short_straight_on_from_an_arc_does_not_turn_away_from_it(self, way: int) -> None:
        arc = '\t(arc (start 18 18.15) (mid 15.87868 17.27132) (end 15 15.15) (width 0.4) (layer "F.Cu") (net "A"))'
        text = board(arc, line(*((15, 15.15), (15, 15.1), (14.9, 15), (10, 15))[::way]))
        straights = [set(track.points) for track in tracks_of(round_bends(text, gaps=GAPS).text) if not track.is_arc]
        assert {Point(15, 15.15), Point(15, 15.1)} in straights

    def test_straights_almost_in_line_are_not_led_to_a_meeting_point_far_away(self) -> None:
        points = ((5, 10), (20, 10), (20, 10.1), (30, 10.2))  # their lines meet at x = 10, half the track back
        done = rounded(line(*points))
        assert (done.text, len(done.left)) == (board(line(*points)), 2)

    def test_nor_does_a_straight_slide_far_along_one_almost_in_line_with_it(self) -> None:
        done = rounded(
            line((5, 10), (15, 10), (25, 10.3), (25, 10.2))
        )  # moved over by 0.1 it would start 3.3 mm further on
        assert {(25.0, 10.3), (25.0, 10.2)} in [
            {(t.start.x, t.start.y), (t.end.x, t.end.y)} for t in tracks_of(done.text)
        ]

    def test_a_straight_does_not_move_past_the_far_end_of_the_short_one_before_it(self) -> None:
        # at x = 19.98 it would start above the first point, and the track would run back on itself there
        done = rounded(line((20, 10), (20.16, 10.16), (20.16, 20), (19.98, 20), (19.98, 32)))
        assert min(p.y for track in tracks_of(done.text) for p in track.points) == 10
        assert level(done.text) == {20.16, 19.98}

    def test_a_track_ending_at_the_corner_keeps_the_jog_it_is_joined_to(self) -> None:
        joining = line((15.1, 15.25), (20, 15.25)).replace('"A0"', '"b0"')  # it would miss the corner at (15, 15)
        done = rounded(line((10, 20), (14.9, 15.1), (15, 15.1), (15, 10)), joining)
        assert [bend.at for bend in done.left] == [Point(14.9, 15.1), Point(15, 15.1)]

    def test_its_corners_are_rounded_with_small_arcs_when_they_have_room(self) -> None:
        done = rounded(line((10, 10), (20, 10), (20.13, 10.13), (30, 10.13)))
        assert (tilted(done.text), done.rounded, done.left) == (0, 2, ())

    def test_with_room_for_one_arc_the_other_corner_is_named_as_too_short(self) -> None:
        done = rounded(line((10, 10), (20, 10), (20.1, 10.1), (30, 10.1)))
        assert (tilted(done.text), done.rounded) == (0, 1)
        assert [(bend.at, bend.reason) for bend in done.left] == [(Point(20, 10), "a straight beside it is too short")]

    def test_other_copper_beside_the_straight_keeps_it_where_it_is(self) -> None:
        # half the way over there would be room, the whole way there is not; the other straight is held
        wall = part("R1", 20.97, 15, "B")
        done = rounded(line(*STAGGERED), via(20.1, 26, "A"), wall)
        assert (tilted(done.text), level(done.text)) == (0, {20.0, 20.1})
        copper = read_board(done.text).footprint("R1").pads[0].outline
        assert min(point_polygon_distance(p, copper) for t in tracks_of(done.text) for p in t.points) - 0.2 >= 0.2

    @pytest.mark.parametrize("first", ["A", "B"])
    def test_two_nets_do_not_both_move_into_the_room_between_them(self, first: str) -> None:
        # A's straight can move from 20 to 20.1, B's from 20.75 to 20.65: one leaves 0.25 mm between them, both 0.15
        rows = {"A": line(*STAGGERED), "B": line(*FACING, net="B")}
        done = rounded(rows.pop(first), *rows.values(), via(20.1, 26, "A"), via(20.65, 5, "B"))
        a, b = tracks_of(done.text, "A"), tracks_of(done.text, "B")
        near = min(
            segment_distance(p, q, u, v)
            for one in a
            for other in b
            for p, q in pairwise(one.points)
            for u, v in pairwise(other.points)
        )
        assert tilted(done.text) == 0
        assert near - 0.4 == pytest.approx(0.25, abs=1e-3), "one moved, the other did not"

    @pytest.mark.parametrize("other", ["the same net", "the other layer"])
    def test_a_line_that_moved_is_no_obstacle_to_its_own_net_nor_on_another_layer(self, other: str) -> None:
        net = "A" if other == "the same net" else "B"
        facing = line(*FACING, net=net).replace(f'uuid "{net}', 'uuid "c')
        facing = facing if net == "A" else facing.replace("F.Cu", "B.Cu")
        done = rounded(line(*STAGGERED), facing, via(20.1, 26, "A"), via(20.65, 5, net))
        assert (tilted(done.text), level(done.text) | level(done.text, net)) == (0, {20.1, 20.65})

    def test_a_group_ending_beside_the_jog_holds_the_straight_there(self) -> None:
        text = board(line(*STAGGERED), render_group(BoardGroup("block:mcu", "g", ("A0",))), via(20.1, 26, "A"))
        done = round_bends(text, gaps=GAPS)
        assert (tilted(done.text), level(done.text)) == (0, {20.0, 20.1})
        assert Point(20, 20) in [bend.at for bend in done.left]


class TestWhatElseMayNotTurn:
    @pytest.mark.parametrize("on", [20, 2], ids=["same side", "other side"])
    def test_a_kink_too_slight_to_round_is_not_smoothed_into_a_tilted_straight(self, on: float) -> None:
        done = rounded(line((10, 10), (20, 10), (30, 10.04), (30, on)))
        assert (done.rounded, done.left) == (1, ())
        flat = [t for t in tracks_of(done.text) if not t.is_arc and t.start.y == t.end.y == 10]
        assert len(flat) == 1

    def test_a_straight_tilted_before_keeps_its_direction_when_a_jog_beside_it_goes(self) -> None:
        points = ((10, 10), (20, 10), (22, 20), (22.1, 20), (24.1, 30), (35, 30))
        done = rounded(line(*points))
        lean = [
            (t.end.x - t.start.x) / (t.end.y - t.start.y)
            for t in tracks_of(done.text)
            if not t.is_arc and abs(t.end.y - t.start.y) > 1
        ]
        assert lean == pytest.approx([0.2], abs=1e-4)

    def test_the_committed_board_has_no_more_tilted_straights_than_before(self) -> None:
        (path,) = REAL_BOARD_DIR.glob("*.kicad_pcb")
        text = path.read_text(encoding="utf-8")
        done = round_bends(text)
        assert done.rounded > 0
        assert tilted(done.text) <= tilted(text)

    def test_no_line_of_straights_and_jogs_comes_out_tilted_torn_or_moved_at_its_ends(self) -> None:
        dice = random.Random(21)  # noqa: S311 - the same lines on every run, nothing secret
        gone = 0
        for _ in range(300):
            points = _wandering(dice)
            done = rounded(line(*points))
            assert tilted(done.text) == 0, points
            assert ends(done.text) == {points[0], points[-1]}, points
            assert _headings(done.text) <= WAYS or {(w + 4) % 8 for w in _headings(done.text)} <= WAYS, points
            short = sum(math.dist(a, b) < 0.2 for a, b in pairwise(points))
            gone += short > sum(
                math.dist((t.start.x, t.start.y), (t.end.x, t.end.y)) < 0.2 for t in tracks_of(done.text)
            )
        assert gone > 100, "most of them had a jog that could go"


#: The headings of a random line, in steps of 45 degrees: none is another one's way back.
WAYS = {7, 0, 1, 2}


def _headings(text: str) -> set[int]:
    """Which way each straight longer than what writing it may turn runs, in steps of 45 degrees."""
    return {
        round(math.atan2(t.end.y - t.start.y, t.end.x - t.start.x) / (math.pi / 4)) % 8
        for t in tracks_of(text)
        if not t.is_arc and math.dist((t.start.x, t.start.y), (t.end.x, t.end.y)) > 10 * WRITTEN
    }


def _wandering(dice: random.Random) -> tuple[XY, ...]:
    """A line of straights at 0, 45 and 90 degrees, never back to the left, about every third of them a jog."""
    x, y, way, points = 5.0, 18.0, 0, [(5.0, 18.0)]
    for _ in range(dice.randint(3, 9)):
        way = dice.choice([w for w in sorted(WAYS) if w != way])
        step = dice.choice((0.05, 0.1, 0.13)) if dice.random() < 0.35 else dice.randint(5, 35) / 10
        x, y = round(x + step * (way != 2), 4), round(y + step * (0, 1, 1, 0, 0, 0, 0, -1)[way], 4)
        points.append((x, y))
    return tuple(points)
