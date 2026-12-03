"""A board house's manufacturing limits, and the KiCad custom design rules written from them.

:data:`JLCPCB` holds JLCPCB's limits (Economic PCBA). Their published 2-layer, 1.6 mm FR4 capabilities
(https://jlcpcb.com/capabilities/pcb-capabilities, read 2026-12-03) are the floor; the values here
keep a margin above it, because a board built right at the floor is the one that fails.

    rule                         JLCPCB min      here
    track width / spacing        0.10            0.15
    via drill / diameter         0.15 / 0.25     0.30 / 0.60 (via annular 0.15)
    PTH annular ring             0.18 (rec 0.25) 0.25
    NPTH hole                    0.50            0.50
    hole to hole (pads)          0.45            0.50
    PTH hole to other copper     0.28 (rec 0.35) 0.30
    copper to board edge         0.20            0.30
    solder mask web              0.10            0.10
    silkscreen line / text       0.15 / 1.0      0.15 / 1.0
    silkscreen to pad            0.15            0.15

KiCad's board settings cannot tell a part's pad from a thermal via inside a heatsink pad, so the
per-kind rules live in the project's custom rules file (``<board>.kicad_dru``), written by
:func:`dru_text`. Silkscreen line width has no DRC constraint in KiCad; whatever builds the board
has to raise thin lines itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

__all__ = ["JLCPCB", "PRESETS", "FabRules", "dru_text"]


@dataclass(frozen=True)
class FabRules:
    """One board house's limits in mm, each kept with a margin above the house's own floor."""

    name: str
    track_min: float
    clearance_min: float
    via_drill_min: float
    via_diameter_min: float
    via_annular_min: float
    pth_annular_min: float
    small_hole_max: float  # plated holes up to this drill are vias, even when they are pads
    npth_min: float
    hole_to_hole_min: float
    hole_clearance_min: float
    copper_edge_min: float
    mask_web_min: float
    silk_line_min: float
    silk_text_height_min: float
    silk_text_thickness_min: float
    silk_clearance_min: float


JLCPCB = FabRules(
    name="JLCPCB",
    track_min=0.15,
    clearance_min=0.15,
    via_drill_min=0.3,
    via_diameter_min=0.6,
    via_annular_min=0.15,
    pth_annular_min=0.25,
    small_hole_max=0.5,
    npth_min=0.5,
    hole_to_hole_min=0.5,
    hole_clearance_min=0.3,
    copper_edge_min=0.3,
    mask_web_min=0.1,
    silk_line_min=0.15,
    silk_text_height_min=1.0,
    silk_text_thickness_min=0.15,
    silk_clearance_min=0.15,
)


#: Every preset by its lower-case name.
PRESETS = MappingProxyType({"jlcpcb": JLCPCB})


def dru_text(rules: FabRules) -> str:
    """KiCad custom design rules (a ``.kicad_dru``) for what the board settings cannot express per kind of hole.

    Example:
        >>> dru_text(JLCPCB).splitlines()[0]
        '(version 1)'
    """
    small = f"{rules.small_hole_max}mm"
    pth = "A.Type == 'Pad' && A.Pad_Type == 'Through-hole'"
    return f"""(version 1)

(rule "{rules.name}: PTH pad annular ring"
  (condition "{pth} && A.Hole_Size_X > {small}")
  (constraint annular_width (min {rules.pth_annular_min}mm)))

(rule "{rules.name}: small plated holes are vias (thermal vias in a pad)"
  (condition "{pth} && A.Hole_Size_X <= {small}")
  (constraint annular_width (min {rules.via_annular_min}mm)))

(rule "{rules.name}: via annular ring"
  (condition "A.Type == 'Via'")
  (constraint annular_width (min {rules.via_annular_min}mm)))

(rule "{rules.name}: NPTH hole"
  (condition "A.Type == 'Pad' && A.Pad_Type == 'NPTH, mechanical'")
  (constraint hole_size (min {rules.npth_min}mm)))
"""
