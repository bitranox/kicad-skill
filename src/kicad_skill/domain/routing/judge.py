"""Judge routed placements: the copper a routed board costs, and which grounds get a traced pour before routing.

A placement is judged by routing it for real (the cheap stand-ins, airwire crossings and wire length, did not
predict the routed result on pwm-pump-controller's boards: the THT seed with the most crossings of its round
routed best). Seeds rank by, in order:

1. unconnected items after a zone refill, fewest first;
2. DRC errors, fewest first;
3. copper cost: total track length plus :data:`VIA_MM` per signal via, lowest first (the user's method: a via
   costs about as much as 10 mm of track). A via on a ground net or on a net with a zone of its own (a
   regulator's cooling copper) is part of that copper, not a routing detour, and is not counted.

Before routing, a board with two ground nets or more needs a pour outline for every ground but one (the
remaining one pours over the rest of the board). The one that pours the rest is the ground the power entry
block mostly uses, since that block feeds every other; without a power entry chain it is the ground with the
most pads. A ground the board already has a zone for keeps that zone.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from math import hypot
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_split import Joining, ground_outline
from kicad_skill.domain.pcb.zones import remove_named

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles

__all__ = [
    "VIA_MM",
    "CopperCost",
    "PlacementGrade",
    "SeedKey",
    "copper_cost",
    "parts_outside_pour",
    "seed_key",
    "traced_grounds",
]

#: What one signal via costs, in mm of track.
VIA_MM = 10.0


@dataclass(frozen=True)
class CopperCost:
    """A routed board's copper: track length and signal vias, and the cost they add up to.

    Attributes:
        track_mm: the length of every track, mm.
        signal_vias: vias on nets that are neither a ground nor carry a zone of their own.
    """

    track_mm: float
    signal_vias: int

    @property
    def cost(self) -> float:
        """Track length plus :data:`VIA_MM` per signal via, mm."""
        return self.track_mm + VIA_MM * self.signal_vias


def copper_cost(board: BoardGeometry, grounds: Collection[str]) -> CopperCost:
    """The copper cost of a routed ``board`` (see the module text).

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> text = '(kicad_pcb (segment (start 0 0) (end 3 4) (width 0.25) (layer "F.Cu") (net "A")))'
        >>> copper_cost(read_board(text), ()).track_mm
        5.0
    """
    length = sum(hypot(b.x - a.x, b.y - a.y) for t in board.tracks for a, b in pairwise(t.points))
    zoned = {zone.net for zone in board.zones if zone.net}
    vias = sum(1 for via in board.vias if via.net not in grounds and via.net not in zoned)
    return CopperCost(track_mm=length, signal_vias=vias)


@dataclass(frozen=True)
class PlacementGrade:
    """What a seed's placement left, as the seed ranking reads it after the routing's own counts.

    Attributes:
        floorplan_errors: the errors the placer's own floorplan grade found (unmet proximity claims, a cap beyond
            its decap limit).
        pour_split: a traced pour still cuts another ground's pour in two.
        outside_pour: how many parts of a traced ground sit outside its pour.
    """

    floorplan_errors: int
    pour_split: bool
    outside_pour: int


class SeedKey(NamedTuple):
    """A routed seed's sort key, lower better; the field order is the ranking order (:func:`seed_key`).

    Read a count by its name, never by unpacking: a reader by position takes another count without a sound once the
    ranking order changes.
    """

    unconnected: int
    drc_errors: int
    pour_split: int
    outside_pour: int
    floorplan_errors: int
    cost: float


def seed_key(unconnected: int, drc_errors: int, cost: float, *, grade: PlacementGrade) -> SeedKey:
    """The sort key a routed seed ranks by: fewest unconnected, then fewest DRC errors, then a seed whose traced pour
    cuts no other ground's pour in two, then fewest parts outside their ground's pour, then fewest errors in the
    placer's floorplan grade, then lowest cost.

    A part outside its traced ground's pour has its ground pads reached by tracks only; a routing that connects
    everything that way is still worse than one that keeps the part on its pour. Measured on pwm-pump-controller's
    SMD board (2026-12-14): a ground repair that placed a seed again connected every pad but left the ADC front end
    of five parts off the analog pour, and with no count of it the repair was kept as clean. A split pour comes
    first because it leaves a whole ground in two pieces that only tracks join, where a part off its pour is one
    part's ground reached by a track. The floorplan errors come after both: bringing parts back onto their pour means
    placing the board again, where an error is one distance to shorten.

    Args:
        unconnected: KiCad's unconnected items.
        drc_errors: KiCad's DRC errors.
        cost: track length plus the via cost.
        grade: what the placement left (:class:`PlacementGrade`).

    Example:
        >>> split = seed_key(0, 0, 5.0, grade=PlacementGrade(0, pour_split=True, outside_pour=0))
        >>> min(split, seed_key(0, 0, 9.0, grade=PlacementGrade(0, pour_split=False, outside_pour=2))).outside_pour
        2
    """
    return SeedKey(
        unconnected=unconnected,
        drc_errors=drc_errors,
        pour_split=int(grade.pour_split),
        outside_pour=grade.outside_pour,
        floorplan_errors=grade.floorplan_errors,
        cost=round(cost, 3),
    )


def traced_grounds(board: BoardGeometry, roles: Roles) -> tuple[str, ...]:
    """The ground nets that need a traced pour outline before routing (see the module text), in name order."""
    zoned = {zone.net for zone in board.zones if zone.net}
    if not roles.grounds:
        return ()
    entry = roles.blocks.get(roles.power_entry[0], "") if roles.power_entry else ""
    counts: Counter[str] = Counter()
    for fp in board.footprints:
        if entry and roles.blocks.get(fp.reference, "") != entry:
            continue
        counts.update(pad.net for pad in fp.pads if pad.net in roles.grounds)
    rest = counts.most_common(1)[0][0] if counts else min(roles.grounds)
    return tuple(sorted(net for net in roles.grounds if net != rest and net not in zoned))


def parts_outside_pour(text: str, roles: Roles) -> tuple[str, ...]:
    """The parts of a traced ground that its pour leaves out, their ground pads reached by tracks only.

    Each traced ground's outline is traced again from where its parts stand now (:func:`ground_outline`), so the
    count follows a part that moved; the board's own zones are not read for it.

    Args:
        text: the board's text.
        roles: its roles, which name its ground nets.

    Returns:
        The references, each once, in the order the outlines name them; empty on a board with one ground.
    """
    grounds = frozenset(roles.grounds)
    # A `place` outline is place-auto's own trace of a ground, not a zone the user drew: read with it, that ground
    # counts as zoned and is never traced, so no part would ever be found outside its pour on a placed board.
    bare = read_board(remove_named(text, ["place"]))
    geo = read_board(text)
    outlines = [ground_outline(geo, net, others=grounds - {net}, join=Joining()) for net in traced_grounds(bare, roles)]
    return tuple(dict.fromkeys(ref for outline in outlines for ref in (*outline.left_out, *outline.apart)))
