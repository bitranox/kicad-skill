"""How good an unrouted placement is, without KiCad: the key ``board judge-moves`` ranks a move list by.

A board with no track and no via (:func:`is_routed`) cannot be judged by routing it, so its parts are judged where
they stand, from the placement lint (:func:`~kicad_skill.domain.pcb.lint.lint_board`) and the airwires
(:func:`~kicad_skill.domain.pcb.ratsnest.ratsnest`). Lower is better, field by field in this order:

1. ``refused``: findings of the two rules no board can be built past, a courtyard off the board and two courtyards
   on one spot (:data:`REFUSING_RULES`); they are not counted again among the errors;
2. ``lint_errors``, then ``lint_warnings``: every other error and warning of the lint, the ``reference-*`` label
   rules left out, because a part's label is placed again once its move is kept and would otherwise count against
   the move; info findings are not counted;
3. ``crossings``: pairs of airwires of different nets that cross;
4. ``airwire_mm``: the airwires' total length, to 0.01 mm.

Ground nets are left out of the crossings and the length, as ``Placer.untangle`` leaves them
(:func:`~kicad_skill.domain.pcb.untangle.ground_nets`): they reach a pour, not a track. Pours, tracks and vias are
not read; a pour on an unrouted board neither helps nor hurts its key.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.ratsnest import ratsnest
from kicad_skill.domain.pcb.untangle import ground_nets

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["LABEL_RULES", "REFUSING_RULES", "PlacementKey", "is_routed", "placement_key"]

#: The lint rules whose findings make a placement one no board can be built from.
REFUSING_RULES = frozenset({"courtyard-outside-board", "courtyard-overlap"})

#: The prefixes of the lint rules about where a label or a text stands; after a kept move they are placed again.
LABEL_RULES = ("reference-", "text-")


@dataclass(frozen=True)
class PlacementKey:
    """How an unrouted placement stands; :meth:`key` compares two of them.

    Attributes:
        refused: findings of :data:`REFUSING_RULES`.
        lint_errors: the lint's other errors, label rules left out.
        lint_warnings: the lint's warnings, label rules left out.
        crossings: pairs of airwires of different nets that cross, ground nets left out.
        airwire_mm: the airwires' total length in mm, ground nets left out, rounded to 0.01 mm.
    """

    refused: int
    lint_errors: int
    lint_warnings: int
    crossings: int
    airwire_mm: float

    def key(self) -> tuple[int, int, int, int, float]:
        """Lower is better: refused, then errors, then warnings, then crossings, then airwire length.

        Example:
            >>> PlacementKey(0, 0, 1, 0, 0.0).key() > PlacementKey(0, 0, 0, 9, 99.0).key()
            True
        """
        return (self.refused, self.lint_errors, self.lint_warnings, self.crossings, self.airwire_mm)


def is_routed(board: BoardGeometry) -> bool:
    """Whether ``board`` holds a track or a via; a pour alone does not make a board routed."""
    return bool(board.tracks or board.vias)


def placement_key(board: BoardGeometry, *, roles: Roles | None = None, overhang: Collection[str] = ()) -> PlacementKey:
    """The placement key of ``board``.

    Args:
        board: the board as :func:`~kicad_skill.domain.pcb.geometry.read_board` reads it.
        roles: the parts' roles: with them the lint's role rules count too, as ``board problems`` counts them.
        overhang: parts meant to stick out past the edge, exempt from ``courtyard-outside-board``.

    Raises:
        ValueError: ``overhang`` names a part the board does not have.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> board = read_board('''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
        ...   (footprint "R" (layer "F.Cu") (at 29 10) (property "Reference" "R1" (at 0 0) (layer "F.Fab"))
        ...     (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd"))))''')
        >>> placement_key(board), placement_key(board, overhang={"R1"}).key()
        (PlacementKey(refused=1, lint_errors=0, lint_warnings=0, crossings=0, airwire_mm=0.0), (0, 0, 0, 0, 0.0))
    """
    findings = [f for f in lint_board(board, overhang=overhang, roles=roles) if not f.rule.startswith(LABEL_RULES)]
    nest = ratsnest(board, exclude=ground_nets(board, roles))
    # Rounded so float noise never counts as better: the same airwires summed in another order, or a part moved
    # there and back, differ in the last bits. 0.01 mm is far below any length a placement choice turns on.
    return PlacementKey(
        refused=sum(f.rule in REFUSING_RULES for f in findings),
        lint_errors=sum(f.severity == "error" and f.rule not in REFUSING_RULES for f in findings),
        lint_warnings=sum(f.severity == "warning" for f in findings),
        crossings=nest.crossings,
        airwire_mm=round(nest.length, 2),
    )
