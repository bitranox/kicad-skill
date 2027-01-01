"""The lattice of ground vias: where the places lie, what they keep clear of and which ground they take."""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import replace
from itertools import combinations, pairwise
from typing import TYPE_CHECKING

import pytest

from kicad_skill.domain.pcb.geometry import TrackView, ViaView, read_board
from kicad_skill.domain.pcb.ground_lattice import (
    Circle,
    LatticePlace,
    LatticeRules,
    PlaceReason,
    ViaSize,
    lattice_points,
    lattice_rules,
)
from kicad_skill.domain.pcb.keep_clear import TrackGaps
from kicad_skill.domain.pcb.net_gaps import NetGap, NetGaps
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, flatten_circle, point_segment_distance, rounded_box

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

XY = tuple[float, float]
RULES = LatticeRules()
BOTH = '"F.Cu" "B.Cu"'
EDGE, GRID, SIGNAL = PlaceReason.EDGE, PlaceReason.GRID, PlaceReason.SIGNAL
#: On the 50 x 40 board: the edge row lies 0.9 mm in, 19 steps wide and 15 steps high.
COLUMNS = [round(0.9 + i * 48.2 / 19, 4) for i in range(20)]
ROWS = [round(0.9 + j * 38.2 / 15, 4) for j in range(16)]


def rect(x0: float, y0: float, x1: float, y1: float) -> list[XY]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def corners(polygon: Polygon) -> list[XY]:
    return [(p.x, p.y) for p in polygon.points]


BOARD = rect(0, 0, 50, 40)
L_SHAPE = [(0.0, 0.0), (50.0, 0.0), (50.0, 18.0), (22.0, 18.0), (22.0, 40.0), (0.0, 40.0)]


def pts(points: Sequence[XY]) -> str:
    return "(pts " + " ".join(f"(xy {x:.6f} {y:.6f})" for x, y in points) + ")"


def zone(net: str, *outlines: Sequence[XY], layers: str = BOTH, priority: int = 0, keepout: str = "") -> str:
    """A pour of ``net``: the first outline, the later ones cut out of it as KiCad writes holes."""
    polygons = " ".join(f"(polygon {pts(outline)})" for outline in outlines)
    ranked = f" (priority {priority})" if priority else ""
    ruled = f" (keepout {keepout})" if keepout else ""
    return f'(zone (net "{net}") (layers {layers}){ranked}{ruled} (fill yes) {polygons})'


def drawn(*items: str, outline: Sequence[XY] = BOARD, pour: bool = True) -> str:
    """A board of ``outline``, GND poured over all of it on both sides unless told otherwise."""
    edge = f'(gr_poly {pts(outline)} (stroke (width 0.05) (type solid)) (fill no) (layer "Edge.Cuts"))'
    ground = (zone("GND", outline),) if pour else ()
    return "(kicad_pcb (version 20260206)\n" + "\n".join((edge, *ground, *items)) + "\n)\n"


def pad(x: float, y: float, w: float, h: float, *, net: str = "SIG", angle: float = 0, more: str = "smd rect") -> str:
    layers, _, hole = '"F.Cu"', "", ""
    if more != "smd rect":
        layers, hole = '"*.Cu" "*.Mask"', f"(drill {min(w, h) if more.startswith('np') else min(w, h) / 2})"
    named = f'(net "{net}")' if net else ""
    return (
        f'(footprint "Lib:P" (layer "F.Cu") (at {x} {y}) (property "Reference" "P{x}_{y}" (at 0 0) (layer "F.Fab"))'
        f' (pad "1" {more} (at 0 0 {angle}) (size {w} {h}) {hole} (layers {layers}) {named}))'
    )


def segment(net: str, a: XY, b: XY, *, layer: str = '(layer "F.Cu")', width: float = 0.4) -> str:
    return f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}) {layer} (net "{net}"))'


def via(x: float, y: float, net: str, *, size: float = 0.6, drill: float = 0.3) -> str:
    return f'(via (at {x} {y}) (size {size}) (drill {drill}) (layers "F.Cu" "B.Cu") (net "{net}"))'


def places(
    text: str, *grounds: str, rules: LatticeRules = RULES, avoid: Iterable[Circle] = ()
) -> tuple[LatticePlace, ...]:
    return lattice_points(read_board(text), grounds or ("GND",), rules, tuple(avoid))


def spots(found: Iterable[LatticePlace], *reasons: PlaceReason) -> set[XY]:
    return {(p.at.x, p.at.y) for p in found if not reasons or p.reason in reasons}


def nearest(found: Iterable[LatticePlace], x: float, y: float) -> float:
    return min(math.dist((p.at.x, p.at.y), (x, y)) for p in found)


def edge_distance(point: Point, outline: Sequence[XY]) -> float:
    polygon = Polygon(tuple(Point(*xy) for xy in outline))
    assert polygon.contains(point), f"{point} lies off the board"
    return min(point_segment_distance(point, a, b) for a, b in polygon.edges())


def assert_spaced(found: Sequence[LatticePlace], rules: LatticeRules = RULES) -> None:
    """No two vias nearer than the least distance, nor their holes nearer than the rule."""
    assert len(found) > 1
    nearest_two = min(math.dist((a.at.x, a.at.y), (b.at.x, b.at.y)) for a, b in combinations(found, 2))
    assert nearest_two >= max(rules.apart, rules.via.drill + rules.hole_to_hole) - 1e-6


# --- the edge row


def test_the_edge_row_runs_round_a_rectangle_in_even_steps_with_a_via_in_each_corner() -> None:
    found = places(drawn())
    wanted = {(x, y) for x in COLUMNS for y in (0.9, 39.1)} | {(x, y) for x in (0.9, 49.1) for y in ROWS}
    assert spots(found, EDGE) == wanted
    assert Counter(p.reason for p in found)[EDGE] == len(wanted)
    assert_spaced(found)


def test_the_edge_row_of_a_round_board_is_one_even_ring_without_corners() -> None:
    outline = corners(flatten_circle(Point(25, 25), 20))
    found = places(drawn(outline=outline))
    ring = [p.at for p in found if p.reason is EDGE]
    assert len(ring) == round(2 * math.pi * 19.1 / 2.5)
    assert all(0.9 - 1e-3 <= edge_distance(p, outline) <= 0.95 for p in ring)
    turned = sorted(math.atan2(p.y - 25, p.x - 25) for p in ring)
    steps = [b - a for a, b in pairwise([*turned, turned[0] + 2 * math.pi])]
    assert max(steps) - min(steps) < 0.02
    assert_spaced(found)


@pytest.mark.parametrize("radius", [1.0, 3.0, 6.0])
def test_a_rounded_corner_is_walked_by_its_length_and_gets_no_corner_via(radius: float) -> None:
    outline = corners(rounded_box(Box(0, 0, 50, 40), radius))
    found = places(drawn(outline=outline))
    ring = sorted((p.at for p in found if p.reason is EDGE), key=lambda p: math.atan2(p.y - 20, p.x - 25))
    gaps = [math.dist((a.x, a.y), (b.x, b.y)) for a, b in pairwise([*ring, ring[0]])]
    assert min(gaps) > 0.65 * 2.5
    assert max(gaps) < 1.35 * 2.5
    assert all(edge_distance(p, outline) >= 0.9 - 1e-3 for p in ring)
    assert_spaced(found)


def test_a_corner_rounded_less_than_the_edge_distance_is_a_sharp_corner_of_the_row() -> None:
    rounded = drawn(outline=corners(rounded_box(Box(0, 0, 50, 40), 0.5)))
    assert spots(places(rounded), EDGE) == spots(places(drawn()), EDGE) != set()


def test_the_edge_row_follows_an_l_shape_with_a_via_in_each_of_its_six_corners() -> None:
    found = places(drawn(outline=L_SHAPE))
    in_corners = {(0.9, 0.9), (49.1, 0.9), (49.1, 17.1), (21.1, 17.1), (21.1, 39.1), (0.9, 39.1)}
    assert in_corners <= spots(found, EDGE)
    away = {xy: edge_distance(Point(*xy), L_SHAPE) for xy in spots(found, EDGE)}
    assert away.pop((21.1, 17.1)) == pytest.approx(0.9 * math.sqrt(2))  # round the inner corner
    assert min(away.values()) == pytest.approx(0.9)
    assert max(away.values()) < 0.9 * math.sqrt(2)
    assert_spaced(found)


@pytest.mark.parametrize("turned", [False, True])
def test_the_edge_row_does_not_depend_on_which_way_the_outline_is_drawn(*, turned: bool) -> None:
    split = [(0.0, 0.0), (20.0, 0.0), (20.0, 0.0), *BOARD[1:]]  # a corner in the middle of a side, drawn twice
    outline = split[::-1] if turned else split
    assert spots(places(drawn(outline=outline)), EDGE) == spots(places(drawn()), EDGE) != set()


def test_a_tab_too_narrow_for_the_row_is_passed_by() -> None:
    tab = [(0.0, 0.0), (50.0, 0.0), (50.0, 20.0), (55.0, 20.0), (55.0, 21.0), (50.0, 21.0), (50.0, 40.0), (0.0, 40.0)]
    assert spots(places(drawn(outline=tab)), EDGE) == spots(places(drawn()), EDGE) != set()


# --- the inner lattice


def test_the_lattice_of_a_rectangle_is_staggered_and_lines_up_with_the_edge_row() -> None:
    found = places(drawn())
    half_x = [round((a + b) / 2, 4) for a, b in pairwise(COLUMNS)]
    half_y = [round((a + b) / 2, 4) for a, b in pairwise(ROWS)]
    full = {(x, y) for x in COLUMNS[1:-1] for y in ROWS[1:-1]}
    half = {(x, y) for x in half_x for y in half_y}
    got = spots(found, GRID)
    assert len(got) == len(full) + len(half)
    assert all(min(math.dist(a, b) for b in full | half) < 2e-4 for a in got)
    assert {p.net for p in found} == {"GND"}


def test_with_rounded_corners_the_columns_and_rows_still_meet_the_edge_row_on_all_four_sides() -> None:
    found = places(drawn(outline=corners(rounded_box(Box(0, 0, 50, 40), 3))))
    ring, grid = spots(found, EDGE), spots(found, GRID)
    top, bottom = ({x for x, y in ring if y == side} for side in (0.9, 39.1))
    left, right = ({y for x, y in ring if x == side} for side in (0.9, 49.1))
    straight_x, straight_y = {x for x in COLUMNS if 3 <= x <= 47}, {y for y in ROWS if 3 <= y <= 37}
    assert straight_x <= top
    assert straight_x <= bottom
    assert straight_y <= left
    assert straight_y <= right
    assert {(x, y) for x in COLUMNS[1:-1] for y in ROWS[1:-1]} <= grid


def test_on_another_outline_the_lattice_starts_at_the_box_and_stays_inside_the_edge_row() -> None:
    found = places(drawn(outline=L_SHAPE))
    grid = spots(found, GRID)
    inside = {(x, y) for x in COLUMNS[1:-1] for y in ROWS[1:-1] if y < 15.5 or x < 19.5}
    assert inside <= grid
    assert all(y < 17.1 or x < 21.1 for x, y in grid)


def test_a_board_smaller_than_one_step_gets_its_corners_alone() -> None:
    found = places(drawn(outline=rect(0, 0, 3, 3)))
    assert spots(found) == {(0.9, 0.9), (2.1, 0.9), (0.9, 2.1), (2.1, 2.1)}


def test_a_board_with_room_for_one_via_gets_one_and_a_narrower_one_none() -> None:
    assert len(places(drawn(outline=rect(0, 0, 2, 2)))) == 1
    assert places(drawn(outline=rect(0, 0, 1.7, 30))) == ()


def test_a_board_without_a_closed_outline_gets_no_places() -> None:
    open_board = '(kicad_pcb (gr_line (start 0 0) (end 50 0) (layer "Edge.Cuts"))' + zone("GND", BOARD) + ")"
    assert places(open_board) == ()
    assert places(drawn()) != ()


def test_the_ends_of_a_board_with_a_long_waist_too_narrow_for_a_via_keep_theirs() -> None:
    waist = [(5.0, 4.5), (45.0, 4.5), (45.0, 2.0), (50.0, 2.0), (50.0, 8.0), (45.0, 8.0), (45.0, 5.5), (5.0, 5.5)]
    outline = [(0.0, 2.0), (5.0, 2.0), *waist, (5.0, 8.0), (0.0, 8.0)]
    found = places(drawn(outline=outline))
    assert {(0.9, 2.9), (0.9, 7.1), (49.1, 2.9), (49.1, 7.1)} <= spots(found, EDGE)
    assert all(edge_distance(p.at, outline) >= 0.85 - 1e-6 for p in found)


def test_no_lattice_place_lies_between_the_edge_row_and_the_edge() -> None:
    # the edge itself would allow 0.4 mm, and the row's own vias leave room between them
    lenient = replace(RULES, apart=0.8, gaps=TrackGaps(copper=0.1, hole=0.1, edge=0.05))
    low = ROWS[6] + 0.6  # the inner side of the L 0.6 mm below a row of the lattice
    shape = [(0.0, 0.0), (50.0, 0.0), (50.0, low), (23.2, low), (23.2, 40.0), (0.0, 40.0)]
    grid = [p for p in places(drawn(outline=shape), rules=lenient) if p.reason is GRID]
    assert grid
    assert min(edge_distance(p.at, shape) for p in grid) >= 0.9 - 1e-6


# --- a taken place


NODE = (COLUMNS[8], ROWS[6])


def _shift(found: Iterable[LatticePlace], node: XY = NODE) -> XY | None:
    """How far the via of ``node`` lies from it, along x and y; ``None`` for a place left out."""
    near = [xy for xy in spots(found) if math.dist(xy, node) < 0.75]
    assert len(near) <= 1
    return (round(near[0][0] - node[0], 4), round(near[0][1] - node[1], 4)) if near else None


def test_a_taken_place_slides_along_one_axis_to_the_nearest_free_spot() -> None:
    x, y = NODE
    beside = pad(x - 0.3, y, 1.0, 3.0)  # its edge 0.2 mm past the node: 0.5 mm of room is needed, the way is 0.7
    assert _shift(places(drawn(beside))) == (0.7, 0.0)
    above = pad(x, y - 1.1, 3.0, 2.0)  # its edge 0.1 mm short of the node: 0.4 mm is enough
    assert _shift(places(drawn(above))) == (0.0, 0.4)


def test_a_place_with_nothing_free_within_the_longest_slide_is_left_out() -> None:
    x, y = NODE
    found = places(drawn(pad(x, y, 0.42, 0.42)))
    assert _shift(found) in {(0.8, 0.0), None}
    assert _shift(found) is None
    assert _shift(places(drawn(pad(x, y, 0.38, 0.38)))) == (0.7, 0.0)
    assert spots(places(drawn())) - spots(found) == {NODE}


def test_a_slide_never_takes_the_place_of_a_neighbour() -> None:
    long = LatticeRules(slide=3.0)
    x, y = NODE
    found = places(drawn(pad(x, y, 1.4, 1.4)), rules=long)
    assert spots(places(drawn())) - spots(found) == {NODE}


def test_a_taken_place_of_the_edge_row_slides_along_the_edge_first() -> None:
    upright, level = (0.9, ROWS[6]), (COLUMNS[8], 0.9)
    found = places(drawn(pad(*upright, 0.3, 0.3), pad(*level, 0.3, 0.3)))
    assert _shift(found, upright) == (0.0, 0.7)
    assert _shift(found, level) == (0.7, 0.0)


def test_a_place_of_the_edge_row_does_not_slide_nearer_to_the_edge_than_the_rule() -> None:
    along = drawn(segment("SIG", (3, 1.3), (47, 1.3)))  # free for a via again 0.6 mm from the edge, where 0.85 is asked
    found = places(along)
    assert found
    assert not [xy for xy in spots(found) if 4 < xy[0] < 46 and xy[1] < 1.3]


def test_a_ground_via_standing_near_a_place_serves_it() -> None:
    x, y = NODE
    found = places(drawn(via(x + 0.5, y + 0.3, "GND")))
    assert spots(places(drawn())) - spots(found) == {NODE}
    assert spots(found) < spots(places(drawn()))


# --- signal vias


WIDE = LatticeRules(step=9.0)


def test_a_signal_via_without_a_ground_via_near_gets_one_beside_it() -> None:
    x, y = 13.0, 8.0
    (found,) = (p for p in places(drawn(via(x, y, "SIG")), rules=WIDE) if p.reason is SIGNAL)
    away = math.dist((found.at.x, found.at.y), (x, y))
    assert 0.6 + 0.2 - 1e-6 <= away <= WIDE.served
    assert found.net == "GND"


def test_a_signal_via_with_a_ground_via_near_gets_none() -> None:
    near = drawn(via(13, 8, "SIG"), via(14.6, 8, "GND"))
    far = drawn(via(13, 8, "SIG"), via(14.8, 8, "GND"))
    assert spots(places(near, rules=WIDE), SIGNAL) == set()
    assert len(spots(places(far, rules=WIDE), SIGNAL)) == 1


def test_a_signal_via_with_no_room_beside_it_gets_none() -> None:
    walls = (pad(13 + dx, 8 + dy, 1.6, 1.6) for dx, dy in ((1.3, 0), (-1.3, 0), (0, 1.3), (0, -1.3)))
    assert spots(places(drawn(via(13, 8, "SIG"), *walls), rules=WIDE), SIGNAL) == set()
    one_open = (pad(13 + dx, 8 + dy, 1.2, 2.6) for dx, dy in ((1.3, 0), (-1.3, 0)))
    assert len(spots(places(drawn(via(13, 8, "SIG"), *one_open), rules=WIDE), SIGNAL)) == 1


def test_a_via_of_another_ground_is_no_signal_via() -> None:
    text = drawn(via(13, 8, "GNDA"), via(22.5, 8, "SIG"))
    found = places(text, rules=WIDE)
    assert nearest(found, 13, 8) > 1.7
    assert nearest(found, 22.5, 8) < 1.7


# --- what a place keeps clear of


def _track_room(found: Iterable[LatticePlace], a: XY, b: XY) -> float:
    return min(point_segment_distance(p.at, Point(*a), Point(*b)) for p in found)


@pytest.mark.parametrize(
    "layer", ['(layer "F.Cu")', '(layer "B.Cu")', '(layer "In1.Cu")', '(layers "F.Cu" "F.Mask")'], ids=str
)
def test_a_track_straight_through_a_row_moves_the_row_aside_on_whatever_layer(layer: str) -> None:
    a, b = (3.0, ROWS[6]), (47.0, ROWS[6])
    found = places(drawn(segment("SIG", a, b, layer=layer)))
    assert _track_room(found, a, b) >= 0.2 + 0.3 + 0.2 - 1e-6  # half the track, the via's radius, the clearance
    moved = [_shift(found, (x, ROWS[6])) for x in COLUMNS[2:-2]]
    assert moved == [(0.0, 0.7)] * len(moved)


def test_a_track_of_the_ground_does_not_block() -> None:
    a, b = (3.0, ROWS[6]), (47.0, ROWS[6])
    assert spots(places(drawn(segment("GND", a, b)))) == spots(places(drawn())) != set()


def test_a_track_of_the_other_ground_blocks() -> None:
    a, b = (3.0, ROWS[6]), (47.0, ROWS[6])
    found = places(drawn(segment("GNDA", a, b)), "GND", "GNDA")
    assert _track_room(found, a, b) >= 0.7 - 1e-6


def _by_net(**wide: float) -> LatticeRules:
    """The usual rules on a board where the nets of ``wide`` ask for that clearance and every other for 0.2 mm."""
    nets = {net: NetGap(clearance, f"the net class of {net}") for net, clearance in wide.items()}
    return replace(RULES, gaps=NetGaps(nets, NetGap(0.2, "the net class Default"), hole=0.25, edge=0.5))


LONG = ((10.0, 20.0), (40.0, 20.0))


@pytest.mark.parametrize("kind", ["track", "pad", "via"])
def test_a_place_keeps_what_the_net_beside_it_asks_for_and_no_net_elsewhere(kind: str) -> None:
    row = [(x + 0.3, 20.0) for x in range(10, 41)]

    def beside(net: str) -> list[str]:
        items = {
            "track": [segment(net, *LONG)],
            "pad": [pad(25, 20, 30.0, 0.4, net=net)],
            "via": [via(x, y, net) for x, y in row],
        }
        return items[kind]

    def room(found: Iterable[LatticePlace]) -> float:
        if kind == "track":
            return _track_room(found, *LONG) - 0.2
        if kind == "pad":
            return _pad_room(found, rect(10, 19.8, 40, 20.2)) + 0.3
        return min(nearest(found, x, y) for x, y in row) - 0.3

    rules = _by_net(HV=0.6)
    usual, wide = (
        places(drawn(*beside("SIG"))),
        places(drawn(*beside("SIG")), rules=replace(RULES, gaps=TrackGaps(0.6))),
    )
    assert usual != wide
    assert places(drawn(*beside("SIG")), rules=rules) == usual
    beside_wide = places(drawn(*beside("HV")), rules=rules)
    assert room(usual) < 0.3 + 0.6 - 0.01
    assert room(beside_wide) >= 0.3 + 0.6 - 1e-6


def test_each_of_two_grounds_keeps_its_own_clearance_to_a_signal() -> None:
    halves = [zone("GND", rect(0, 0, 25, 40)), zone("GNDA", rect(25, 0, 50, 40))]
    tracks = [segment("SIG", (2, 20), (23, 20)), segment("SIG", (27, 20), (48, 20))]
    found = places(drawn(*halves, *tracks, pour=False), "GND", "GNDA", rules=_by_net(GNDA=0.6))
    rooms = {net: _track_room([p for p in found if p.net == net], (2, 20), (48, 20)) for net in ("GND", "GNDA")}
    assert rooms["GNDA"] >= 0.2 + 0.3 + 0.6 - 1e-6
    assert 0.2 + 0.3 + 0.2 - 1e-6 <= rooms["GND"] < 0.2 + 0.3 + 0.6


def test_a_place_keeps_the_clearance_of_a_wide_pour_from_its_edge() -> None:
    pour = zone("HV", rect(20, 10, 30, 30), priority=1)
    found = places(drawn(pour), rules=_by_net(HV=0.6))
    around = Polygon(tuple(Point(x, y) for x, y in rect(20, 10, 30, 30)))
    assert min(min(point_segment_distance(p.at, a, b) for a, b in around.edges()) for p in found) >= 0.3 + 0.6 - 1e-6


def _pad_room(found: Iterable[LatticePlace], outline: Sequence[XY]) -> float:
    polygon = Polygon(tuple(Point(*xy) for xy in outline))
    away = (
        0.0 if polygon.contains(p.at) else min(point_segment_distance(p.at, a, b) for a, b in polygon.edges())
        for p in found
    )
    return min(away) - 0.3


def _turned(x: float, y: float, w: float, h: float, degrees: float) -> list[XY]:
    k = math.radians(degrees)
    return [
        (x + dx * math.cos(k) + dy * math.sin(k), y - dx * math.sin(k) + dy * math.cos(k))
        for dx, dy in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))
    ]


def test_a_turned_pad_is_kept_clear_of_as_it_lies() -> None:
    found = places(drawn(pad(25, 20, 1.0, 12.0, angle=30)))
    assert 0.2 - 1e-6 <= _pad_room(found, _turned(25, 20, 1.0, 12.0, 30)) < 0.4
    assert nearest(found, 25 - 2.5, 20 - 4.5) < 1.6  # inside the pad's box, off its copper


@pytest.mark.parametrize("net", ["GND", "SIG", ""])
def test_a_pad_of_any_net_is_stood_clear_of(net: str) -> None:
    room = 0.15 if net == "GND" else 0.2
    found = places(drawn(pad(25, 20, 9.0, 7.0, net=net)))
    assert room - 1e-6 <= _pad_room(found, _turned(25, 20, 9.0, 7.0, 0)) < room + 0.1


def test_the_room_to_a_pad_of_its_own_net_is_the_rules_own() -> None:
    found = places(drawn(pad(25, 20, 9.0, 7.0, net="GND")), rules=replace(RULES, pad_room=0.5))
    assert 0.5 - 1e-6 <= _pad_room(found, _turned(25, 20, 9.0, 7.0, 0)) < 0.6


@pytest.mark.parametrize(("net", "kind"), [("GND", "thru_hole circle"), ("", "np_thru_hole circle")])
def test_holes_keep_the_boards_hole_to_hole_rule(net: str, kind: str) -> None:
    hole = pad(25, 20, 2.0, 2.0, net=net, more=kind)
    radius = 1.0 if kind.startswith("np") else 0.5
    strict = replace(RULES, hole_to_hole=1.5)
    assert nearest(places(drawn(hole)), 25, 20) < radius + 0.15 + 1.5
    assert nearest(places(drawn(hole), rules=strict), 25, 20) >= radius + 0.15 + 1.5 - 1e-6


def test_two_new_vias_keep_the_hole_rule_when_it_asks_for_more_than_the_least_distance() -> None:
    strict = replace(RULES, hole_to_hole=2.2)
    assert_spaced(places(drawn(), rules=strict), strict)


def test_a_hole_keeps_its_clearance_to_foreign_copper_when_that_asks_for_more() -> None:
    strict = replace(RULES, gaps=TrackGaps(copper=0.2, hole=0.9, edge=0.5))
    found = places(drawn(pad(25, 20, 9.0, 7.0)), rules=strict)
    assert _pad_room(found, _turned(25, 20, 9.0, 7.0, 0)) + 0.3 >= 0.15 + 0.9 - 1e-6


@pytest.mark.parametrize("layers", [BOTH, '"F.Cu"', '"In2.Cu"', '"*.Cu"'])
def test_a_via_keep_out_on_any_copper_layer_is_kept_out_of(layers: str) -> None:
    area = rect(20, 15, 30, 25)
    rule = "(tracks allowed) (vias not_allowed) (copperpour allowed)"
    assert _pad_room(places(drawn(zone("", area, layers=layers, keepout=rule))), area) >= -1e-6
    assert nearest(places(drawn(zone("", area, keepout="(tracks not_allowed) (vias allowed)"))), 25, 20) < 1.3


def test_a_keep_out_of_a_footprint_and_one_that_forbids_the_pour_count_too() -> None:
    area = rect(20, 15, 30, 25)
    for rule in ("(vias not_allowed)", "(copperpour not_allowed)"):
        kept = zone("", area, keepout=rule)
        part = f'(footprint "Lib:K" (layer "F.Cu") (at 1 1) (property "Reference" "RV1") {kept})'
        assert _pad_room(places(drawn(part)), area) >= -1e-6


def test_a_cut_out_is_kept_clear_of_like_the_edge() -> None:
    hole = rect(19.2, 15, 30, 25)
    cut = f'(gr_poly {pts(hole)} (stroke (width 0.05) (type solid)) (fill no) (layer "Edge.Cuts"))'
    found = places(drawn(cut))
    assert 0.5 - 1e-6 <= _pad_room(found, hole) < 0.75
    assert_spaced(found)


def test_a_larger_edge_rule_moves_the_whole_row_in() -> None:
    strict = replace(RULES, gaps=TrackGaps(copper=0.2, hole=0.25, edge=1.5))
    row = [p.at for p in places(drawn(), rules=strict) if p.reason is EDGE]
    assert row
    assert all(1.8 <= edge_distance(p, BOARD) < 1.9 for p in row)


def test_an_edge_rule_at_the_rows_own_distance_keeps_a_ring_of_odd_places() -> None:
    """Every place is rounded, so a row laid exactly at the limit would lose about half its vias."""
    strict = replace(RULES, gaps=TrackGaps(copper=0.2, hole=0.25, edge=1.5))
    outline = corners(flatten_circle(Point(25, 25), 20))
    row = [p for p in places(drawn(outline=outline), rules=strict) if p.reason is EDGE]
    assert len(row) == round(2 * math.pi * 18.15 / 2.5)


def test_a_line_of_the_edge_that_closes_nothing_is_kept_clear_of() -> None:
    a, b = (10.0, 21.0), (40.0, 21.0)
    line = f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "Edge.Cuts"))'
    found = places(drawn(line))
    assert 0.8 - 1e-6 <= _track_room(found, a, b) < 1.0


def test_the_pour_of_another_net_on_an_inner_layer_takes_nothing() -> None:
    plane = zone("VCC", BOARD, layers='"In1.Cu"')
    assert spots(places(drawn(plane))) == spots(places(drawn())) != set()


def test_no_place_enters_a_circle_to_avoid() -> None:
    screw = Circle(Point(5, 5), 3.4)
    found = places(drawn(), avoid=[screw])
    assert 3.7 - 1e-6 <= nearest(found, 5, 5) < 4.2
    assert len(found) < len(places(drawn()))


# --- which ground


RING = [(20.0, 12.0), (32.0, 12.0), (32.0, 28.0), (20.0, 28.0)]
HOLE = [(19.5, 11.5), (32.5, 11.5), (32.5, 28.5), (19.5, 28.5)]


def _signed(at: Point, outline: Sequence[XY]) -> float:
    """How far a point lies inside an outline, negative outside."""
    polygon = Polygon(tuple(Point(*xy) for xy in outline))
    away = min(point_segment_distance(at, a, b) for a, b in polygon.edges())
    return away if polygon.contains(at) else -away


def test_each_of_two_grounds_gets_the_places_over_its_own_copper() -> None:
    text = drawn(zone("GND", BOARD, HOLE), zone("GNDA", RING), pour=False)
    found = places(text, "GND", "GNDA")
    assert {p.net for p in found} == {"GND", "GNDA"}
    assert all(_signed(p.at, RING) >= 0.5 - 1e-6 for p in found if p.net == "GNDA")
    assert all(_signed(p.at, HOLE) <= -0.5 + 1e-6 for p in found if p.net == "GND")
    assert_spaced(found)


def test_a_ground_not_asked_for_gets_no_places() -> None:
    text = drawn(zone("GND", BOARD, HOLE), zone("GNDA", RING), pour=False)
    found = places(text, "GNDA")
    assert {p.net for p in found} == {"GNDA"}


def test_a_hole_inside_a_hole_and_a_hole_named_twice_stay_empty() -> None:
    inner = rect(23, 16, 29, 24)
    found = places(drawn(zone("GND", BOARD, HOLE, HOLE, inner), pour=False))
    assert found
    assert all(_signed(p.at, HOLE) < 0 for p in found)


def test_a_pour_of_higher_priority_nested_in_the_ground_takes_its_places_away() -> None:
    found = places(drawn(zone("VOUT", RING, layers='"F.Cu"', priority=1)))
    assert found
    assert all(_signed(p.at, RING) <= -0.5 + 1e-6 for p in found)


def teardrop(net: str, outline: Sequence[XY], priority: int = 9) -> str:
    """What KiCad draws round the end of a track, on the front; it outranks every pour."""
    held = zone(net, outline, layers='"F.Cu"', priority=priority)
    return held.replace("(zone ", "(zone (attr (teardrop (type padvia))) ", 1)


def test_a_teardrop_of_the_ground_is_no_pour_a_via_may_stand_in() -> None:
    pours = zone("GND", BOARD, HOLE, layers='"F.Cu"'), zone("GND", BOARD, layers='"B.Cu"')
    found = places(drawn(*pours, teardrop("GND", RING), pour=False))
    assert found
    assert all(_signed(p.at, HOLE) < 0 for p in found)


def test_a_teardrop_of_another_net_takes_the_places_it_covers() -> None:
    found = places(drawn(teardrop("VOUT", RING)))
    assert found
    assert all(_signed(p.at, RING) <= -0.5 + 1e-6 for p in found)


def test_a_pour_of_lower_priority_under_the_ground_takes_nothing() -> None:
    text = drawn(zone("GND", BOARD, priority=2), zone("VOUT", RING, priority=1), pour=False)
    assert spots(places(text)) == spots(places(drawn())) != set()


def test_where_two_nets_share_a_priority_no_place_is_free() -> None:
    found = places(drawn(zone("VOUT", RING)))
    assert found
    assert all(_signed(p.at, RING) <= -0.5 + 1e-6 for p in found)


def test_a_second_zone_of_the_same_ground_takes_nothing() -> None:
    assert spots(places(drawn(zone("GND", RING, priority=2)))) == spots(places(drawn())) != set()


def test_a_pour_on_one_outer_layer_alone_gives_no_places() -> None:
    front, back = zone("GND", BOARD, layers='"F.Cu"'), zone("GND", RING, layers='"B.Cu"')
    assert places(drawn(front, pour=False)) == ()
    found = places(drawn(front, back, pour=False))
    assert found
    assert all(_signed(p.at, RING) >= 0.5 - 1e-6 for p in found)


# --- the same every time, and how much work


def test_the_same_board_gives_the_same_places_in_the_same_order() -> None:
    items = [pad(9 + 6 * k, 8 + 5 * k, 2.2, 1.4, angle=20 * k) for k in range(5)]
    text = drawn(*items, via(11, 30, "SIG"), segment("SIG", (3, 33), (44, 6)))
    assert places(text) == places(text) != ()


class _CountedPoint(Point):
    """A point that counts how often its place is looked at."""

    looked_at = 0

    def __getattribute__(self, name: str) -> object:
        if name == "x":
            _CountedPoint.looked_at += 1
        return super().__getattribute__(name)


def _looks(rows: int) -> int:
    """The looks at 100 tracks and 100 vias a row, the board as long as it has rows."""
    outline = rect(0, 0, 201, 4 * rows + 2)
    board = read_board(drawn(outline=outline))
    tracks: list[TrackView] = []
    vias: list[ViaView] = []
    for k in range(100 * rows):
        x, y = k % 100 * 2.0 + 1.0, k // 100 * 4.0 + 2.0
        a, b = _CountedPoint(x, y), _CountedPoint(x + 1.5, y + 1.5)
        tracks.append(TrackView("SIG", "F.Cu", a, b, 0.25, None, (a, b)))
        vias.append(ViaView(_CountedPoint(x, y + 2.0), 0.6, 0.3, ("F.Cu", "B.Cu"), "SIG"))
    _CountedPoint.looked_at = 0
    found = lattice_points(replace(board, tracks=tuple(tracks), vias=tuple(vias)), ("GND",), RULES)
    assert len(found) > 10 * rows
    return _CountedPoint.looked_at


def test_the_work_for_a_thousand_tracks_and_vias_grows_with_their_number_not_its_square() -> None:
    few, many = _looks(2), _looks(10)  # 200 and 1000 of each
    assert few > 0
    assert many < 7 * few


# --- the rules


def test_the_clearances_come_from_the_boards_own_rules() -> None:
    minimums = {"min_hole_to_hole": 0.5, "min_hole_clearance": 0.3, "min_copper_edge_clearance": 0.35}
    project = {
        "board": {"design_settings": {"rules": minimums}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.25}]},
    }
    rules = lattice_rules(json.dumps(project))
    assert (rules.gaps, rules.hole_to_hole) == (TrackGaps(copper=0.25, hole=0.3, edge=0.35), 0.5)
    assert replace(rules, gaps=TrackGaps(), hole_to_hole=0.25) == LatticeRules()


@pytest.mark.parametrize("project", [None, "", "no json", '{"board": {"design_settings": {"rules": []}}}'])
def test_a_board_without_rules_keeps_the_usual_clearances(project: str | None) -> None:
    assert lattice_rules(project) == LatticeRules()


@pytest.mark.parametrize("name", ["edge", "step", "slide_step", "apart"])
@pytest.mark.parametrize("value", [0.0, -1.0, math.nan, math.inf])
def test_a_rule_that_is_no_length_is_refused(name: str, value: float) -> None:
    with pytest.raises(ValueError, match=name):
        replace(RULES, **{name: value})


def test_a_step_below_the_least_distance_is_refused_because_no_via_could_stand_there() -> None:
    with pytest.raises(ValueError, match="step"):
        LatticeRules(step=0.01)


@pytest.mark.parametrize(("diameter", "drill"), [(0.6, 0.6), (0.3, 0.6), (0.6, 0.0), (math.nan, 0.3)])
def test_a_via_without_copper_round_its_hole_is_refused(diameter: float, drill: float) -> None:
    with pytest.raises(ValueError, match="via"):
        ViaSize(diameter, drill)
