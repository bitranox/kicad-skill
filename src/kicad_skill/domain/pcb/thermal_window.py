"""Electrolytic capacitors kept in their thermal window after placement (rules 13 and 18).

An aluminium electrolytic's life halves for every 10 C warmer (Cornell Dubilier, Chemi-Con), so the capacitor
makers say to keep heat sources away from it and off the board's other side under it (Nichicon, Chemi-Con). A
bulk capacitor still has to stay near the pin it serves: "no more than one inch away from the power pin"
(Porley). So each electrolytic gets a window: its courtyard at least ``least`` mm from every heat source, and,
when it is a bulk capacitor, its supply pad within ``most`` mm of its pin. No source gives the near edge in mm;
:data:`~kicad_skill.domain.pcb.lint_support.THERMAL_DISTANCE` is an estimate.

A placer that only pulls a capacitor toward its pin (KRT's ``max_mm`` claim) leaves it beside the regulator, and
KRT refuses a minimum by design, so this pass runs after it: an electrolytic outside its window (too near a heat
source, or a bulk one too far from its pin) moves to the free spot nearest where it stood that lies inside, on
the same side, by :meth:`Placer.keep_cool`. One with no such spot stays and is reported; the board lint names
it too (``thermal-distance``, ``decoupling-distance``).

Example:
    >>> from kicad_skill.domain.pcb.roles import derive_roles
    >>> keep_electrolytics_cool("(kicad_pcb)", derive_roles(read_board("(kicad_pcb)"))).moved
    ()
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint_support import BULK_DECOUPLING_WARNING, THERMAL_DISTANCE, natural, polarised_kind
from kicad_skill.domain.pcb.placer import Placer, Tether
from kicad_skill.domain.placement import PlacementError

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["CoolResult", "keep_electrolytics_cool"]


@dataclass(frozen=True)
class CoolResult:
    """The board after the pass.

    Attributes:
        text: the board text, unchanged when nothing moved.
        moved: the electrolytics moved into their window.
        stuck: the electrolytics outside their window with no free spot inside it; they stay where they were.
    """

    text: str
    moved: tuple[str, ...]
    stuck: tuple[str, ...]


def keep_electrolytics_cool(
    text: str,
    roles: Roles,
    *,
    fixed: Collection[str] = (),
    least: float = THERMAL_DISTANCE,
    most: float = BULK_DECOUPLING_WARNING,
) -> CoolResult:
    """Move each electrolytic outside its window into it: too near a heat source, or too far from its pin.

    Args:
        text: the board text.
        roles: the board's roles; ``heat_sources`` and the bulk ``decoupling`` entries are read.
        fixed: parts never moved.
        least: the least courtyard gap to every heat source, mm.
        most: the farthest a bulk capacitor's supply pad may sit from the pin it serves, mm.

    Returns:
        The board and what moved or could not.
    """
    board = read_board(text)
    present = {fp.reference for fp in board.footprints}
    hot = tuple(sorted(roles.heat_sources & present, key=natural))
    if not hot:
        return CoolResult(text, (), ())
    tethers = {
        d.capacitor: Tether(d.supply_pad, f"{d.serves.reference}.{d.serves.pad}", most)
        for d in roles.decoupling
        if d.bulk
    }
    electrolytics = sorted(
        (
            fp.reference
            for fp in board.footprints
            if polarised_kind(fp) == "polarised capacitor" and fp.reference not in roles.heat_sources
        ),
        key=natural,
    )
    placer = Placer(text)
    moved: list[str] = []
    stuck: list[str] = []
    for ref in electrolytics:
        if ref in fixed:
            continue
        try:
            if placer.keep_cool(ref, hot=hot, least=least, tether=tethers.get(ref)):
                moved.append(ref)
        except PlacementError:
            stuck.append(ref)
    return CoolResult(placer.text(), tuple(moved), tuple(stuck))
