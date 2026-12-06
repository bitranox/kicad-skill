"""The room kept free beside a ground pad the pour left cut off, so the ground track has a way out.

A pad whose part sits tight against its neighbours (courtyards a quarter millimetre apart) with its own pins too
close for a supply-width track between them is walled in: the pour cannot reach it and neither can the ground pass
(measured on the pwm SMD board: J5's corner GND pin between U2, R8 and its own pins). The place step then places the
board again with that pad's part held where it is and a rectangle beside the pad that no other part may stand in.

The rectangles go beyond the part's courtyard on each side where the pad sits near that edge: its distance to the
edge less than half its distance to the opposite one. A corner pin gets two, an end pin one, a pin in the middle of
its part none (its way out is past its own pins, which no placement changes). Each spans the pad's extent plus
:data:`REACH_MARGIN` across, and reaches :data:`REACH_DEPTH` out.

Example:
    >>> from kicad_skill.domain.pcb.geometry import read_board
    >>> reach_areas(read_board("(kicad_pcb)"), [])
    []
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.polygon import Box

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.pads import PadView

__all__ = ["REACH_DEPTH", "REACH_MARGIN", "ReachArea", "reach_areas"]

#: How far the room reaches beyond the part's courtyard, mm. Measured on the pwm SMD board: J5 moved 1.5 mm from
#: U2 freed its GND pin, and room of this depth beside the pin freed it in each of three placements.
REACH_DEPTH = 1.5
#: How far the room reaches past the pad on each side across it, mm: the supply track width.
REACH_MARGIN = 0.6


@dataclass(frozen=True)
class ReachArea:
    """Room beside one pad that no part but ``owner`` may stand in.

    Attributes:
        name: ``reach <reference>.<pad> <side>``, the side being left, right, up or down on the board.
        box: the room, board mm.
        owner: the reference of the pad's part.
    """

    name: str
    box: Box
    owner: str


def _courtyard(footprint: FootprintView, pad: PadView) -> Box:
    boxes = [c.box for c in footprint.courtyards] or [pad.outline.box]
    return Box(min(b.x0 for b in boxes), min(b.y0 for b in boxes), max(b.x1 for b in boxes), max(b.y1 for b in boxes))


def _areas(footprint: FootprintView, pad: PadView, depth: float) -> list[ReachArea]:
    court, at, extent = _courtyard(footprint, pad), pad.centre, pad.outline.box
    across_x = (extent.x0 - REACH_MARGIN, extent.x1 + REACH_MARGIN)
    across_y = (extent.y0 - REACH_MARGIN, extent.y1 + REACH_MARGIN)
    left, right, up, down = at.x - court.x0, court.x1 - at.x, at.y - court.y0, court.y1 - at.y
    sides = (
        ("left", left < right / 2, Box(court.x0 - depth, across_y[0], court.x0, across_y[1])),
        ("right", right < left / 2, Box(court.x1, across_y[0], court.x1 + depth, across_y[1])),
        ("up", up < down / 2, Box(across_x[0], court.y0 - depth, across_x[1], court.y0)),
        ("down", down < up / 2, Box(across_x[0], court.y1, across_x[1], court.y1 + depth)),
    )
    name = f"reach {footprint.reference}.{pad.number}"
    return [ReachArea(f"{name} {side}", box, footprint.reference) for side, near, box in sides if near]


def reach_areas(
    board: BoardGeometry, pads: Sequence[tuple[str, str]], *, depth: float = REACH_DEPTH
) -> list[ReachArea]:
    """The room to keep free beside each pad (reference, number), in the order given.

    Raises:
        ValueError: a pad the board lacks, or a depth that is not positive.
    """
    if depth <= 0:
        raise ValueError(f"the reach depth must be positive, got {depth}")
    found: list[ReachArea] = []
    for reference, number in pads:
        footprint = next((fp for fp in board.footprints if fp.reference == reference), None)
        pad = next((p for p in footprint.pads if p.number == number), None) if footprint is not None else None
        if footprint is None or pad is None:
            raise ValueError(f"the board has no pad {reference}.{number}")
        found += _areas(footprint, pad, depth)
    return found
