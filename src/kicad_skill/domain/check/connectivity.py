"""Whether two netlists describe one circuit: which pins each net joins, net names ignored."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias

from kicad_skill.domain.schematic.netlist import PinRef

if TYPE_CHECKING:
    from kicad_skill.domain.schematic.netlist import Netlist

__all__ = ["ConnectivityDiff", "PinGroup", "connectivity_diff", "pin_groups"]

PinGroup: TypeAlias = frozenset[PinRef]


@dataclass(frozen=True)
class ConnectivityDiff:
    """The pin groups only one side of a comparison has; both empty means one circuit.

    Attributes:
        only_in_a: groups the first netlist joins and the second does not.
        only_in_b: groups the second netlist joins and the first does not.
    """

    only_in_a: frozenset[PinGroup]
    only_in_b: frozenset[PinGroup]

    @property
    def matches(self) -> bool:
        """True when both netlists join exactly the same pins."""
        return not (self.only_in_a or self.only_in_b)


def pin_groups(netlist: Netlist) -> frozenset[PinGroup]:
    """Each net that joins two or more pins, as the set of its ``(reference, pin)`` pairs.

    Net names are dropped on purpose: a schematic tool may rename nets (``N$1``, a label of its
    own), and only which pins are joined decides whether two netlists describe one circuit. A
    pin alone on its net joins nothing, so it forms no group; if it is joined elsewhere, the
    group there differs.

    Example:
        >>> from kicad_skill.domain.schematic.netlist import Netlist
        >>> nets = {"A": frozenset({("R1", "1"), ("C1", "1")}), "B": frozenset({("R1", "2")})}
        >>> sorted(sorted(group) for group in pin_groups(Netlist({}, nets)))
        [[('C1', '1'), ('R1', '1')]]
    """
    return frozenset(members for members in netlist.nets.values() if len(members) > 1)


def connectivity_diff(a: Netlist, b: Netlist) -> ConnectivityDiff:
    """The pin groups only ``a`` has and those only ``b`` has.

    Args:
        a: the reference netlist, such as the one the board was built from.
        b: the netlist to compare, such as one kicad-cli exported from a drawn schematic.

    Returns:
        The difference; :attr:`ConnectivityDiff.matches` is true when there is none.
    """
    groups_a, groups_b = pin_groups(a), pin_groups(b)
    return ConnectivityDiff(only_in_a=groups_a - groups_b, only_in_b=groups_b - groups_a)
