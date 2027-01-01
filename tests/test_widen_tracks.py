"""Supply tracks widened into free room: at most twice as wide, a ceiling per net, never narrower, clear of all else."""

from __future__ import annotations

import math
from itertools import pairwise

import pytest
from role_fixtures import board, pad

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import TrackGaps
from kicad_skill.domain.pcb.widen_tracks import (
    DEFAULT_KEEP,
    PourState,
    ShrunkPour,
    Widening,
    WidthCapError,
    WidthCaps,
    parse_cap,
    pour_loss,
    pour_state,
    shrunk_pours,
    widen_net,
    widening_order,
)

GAPS = TrackGaps(copper=0.2, hole=0.25, edge=0.5)


def track(*points: tuple[float, float], net: str = "VIN", width: float = 0.4, layer: str = "F.Cu") -> str:
    return "\n".join(
        f'\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}) (layer "{layer}") (net "{net}"))'
        for a, b in pairwise(points)
    )


def arc(start: tuple[float, float], mid: tuple[float, float], end: tuple[float, float], *, width: float) -> str:
    return (
        f"\t(arc (start {start[0]} {start[1]}) (mid {mid[0]} {mid[1]}) (end {end[0]} {end[1]})"
        f' (width {width}) (layer "F.Cu") (net "VIN"))'
    )


def part(ref: str, x: float, y: float, net: str) -> str:
    shown = f'(property "Reference" "{ref}" (at 0 0) (layer "F.Fab"))'
    return f'\t(footprint "Lib:P" (layer "F.Cu") (at {x} {y}) {shown} {pad("1", 0, 0, net)})'


def widened(*items: str, net: str = "VIN", cap: float = 3.0) -> Widening:
    return widen_net(board(*items), net=net, cap=cap, gaps=GAPS)


def widths(done: Widening, net: str = "VIN") -> list[float]:
    return [t.width for t in read_board(done.text).tracks if t.net == net]


def test_a_track_in_open_room_doubles() -> None:
    done = widened(track((10, 20), (30, 20)))
    assert widths(done) == [0.8]
    assert (done.net.pieces, done.net.widened) == (1, 1)
    assert (done.net.widths_before, done.net.widths_after) == ((0.4,), (0.8,))


def test_the_ceiling_stops_a_wide_track_before_it_doubles() -> None:
    assert widths(widened(track((10, 20), (30, 20), width=2.0))) == [3.0]


def test_a_foreign_track_beside_it_limits_the_width_to_the_room_less_the_clearance() -> None:
    # Centre lines 0.7 apart: the other track's copper edge is 0.5 away, the clearance leaves a half width of 0.3.
    done = widened(track((10, 20), (30, 20)), track((10, 20.7), (30, 20.7), net="SIG"))
    assert widths(done) == [pytest.approx(0.6)]
    assert widths(done, "SIG") == [0.4]


def test_a_track_with_no_room_to_spare_keeps_its_width() -> None:
    items = (track((10, 20), (30, 20)), track((10, 20.6), (30, 20.6), net="SIG"))
    done = widened(*items)
    assert widths(done) == [0.4]
    assert (done.net.widened, done.text) == (0, board(*items))


def test_a_track_closer_than_its_clearance_is_never_made_narrower() -> None:
    done = widened(track((10, 20), (30, 20)), track((10, 20.5), (30, 20.5), net="SIG"))
    assert widths(done) == [0.4]
    assert (done.net.widened, done.net.widths_after) == (0, (0.4,))


def test_a_foreign_pad_beside_the_end_limits_the_round_end_too() -> None:
    # The end at (20, 20) sits on its own pad; the foreign pad's edge is 1.1 mm away, so the half width stays 0.9.
    done = widened(track((10, 20), (20, 20), width=1.0), part("J1", 20, 20, "VIN"), part("J2", 21.6, 20, "SIG"))
    assert widths(done) == [pytest.approx(1.8)]


def test_a_round_pad_limits_the_width_by_its_true_circle_not_its_flat_sides() -> None:
    # The pad's 16 corners lie on the circle from +x on, so at 11.25 degrees a flat side faces the track, 0.016 mm
    # inside the true circle. The track runs square to that direction, 1.44 mm from the centre: the true copper
    # leaves a half width of 0.39 (width 0.75 on the grid); the flat side alone would allow 0.80.
    u = (math.cos(math.radians(11.25)), math.sin(math.radians(11.25)))
    near = (20 + 1.44 * u[0], 20 + 1.44 * u[1])
    a, b = (near[0] - 10 * u[1], near[1] + 10 * u[0]), (near[0] + 10 * u[1], near[1] - 10 * u[0])
    pad = '(pad "1" thru_hole circle (at 0 0) (size 1.7 1.7) (drill 1) (layers "*.Cu") (net "SIG"))'
    shown = '(property "Reference" "J1" (at 0 0) (layer "F.Fab"))'
    done = widened(track(a, b, width=0.5), f'\t(footprint "Lib:P" (layer "F.Cu") (at 20 20) {shown} {pad})')
    assert widths(done) == [pytest.approx(0.75)]


def test_the_board_edge_limits_the_width_by_the_edge_clearance() -> None:
    # 1.0 mm to the edge, 0.5 mm clearance, and 0.05 mm kept for an edge arc the reader may have flattened: the board
    # reader does not say which edge pieces were curves, so a straight edge pays it too.
    assert widths(widened(track((10, 1), (30, 1), width=0.6))) == [pytest.approx(0.9)]


def test_only_the_named_net_changes() -> None:
    done = widened(track((10, 20), (30, 20)), track((10, 30), (30, 30), net="SIG"))
    assert widths(done, "SIG") == [0.4]


# A half circle about (10, 25), radius 5, bulging to x = 15.
HALF_CIRCLE = ((10, 20), (15, 25), (10, 30))


def test_an_arc_of_the_net_doubles_in_open_room() -> None:
    done = widened(arc(*HALF_CIRCLE, width=0.5), track((17, 20), (17, 30), net="SIG"))
    assert widths(done) == [pytest.approx(1.0)]


def test_an_arc_squeezed_by_a_neighbour_widens_only_as_far_as_its_nearest_point_allows() -> None:
    # Its outermost point (15, 25) is 0.83 from the other centre line: 0.63 to its copper, a half width of 0.43.
    done = widened(arc(*HALF_CIRCLE, width=0.5), track((15.83, 20), (15.83, 30), net="SIG"))
    assert widths(done) == [pytest.approx(0.85)]


#: A foreign track beside the run's second piece (down x = 30 from y = 20 to 35) leaves it room for 0.6 mm.
PINCH = track((30.7, 24), (30.7, 31), net="SIG")


def test_a_run_of_joined_pieces_takes_the_one_width_its_tightest_piece_allows() -> None:
    # One width per run: a step between two pieces of a run would be a neck, and round-bends cannot round it.
    done = widened(track((10, 20), (30, 20), (30, 35)), PINCH)
    assert widths(done) == [pytest.approx(0.6), pytest.approx(0.6)]
    assert (done.net.widened, done.net.widths_after) == (2, (0.6,))


def test_a_pad_of_the_net_at_a_joint_ends_the_run() -> None:
    done = widened(track((10, 20), (30, 20), (30, 35)), PINCH, part("J1", 30, 20, "VIN"))
    assert widths(done) == [0.8, pytest.approx(0.6)]


def test_a_branch_ends_the_runs_that_meet_there() -> None:
    done = widened(track((10, 20), (30, 20), (30, 35)), track((30, 20), (40, 20)), PINCH)
    assert widths(done) == [0.8, pytest.approx(0.6), 0.8]


def test_pieces_routed_in_different_widths_are_runs_of_their_own() -> None:
    done = widened(track((10, 20), (30, 20)), track((30, 20), (30, 35), width=0.5), PINCH)
    assert widths(done) == [0.8, pytest.approx(0.6)]


def test_an_arc_joined_to_a_straight_shares_its_run() -> None:
    # The arc leaves the straight at (30, 20) and has room for 1.0; the straight is pinched to 0.6, so both get 0.6.
    items = (track((30, 35), (30, 20), width=0.5), arc((30, 20), (31.464, 16.464), (35, 15), width=0.5), PINCH)
    done = widened(*items)
    assert widths(done) == [pytest.approx(0.6), pytest.approx(0.6)]


def test_widths_are_written_on_a_twentieth_of_a_millimetre_rounded_down() -> None:
    # The room allows 0.666 mm.
    done = widened(track((10, 20), (30, 20)), track((10, 20.733), (30, 20.733), net="SIG"))
    assert widths(done) == [pytest.approx(0.65)]


def test_a_gain_below_the_grid_leaves_the_track_as_it_was() -> None:
    # The room allows 0.44 mm, which the grid rounds down to the 0.4 the track already has.
    done = widened(track((10, 20), (30, 20)), track((10, 20.62), (30, 20.62), net="SIG"))
    assert (widths(done), done.net.widened) == ([0.4], 0)


def test_a_cap_override_matches_by_net_pattern_and_the_first_match_wins() -> None:
    caps = WidthCaps(default=3.0, patterns=(("V*", 0.6), ("VIN", 2.0)))
    assert (caps.of("VIN"), caps.of("+5V")) == (0.6, 3.0)
    assert widths(widened(track((10, 20), (30, 20)), cap=caps.of("VIN"))) == [0.6]


def test_the_widest_routed_net_goes_first_and_ties_go_by_name() -> None:
    nets = (("+5V", 2.0, 1), ("VIN", 2.0, 5), ("+3V3", 1.0, 9))
    text = board(*(track((1, y), (2, y), net=net, width=width) for net, width, y in nets))
    assert widening_order(read_board(text), ["VIN", "+3V3", "+5V", "NONE"]) == ["+5V", "VIN", "+3V3"]


def test_a_pour_that_keeps_its_pieces_and_its_share_passes() -> None:
    before = {"GNDA": PourState(2, 100.0), "GNDD": PourState(5, 400.0)}
    after = {"GNDA": PourState(2, 95.0), "GNDD": PourState(4, 399.0)}
    assert pour_loss(before, after, keep=0.95) == ""


def test_a_pour_below_its_share_is_named_with_what_it_kept() -> None:
    before = {"GNDA": PourState(2, 100.0), "GNDD": PourState(5, 400.0)}
    after = {"GNDA": PourState(2, 100.0), "GNDD": PourState(5, 379.0)}
    expected = "GNDD's pour keeps 94.8% of its area (379.00 of 400.00 mm2), 95% is the least allowed"
    assert pour_loss(before, after, keep=0.95) == expected


def test_a_pour_split_into_more_pieces_is_named_even_with_its_area_kept() -> None:
    before = {"GND": PourState(1, 100.0)}
    assert pour_loss(before, {"GND": PourState(2, 100.0)}, keep=0.95) == "GND's pour falls into 2 pieces, it had 1"


def test_a_pour_gone_after_the_fill_counts_as_nothing_kept() -> None:
    assert pour_loss({"GND": PourState(1, 100.0)}, {}, keep=0.95).startswith("GND's pour keeps 0.0%")


def test_the_pour_state_counts_each_filled_polygon_of_the_net_and_adds_their_areas() -> None:
    fill = '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 4 0) (xy 4 2) (xy 0 2)))'
    other = '(filled_polygon (layer "B.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1) (xy 0 1)))'
    zone = f'\t(zone (net "GND") (net_name "GND") (layer "F.Cu") {fill} {other})'
    foreign = f'\t(zone (net "VIN") (net_name "VIN") (layer "F.Cu") {fill})'
    assert pour_state(board(zone, foreign), "GND") == PourState(2, 9.0)


def _shrunk(before: dict[str, float], after: dict[str, float]) -> list[ShrunkPour]:
    return list(shrunk_pours(before, after, keep=DEFAULT_KEEP))


def test_a_single_pour_that_shrank_is_told_though_all_together_kept_enough() -> None:
    before, after = {"GND": 3000.0, "GNDA": 500.0}, {"GND": 3010.0, "GNDA": 401.0}
    (told,) = _shrunk(before, after)
    assert (told, told.percent) == (ShrunkPour("GNDA", 500.0, 401.0), 80.2)


@pytest.mark.parametrize("was", [100.0, 14.0, 6.0, 2.0, 1234.0])
def test_exactly_the_least_share_is_no_shrunk_pour_and_a_tenth_less_is(was: float) -> None:
    least = round(was * 95 / 100, 1)
    assert _shrunk({"GND": was}, {"GND": least}) == []
    assert _shrunk({"GND": was}, {"GND": round(least - 0.1, 1)}) != []


def test_the_share_a_pour_keeps_is_never_rounded_up_to_the_least() -> None:
    (told,) = _shrunk({"GND": 2000.0}, {"GND": 1899.9})
    assert told.percent == 94.9


@pytest.mark.parametrize("after", [{}, {"GND": 0.0}], ids=["no zone left", "nothing filled"])
def test_a_pour_gone_altogether_is_told_and_one_that_never_was_is_not(after: dict[str, float]) -> None:
    (told,) = _shrunk({"GND": 40.0, "GNDA": 0.0}, after)
    assert (told, told.percent) == (ShrunkPour("GND", 40.0, 0.0), 0.0)


@pytest.mark.parametrize("text", ["+5V", "=1", "VIN=0", "VIN=-1", "VIN=wide"])
def test_a_width_ceiling_needs_a_pattern_and_a_width_above_zero(text: str) -> None:
    with pytest.raises(WidthCapError, match="PATTERN=MM"):
        parse_cap(text)


def test_a_width_ceiling_splits_at_its_last_equals_sign() -> None:
    assert parse_cap("A=B=1.5") == ("A=B", 1.5)
