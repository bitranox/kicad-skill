"""Sheet geometry: KiCad's 1.27 mm connection grid and symbol transforms.

Library symbols use y up; a schematic sheet uses y down. KiCad turns a symbol
counterclockwise (as seen on screen) by its angle.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["GRID", "Orientation", "Point", "inside", "key", "on_grid", "on_wire", "to_sheet"]

GRID = 1.27  # pins and wire ends only connect on this grid (mm)
_GRID_TOLERANCE = 1e-4  # in grid steps: float noise, far below any real offset
Point = tuple[float, float]

# (cos, sin) per quarter turn: exact, so a turned pin lands exactly on the grid.
_TURNS = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


@dataclass(frozen=True)
class Orientation:
    """How a symbol sits on the sheet: turned counterclockwise by ``rotation``, then mirrored if ``mirror``.

    ``mirror`` is KiCad's ``(mirror y)``: a left-right flip on the sheet, applied after the turn.

    Raises:
        ValueError: ``rotation`` is not 0, 90, 180 or 270.
    """

    rotation: int = 0
    mirror: bool = False

    def __post_init__(self) -> None:
        if self.rotation not in _TURNS:
            raise ValueError(f"rotation {self.rotation} is not a quarter turn (0, 90, 180, 270)")


def key(p: Point) -> Point:
    """``p`` rounded so that float noise from arithmetic compares equal."""
    return (round(p[0], 3) + 0.0, round(p[1], 3) + 0.0)


def on_grid(p: Point) -> bool:
    """True when both coordinates sit on the 1.27 mm connection grid."""
    return all(abs(v / GRID - round(v / GRID)) < _GRID_TOLERANCE for v in p)


def to_sheet(origin: Point, rotation: int, local: Point, *, mirror: bool = False) -> Point:
    """Sheet position of a library point of a symbol placed at ``origin``, turned by ``rotation``.

    ``mirror`` is KiCad's ``(mirror y)``: after the turn, the symbol is flipped left to right on
    the sheet (checked against kicad-cli in tests/test_kicad_oracle.py; the order matters at 90 and 270).

    Raises:
        ValueError: ``rotation`` is not 0, 90, 180 or 270.
    """
    if rotation % 360 not in _TURNS:
        raise ValueError(f"rotation {rotation} is not a quarter turn (0, 90, 180, 270)")
    cos, sin = _TURNS[rotation % 360]
    x, y = local
    dx = x * cos - y * sin
    return key((origin[0] + (-dx if mirror else dx), origin[1] - (x * sin + y * cos)))


def inside(p: Point, a: Point, b: Point) -> bool:
    """True when ``p`` lies on the horizontal or vertical segment a-b, strictly between its ends."""
    p, a, b = key(p), key(a), key(b)
    if a[1] == b[1] == p[1]:
        return min(a[0], b[0]) < p[0] < max(a[0], b[0])
    if a[0] == b[0] == p[0]:
        return min(a[1], b[1]) < p[1] < max(a[1], b[1])
    return False


def on_wire(p: Point, a: Point, b: Point) -> bool:
    """True when ``p`` lies on the horizontal or vertical segment a-b, its ends included."""
    p, a, b = key(p), key(a), key(b)
    return p in (a, b) or inside(p, a, b)
