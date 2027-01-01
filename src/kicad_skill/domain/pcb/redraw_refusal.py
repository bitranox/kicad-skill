"""Why a drawing is no answer: the nets without a way, what bars their pads, and the nets whose tracks touch.

Where the nets of a board ask for different clearances, one that asks for more than the least can be what leaves no way.
It is told then with the net class it comes from, as a fact and not as the proven cause.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import on_layer
from kicad_skill.domain.pcb.redraw_problem import Bars
from kicad_skill.domain.pcb.zones import COPPER_LAYERS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.net_gaps import NetGap
    from kicad_skill.domain.pcb.pads import PadView
    from kicad_skill.domain.pcb.redraw_problem import Obstacle, RedrawProblem

__all__ = ["barred_pads", "unfinished"]

#: So many clearances of other copper are told of a net at most.
_MOST_TOLD = 3


def barred_pads(problem: RedrawProblem, net: str) -> tuple[str, ...]:
    """The pads of ``net`` whose middle no track of its width can reach, each with what bars it.

    A pad in the bare copper round a screw hole is the usual one: a screw head would join it to the ground there.
    """
    half = next(one.width for one in problem.nets if one.name == net) / 2
    parts = read_board(problem.kept.text).footprints
    pads = [(f"{part.reference}.{pad.number}", pad) for part in parts for pad in part.pads if pad.net == net]
    standing = [one for one in problem.facing(net) if one.bars is not Bars.VIAS]
    own = problem.gaps.of(net).clearance
    barred = ((name, _bars(standing, pad, half)) for name, pad in pads)
    return tuple(f"pad {name} lies in {one.name}{_wider(one.asks, own)}" for name, one in barred if one is not None)


def _wider(asks: NetGap | None, own: float) -> str:
    """What copper that ``asks`` for more than the net's ``own`` clearance keeps to it; ``""`` for no more."""
    return f", which keeps {_told(asks)}" if asks is not None and asks.clearance > own else ""


def _told(gap: NetGap) -> str:
    return f"{gap.clearance:g} mm ({gap.asked_by})"


def _bars(standing: Sequence[Obstacle], pad: PadView, half: float) -> Obstacle | None:
    """What keeps a track off the middle of ``pad`` on every layer it is on; ``None`` when one is free."""
    first: Obstacle | None = None
    for number, layer in enumerate(COPPER_LAYERS):
        if not on_layer(pad.layers, layer):
            continue
        near = (
            one for one in standing if one.layer == number and one.shape.distance(pad.centre) < one.shape.gap + half
        )
        found = next(near, None)
        if found is None:
            return None
        first = first or found
    return first


def _why(problem: RedrawProblem, net: str) -> str:
    """What is known of a ``net`` without a way, in brackets; ``""`` for nothing."""
    own, pads = problem.gaps.of(net), barred_pads(problem, net)
    told = [f"it keeps {_told(own)}"] if own.clearance > problem.gaps.least else []
    if not pads:
        asked = {one.asks for one in problem.facing(net) if one.asks is not None and one.asks.clearance > own.clearance}
        most = sorted(asked, key=lambda gap: (-gap.clearance, gap.asked_by))[:_MOST_TOLD]
        told += [f"other copper keeps {_told(gap)}" for gap in most]
    return f" ({'; '.join(told + list(pads))})" if told or pads else ""


def _between(problem: RedrawProblem, one: str, other: str) -> str:
    """The clearance of two nets and what asks for it, in brackets; ``""`` where every net asks for that much."""
    gap = max(problem.gaps.of(one), problem.gaps.of(other), key=lambda gap: gap.clearance)
    return f" ({_told(gap)} between them)" if gap.clearance > problem.gaps.least else ""


def unfinished(problem: RedrawProblem, missing: Sequence[str], touching: Sequence[tuple[str, str]]) -> str:
    """Why a drawing with nets ``missing`` a way and pairs of nets ``touching`` is not used; ``""`` when neither is."""
    told: list[str] = []
    if missing:
        told.append(f"no way was found for {', '.join(f'{net}{_why(problem, net)}' for net in missing)}")
    told += [f"the tracks of {one} and {other} still touch{_between(problem, one, other)}" for one, other in touching]
    return "; ".join(told)
