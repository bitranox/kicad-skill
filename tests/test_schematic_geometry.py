"""Where a library point lands on the sheet, and what counts as on a wire."""

from __future__ import annotations

import pytest

from kicad_skill.domain.schematic.geometry import on_wire
from kicad_skill.schematic import Orientation, inside, key, on_grid, to_sheet

ABOVE = (0.0, 3.81)  # a pin 3.81 mm above the symbol origin, in library coordinates (y up)


@pytest.mark.parametrize(
    ("rotation", "expected"),
    [(0, (100.0, 46.19)), (90, (96.19, 50.0)), (180, (100.0, 53.81)), (270, (103.81, 50.0))],
)
def test_library_points_turn_counterclockwise_and_flip_into_sheet_coordinates(
    rotation: int, expected: tuple[float, float]
) -> None:
    assert to_sheet((100.0, 50.0), rotation, ABOVE) == pytest.approx(expected)


def test_only_quarter_turns_are_accepted() -> None:
    with pytest.raises(ValueError, match="rotation 45"):
        to_sheet((0.0, 0.0), 45, ABOVE)


def test_the_connection_grid_is_1_27_mm() -> None:
    assert on_grid((2.54, 127.0))
    assert on_grid((3.8100000001, -1.27))
    assert not on_grid((2.0, 2.54))


def test_keys_make_float_noise_compare_equal() -> None:
    assert key((3.8100000001, 1.27)) == key((3.81, 1.2699999))


def test_a_point_is_inside_a_segment_only_between_its_ends() -> None:
    a, b = (0.0, 0.0), (10.16, 0.0)
    assert inside((5.08, 0.0), a, b)
    assert inside((5.08, 0.0), b, a)
    assert not inside((0.0, 0.0), a, b)
    assert not inside((10.16, 0.0), a, b)
    assert not inside((5.08, 1.27), a, b)
    assert inside((0.0, 2.54), (0.0, 0.0), (0.0, 5.08))


def test_a_mirrored_symbol_is_turned_first_then_flipped_left_to_right_on_the_sheet() -> None:
    assert to_sheet((100.0, 50.0), 0, (3.81, 0.0), mirror=True) == pytest.approx((96.19, 50.0))
    assert to_sheet((100.0, 50.0), 90, (3.81, 0.0), mirror=True) == pytest.approx((100.0, 46.19))
    assert to_sheet((100.0, 50.0), 90, (0.0, 3.81), mirror=True) == pytest.approx((103.81, 50.0))


def test_an_orientation_refuses_anything_but_a_quarter_turn() -> None:
    with pytest.raises(ValueError, match="rotation 45"):
        Orientation(45)


def test_a_point_is_on_a_wire_between_its_ends_or_at_one_of_them() -> None:
    a, b = (0.0, 0.0), (10.16, 0.0)
    assert on_wire((5.08, 0.0), a, b)
    assert on_wire((0.0, 0.0), a, b)
    assert on_wire((10.16, 0.0), b, a)
    assert not on_wire((12.7, 0.0), a, b)
    assert not on_wire((5.08, 1.27), a, b)
    assert on_wire((0.0, 2.5400000001), (0.0, 0.0), (0.0, 2.54))
