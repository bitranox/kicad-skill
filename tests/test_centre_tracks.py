"""Tracks moved to the middle of the gap they run through, where no pour could have filled it anyway.

The path under test: net A from (15, 15) up to (20, 20), along y = 20 to (30, 20), down to (35, 15), 0.4 mm wide.
Foreign tracks of SIG run along y = 21.0 above and y = 19.2 below it, between x = 22 and 28: 0.6 mm free above the
piece, 0.4 mm below. Centred, it lies at y = 20.1 with 0.5 mm free on each side; its joints slide along the 45 degree
neighbours to (20.1, 20.1) and (29.9, 20.1).
"""

from __future__ import annotations

from itertools import pairwise

import pytest
from role_fixtures import board, pad, via

from kicad_skill.domain.pcb.centre_tracks import Centring, centre_tracks
from kicad_skill.domain.pcb.geometry import TrackView, read_board
from kicad_skill.domain.pcb.keep_clear import KeepClear, TrackGaps
from kicad_skill.domain.pcb.polygon import segment_distance

GAPS = TrackGaps(copper=0.2, hole=0.25, edge=0.5)
PATH = ((15, 15), (20, 20), (30, 20), (35, 15))


def track(*points: tuple[float, float], net: str = "A", width: float = 0.4) -> str:
    return "\n".join(
        f'\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}) (layer "F.Cu") (net "{net}"))'
        for a, b in pairwise(points)
    )


ABOVE = track((22, 21.0), (28, 21.0), net="SIG")
BELOW = track((22, 19.2), (28, 19.2), net="SIG2")


def zone(*, clearance: float, min_width: float) -> str:
    outline = "(polygon (pts (xy 1 1) (xy 49 1) (xy 49 39) (xy 1 39)))"
    return (
        f'\t(zone (net "GND") (net_name "GND") (layer "F.Cu") (connect_pads (clearance {clearance}))'
        f" (min_thickness {min_width}) {outline})"
    )


def centred(*items: str) -> Centring:
    return centre_tracks(board(*items), gaps=GAPS)


def tracks_of(done: Centring, net: str = "A") -> list[TrackView]:
    return [t for t in read_board(done.text).tracks if t.net == net]


def corners(done: Centring) -> list[tuple[float, float]]:
    pieces = tracks_of(done)
    return [(round(p.x, 4), round(p.y, 4)) for p in (pieces[0].start, *(t.end for t in pieces))]


def test_a_piece_between_two_foreign_tracks_moves_to_the_middle_and_its_joints_slide() -> None:
    done = centred(track(*PATH), ABOVE, BELOW)
    assert corners(done) == [(15, 15), (20.1, 20.1), (29.9, 20.1), (35, 15)]
    assert [(m.net, round(m.shift, 4)) for m in done.moved] == [("A", 0.1)]


def test_a_centred_path_keeps_its_clearance_to_everything_foreign() -> None:
    done = centred(track(*PATH), ABOVE, BELOW)
    result = read_board(done.text)
    shapes = KeepClear(result, GAPS).foreign("A", "F.Cu")
    for piece in tracks_of(done):
        nearest = min(
            segment_distance(piece.start, piece.end, p, q) - s.half - s.slack - s.gap
            for s in shapes
            for p, q in s.lines
        )
        assert nearest >= piece.width / 2 - 1e-6


def test_a_piece_already_in_the_middle_stays() -> None:
    items = (track(*PATH), ABOVE, track((22, 19.0), (28, 19.0), net="SIG2"))
    done = centred(*items)
    assert (done.moved, done.text) == ((), board(*items))


def test_a_piece_with_open_room_on_one_side_stays() -> None:
    assert centred(track(*PATH), ABOVE).moved == ()


def test_a_piece_ending_on_a_pad_of_its_own_net_stays() -> None:
    shown = '(property "Reference" "J1" (at 0 0) (layer "F.Fab"))'
    part = f'\t(footprint "Lib:P" (layer "F.Cu") (at 20 20) {shown} {pad("1", 0, 0, "A")})'
    assert centred(track(*PATH), ABOVE, BELOW, part).moved == ()


def test_a_piece_ending_on_a_via_of_its_own_net_stays() -> None:
    assert centred(track(*PATH), ABOVE, BELOW, via(30, 20, "A")).moved == ()


def test_a_piece_whose_neighbour_runs_on_in_line_stays() -> None:
    assert centred(track((10, 20), (20, 20), (30, 20), (35, 15)), ABOVE, BELOW).moved == ()


def test_a_piece_whose_neighbour_is_an_arc_stays() -> None:
    arc = '\t(arc (start 30 20) (mid 32 19) (end 33 17) (width 0.4) (layer "F.Cu") (net "A"))'
    assert centred(track(*PATH[:3]), arc, ABOVE, BELOW).moved == ()


def test_a_piece_at_a_branch_stays() -> None:
    assert centred(track(*PATH), track((30, 20), (30, 25)), ABOVE, BELOW).moved == ()


@pytest.mark.parametrize(
    ("clearance", "min_width", "moves"),
    [
        (0.5, 0.5, True),  # a pour needs 1.0 mm: it fits on neither side, so nothing is lost
        (0.3, 0.25, False),  # 0.55 mm: the 0.6 mm above counts as fillable (beside SIG a pour needs 0.85: safe side)
        (0.1, 0.1, False),
    ],
)
def test_a_piece_is_centred_only_where_no_pour_could_fill_either_side(
    clearance: float, min_width: float, *, moves: bool
) -> None:
    done = centred(track(*PATH), ABOVE, BELOW, zone(clearance=clearance, min_width=min_width))
    assert bool(done.moved) is moves


def test_a_piece_whose_neighbour_meets_it_at_a_shallow_angle_stays() -> None:
    # 2.5 degrees: a 0.1 mm shift would slide the joint 2.3 mm along the neighbour.
    assert centred(track((10, 19.56), (20, 20), (30, 20), (35, 15)), ABOVE, BELOW).moved == ()


def test_a_neighbour_that_would_slide_too_near_foreign_copper_holds_the_piece() -> None:
    # The neighbour down from (30, 20) is 1.0 mm wide; a via of SIG at (30, 21) is just clear of its round end now,
    # and the shift would bring that end nearer than 0.2 mm, while the piece itself would stay clear.
    wide = track((30, 20), (35, 15), width=1.0)
    done = centred(track(*PATH[:3]), wide, ABOVE, BELOW, via(30, 21, "SIG"))
    assert done.moved == ()
