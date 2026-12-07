"""How a board stands, as the repair commands and place-auto's LLM step judge it.

The key ranks unconnected items first, then DRC errors, then ground nets the ground pass narrowed, then copper:
an open connection is a broken board, an error a board that fails its rules, a narrowed ground a weaker one, and
copper only a cost.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.operations.routing import routed_drc
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.routing.judge import copper_cost

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["MoveScore", "board_score"]


class MoveScore(BaseModel, frozen=True):
    """How a board stands: what place-auto ranks repairs by.

    Attributes:
        unconnected: unconnected items in KiCad's DRC.
        drc_errors: DRC errors.
        ground_necked: ground nets whose ground pass narrowed a track (none known for the board as given).
        cost: track length in mm plus 10 mm per signal via.
    """

    unconnected: int
    drc_errors: int
    ground_necked: list[str]
    cost: float

    def key(self) -> tuple[int, int, int, float]:
        """Lower is better: unconnected, then errors, then narrowed grounds, then cost."""
        return (self.unconnected, self.drc_errors, len(self.ground_necked), round(self.cost, 3))


def board_score(pcb: Path, content: bytes, grounds: frozenset[str], *, necked: list[str]) -> MoveScore:
    """How ``content`` stands as ``pcb`` would hold it: KiCad's DRC beside its project, and its copper cost."""
    drc = routed_drc(pcb, content)
    cost = copper_cost(read_board(content.decode("utf-8")), grounds)
    return MoveScore(unconnected=drc.unconnected, drc_errors=drc.errors, ground_necked=necked, cost=round(cost.cost, 1))
