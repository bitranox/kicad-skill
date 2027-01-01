"""How near a via lies to the hole of a pad: the one answer ``board ground-vias`` and the part moves share.

Apart from the clearance of two nets a board asks for a distance between two drilled holes, whatever their nets are, and
between a hole and copper of another net (:class:`~kicad_skill.domain.pcb.keep_clear.HoleGaps`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import turn
from kicad_skill.domain.pcb.polygon import Point, point_segment_distance

if TYPE_CHECKING:
    from collections.abc import Iterable

    from kicad_skill.domain.pcb.geometry import FootprintView, ViaView
    from kicad_skill.domain.pcb.keep_clear import HoleGaps
    from kicad_skill.domain.pcb.pads import PadView

__all__ = ["PadHole", "holes_of"]

_WRITTEN = 1e-4  # what a place loses when a file is written, mm; a via at the gap itself keeps it


class PadHole:
    """The hole of a pad, a slot as it lies."""

    def __init__(self, pad: PadView, drill: tuple[float, float]) -> None:
        self.net, (width, height) = pad.net, drill
        self._radius = min(drill) / 2
        ahead = turn(((width / 2 - self._radius), (height / 2 - self._radius)), pad.angle)
        self._start = Point(pad.centre.x - ahead[0], pad.centre.y - ahead[1])
        self._end = Point(pad.centre.x + ahead[0], pad.centre.y + ahead[1])

    def crowds(self, via: ViaView, gaps: HoleGaps) -> bool:
        """``via`` lies in it, or nearer to it than ``gaps`` allow."""
        need = gaps.of_via(via.size, via.drill, own=via.net == self.net)
        return point_segment_distance(via.position, self._start, self._end) - self._radius < need - _WRITTEN


def holes_of(parts: Iterable[FootprintView]) -> tuple[PadHole, ...]:
    """The holes of the pads of ``parts``, those of a bare hole without copper among them."""
    return tuple(PadHole(pad, pad.drill) for part in parts for pad in part.pads if pad.drill is not None)
