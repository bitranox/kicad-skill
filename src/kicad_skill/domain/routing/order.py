"""The order ``route all`` routes a board in: supply first, then signals, ground last through its pour (plan 5d).

The nets fall into three groups:

* **supply**: every net of a power entry part (``Roles.power_entry``: connector, fuse, diodes, input
  capacitors, regulator, the regulator's output included) and every net a bulk capacitor
  (``Decoupling.bulk``, 10 uF and up) decouples, ground left out. Routed first, while the board is still
  empty, so they take the short direct paths, at their ``--power-net`` width, or ``supply_width``
  where no pattern matches.
* **ground**: the roles' grounds and every net named as ground. Never routed with the rest: after
  the signals, their pours are drawn and filled, and only the ground pads the pour left unconnected
  are routed, each ground net in a pass of its own with every other ground's pour fenced off. Where
  :attr:`OrderRequest.ground_neck` allows it, a ground net that pass leaves open is routed once more,
  narrowed only where the wide track cannot pass, down to the board's own minimums.
* **signal**: every other net with two pads or more.

:func:`order_runs` gives the ``route.py`` argument lists of the first two passes; :func:`ground_run`
the one of a ground pass. A pass with no nets is left out: KiCadRoutingTools exits 1 on an empty
selection.

Example:
    >>> nets = NetGroups(supply=("VIN",), signal=("A", "B"), ground=("GND",))
    >>> [run[:3] for run in order_runs(nets, RouteRules(), supply_width=0.6)]
    [('--nets', 'VIN', '--power-nets'), ('--nets', 'A', 'B')]
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles, is_ground_net
from kicad_skill.domain.pcb.zones import PourRules
from kicad_skill.domain.routing.rules import Escalation, PowerNet, RouteRules, krt_name, krt_rule_args

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.schematic.netlist import Netlist

__all__ = ["SUPPLY_WIDTH", "NetGroups", "OrderRequest", "ground_run", "item_nets", "net_groups", "order_runs"]

#: The width supply and ground tracks are routed at when no ``--power-net`` pattern names them, mm.
SUPPLY_WIDTH = 0.6

_BRACKETED = re.compile(r"\[([^\]]+)\]")


@dataclass(frozen=True)
class OrderRequest:
    """What an ordered ``route all`` routes with.

    Attributes:
        rules: the route rules (sizes, power-net widths, rip-up, escalation).
        supply_width: the width of supply and ground tracks no power-net pattern names, mm.
        pour: the pours' settings.
        given: the roles only the caller knows (heat parts, the power entry chain).
        netlist: the board's netlist, whose sheet paths name each part's block; ``None`` when the board carries them.
        ground_neck: route a ground net the ground pass left open once more, letting the track narrow
            where the supply width cannot pass (KiCadRoutingTools' ``--escalation board``: down to the
            board's own minimums); off, every size stays exact and such a pad stays unconnected.
    """

    rules: RouteRules = field(default_factory=RouteRules)
    supply_width: float = SUPPLY_WIDTH
    pour: PourRules = field(default_factory=PourRules)
    given: GivenRoles | None = None
    netlist: Netlist | None = None
    ground_neck: bool = False

    def roles(self, board: BoardGeometry) -> Roles:
        """``board``'s roles from the board, the caller's roles and the netlist: as every command that takes a
        roles file and a netlist derives them for the placement it judges or reports."""
        return derive_roles(board, netlist=self.netlist, given=self.given)


@dataclass(frozen=True)
class NetGroups:
    """A board's nets by routing pass: supply, signal and ground, each sorted."""

    supply: tuple[str, ...]
    signal: tuple[str, ...]
    ground: tuple[str, ...]


def net_groups(board: BoardGeometry, roles: Roles) -> NetGroups:
    """The board's nets in the three groups of the module text."""
    pads: dict[str, int] = {}
    for fp in board.footprints:
        for pad in fp.pads:
            if pad.net:
                pads[pad.net] = pads.get(pad.net, 0) + 1
    ground = {net for net in pads if is_ground_net(net)} | set(roles.grounds)
    chain = set(roles.power_entry)
    supply = {pad.net for fp in board.footprints if fp.reference in chain for pad in fp.pads if pad.net}
    supply |= {dec.net for dec in roles.decoupling if dec.bulk}
    supply -= ground
    signal = {net for net, count in pads.items() if count > 1} - supply - ground
    return NetGroups(
        supply=tuple(sorted(n for n in supply if pads.get(n, 0) > 1)),
        signal=tuple(sorted(signal)),
        ground=tuple(sorted(n for n in ground if n in pads)),
    )


def _widths(nets: Iterable[str], rules: RouteRules, width: float) -> RouteRules:
    """``rules`` with every net no ``--power-net`` pattern matches given ``width``."""
    unmatched = [net for net in nets if not any(fnmatchcase(net, p.pattern) for p in rules.power_nets)]
    return replace(rules, power_nets=(*rules.power_nets, *(PowerNet(net, width) for net in unmatched)))


def _run(nets: Sequence[str], rules: RouteRules) -> tuple[str, ...]:
    return ("--nets", *(krt_name(net) for net in nets), *krt_rule_args(rules))


def order_runs(
    nets: NetGroups, rules: RouteRules, *, supply_width: float = SUPPLY_WIDTH
) -> tuple[tuple[str, ...], ...]:
    """The supply pass (wide) and the signal pass, each left out when it has no nets."""
    runs: list[tuple[str, ...]] = []
    if nets.supply:
        runs.append(_run(nets.supply, _widths(nets.supply, rules, supply_width)))
    if nets.signal:
        runs.append(_run(nets.signal, rules))
    return tuple(runs)


def ground_run(
    net: str, rules: RouteRules, *, supply_width: float = SUPPLY_WIDTH, neck: bool = False
) -> tuple[str, ...]:
    """The pass that routes the pads of ground ``net`` its pour left unconnected, at the supply width.

    With ``neck`` the track may narrow, where the width cannot pass, down to the board's own minimums.
    """
    chosen = replace(rules, escalation=Escalation.BOARD) if neck else rules
    return _run((net,), _widths((net,), chosen, supply_width))


def item_nets(descriptions: Iterable[str]) -> frozenset[str]:
    """The nets KiCad names in DRC item descriptions, in brackets (``Pad 4 [GNDD] of U2``).

    The words around the brackets follow KiCad's language; the bracketed net name does not.

    Example:
        >>> sorted(item_nets(["Pad 4 [GNDD] von U2 auf F.Cu", "Zone [GNDA] auf B.Cu"]))
        ['GNDA', 'GNDD']
    """
    return frozenset(found for text in descriptions for found in _BRACKETED.findall(text))
