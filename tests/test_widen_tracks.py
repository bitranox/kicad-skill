"""Supply tracks widened into free room: at most twice as wide, a ceiling per net, never narrower, clear of all else."""

from __future__ import annotations

from itertools import pairwise

import pytest
from role_fixtures import board, pad

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import TrackGaps
from kicad_skill.domain.pcb.widen_tracks import Widening, WidthCaps, widen_net, widening_order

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


def test_the_board_edge_limits_the_width_by_the_edge_clearance() -> None:
    assert widths(widened(track((10, 1), (30, 1), width=0.6))) == [pytest.approx(1.0)]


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
