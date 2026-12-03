"""Turn a part's screw hole into a heatsink: a plated pad with a grid of thermal vias.

A part such as a TO-220 laid flat has its metal tab on the board, but KiCad's stock footprint
puts only an unplated hole under it, so the tab sits on bare laminate. Here the hole becomes a
plated pad whose copper covers a given box on every copper layer, exposed (no solder mask) and
joined to the copper pours without thermal relief, and small plated holes across the box carry
the heat to the other layers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from kicad_skill.domain.footprint.footprint import Box, Footprint, FootprintError, Pad, PadSpec, Point

__all__ = ["Heatsink", "ViaGrid", "heatsink_pad"]

SOLID = 2  # KiCad's zone_connect value for a pad joined to a pour without thermal relief


@dataclass(frozen=True)
class ViaGrid:
    """Thermal vias: ``drill`` and copper ``pad`` diameter, centre ``pitch``, no via within
    ``keep_clear`` of the screw hole's centre, and at least ``edge`` copper between a via and the box edge."""

    drill: float
    pad: float
    pitch: float
    keep_clear: float
    edge: float = 0.2

    def __post_init__(self) -> None:
        if not 0 < self.drill < self.pad:
            raise ValueError(f"via drill {self.drill} must be positive and smaller than its pad {self.pad}")
        if self.pad >= self.pitch:
            raise ValueError(f"via pad {self.pad:g} is not smaller than the pitch {self.pitch:g}")


def _axis(low: float, high: float, grid: ViaGrid) -> list[float]:
    """Via centres along one axis: as many as fit at the pitch, centred between low and high."""
    margin = grid.pad / 2 + grid.edge
    count = math.floor((high - low - 2 * margin) / grid.pitch + 1e-9) + 1
    first = (low + high) / 2 - (count - 1) * grid.pitch / 2
    return [round(first + i * grid.pitch, 4) for i in range(max(count, 0))]


def _via_spots(copper: Box, hole: Point, grid: ViaGrid) -> list[Point]:
    spots = [(x, y) for y in _axis(copper.y0, copper.y1, grid) for x in _axis(copper.x0, copper.x1, grid)]
    return [p for p in spots if math.dist(p, hole) > grid.keep_clear]


@dataclass(frozen=True)
class Heatsink:
    """What the plated pad becomes: pad ``number``, the ``copper`` box it covers, its ``vias``, and
    the ``mask`` layers left open. ``("F.Mask",)`` keeps the bottom masked: a wave-soldered board
    would otherwise fill the vias from below and raise solder bumps under the tab on top, where the
    part must lie flat for heat transfer."""

    number: str
    copper: Box
    vias: ViaGrid
    mask: tuple[str, ...] = ("*.Mask",)


def heatsink_pad(fp: Footprint, *, hole: Pad, heatsink: Heatsink) -> int:
    """Make ``hole`` a plated pad covering ``heatsink.copper``, add the vias; returns how many vias."""
    if hole.drill is None:
        raise FootprintError(f"{fp.name}: pad {hole.number!r} at {hole.at} has no drill to plate")
    copper = heatsink.copper
    if not copper.contains(hole.at):
        raise FootprintError(f"{fp.name}: copper box {copper} does not contain the hole at {hole.at}")
    layers = ("*.Cu", *heatsink.mask)
    centre = copper.centre
    fp.replace_pad(
        hole,
        PadSpec(
            number=heatsink.number,
            kind="thru_hole",
            shape="rect",
            at=hole.at,
            size=(copper.width, copper.height),
            drill=hole.drill,
            offset=(round(centre[0] - hole.at[0], 4), round(centre[1] - hole.at[1], 4)),
            layers=layers,
            zone_connect=SOLID,
        ),
    )
    grid = heatsink.vias
    spots = _via_spots(copper, hole.at, grid)
    for spot in spots:
        fp.add_pad(
            PadSpec(
                number=heatsink.number,
                kind="thru_hole",
                shape="circle",
                at=spot,
                size=(grid.pad, grid.pad),
                drill=grid.drill,
                layers=layers,
                zone_connect=SOLID,
            )
        )
    return len(spots)
