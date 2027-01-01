"""How far signal tracks run from the next ground via, and the extra vias the far points of them get."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pytest
from test_pcb_ground_lattice import drawn, pad
from test_pcb_screw_rings import segment, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import Circle, LatticeRules, ViaRoom
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.track_ways import FAR, far_track_places, signal_pieces, track_way

if TYPE_CHECKING:
    from collections.abc import Callable

GND = ("GND",)
#: 10 mm of signal track along y = 20, a ground via at its left end.
TRACK = segment("SIG", (10, 20), (20, 20), "sig")
AT_END = via((10, 20.8), "GND", "end")


def places(text: str, *avoid: Circle, held: Callable[[Point], bool] = lambda _at: True) -> list[Point]:
    board = read_board(text)
    assert board.outline is not None
    room = ViaRoom(board, board.outline, GND, LatticeRules(), avoid)
    given = far_track_places(board, GND, room, lambda at, _net: held(at))
    assert {net for _, net in given} <= {"GND"}
    return [at for at, _ in given]


def test_a_track_is_measured_in_half_millimetres_by_the_middle_of_each() -> None:
    pieces = signal_pieces(read_board(drawn(TRACK, segment("GND", (0, 0), (9, 0), "g"))), GND)
    assert len(pieces) == 20
    assert (pieces[0].net, pieces[0].at, pieces[0].length) == ("SIG", Point(10.25, 20), 0.5)


def test_the_way_names_the_worst_point_and_the_length_that_is_far() -> None:
    way = track_way(read_board(drawn(TRACK, via((10, 20), "GND", "end"))), GND)
    assert way is not None
    assert (way.worst, way.net, way.at) == (9.75, "SIG", Point(19.75, 20))
    assert way.median == pytest.approx(5.0)
    assert way.far == pytest.approx(7.0)


def test_a_plated_ground_pad_and_a_via_of_another_ground_count_and_a_signal_via_does_not() -> None:
    def worst(*items: str) -> float:
        way = track_way(read_board(drawn(TRACK, AT_END, *items)), GND)
        assert way is not None
        return way.worst

    alone = worst()
    assert worst(via((20, 20.8), "SIG", "s")) == alone
    assert worst(pad(20, 21, 1, 1, net="GND")) == alone
    unplated = pad(20, 21, 1, 1, net="GND").replace('(layers "F.Cu")', '(layers "F.Cu" "B.Cu")')
    assert unplated.count('"B.Cu"') == 1
    assert worst(unplated) == alone, "a pad without a hole joins nothing"
    assert worst(pad(20, 21, 1, 1, net="GND", more="thru_hole circle")) < 6
    assert worst(via((20, 20.8), "GNDA", "a")) < 6


def test_a_board_without_a_signal_track_or_a_ground_via_has_no_way() -> None:
    assert track_way(read_board(drawn(AT_END)), GND) is None
    assert track_way(read_board(drawn(TRACK)), GND) is None


def test_far_points_get_as_few_vias_as_serve_them_all_and_the_next_run_adds_none() -> None:
    given = places(drawn(TRACK, AT_END))
    assert len(given) == 2
    done = drawn(TRACK, AT_END, *(via((at.x, at.y), "GND", f"n{i}") for i, at in enumerate(given)))
    way = track_way(read_board(done), GND)
    assert way is not None
    assert (way.worst <= FAR, way.far) == (True, 0.0)
    assert places(done) == []
    assert min(math.dist((at.x, at.y), (10, 20.8)) for at in given) >= 1.1
    assert all(abs(at.y - 20) >= 0.6 for at in given)  # clear of the track itself


def test_a_far_point_without_a_free_place_gets_none_and_the_others_still_do() -> None:
    blocked = Circle(Point(20, 20), 4.0)
    given = places(drawn(TRACK, AT_END), blocked)
    assert given
    assert all(math.dist((at.x, at.y), (20, 20)) >= 4.3 - 1e-9 for at in given)
    done = drawn(TRACK, AT_END, *(via((at.x, at.y), "GND", f"n{i}") for i, at in enumerate(given)))
    way = track_way(read_board(done), GND)
    assert way is not None
    assert way.worst > FAR
    assert way.at == Point(19.75, 20)
    assert places(done, blocked) == []


def test_a_place_the_fill_does_not_hold_is_not_given() -> None:
    assert places(drawn(TRACK, AT_END), held=lambda _at: False) == []


def test_the_places_do_not_hang_on_the_order_of_the_file() -> None:
    other = segment("B", (30, 5), (30, 15), "b")
    assert places(drawn(TRACK, other, AT_END)) == places(drawn(AT_END, other, TRACK))


def test_of_two_places_that_serve_as_much_the_nearer_one_is_taken() -> None:
    (at,) = places(drawn(segment("SIG", (19.75, 20), (20.25, 20))))
    assert math.dist((at.x, at.y), (20, 20)) < 0.8


def test_the_second_via_keeps_its_distance_to_the_first() -> None:
    """Only a spot between two short tracks holds a via, too far from each for one to serve both."""
    left, right = segment("A", (16.55, 20), (17.05, 20), "a"), segment("B", (22.95, 20), (23.45, 20), "b")

    def held(within: float) -> Callable[[Point], bool]:
        return lambda at: math.dist((at.x, at.y), (20, 20)) < within

    assert len(places(drawn(left, right), held=held(0.5))) == 1
    assert len(places(drawn(left, right), held=held(1.0))) == 2
