"""What a track keeps clear of: a shape never reports more room than the true copper leaves.

Round copper is stored flattened, with its corners on the curve, so the true curve bulges past the flat sides. A
shape's distance has to allow for that bulge, or a track placed by it comes nearer than its clearance (measured:
KiCad's DRC found 0.231 mm beside a foreign arc and 0.249 mm beside a round through-hole pad where 0.25 mm was due).
"""

from __future__ import annotations

import math

import pytest
from role_fixtures import board

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import KeepClear, Shape, TrackGaps
from kicad_skill.domain.pcb.polygon import Point

GAPS = TrackGaps(copper=0.2, hole=0.25, edge=0.5)


def _footprint(shape: str, size: tuple[float, float], *, layer_pad: str = "F.Cu") -> str:
    pad = f'(pad "1" smd {shape} (at 0 0) (size {size[0]} {size[1]}) (layers "{layer_pad}") (net "B"))'
    return f'\t(footprint "Lib:P" (layer "F.Cu") (at 20 20) (property "Reference" "J1" (at 0 0) (layer "F.Fab")) {pad})'


def _shape_near(text: str, at: Point) -> Shape:
    shapes = KeepClear(read_board(text), GAPS).foreign("A", "F.Cu")
    return min(shapes, key=lambda shape: shape.distance(at))


def _around(centre: Point, radius: float) -> list[Point]:
    """Points on a circle about ``centre``, one every half degree."""
    return [
        Point(centre.x + radius * math.cos(math.radians(a / 2)), centre.y + radius * math.sin(math.radians(a / 2)))
        for a in range(720)
    ]


@pytest.mark.parametrize("diameter", [0.6, 1.7, 3.0])
def test_a_round_pad_never_reads_farther_than_its_true_circle(diameter: float) -> None:
    text = board(_footprint("circle", (diameter, diameter)))
    probes = _around(Point(20, 20), diameter / 2 + 1.0)
    shape = _shape_near(text, probes[0])
    assert max(shape.distance(p) for p in probes) <= 1.0 + 1e-9


def test_a_round_pad_is_not_made_larger_than_the_flattening_needs() -> None:
    text = board(_footprint("circle", (1.7, 1.7)))
    probes = _around(Point(20, 20), 1.85)
    shape = _shape_near(text, probes[0])
    assert min(shape.distance(p) for p in probes) >= 1.0 - 0.017


def test_an_oval_pad_never_reads_farther_than_its_true_rounded_ends() -> None:
    text = board(_footprint("oval", (1.0, 2.0)))
    # The lower end is a half circle of radius 0.5 about (20, 20.5).
    probes = [p for p in _around(Point(20, 20.5), 1.5) if p.y > 20.5]
    shape = _shape_near(text, probes[0])
    assert max(shape.distance(p) for p in probes) <= 1.0 + 1e-9


def test_a_rectangular_pad_keeps_its_exact_distance() -> None:
    text = board(_footprint("rect", (1.0, 1.0)))
    assert _shape_near(text, Point(21.5, 20)).distance(Point(21.5, 20)) == pytest.approx(1.0)


def test_a_foreign_arc_never_reads_farther_than_its_true_curve() -> None:
    arc = '\t(arc (start 10 20) (mid 15 25) (end 10 30) (width 0.4) (layer "F.Cu") (net "B"))'
    # A half circle about (10, 25), radius 5: its copper edge lies 5.2 from the centre on the outside.
    probes = [p for p in _around(Point(10, 25), 6.2) if p.x > 10]
    shape = _shape_near(board(arc), probes[0])
    assert max(shape.distance(p) for p in probes) <= 1.0 + 1e-9
    assert min(shape.distance(p) for p in probes) >= 1.0 - 0.003
