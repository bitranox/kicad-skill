"""How a board stands, routed or only placed, as the repair commands, the review and place-auto report it.

A routed board's key (:class:`MoveScore`) ranks unconnected items first, then DRC errors, then parts left off their
ground's pour, then ground nets the ground pass narrowed, then copper: an open connection is a broken board, an error a
board that fails its rules, a part off its pour one whose ground runs on tracks, a narrowed ground a weaker one, and
copper only a cost. An unrouted board's key (:class:`PlacementKeyData`) is the placement key
of :func:`~kicad_skill.domain.pcb.placement_key.placement_key`, as reported.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, model_validator

from kicad_skill.adapters.operations.routing import routed_drc
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.routing.judge import copper_cost, parts_outside_pour

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.placement_key import PlacementKey
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["BoardKey", "KeyTrail", "MoveScore", "PlacementKeyData", "board_score", "not_better"]


class MoveScore(BaseModel, frozen=True, extra="forbid"):
    """How a board stands: what place-auto ranks repairs by.

    Attributes:
        unconnected: unconnected items in KiCad's DRC.
        drc_errors: DRC errors.
        outside_pour: parts of a traced ground its pour leaves out, their ground pads reached by tracks only
            (:func:`parts_outside_pour`); empty where the caller moves no part, and in a report written before it
            was counted.
        ground_necked: ground nets whose ground pass narrowed a track (none known for the board as given).
        cost: track length in mm plus 10 mm per signal via.
    """

    unconnected: int
    drc_errors: int
    outside_pour: list[str] = Field(default_factory=list[str])
    ground_necked: list[str]
    cost: float

    def key(self) -> tuple[int, int, int, int, float]:
        """Lower is better: unconnected, then errors, then parts off their pour, then narrowed grounds, then cost."""
        return (
            self.unconnected,
            self.drc_errors,
            len(self.outside_pour),
            len(self.ground_necked),
            round(self.cost, 3),
        )

    def rank(self) -> tuple[float, ...]:
        """The order keys are compared by, lower better, whatever their kind: :meth:`key`."""
        return self.key()

    def told(self) -> str:
        """The score in words.

        Example:
            >>> MoveScore(unconnected=1, drc_errors=0, ground_necked=[], cost=80.0).told()
            '1 unconnected, 0 errors, cost 80.0'
        """
        return f"{self.unconnected} unconnected, {self.drc_errors} errors, cost {self.cost}"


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


def board_score(
    pcb: Path, content: bytes, grounds: frozenset[str], *, necked: list[str], roles: Roles | None
) -> MoveScore:
    """How ``content`` stands as ``pcb`` would hold it: KiCad's DRC beside its project, and its copper cost.

    Args:
        pcb: the board file; its project files are staged beside the copy checked.
        content: the board's text, as bytes.
        grounds: its ground nets, left out of the copper cost.
        necked: the ground nets its ground pass narrowed.
        roles: the board's roles, to count the parts left off their ground's pour; ``None`` where the count cannot
            change between the boards compared (a caller that moves no part) or each move was already judged with it.
            Every board one comparison holds is scored with the same choice.
    """
    drc = routed_drc(pcb, content)
    text = content.decode("utf-8")
    cost = copper_cost(read_board(text), grounds)
    outside = list(parts_outside_pour(text, roles)) if roles is not None else []
    return MoveScore(
        unconnected=drc.unconnected,
        drc_errors=drc.errors,
        outside_pour=outside,
        ground_necked=necked,
        cost=round(cost.cost, 1),
    )


def not_better(before: MoveScore, after: MoveScore) -> str:
    """Why a result is not written that is no better than the board it came from; ``""`` when it is better.

    Example:
        >>> was = MoveScore(unconnected=1, drc_errors=0, ground_necked=[], cost=80.0)
        >>> not_better(was, was.model_copy(update={"cost": 92.5}))
        'not better than the board as it was: 1 unconnected, 0 errors, cost 92.5; it had 1, 0 and 80.0'
        >>> not_better(was, was.model_copy(update={"unconnected": 0}))
        ''
    """
    if after.key() < before.key():
        return ""
    return (
        f"not better than the board as it was: {after.unconnected} unconnected, {after.drc_errors} errors, "
        f"cost {after.cost}; it had {before.unconnected}, {before.drc_errors} and {before.cost}"
    )
