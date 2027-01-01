"""The largest rectangle of a board that no part lies in, on rectangles made by hand and against a search over all."""

from __future__ import annotations

from itertools import combinations, product
from random import Random

import pytest

from kicad_skill.domain.pcb.empty_rectangle import largest_empty
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box

_HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"


def _board(*items: str, edge: tuple[float, float] = (30, 20)) -> str:
    return f'(kicad_pcb (gr_rect (start 0 0) (end {edge[0]} {edge[1]}) (layer "Edge.Cuts")) {" ".join(items)})'


def _filled(number: int, box: Box, *, fp_id: str = "Lib:X", side: str = "F") -> str:
    """A part whose courtyard is ``box``."""
    return (
        f'(footprint "{fp_id}" (layer "{side}.Cu") (at 0 0) (property "Reference" "R{number}" (at 0 0))'
        f' (fp_rect (start {box.x0} {box.y0}) (end {box.x1} {box.y1}) (layer "{side}.CrtYd")))'
    )


def _empty(text: str, plug_room: float = 1.5) -> Box:
    return largest_empty(read_board(text), plug_room=plug_room).box


def test_a_board_without_parts_is_empty_and_a_full_one_is_not() -> None:
    bare = largest_empty(read_board(_board()), plug_room=1.5)
    assert (bare.box, bare.area) == (Box(0, 0, 30, 20), 600)
    assert largest_empty(read_board(_board(_filled(1, Box(-1, -1, 31, 21)))), plug_room=1.5).area == 0


@pytest.mark.parametrize(
    ("part", "empty"),
    [
        (Box(8, 9, 10, 11), Box(10, 0, 30, 20)),  # right of it
        (Box(20, 9, 22, 11), Box(0, 0, 20, 20)),  # left of it
        (Box(0, 4, 30, 6), Box(0, 6, 30, 20)),  # below it
        (Box(0, 14, 30, 16), Box(0, 0, 30, 14)),  # above it
        (Box(28, 18, 33, 23), Box(0, 0, 28, 20)),  # it hangs over the corner
    ],
)
def test_the_rectangle_ends_at_a_courtyard_or_at_the_edge(part: Box, empty: Box) -> None:
    assert _empty(_board(_filled(1, part))) == empty


def test_between_two_parts_the_gap_counts_to_the_hair() -> None:
    parts = (_filled(1, Box(0, 0, 9.995, 20)), _filled(2, Box(20.005, 0, 30, 20)))
    assert largest_empty(read_board(_board(*parts)), plug_room=1.5).area == pytest.approx(10.01 * 20)


def test_parts_that_touch_leave_nothing_between_them() -> None:
    tiles = [_filled(n, Box(5 * n, 0, 5 * n + 5, 20)) for n in range(6)]
    assert largest_empty(read_board(_board(*tiles)), plug_room=1.5).area == 0


def test_a_part_on_the_back_fills_the_board_too() -> None:
    assert _empty(_board(_filled(1, Box(8, 9, 10, 11), side="B"))) == Box(10, 0, 30, 20)


def test_the_corner_a_courtyard_leaves_free_is_empty() -> None:
    corners = ((0, 0), (30, 0), (30, 5), (12, 5), (12, 20), (0, 20))
    drawn = " ".join(f"(xy {x} {y})" for x, y in corners)
    part = (
        '(footprint "Lib:L" (layer "F.Cu") (at 0 0) (property "Reference" "U1" (at 0 0))'
        f' (fp_poly (pts {drawn}) (layer "F.CrtYd")))'
    )
    assert _empty(_board(part)) == Box(12, 5, 30, 20)


def test_the_room_round_a_row_of_connectors_is_not_empty() -> None:
    # Four connectors 3 mm apart with a filled board below them: only the strips between and beside them are free.
    row = [_filled(n, Box(3 + 7 * n, 0, 7 + 7 * n, 14), fp_id=_HEADER) for n in range(4)]
    text = _board(*row, _filled(9, Box(0, 15.5, 30, 20)), edge=(31, 20))
    assert largest_empty(read_board(text), plug_room=0).area == pytest.approx(3 * 15.5)
    assert largest_empty(read_board(text), plug_room=1.5).area == pytest.approx(1.5 * 15.5)
    plain = text.replace(_HEADER, "Lib:X")
    assert largest_empty(read_board(plain), plug_room=1.5).area == pytest.approx(3 * 15.5)


def test_the_room_that_is_not_empty_turns_with_the_connector() -> None:
    """A JST VH wants 3 mm along its long sides and 1 mm at its ends."""
    level = _filled(1, Box(0, 0, 30, 8), fp_id="Connector_JST:JST_VH_B8P-VH_1x08_P3.96mm_Vertical")
    upright = _filled(1, Box(0, 0, 8, 20), fp_id="Connector_JST:JST_VH_B8P-VH_1x08_P3.96mm_Vertical")
    assert largest_empty(read_board(_board(level)), plug_room=None).box == Box(0, 11, 30, 20)
    assert largest_empty(read_board(_board(upright)), plug_room=None).box == Box(11, 0, 30, 20)


def test_a_board_without_an_outline_has_no_answer() -> None:
    with pytest.raises(ValueError, match="no outline"):
        largest_empty(read_board(f"(kicad_pcb {_filled(1, Box(0, 0, 1, 1))})"), plug_room=1.5)


def _searched(whole: Box, boxes: list[Box]) -> float:
    """The largest area by trying every pair of sides that a box or the edge has."""
    xs = sorted({whole.x0, whole.x1, *(x for box in boxes for x in (box.x0, box.x1) if whole.x0 < x < whole.x1)})
    ys = sorted({whole.y0, whole.y1, *(y for box in boxes for y in (box.y0, box.y1) if whole.y0 < y < whole.y1)})
    return max(
        (
            (right - left) * (bottom - top)
            for (left, right), (top, bottom) in product(combinations(xs, 2), combinations(ys, 2))
            if not any(box.x0 < right and box.x1 > left and box.y0 < bottom and box.y1 > top for box in boxes)
        ),
        default=0.0,
    )


@pytest.mark.parametrize("seed", range(40))
def test_it_finds_what_a_search_over_all_corners_finds(seed: int) -> None:
    random = Random(seed)  # noqa: S311 - the same boards on every run, nothing secret
    boxes = [
        Box(x, y, x + random.randint(1, 8), y + random.randint(1, 6))
        for x, y in ((random.randint(-2, 28), random.randint(-2, 18)) for _ in range(random.randint(1, 12)))
    ]
    found = largest_empty(read_board(_board(*(_filled(n, box) for n, box in enumerate(boxes)))), plug_room=1.5)
    assert found.area == _searched(Box(0, 0, 30, 20), boxes)
    assert not any(
        box.x0 < found.box.x1 and box.x1 > found.box.x0 and box.y0 < found.box.y1 and box.y1 > found.box.y0
        for box in boxes
    )
