"""Turn parts half a turn where that untangles the airwires (plan 5b): fewer crossings before routing.

:func:`plan_untangle` works on pad positions only and decides which parts to turn by 180 degrees
about their courtyard centre (:meth:`Placer.untangle <kicad_skill.domain.pcb.placer.Placer.untangle>`
then turns them in the board text). A half turn about the courtyard centre keeps the courtyard where
it was, so it never makes a new overlap; it only swaps where the part's pads sit.

* **Candidates**: the parts asked for (every part by default), less locked parts, the roles' edge
  connectors, mounting holes, parts without pads and the caller's ``fixed`` list.
* **Order**: each pass takes the candidates by how many crossings their airwires take part in, most
  first, then by reference, so the same board always gives the same result.
* **Keeping a turn**: only when the crossings drop, or stay the same while the total airwire length
  drops; a tie in both is never kept, so a pass that keeps nothing ends the search.
* **Decoupling (rule 12)**: a turn is undone when a small decoupling capacitor whose supply pad
  faced the pin it serves would stop facing it, whether the capacitor or its IC is the part turned.
* **Nets counted**: ground nets are left out by default (they reach a pour, not a track): the roles'
  grounds and every net :func:`~kicad_skill.domain.pcb.roles.is_ground_net` names. ``exclude`` replaces
  that set.

Turning an IC can move its analog pins away from the analog side (rule 7), and turning a diode or a
polarised capacitor can break "polarity marks one way" (rule 28): the result lists both kinds apart
for a person to look at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from math import hypot
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.lint_support import is_hole, natural, polarised_kind
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.ratsnest import Airwire, airwires, crossing_pairs
from kicad_skill.domain.pcb.roles import is_ground_net

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Decoupling, Roles

__all__ = ["UntangleResult", "UntangleScope", "ground_nets", "plan_untangle"]

_IC = re.compile(r"(U|IC)\d+")
_TRANSISTOR = re.compile(r"Q\d+")
_LENGTH_EPSILON = 1e-6


@dataclass(frozen=True)
class UntangleResult:
    """What :func:`plan_untangle` found.

    Attributes:
        crossings_before: airwire crossings before any turn.
        crossings_after: after the kept turns.
        length_before: total airwire length before, mm.
        length_after: after, mm.
        turned: every part turned half a turn, in reference order.
        review_ics: the turned ICs (rule 7: analog pins may now face away from the analog side).
        review_polarised: the turned diodes, LEDs, polarised capacitors and transistors (rule 28).
        undone: parts whose turn lowered the count but was undone because a decoupling capacitor would
            stop facing its pin (rule 12).
        passes: how many passes ran, the last one keeping nothing.
        excluded_nets: the nets left out of the count.
    """

    crossings_before: int
    crossings_after: int
    length_before: float
    length_after: float
    turned: tuple[str, ...]
    review_ics: tuple[str, ...]
    review_polarised: tuple[str, ...]
    undone: tuple[str, ...]
    passes: int
    excluded_nets: tuple[str, ...]


@dataclass(frozen=True)
class UntangleScope:
    """Which parts :func:`plan_untangle` may turn and which nets it counts.

    Attributes:
        refs: the parts that may turn; every part when ``None``.
        fixed: parts that never turn.
        exclude: the nets left out of the count; :func:`ground_nets` when ``None``.
    """

    refs: frozenset[str] | None = None
    fixed: frozenset[str] = frozenset()
    exclude: frozenset[str] | None = None


@dataclass(frozen=True)
class _Pad:
    number: str
    net: str
    centre: Point


@dataclass(frozen=True)
class _Score:
    crossings: int
    length: float
    wires: tuple[Airwire, ...]
    pairs: tuple[tuple[int, int], ...]

    def beats(self, other: _Score) -> bool:
        if self.crossings != other.crossings:
            return self.crossings < other.crossings
        return self.length < other.length - _LENGTH_EPSILON


def ground_nets(board: BoardGeometry, roles: Roles | None = None) -> frozenset[str]:
    """The nets :func:`plan_untangle` leaves out by default: the roles' grounds and every net named as ground."""
    named = {pad.net for fp in board.footprints for pad in fp.pads if pad.net and is_ground_net(pad.net)}
    return frozenset(named | (roles.grounds if roles is not None else set()))


class _State:
    """Every part's pads where they are now, and the score of that."""

    def __init__(self, board: BoardGeometry, exclude: frozenset[str]) -> None:
        self.exclude = exclude
        self.order = [fp.reference for fp in board.footprints]
        self.pads: dict[str, tuple[_Pad, ...]] = {
            fp.reference: tuple(_Pad(p.number, p.net, p.centre) for p in fp.pads) for fp in board.footprints
        }

    def score(self, pads: Mapping[str, tuple[_Pad, ...]] | None = None) -> _Score:
        layout = pads if pads is not None else self.pads
        nets: dict[str, list[Point]] = {}
        for ref in self.order:
            for pad in layout[ref]:
                if pad.net and pad.net not in self.exclude and not pad.net.startswith("unconnected-"):
                    nets.setdefault(pad.net, []).append(pad.centre)
        wires = tuple(airwires({net: points for net, points in nets.items() if len(points) > 1}))
        pairs = tuple(crossing_pairs(wires))
        return _Score(len(pairs), sum(w.length for w in wires), wires, pairs)

    def turned(self, ref: str, pivot: Point) -> dict[str, tuple[_Pad, ...]]:
        flipped = tuple(
            _Pad(p.number, p.net, Point(2 * pivot.x - p.centre.x, 2 * pivot.y - p.centre.y)) for p in self.pads[ref]
        )
        return {**self.pads, ref: flipped}


def _involvement(state: _State, score: _Score) -> dict[str, int]:
    """How many crossings each part's airwires take part in."""
    owner: dict[tuple[str, float, float], set[str]] = {}
    for ref, pads in state.pads.items():
        for pad in pads:
            owner.setdefault((pad.net, round(pad.centre.x, 6), round(pad.centre.y, 6)), set()).add(ref)
    counts: dict[str, int] = {}
    for i, j in score.pairs:
        refs: set[str] = set()
        for wire in (score.wires[i], score.wires[j]):
            for end in (wire.start, wire.end):
                refs |= owner.get((wire.net, round(end.x, 6), round(end.y, 6)), set())
        for ref in refs:
            counts[ref] = counts.get(ref, 0) + 1
    return counts


def _facing(pads: Mapping[str, tuple[_Pad, ...]], dec: Decoupling) -> bool | None:
    """The capacitor's supply pad is nearer the pin than its ground pad; ``None`` when a pad is missing."""
    by_number = {p.number: p.centre for p in pads.get(dec.capacitor, ())}
    pin = next((p.centre for p in pads.get(dec.serves.reference, ()) if p.number == dec.serves.pad), None)
    supply, ground = by_number.get(dec.supply_pad), by_number.get(dec.ground_pad)
    if pin is None or supply is None or ground is None:
        return None
    return hypot(ground.x - pin.x, ground.y - pin.y) > hypot(supply.x - pin.x, supply.y - pin.y)


def _breaks_facing(
    roles: Roles, ref: str, before: Mapping[str, tuple[_Pad, ...]], after: Mapping[str, tuple[_Pad, ...]]
) -> bool:
    for dec in roles.decoupling:
        if dec.bulk or ref not in {dec.capacitor, dec.serves.reference}:
            continue
        if _facing(before, dec) and _facing(after, dec) is False:
            return True
    return False


def _candidates(board: BoardGeometry, roles: Roles, refs: Collection[str] | None, fixed: Collection[str]) -> list[str]:
    keep: list[str] = []
    for fp in board.footprints:
        if refs is not None and fp.reference not in refs:
            continue
        if fp.locked or fp.reference in roles.edge_connectors or is_hole(fp) or fp.reference in fixed:
            continue
        if fp.pads:
            keep.append(fp.reference)
    return keep


def plan_untangle(
    board: BoardGeometry,
    roles: Roles,
    *,
    pivots: Mapping[str, Point],
    scope: UntangleScope | None = None,
) -> UntangleResult:
    """Which parts to turn half a turn, and the crossings before and after (see the module text).

    Args:
        board: the board as it stands.
        roles: the parts' roles: edge connectors, grounds and decoupling come from them.
        pivots: each part's courtyard centre, which a half turn keeps in place.
        scope: which parts may turn and which nets count; :class:`UntangleScope` by default.

    Returns:
        The parts to turn and what that does to the crossings and the airwire length.
    """
    chosen = scope or UntangleScope()
    left_out = frozenset(chosen.exclude) if chosen.exclude is not None else ground_nets(board, roles)
    state = _State(board, left_out)
    start = state.score()
    current = start
    candidates = _candidates(board, roles, chosen.refs, chosen.fixed)
    flips: dict[str, int] = {}
    undone: set[str] = set()
    passes = 0
    while True:
        passes += 1
        involved = _involvement(state, current)
        kept = False
        for ref in sorted(candidates, key=lambda r: (-involved.get(r, 0), natural(r))):
            trial = state.turned(ref, pivots[ref])
            score = state.score(trial)
            if not score.beats(current):
                continue
            if _breaks_facing(roles, ref, state.pads, trial):
                undone.add(ref)
                continue
            state.pads, current, kept = trial, score, True
            flips[ref] = flips.get(ref, 0) + 1
        if not kept:
            break
    turned = tuple(sorted((ref for ref, n in flips.items() if n % 2), key=natural))
    views = {fp.reference: fp for fp in board.footprints}
    return UntangleResult(
        crossings_before=start.crossings,
        crossings_after=current.crossings,
        length_before=round(start.length, 6),
        length_after=round(current.length, 6),
        turned=turned,
        review_ics=tuple(ref for ref in turned if _IC.fullmatch(ref)),
        review_polarised=tuple(
            ref for ref in turned if polarised_kind(views[ref]) is not None or _TRANSISTOR.fullmatch(ref)
        ),
        undone=tuple(sorted(undone - set(turned), key=natural)),
        passes=passes,
        excluded_nets=tuple(sorted(left_out)),
    )
