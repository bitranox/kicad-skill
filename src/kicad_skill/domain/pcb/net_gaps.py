"""How far apart the copper of any two nets of one board stays, by the name KiCad shows for each net.

:class:`NetGaps` answers for a board what :mod:`~kicad_skill.domain.pcb.net_clearances` reads from its project: the gap
between two nets is the larger of their clearances and at least the board's minimum. It also tells which net class asks
for a clearance, so that a refusal can name it.

Measured on KiCad 10.0.8: copper of no net has the clearance of Default, also where a pattern ``*`` puts every net into
another class, and a class whose clearance is 0 asks for nothing at all, not even that two nets do not touch. Such a net
keeps :class:`~kicad_skill.domain.pcb.keep_clear.TrackGaps`' usual gap here, as every track of a project without any
clearance does.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.pcb.keep_clear import TrackGaps, track_gaps
from kicad_skill.domain.pcb.net_clearances import net_clearances

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kicad_skill.domain.pcb.net_clearances import ClassClearance

__all__ = ["NetGap", "NetGaps", "net_gaps"]


class NetGap(NamedTuple):
    """The clearance copper of one net asks for, mm, and what asks for it, for people."""

    clearance: float
    asked_by: str


@dataclass(frozen=True)
class NetGaps:
    """The clearances of a board's nets, mm.

    Attributes:
        nets: that of each net, by the name KiCad shows.
        bare: that of copper of no net.
        hole: what copper keeps from the hole of another net.
        edge: what it keeps from the board's edge.
    """

    nets: Mapping[str, NetGap]
    bare: NetGap
    hole: float
    edge: float

    def of(self, net: str) -> NetGap:
        """What copper of ``net`` asks for; ``""`` is no net."""
        return self.nets.get(net, self.bare)

    def between(self, one: str, other: str) -> float:
        """The gap copper of the net ``one`` keeps to copper of ``other``."""
        return max(self.of(one).clearance, self.of(other).clearance)

    @property
    def widest(self) -> float:
        """The largest clearance of any net."""
        return max(gap.clearance for gap in (self.bare, *self.nets.values()))

    @property
    def least(self) -> float:
        """The least clearance of any net."""
        return min((gap.clearance for gap in self.nets.values()), default=self.bare.clearance)


def net_gaps(project: str | None, nets: Mapping[str, str]) -> NetGaps:
    """The clearances a ``.kicad_pro`` text gives the ``nets`` of a board.

    Args:
        project: the project's text; KiCad's own clearances hold without one.
        nets: each net's name as the board file holds it, the one KiCad matches a class by, by the name it shows.

    Example:
        >>> classes = '[{"name": "Default", "clearance": 0.15}, {"name": "Supply", "clearance": 0.4, "priority": 0}]'
        >>> named = '{"V{slash}IN": ["Supply"]}'
        >>> pro = f'{{"net_settings": {{"classes": {classes}, "netclass_assignments": {named}}}}}'
        >>> gaps = net_gaps(pro, {"A": "A", "B": "B", "V/IN": "V{slash}IN"})
        >>> gaps.between("A", "B"), gaps.between("A", "V/IN"), gaps.of("V/IN").asked_by
        (0.15, 0.4, 'the net class Supply')
        >>> gaps.least, gaps.widest
        (0.15, 0.4)
    """
    classes, others = net_clearances(project), track_gaps(project)

    def gap(asked: ClassClearance) -> NetGap:
        if classes.minimum > asked.clearance:
            return NetGap(classes.minimum, "the board's least clearance")
        if asked.clearance <= 0:
            return NetGap(TrackGaps().copper, "KiCad's usual clearance")
        return NetGap(asked.clearance, f"the net class {asked.name}")

    return NetGaps(
        nets={shown: gap(classes.asked_for(raw)) for shown, raw in nets.items() if shown},
        bare=gap(classes.of_default),
        hole=others.hole,
        edge=others.edge,
    )
