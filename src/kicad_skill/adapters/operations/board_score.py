"""How a board stands, routed or only placed, as the repair commands, the review and place-auto report it.

A routed board's key (:class:`MoveScore`) ranks unconnected items first, then DRC errors, then ground nets the ground
pass narrowed, then copper: an open connection is a broken board, an error a board that fails its rules, a narrowed
ground a weaker one, and copper only a cost. An unrouted board's key (:class:`PlacementKeyData`) is the placement key
of :func:`~kicad_skill.domain.pcb.placement_key.placement_key`, as reported.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel, model_validator

from kicad_skill.adapters.operations.routing import routed_drc
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.routing.judge import copper_cost

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.placement_key import PlacementKey

__all__ = ["BoardKey", "KeyTrail", "MoveScore", "PlacementKeyData", "board_score"]


class MoveScore(BaseModel, frozen=True, extra="forbid"):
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

    def rank(self) -> tuple[float, ...]:
        """The order keys are compared by, lower better, whatever their kind: :meth:`key`."""
        return self.key()


class PlacementKeyData(BaseModel, frozen=True, extra="forbid"):
    """An unrouted board's placement key, as reported.

    Attributes:
        refused: courtyards off the board or on one spot.
        lint_errors: the placement lint's other errors, the label rules left out.
        lint_warnings: its warnings, the label rules left out.
        crossings: pairs of airwires of different nets that cross, ground nets left out.
        airwire_mm: the airwires' total length, mm, ground nets left out, to 0.01 mm.
        key: the five fields in the order they are compared; lower is better.
    """

    refused: int
    lint_errors: int
    lint_warnings: int
    crossings: int
    airwire_mm: float
    key: list[float]

    @model_validator(mode="after")
    def _key_is_the_fields(self) -> PlacementKeyData:
        """``key`` copies the five fields, so a copy that differs from them (a report edited by hand) is refused."""
        fields = [self.refused, self.lint_errors, self.lint_warnings, self.crossings, self.airwire_mm]
        if self.key != fields:
            raise ValueError(f"key must be the five fields in the order they are compared, {fields}")
        return self

    @classmethod
    def of(cls, key: PlacementKey) -> PlacementKeyData:
        """``key`` as reported."""
        return cls(
            refused=key.refused,
            lint_errors=key.lint_errors,
            lint_warnings=key.lint_warnings,
            crossings=key.crossings,
            airwire_mm=key.airwire_mm,
            key=list(key.key()),
        )

    def rank(self) -> tuple[float, ...]:
        """The order keys are compared by, lower better, whatever their kind: the five fields of ``key``."""
        return tuple(self.key)


#: A board's key: a routed board's (:class:`MoveScore`) or an unrouted one's (:class:`PlacementKeyData`).
BoardKey = PlacementKeyData | MoveScore


@dataclass(frozen=True)
class KeyTrail:
    """A board's key before a list of calls and after each of them, all of one kind.

    Attributes:
        before: the key before the first call.
        cumulative: the key after each call, in order (a routed list's one key, after it was routed once); at least
            one.
    """

    before: BoardKey
    cumulative: tuple[BoardKey, ...]

    @property
    def after(self) -> BoardKey:
        """The key after the last call."""
        return self.cumulative[-1]

    def better(self) -> bool:
        """Whether the list ends better than it began; an equal key is not better."""
        return self.after.rank() < self.before.rank()


def board_score(pcb: Path, content: bytes, grounds: frozenset[str], *, necked: list[str]) -> MoveScore:
    """How ``content`` stands as ``pcb`` would hold it: KiCad's DRC beside its project, and its copper cost."""
    drc = routed_drc(pcb, content)
    cost = copper_cost(read_board(content.decode("utf-8")), grounds)
    return MoveScore(unconnected=drc.unconnected, drc_errors=drc.errors, ground_necked=necked, cost=round(cost.cost, 1))
