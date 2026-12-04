"""What the placement helpers reason about: outlines, the side each pin faces, text extents, orientation choice.

Everything here works on a library symbol and an orientation alone, before anything is put on a
sheet, so a helper can try each of the eight orientations and measure a part before it decides
where the part goes.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from kicad_skill.domain.schematic.geometry import GRID, Orientation, Point, key, to_sheet
from kicad_skill.domain.schematic.sheet import field_spots

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from kicad_skill.domain.schematic.symbols import LibSymbol

__all__ = [
    "CHAR_WIDTH",
    "ORIENTATIONS",
    "TEXT_HEIGHT",
    "Box",
    "Facing",
    "capacitance",
    "choose_orientation",
    "field_boxes",
    "fields_for",
    "outline",
    "pin_facings",
    "snap_up",
    "text_box",
]

Facing = Literal["left", "right", "up", "down"]
TEXT_HEIGHT = 1.27  # the sheet's field font size (mm)
CHAR_WIDTH = 1.27  # a generous width per character of KiCad's stroke font at 1.27 mm
_EPS = 1e-6

# The order in which orientations are tried: turns before mirror images, so a symbol is only
# mirrored when no plain turn satisfies the constraints.
ORIENTATIONS = tuple(Orientation(rotation, mirror) for mirror in (False, True) for rotation in (0, 90, 180, 270))


@dataclass(frozen=True)
class Box:
    """An axis-aligned rectangle in sheet coordinates (y down)."""

    x0: float
    y0: float
    x1: float
    y1: float

    def overlaps(self, other: Box) -> bool:
        """True when the two boxes share area; boxes that only touch along an edge do not overlap."""
        return (
            self.x0 < other.x1 - _EPS
            and other.x0 < self.x1 - _EPS
            and self.y0 < other.y1 - _EPS
            and other.y0 < self.y1 - _EPS
        )

    def union(self, other: Box) -> Box:
        """The smallest box holding both."""
        return Box(min(self.x0, other.x0), min(self.y0, other.y0), max(self.x1, other.x1), max(self.y1, other.y1))

    def moved(self, dx: float, dy: float) -> Box:
        """The box shifted by ``(dx, dy)``."""
        return Box(self.x0 + dx, self.y0 + dy, self.x1 + dx, self.y1 + dy)


def snap_up(value: float) -> float:
    """``value`` rounded up to the next point of the 1.27 mm grid (a point on the grid stays)."""
    steps = value / GRID
    nearest = round(steps)
    whole = nearest if abs(steps - nearest) < _EPS else math.ceil(steps)
    return key((whole * GRID, 0.0))[0]


def outline(symbol: LibSymbol, at: Point, orient: Orientation) -> Box:
    """The sheet box of ``symbol``'s body and pins when its origin is at ``at``."""
    x0, y0, x1, y1 = symbol.body
    corners = [to_sheet(at, orient.rotation, c, mirror=orient.mirror) for c in ((x0, y0), (x1, y1))]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return Box(min(xs), min(ys), max(xs), max(ys))


def _facing(box: Box, p: Point) -> Facing:
    """The edge of ``box`` the pin end ``p`` lies on; a pin end is always on the edge of a body with its pins."""
    if abs(p[0] - box.x0) < _EPS:
        return "left"
    if abs(p[0] - box.x1) < _EPS:
        return "right"
    return "up" if abs(p[1] - box.y0) < _EPS else "down"


def pin_facings(symbol: LibSymbol, unit: int, at: Point, orient: Orientation) -> dict[str, tuple[Point, Facing]]:
    """Each pin of ``unit`` by number: its sheet point and the side of the part it faces."""
    box = outline(symbol, at, orient)
    points = {p.number: to_sheet(at, orient.rotation, p.at, mirror=orient.mirror) for p in symbol.unit_pins(unit)}
    return {number: (point, _facing(box, point)) for number, point in points.items()}


def _fits(facings: Mapping[str, tuple[Point, Facing]], want: Mapping[str, Facing], level: Collection[str]) -> bool:
    if any(facings[pin][1] != side for pin, side in want.items()):
        return False
    return len({facings[pin][0][1] for pin in level}) <= 1


def _lowness(facings: Mapping[str, tuple[Point, Facing]], low: Collection[str], anchor: str) -> float:
    return sum(facings[pin][0][1] - facings[anchor][0][1] for pin in low)


def choose_orientation(
    symbol: LibSymbol,
    unit: int,
    want: Mapping[str, Facing],
    *,
    level: Collection[str] = (),
    low: Collection[str] = (),
) -> Orientation:
    """The first orientation in which every pin of ``want`` faces its side, preferring ``low`` pins low.

    Args:
        symbol: the library symbol.
        unit: the unit placed.
        want: pin number -> the side it must face.
        level: pin numbers that must end on one horizontal line (a chain's in and out pins).
        low: pin numbers to keep as low as possible (pins on the ground net), which decides
            between orientations that satisfy ``want`` equally.

    Raises:
        ValueError: no orientation satisfies ``want`` and ``level``.
    """
    anchor = next(iter(want), next(iter(low), ""))
    best: tuple[float, Orientation] | None = None
    for orient in ORIENTATIONS:
        facings = pin_facings(symbol, unit, (0.0, 0.0), orient)
        if not _fits(facings, want, level):
            continue
        score = _lowness(facings, low, anchor) if anchor else 0.0
        if best is None or score > best[0] + _EPS:
            best = (score, orient)
    if best is None:
        wanted = ", ".join(f"pin {pin} {side}" for pin, side in want.items())
        raise ValueError(f"{symbol.lib_id}: no orientation puts {wanted}")
    return best[1]


def fields_for(facings: Collection[Facing], box: Box) -> str:
    """The side for a part's reference and value: one its pins do not use, so no wire runs through the text.

    A lying part with pins left and right only gets one field above and one below; a part with
    pins on one side only gets them on the opposite side.
    """
    used = set(facings)
    if not used & {"up", "down"} and used:
        if used == {"left", "right"}:
            return "auto" if box.x1 - box.x0 >= box.y1 - box.y0 else "above"
        return "left" if used == {"right"} else "right"
    for side, facing in (("above", "up"), ("below", "down"), ("right", "right"), ("left", "left")):
        if facing not in used:
            return side
    return "right"


def text_box(at: Point, justify: str, text: str) -> Box:
    """The estimated box of one line of field text at ``at`` with KiCad's horizontal ``justify``."""
    width = len(text) * CHAR_WIDTH
    x0 = at[0] if justify == "left" else at[0] - width if justify == "right" else at[0] - width / 2
    return Box(x0, at[1] - TEXT_HEIGHT / 2, x0 + width, at[1] + TEXT_HEIGHT / 2)


def field_boxes(box: Box, fields: str, texts: tuple[str, str]) -> list[Box]:
    """The boxes of a part's reference and value text for the ``fields`` side (see ``field_spots``)."""
    spots = field_spots((box.x0, box.y0, box.x1, box.y1), fields)
    return [text_box(at, justify, text) for (at, justify), text in zip(spots, texts, strict=True)]


_MICRO = chr(0xB5)  # the micro sign, kept out of the source as a character
_RKM = re.compile(rf"^(\d+(?:\.\d+)?)?([pnu{_MICRO}m])(\d*)", re.IGNORECASE)
_SCALE = {"p": 1e-12, "n": 1e-9, "u": 1e-6, _MICRO: 1e-6, "m": 1e-3}


def capacitance(value: str) -> float | None:
    """A capacitor value in farads from RKM or plain notation (``100n``, ``4u7``, ``47u/50V``, ``0.1uF``).

    Returns ``None`` for a value it cannot read.

    Examples:
        >>> capacitance("4u7")
        4.7e-06
        >>> capacitance("47u/50V") == 47e-6
        True
        >>> capacitance("big") is None
        True
    """
    found = _RKM.match(value.strip())
    if found is None or not (found[1] or found[3]):
        return None
    whole, unit, fraction = found[1] or "0", found[2].lower(), found[3]
    number = float(f"{whole}.{fraction}") if fraction and "." not in whole else float(whole)
    return round(number * _SCALE[unit], 18)
