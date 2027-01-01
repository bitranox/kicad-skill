"""How much room is kept free beside a plug, and which pairs of parts lack it, on boards of a few parts."""

from __future__ import annotations

import math
from itertools import pairwise, permutations
from random import Random

import pytest
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.geometry import FootprintView, read_board
from kicad_skill.domain.pcb.plug_room import (
    AxisRoom,
    PlugRoom,
    PlugShortfall,
    PlugShortfalls,
    plug_shortfalls,
    room_of,
)
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, nearest_vector

pytestmark = pytest.mark.os_agnostic

_TWO = (pad("1", -1, 0, "A"), pad("2", 1, 0, "B"))
_LATCHED = "Own:IDC-Header_2x05_P2.54mm_Latch_Vertical"  # 1 mm at its sides, 12 mm at its ends
_VH = "Own:JST_VH_B4P-VH_1x04_P3.96mm_Vertical"  # 3 mm at its sides, 1 mm at its ends
_MSTB = "Own:PhoenixContact_MSTBVA_2,5_4-G-5,08_1x04_P5.08mm_Vertical"  # 7 mm at its sides, 1 mm at its ends
_CHIP = "Resistor_SMD:R_0805_2012Metric"


def _at(ref: str, x: float, y: float = 20, fp_id: str = "Lib:X") -> str:
    """A part with a courtyard of 4 x 2 mm."""
    return part(ref, x, y, *_TWO, fp_id=fp_id)


def _short(*parts: str, stand: tuple[str, ...] = (), room: float = 1.5) -> PlugShortfalls:
    return plug_shortfalls(read_board(board(*parts)), stand, room)


def _pairs(found: tuple[PlugShortfall, ...]) -> list[tuple[str, str, float]]:
    return [(pair.first, pair.second, round(pair.missing, 6)) for pair in found]


def test_a_shortfall_is_the_room_less_the_distance_of_the_courtyards() -> None:
    found = _short(_at("R1", 10), _at("J1", 14.5), _at("R2", 14.5, 22.6))
    assert _pairs(found.movable) == [("J1", "R1", 1.0), ("J1", "R2", 0.9)]
    assert found.standing == ()
    assert found.missing == pytest.approx(1.9)


def test_the_distance_past_a_corner_is_the_straight_one() -> None:
    found = _short(_at("J1", 10), _at("R1", 14.9, 23.2))  # 0.9 beside, 1.2 above: 1.5 apart
    assert found.movable == ()
    assert _pairs(_short(_at("J1", 10), _at("R1", 14.6, 22.8)).movable) == [("J1", "R1", 0.5)]


@pytest.mark.parametrize(("gap", "pairs"), [(1.4951, []), (1.4949, [("J1", "R1", 0.0051)])])
def test_five_micrometres_are_forgiven_for_rounding(gap: float, pairs: list[tuple[str, str, float]]) -> None:
    assert _pairs(_short(_at("J1", 10), _at("R1", 14 + gap)).movable) == pairs


def test_a_pair_where_both_stand_is_told_apart() -> None:
    parts = (_at("J1", 10), _at("J2", 14.5), _at("R1", 19))
    found = _short(*parts, stand=("J1", "J2"))
    assert (_pairs(found.movable), _pairs(found.standing)) == ([("J2", "R1", 1.0)], [("J1", "J2", 1.0)])
    assert found.missing == pytest.approx(1.0)


def test_a_standing_connector_wants_its_room_from_a_part_that_moves() -> None:
    assert _pairs(_short(_at("J1", 10), _at("R1", 14.5), stand=("J1",)).movable) == [("J1", "R1", 1.0)]
    assert _pairs(_short(_at("J1", 10), _at("R1", 14.5), stand=("R1",)).movable) == [("J1", "R1", 1.0)]


def _lacks(found: PlugShortfalls) -> list[tuple[str, float]]:
    return [(lack.plug, round(lack.missing, 6)) for lack in found.lacks]


def test_a_plug_lacks_in_all_what_it_lacks_beside_each_part_a_move_can_mend() -> None:
    # J1 lacks 1 mm beside R1 and 0.9 beside R2; beside J2 it lacks another 1, and J2 the same, but both of them stand
    parts = (_at("J1", 10), _at("R1", 5.5), _at("R2", 8, 22.6), _at("J2", 14.5))
    assert _lacks(_short(*parts)) == [("J1", 2.9), ("J2", 1.0)]
    assert _lacks(_short(*parts, stand=("J1", "J2"))) == [("J1", 1.9)]


def test_of_a_pair_of_plugs_each_lacks_its_own_room() -> None:
    # 0.5 mm apart: the ribbon header's end wants 12 mm, the pin header behind it less; the pair tells the larger
    parts = (_sized("J1", (20, 20), (20, 9), _LATCHED), _sized("J2", (31.5, 20), (2, 20), "Own:JST_XH_1x08_Vertical"))
    found = plug_shortfalls(read_board(board(*parts)), (), None)
    assert _pairs(found.movable) == [("J1", "J2", 11.5)]
    assert _lacks(found) == [("J1", 11.5), ("J2", 1.0)]
    assert [lack.family for lack in found.lacks] == ["IDC, latches drawn shut", "wire housing, plugged from above"]


def test_two_parts_no_plug_goes_into_may_stand_close() -> None:
    assert _short(_at("R1", 10), _at("R2", 14.1)) == PlugShortfalls((), (), ())


def test_overlapping_parts_miss_the_whole_room() -> None:
    assert _pairs(_short(_at("J1", 10), _at("R1", 11)).movable) == [("J1", "R1", 1.5)]


def test_a_part_on_the_back_and_a_hole_count_as_neighbours() -> None:
    back = _at("R1", 14.5).replace('"F.', '"B.')
    hole = _at("H1", 5.5)
    assert _pairs(_short(_at("J1", 10), back, hole).movable) == [("H1", "J1", 1.0), ("J1", "R1", 1.0)]


def test_no_room_asked_for_is_none_missing() -> None:
    assert _short(_at("J1", 10), _at("R1", 11), room=0.0) == PlugShortfalls((), (), ())


def test_shortfalls_do_not_follow_the_order_in_the_file() -> None:
    parts = (_at("J1", 10), _at("J2", 14.5), _at("R1", 5.6), _at("R1", 10, 22.2))  # two parts of one reference
    answers = {_short(*order) for order in permutations(parts)}
    assert len(answers) == 1
    assert _pairs(answers.pop().movable) == [
        ("J1", "J2", 1.0),
        ("J1", "R1", 1.1),
        ("J1", "R1", 1.3),
        ("J2", "R1", 0.961484),
    ]


# --- the table's room ----------------------------------------------------------------------------


def _sized(ref: str, at: tuple[float, float], size: tuple[float, float], fp_id: str, *, angle: float = 0) -> str:
    """A part with a courtyard of ``size`` as it lies unturned; its pins go through the board unless it is named SMD."""
    (x, y), (w, h) = at, size
    plain = "(fp_rect (start -2 -1) (end 2 1)"
    item = part(ref, x, y, *_TWO, fp_id=fp_id).replace(
        plain, f"(fp_rect (start {-w / 2} {-h / 2}) (end {w / 2} {h / 2})"
    )
    item = item if "_SMD" in fp_id else item.replace("(attr smd)", "(attr through_hole)")
    return item.replace(f"(at {x} {y})", f"(at {x} {y} {angle})", 1)


def _room(fp_id: str, size: tuple[float, float], *, angle: float = 0) -> PlugRoom:
    view: FootprintView = read_board(board(_sized("J1", (20, 20), size, fp_id, angle=angle))).footprints[0]
    room = room_of(view, None)
    assert room is not None
    return room


@pytest.mark.parametrize(
    ("angle", "room"), [(0, (12, 1)), (90, (1, 12)), (180, (12, 1)), (-90, (1, 12)), (90.005, (1, 12))]
)
def test_the_room_at_the_ends_turns_with_the_part(angle: float, room: tuple[float, float]) -> None:
    assert _room(_LATCHED, (20, 9), angle=angle).beside_tall == room


def test_the_long_sides_are_those_of_the_courtyard_not_those_along_x() -> None:
    assert _room(_LATCHED, (9, 20)).beside_tall == (1, 12)


@pytest.mark.parametrize(
    ("fp_id", "size", "angle", "both"),
    [
        pytest.param(_LATCHED, (12.9, 10), 0, True, id="about square"),
        pytest.param(_LATCHED, (13, 10), 0, False, id="longer than wide by three tenths"),
        pytest.param(_LATCHED, (20, 9), 45, True, id="askew on the board"),
        pytest.param("Own:Molex_Micro-Fit_3.0_2x01_P3.00mm_Vertical", (8.2, 13), 0, True, id="longer across its rows"),
        pytest.param("Own:Molex_Micro-Fit_3.0_2x03_P3.00mm_Vertical", (14.2, 10), 0, False, id="longer along its rows"),
        pytest.param("Own:PinHeader_2x04_P1.00mm_Vertical_SMD", (3.5, 7), 0, True, id="pads stand out at its sides"),
        pytest.param("Own:PinHeader_2x05_P1.00mm_Vertical_SMD", (4, 7), 0, False, id="enough columns"),
    ],
)
def test_where_the_courtyard_does_not_tell_the_long_sides_the_larger_room_holds_all_round(
    fp_id: str, size: tuple[float, float], angle: float, both: bool
) -> None:
    x, y = _room(fp_id, size, angle=angle).beside_tall
    assert (x == y) is both
    if both:
        assert x == max(_room(fp_id.replace("2x01", "2x09").replace("2x04", "2x09"), (40, 10)).beside_tall)


def test_beside_a_low_part_a_plug_wants_a_millimetre_and_a_half_at_most() -> None:
    assert _room(_MSTB, (20, 9)) == ((1, 7), (1, 1.5))


@pytest.mark.parametrize("fp_id", [_LATCHED, _VH])
def test_a_latch_of_unknown_height_wants_its_room_beside_a_low_part_too(fp_id: str) -> None:
    tall, low = _room(fp_id, (20, 9))
    assert tall == low


def test_one_room_for_every_plug_leaves_the_table_out() -> None:
    view = read_board(board(_sized("J1", (20, 20), (20, 9), _MSTB))).footprints[0]
    assert room_of(view, 2.5) == PlugRoom(AxisRoom(2.5, 2.5), AxisRoom(2.5, 2.5))
    assert room_of(view, 0) == PlugRoom(AxisRoom(0, 0), AxisRoom(0, 0))


def _told(*parts: str, room: float | None = None) -> list[tuple[str, str, float, float, str, str]]:
    found = plug_shortfalls(read_board(board(*parts)), (), room).movable
    places = 6
    return [
        (one.first, one.second, round(one.missing, places), round(one.wanted, places), one.plug, one.family)
        for one in found
    ]


def test_a_pair_is_told_with_the_room_wanted_there_and_the_family_it_is_judged_by() -> None:
    plug = _sized("J1", (20, 20), (10, 4), _VH)
    beside, above = _sized("R1", (28.5, 20), (6, 2), "Own:X"), _sized("R2", (20, 24), (6, 2), "Own:X")
    assert _told(plug, beside, above) == [
        ("J1", "R1", 0.5, 1.0, "J1", "JST VH, upright"),
        ("J1", "R2", 2.0, 3.0, "J1", "JST VH, upright"),
    ]


def test_past_a_corner_the_room_goes_over_from_the_one_to_the_other() -> None:
    plug = _sized("J1", (20, 20), (10, 4), _VH)  # 0.6 beside and 0.8 above: 1 mm apart
    wanted = 1 / math.hypot(0.6 / 1, 0.8 / 3)
    assert _told(plug, _sized("R1", (28.6, 23.8), (6, 2), "Own:X")) == [
        ("J1", "R1", round(wanted - 1, 6), round(wanted, 6), "J1", "JST VH, upright")
    ]


@pytest.mark.parametrize(
    ("at", "wanted"),
    [
        pytest.param((27, 20), 1, id="overlapping, further apart along x"),
        pytest.param((20, 22), 3, id="overlapping, further apart along y"),
        pytest.param((28, 23), 3, id="corner on corner"),
    ],
)
def test_parts_that_touch_or_overlap_lack_all_of_one_room(at: tuple[float, float], wanted: float) -> None:
    pair = _told(_sized("J1", (20, 20), (10, 4), _VH), _sized("R1", at, (6, 2), "Own:X"))
    assert pair == [("J1", "R1", wanted, wanted, "J1", "JST VH, upright")]


def test_of_two_plugs_side_by_side_the_larger_of_the_facing_rooms_holds() -> None:
    latched, other = _sized("J2", (20, 20), (20, 9), _LATCHED), _sized("J1", (20, 28), (10, 5), "Own:X")
    assert _told(latched, other) == [("J1", "J2", 1.0, 2.0, "J1", "connector of unknown type")]
    beside = _sized("J1", (37, 20), (5, 5), "Own:X")
    assert _told(latched, beside) == [("J1", "J2", 7.5, 12.0, "J2", "IDC, latches drawn shut")]


def test_a_low_neighbour_may_stand_nearer() -> None:
    plug = _sized("J1", (20, 20), (20, 9), _MSTB)
    assert _told(plug, _sized("R1", (20, 27), (6, 2), _CHIP)) == []
    assert _told(plug, _sized("R1", (20, 27), (6, 2), "Own:X"))[0][2:4] == (5.5, 7.0)


def test_with_one_room_for_all_the_low_ones_keep_it_too() -> None:
    plug, chip = _sized("J1", (20, 20), (20, 9), _MSTB), _sized("R1", (20, 27), (6, 2), _CHIP)
    assert _told(plug, chip, room=3)[0][2:4] == (1.5, 3)


# --- neighbours that are no rectangle ---

_Corners = list[tuple[float, float]]
_WIDE = (10.0, 4.0)  # the plug's courtyard in the tests below


def _ring(radius: float, count: int, turn: float = 0.0) -> _Corners:
    steps = [turn + 2 * math.pi * n / count for n in range(count)]
    return [(radius * math.cos(step), radius * math.sin(step)) for step in steps]


def _drawn(ref: str, at: tuple[float, float], corners: _Corners, fp_id: str = "Own:X") -> str:
    points = " ".join(f"(xy {x:.6f} {y:.6f})" for x, y in corners)
    square = '(fp_rect (start -1.0 -1.0) (end 1.0 1.0) (layer "F.CrtYd"))'
    item = _sized(ref, at, (2, 2), fp_id)
    assert square in item
    return item.replace(square, f'(fp_poly (pts {points}) (layer "F.CrtYd"))')


def _figure(room: AxisRoom, size: tuple[float, float], corners: _Corners) -> float:
    """What a plug of ``size`` round (0, 0) lacks beside an outline: told point by point along its edge.

    The point that takes up most of the room decides, a point as far away as the room there reaches taking up all.
    """
    most = (1.0, 0.0)
    for (ax, ay), (bx, by) in pairwise([*corners, corners[0]]):
        steps = math.ceil(math.hypot(bx - ax, by - ay) / 0.002)
        for n in range(steps):
            x, y = ax + (bx - ax) * n / steps, ay + (by - ay) * n / steps
            beside, above = max(0.0, abs(x) - size[0] / 2), max(0.0, abs(y) - size[1] / 2)
            used = math.hypot(beside / room.x, above / room.y)
            if used < 0.02:
                return math.inf  # they overlap or all but touch: no direction to tell the room by
            if used < most[0]:
                most = (used, math.hypot(beside, above) * (1 / used - 1))
    return most[1]


def _outline_of(random: Random) -> _Corners:
    """A round part, one with bevelled corners, one askew, and one with a slanted bay."""
    w, h, cut = random.uniform(2, 8), random.uniform(2, 8), random.uniform(0.2, 0.9)
    slanted = random.choice(
        [
            _ring(w, 24),
            [(-w, -h), (w - cut, -h), (w, cut - h), (w, h - cut), (w - cut, h), (cut - w, h), (-w, h - cut)],
            _ring(w, 4, random.uniform(0.1, 1.4)),
            [(-w, -h), (w, -h), (w, h), (w / 2, h), (0.0, -h / 2), (-w / 2, h), (-w, h)],
        ]
    )
    return [(round(x, 4), round(y, 4)) for x, y in slanted]


@pytest.mark.parametrize("fp_id", [_VH, _LATCHED, _MSTB, "Own:X"])
def test_a_neighbour_with_a_slanted_side_is_measured_by_its_outline(fp_id: str) -> None:
    random = Random(fp_id)  # noqa: S311 - the same outlines on every run, nothing secret
    room = _room(fp_id, _WIDE).beside_tall
    told = 0
    for _ in range(120):
        corners, x, y = _outline_of(random), random.uniform(5, 14), random.uniform(2, 20)
        true = _figure(room, _WIDE, [(x + a, y + b) for a, b in corners])
        if true == math.inf or 0 < true < 0.02:
            continue  # the second is what rounding decides
        found = _told(_sized("J1", (40, 40), _WIDE, fp_id), _drawn("X1", (40 + x, 40 + y), corners))
        assert [one[2] for one in found] == ([pytest.approx(true, abs=0.05)] if true else []), (x, y, corners)
        told += bool(true)
    assert told >= 10


def test_a_plug_with_slanted_sides_is_measured_by_them_too() -> None:
    """A corner lies 1.46 mm off the slanted side, nearly straight above it: 49.3 % of the 2.96 mm wanted that way."""
    plug = _drawn("J1", (20, 20), [(-6, 0), (0, -3), (6, 0), (0, 3)], _VH)
    above = _sized("Q1", (27, 23), (4, 2), "Own:TO")
    ((_, _, missing),) = _pairs(plug_shortfalls(read_board(board(plug, above)), (), None).movable)
    assert missing == pytest.approx(1.502, abs=0.001)


def test_of_a_neighbour_in_the_shape_of_an_l_the_nearest_leg_counts() -> None:
    """One leg ends 1.5 mm above the plug, the rest of the part 4.5 mm: 5.5 of the 7 mm are missing."""
    leg_and_rest = [(-6.0, -4.0), (-2.0, -4.0), (-2.0, -1.0), (6.0, -1.0), (6.0, 3.0), (-6.0, 3.0)]
    plug = _sized("J1", (20, 20), (20, 9), _MSTB)
    assert _told(plug, _drawn("Q1", (20, 30), leg_and_rest))[0][2:4] == pytest.approx((5.5, 7.0))


def test_of_two_ways_that_take_up_the_same_share_the_longer_one_is_told() -> None:
    beside_and_above = Polygon(tuple(Point(*at) for at in ((2, -5), (6, -5), (6, 6), (-5, 6), (-5, 3), (2, 3))))
    way = nearest_vector(Box(0, 0, 1, 1).polygon(), beside_and_above, along=(1, 2))
    assert way is not None
    assert math.hypot(way.x, way.y) == pytest.approx(2)


def test_no_room_is_missing_where_only_the_box_round_a_capacitor_is_near() -> None:
    """The box is 0.4 mm beside and 0.9 mm above the plug, the capacitor itself 4.2 mm from its corner."""
    plug = _sized("J1", (20, 20), _WIDE, _VH)
    assert _told(plug, _drawn("C1", (33.4, 30.9), _ring(8, 48))) == []
    assert _told(plug, _sized("C1", (33.4, 30.9), (16, 16), "Own:X"))[0][2] > 0.9


def test_a_mounting_hole_is_round_to_a_plug_with_unlike_rooms() -> None:
    hole = _sized("H1", (28, 25), (6, 6), "MountingHole:MountingHole_3.2mm_M3")
    lack = _told(_sized("J1", (20, 20), _WIDE, _VH), hole)[0][2]
    true = _figure(AxisRoom(1, 3), _WIDE, [(8 + x, 5 + y) for x, y in _ring(3, 720)])
    assert lack == pytest.approx(true, abs=0.05)


def test_a_hole_beside_the_long_reach_of_a_latch_is_not_passed_over() -> None:
    """From the middle of the hole the way to the corner has room enough; past its rim, along the reach, it has not."""
    latched = _sized("J1", (20, 20), (4, 10), _LATCHED)  # upright: 1 mm beside it, 12 mm at its ends
    hole = _sized("H1", (25.5, 30), (6, 6), "MountingHole:MountingHole_3.2mm_M3")
    true = _figure(AxisRoom(1, 12), (4, 10), [(5.5 + x, 10 + y) for x, y in _ring(3, 720)])
    assert true > 2
    assert _told(latched, hole)[0][2] == pytest.approx(true, abs=0.05)
