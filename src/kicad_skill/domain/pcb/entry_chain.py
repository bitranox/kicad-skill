"""The power entry chain: the nets between a supply pin and the edge connector that feeds it.

Power comes in at a connector and passes a fuse, a reverse-polarity diode, a ferrite bead or an inductor before it
reaches a regulator's input. Those parts' pins are passive, so the nets between them are no supply nets to
:mod:`kicad_skill.domain.pcb.roles`, which reads pin types. They carry the whole input current all the same, so a
caller that treats supply nets specially (wider tracks) needs them too.

The walk starts at every supply net and steps through a part whose reference is a fuse (``F``), a diode (``D``), an
inductor (``L``) or a ferrite bead (``FB``) and whose pads sit on exactly two nets, neither of them ground. A resistor
is never stepped through: a pull-up from a supply to a terminal pin would make that signal a supply. A path counts
when it ends at a net with a pad of an edge connector (``Roles.edge_connectors``); a branch that reaches none adds
nothing, and a pin header is no edge connector.

Every simple path counts, not only the first the search meets, so a net on a longer path to the connector belongs to
the chain although a shorter path reaches the connector too. Simple paths multiply on a dense mesh of series parts, so
the search stops after ``max_steps`` net visits in all and returns what it found by then.

Example:
    >>> chain = EntryChain(supply="VIN", connector="J1", parts=("F1", "D1"), nets=("VIN_RAW", "VIN_FUSED"))
    >>> chain.nets
    ('VIN_RAW', 'VIN_FUSED')
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["DEFAULT_MAX_STEPS", "EntryChain", "entry_chains"]

#: Net visits the search makes at most, over all supply nets together.
DEFAULT_MAX_STEPS = 10_000

#: Fuse, diode, inductor, ferrite bead: the parts power passes in series on its way in.
_SERIES = re.compile(r"(?:F|D|L|FB)\d+")

#: A part passes power on in series when its pads sit on two nets: in on one, out on the other.
_IN_SERIES = 2


@dataclass(frozen=True)
class EntryChain:
    """One path of the power entry chain, from an edge connector to a supply net.

    Attributes:
        supply: the supply net the path ends at.
        connector: the edge connector it starts at.
        parts: the series parts along it, the connector's side first.
        nets: the nets of the path, the connector's net first; the supply net is not among them.
    """

    supply: str
    connector: str
    parts: tuple[str, ...]
    nets: tuple[str, ...]


@dataclass(frozen=True)
class _Graph:
    """The nets series parts join, and the edge connectors on each net."""

    steps: dict[str, list[tuple[str, str]]]
    connectors: dict[str, list[str]]


def _graph(board: BoardGeometry, roles: Roles) -> _Graph:
    nets_of = {fp.reference: frozenset(p.net for p in fp.pads if p.net) for fp in board.footprints}
    steps: dict[str, list[tuple[str, str]]] = defaultdict(list)
    connectors: dict[str, list[str]] = defaultdict(list)
    for ref in sorted(nets_of):
        nets = nets_of[ref]
        if ref in roles.edge_connectors:
            for net in sorted(nets):
                connectors[net].append(ref)
        elif _SERIES.fullmatch(ref) and len(nets) == _IN_SERIES and not nets & roles.grounds:
            first, second = sorted(nets)
            steps[first].append((ref, second))
            steps[second].append((ref, first))
    return _Graph(steps=steps, connectors=connectors)


def entry_chains(board: BoardGeometry, roles: Roles, *, max_steps: int = DEFAULT_MAX_STEPS) -> tuple[EntryChain, ...]:
    """Every path from a supply net through series parts to an edge connector.

    Args:
        board: the board read by :func:`kicad_skill.domain.pcb.geometry.read_board`.
        roles: its roles; ``supply_pins``, ``grounds`` and ``edge_connectors`` are read.
        max_steps: net visits the search makes at most, over all supply nets together.

    Returns:
        One chain per path, in search order; parallel parts give one chain each.

    Examples:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> from kicad_skill.domain.pcb.roles import derive_roles
        >>> empty = read_board('(kicad_pcb (version 20260206) (gr_rect (start 0 0) (end 9 9) (layer "Edge.Cuts")))')
        >>> entry_chains(empty, derive_roles(empty))
        ()
    """
    graph = _graph(board, roles)
    found: list[EntryChain] = []
    budget = max_steps
    for supply in sorted({pin.net for pin in roles.supply_pins} - roles.grounds):
        stack: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [(supply, (supply,), ())]
        while stack and budget > 0:
            budget -= 1
            net, path, parts = stack.pop()
            if len(path) > 1:
                found.extend(EntryChain(supply, c, parts[::-1], path[:0:-1]) for c in graph.connectors.get(net, ()))
            stack.extend((nxt, (*path, nxt), (*parts, ref)) for ref, nxt in graph.steps.get(net, ()) if nxt not in path)
    return tuple(found)
