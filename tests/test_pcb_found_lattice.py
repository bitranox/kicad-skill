"""The lattice a board has, read from its loose ground vias, and that it is laid again as it was."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace

import pytest
from test_pcb_ground_lattice import RULES, drawn, pad, segment

from kicad_skill.domain.pcb.found_lattice import FoundLattice, found_lattice
from kicad_skill.domain.pcb.geometry import ViaView, read_board
from kicad_skill.domain.pcb.ground_lattice import ViaSize, lattice_points
from kicad_skill.domain.pcb.polygon import Point

USUAL = ViaSize()
#: Parts and tracks the vias have to give way to.
BUSY = drawn(
    *(pad(6 + 5 * i, 8 + 6 * j, 1.5, 1.0) for i in range(8) for j in range(5)),
    *(segment("SIG", (4, 5 + 6 * j), (45, 5 + 6 * j)) for j in range(5)),
)


def ground_via(x: float, y: float, size: ViaSize = USUAL) -> ViaView:
    return ViaView(Point(x, y), size.diameter, size.drill, ("F.Cu", "B.Cu"), "GND")


def apart(a: ViaView, b: ViaView) -> float:
    return math.dist((a.position.x, a.position.y), (b.position.x, b.position.y))


def laid(step: float, text: str = BUSY) -> list[ViaView]:
    places = lattice_points(read_board(text), ("GND",), replace(RULES, step=step))
    return [ground_via(one.at.x, one.at.y) for one in places]


@pytest.mark.parametrize("step", [1.6, 2.0, 2.5, 3.0, 3.7, 5.0])
def test_a_lattice_that_was_laid_is_found_and_laid_again_with_the_same_vias(step: float) -> None:
    once = laid(step)
    found = found_lattice(once)
    assert found.step is not None
    assert [one.position for one in laid(found.step)] == [one.position for one in once]


#: A board of 160 x 100 mm with parts and signal tracks all over.
WIDE = drawn(
    *(pad(8 + 12 * i, 9 + 11 * j, 1.5, 1.0) for i in range(12) for j in range(8)),
    *(segment("SIG", (4, 5 + 9 * j), (150, 5 + 9 * j)) for j in range(10)),
    outline=[(0, 0), (160, 0), (160, 100), (0, 100)],
)


@pytest.mark.parametrize("step", [10.0, 14.1, 14.3, 15.0, 17.5, 20.0, 30.0, 40.0])
def test_a_lattice_wider_than_ten_mm_between_neighbours_is_found(step: float) -> None:
    once = laid(step, WIDE)
    found = found_lattice(once)
    assert found.step is not None
    assert [one.position for one in laid(found.step, WIDE)] == [one.position for one in once]


def test_single_vias_far_from_each_other_are_no_lattice_however_far_they_are_looked_for() -> None:
    assert found_lattice([ground_via(40.0 * k + 0.9 * k * k, 13.0 * (k % 3)) for k in range(30)]).step is None
    assert found_lattice([ground_via(60.0 * i, 60.0 * j) for i in range(3) for j in range(3)]).step is None


def test_a_square_lattice_keeps_its_distance_and_its_number_of_vias() -> None:
    square = [ground_via(0.75 + 1.5 * i, 0.75 + 1.5 * j) for i in range(33) for j in range(26)]
    found = found_lattice(square)
    assert found.step == pytest.approx(1.5 * math.sqrt(2), abs=0.03)
    again = laid(found.step or 0.0, drawn())
    near = Counter(round(min(apart(a, b) for b in again if b is not a), 1) for a in again)
    assert near.most_common(1)[0][0] == 1.5
    assert len(again) == pytest.approx(len(square), rel=0.05)


def test_a_handful_of_vias_two_of_them_at_one_distance_is_no_lattice() -> None:
    few = [ground_via(x, y) for x, y in ((3, 3), (5, 3), (12, 9), (30, 4), (33.7, 9.1), (40, 30), (21, 33.3))]
    assert found_lattice(few) == FoundLattice(USUAL, None)


def test_many_vias_that_share_no_distance_are_no_lattice() -> None:
    # each pair a little further apart than the one before it
    pairs = [(ground_via(1 + 10 * k, 5), ground_via(2 + 10 * k + 0.11 * k, 5)) for k in range(30)]
    assert found_lattice([one for pair in pairs for one in pair]).step is None


#: A board of 25 x 20 mm full of parts and tracks: of the 49 vias of its lattice 10 stand where the lattice has them.
SMALL = drawn(
    *(pad(4 + 5 * i, 5 + 5 * j, 1.5, 1.0) for i in range(4) for j in range(3)),
    *(segment("SIG", (3, 2.5 + 5 * j), (22, 2.5 + 5 * j)) for j in range(3)),
    outline=[(0, 0), (25, 0), (25, 20), (0, 20)],
)
#: Vias somewhere, no two of them at one distance.
LOOSE = [ground_via(8 + 3.1 * k + 0.17 * k * k, 10 + 9 * math.sin(2.2 * k)) for k in range(12)]


def test_a_wide_lattice_on_a_small_full_board_is_found() -> None:
    once = laid(5.0, SMALL)
    found = found_lattice(once)
    assert found.step is not None
    assert [one.position for one in laid(found.step, SMALL)] == [one.position for one in once]


def test_a_lattice_with_many_vias_moved_out_of_the_way_is_found() -> None:
    # of 1362 vias 440 stand at the distance of the lattice, and half as many have it in two directions
    full = drawn(
        *(pad(4 + 4 * i, 5 + 5 * j, 1.5, 1.0) for i in range(19) for j in range(11)),
        *(segment("SIG", (3, 2.5 + 5 * j), (75, 2.5 + 5 * j)) for j in range(12)),
        outline=[(0, 0), (78, 0), (78, 60), (0, 60)],
    )
    assert found_lattice(laid(2.5, full)).step == pytest.approx(2.5, abs=0.05)


def rows(*heights: float, apart: float = 2.54, count: int = 25) -> list[ViaView]:
    return [ground_via(2 + apart * i, y) for i in range(count) for y in heights]


def ring(x: float, y: float, count: int = 12, radius: float = 3.2) -> list[ViaView]:
    turn = 2 * math.pi / count
    return [ground_via(x + radius * math.cos(turn * i), y + radius * math.sin(turn * i)) for i in range(count)]


@pytest.mark.parametrize(
    "vias",
    [
        rows(0.9, 32.1),
        [*rows(0.9, 32.1), *(ground_via(at, y) for at in (2 - 2.54, 2 + 25 * 2.54) for y in (3.4, 5.9, 8.5, 11.0))],
        rows(15.0, count=30),
        [via for x in (4, 69) for y in (4, 29) for via in ring(x, y)],
        [via for x in (4, 69) for y in (4, 29) for via in ring(x, y, 6)],
        [*rows(0.9, count=12), *rows(15.0, 17.54, 20.08, count=3)],
    ],
    ids=[
        "a row along two edges",
        "a row all round",
        "a row beside a track",
        "rings of twelve",
        "rings of six",
        "a block of nine",
    ],
)
def test_vias_in_a_line_or_a_few_in_a_block_are_no_lattice(vias: list[ViaView]) -> None:
    assert found_lattice([*vias, *LOOSE]).step is None


def test_a_lattice_is_found_beside_a_row_with_more_vias_at_another_distance() -> None:
    lattice = [ground_via(10 + 4.0 * i, 8 + 4.0 * j) for i in range(8) for j in range(5)]
    found = found_lattice([*rows(0.9, 32.1), *lattice])
    assert found.step == pytest.approx(4.0 * math.sqrt(2), abs=0.03)


def test_the_via_is_the_one_most_of_them_are() -> None:
    large = ViaSize(0.8, 0.4)
    assert found_lattice([ground_via(1, 1), ground_via(9, 1, large), ground_via(20, 1, large)]).via == large
    assert found_lattice([ground_via(1, 1), ground_via(9, 1, large)]).via == USUAL  # of two alike the smaller


def test_a_board_without_loose_ground_vias_has_neither() -> None:
    assert found_lattice([]) == FoundLattice(None, None)
    assert found_lattice([ground_via(1, 1)]) == FoundLattice(USUAL, None)
