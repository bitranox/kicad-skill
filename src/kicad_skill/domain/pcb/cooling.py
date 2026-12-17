"""Cooling copper for heat parts, laid out from where each part stands now (rule 17, plan 5b and 5d).

A heat part (``Roles.heat_sources``) sheds heat through the copper on its tab. Its cooling copper is
always laid out anew from its present position and angle, never carried over from an earlier spot or
turn:

* **Tab pad**: the part's largest pad on a net.
* **Tab side**: from the middle of its other pads towards the tab pad, along the nearer axis.
* **Area**: a box that starts at the tab pad and grows in 0.5 mm steps forwards (the tab side) and to
  both sides, never back over the pins, until it holds the target area or every step would come
  within the clearance of a pad of another net or of the part's own other pads, or of the board edge.
  It may reach under another part's body: copper there touches nothing. An electrolytic capacitor's body
  stops it like a pad of another net, though, its pads on the tab's net included (rule 18). The target is half of rule
  17's largest tabled area per layer: the copper of the tab's net on the other layer, joined by the
  vias, counts too.
* **Copper**: one zone of the tab's net per copper layer over that box, joining its pads solidly (no
  relief spokes), above the ground pours in priority; and the tab pad itself set to a solid zone
  connection.
* **Thermal vias**: a grid of vias of the tab's net in the tab pad and around it (up to ``via_reach``
  past its edge), inside the box, clear of every other pad; none when the footprint brings its own
  (more than one plated hole on the tab's net, as a heatsink footprint has).
* **Keep-out**: before anything is routed, a rule area over the box keeps every track out of it
  (vias stay allowed, the thermal vias among them), so no signal cuts the copper in two.

:func:`thermal_resistance` estimates the junction-to-air resistance from the copper area with rule 17's
table, for the packages it has one for (TO-252); other packages get no estimate.

Example:
    >>> round(thermal_resistance("Package_TO_SOT_SMD:TO-252-2", 194.0) or 0, 1)
    60.0
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from math import ceil, floor, log
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.lint_support import polarised_kind
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, Connection, PourRules, ZoneShape, keepout_item, zone_item
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.pads import PadView

__all__ = [
    "COOLING_PRIORITY",
    "RULE17_TABLES",
    "Cooling",
    "CoolingRules",
    "cooling_layout",
    "cooling_zones",
    "keepout_items",
    "solid_pad",
    "thermal_resistance",
    "via_items",
]

#: Rule 17's tables: package keyword, then (copper mm2, C/W) pairs, the minimum pad first.
RULE17_TABLES: dict[str, tuple[tuple[float, float], ...]] = {
    "TO-252": ((0.0, 103.0), (194.0, 60.0), (645.0, 47.0)),
}

#: The cooling zones lie above the ground pours (priority 0, a traced one 1) so their copper is never knocked out.
COOLING_PRIORITY = 2

_STEP = 0.5
_NAMED = 2  # a list's leading atoms: its keyword, then its name or number
_EPSILON = 1e-6


@dataclass(frozen=True)
class CoolingRules:
    """How cooling copper is laid out, mm and mm2.

    Attributes:
        target_area: the copper wanted per layer (half of rule 17's 645 mm2: both layers count).
        clearance: from another part's courtyard and the part's own other pads.
        edge: from the board edge.
        via_size: a thermal via's copper diameter.
        via_drill: its hole.
        via_pitch: the grid the thermal vias sit on.
        via_reach: how far past the tab pad's edge thermal vias go.
    """

    target_area: float = 322.5
    clearance: float = 0.5
    edge: float = 0.5
    via_size: float = 0.6
    via_drill: float = 0.3
    via_pitch: float = 1.2
    via_reach: float = 2.5


@dataclass(frozen=True)
class Cooling:
    """One heat part's cooling copper: its tab pad, the pad's centre and net, the box, the thermal vias."""

    reference: str
    footprint: str
    tab_pad: str
    net: str
    box: Box
    vias: tuple[Point, ...]
    tab_centre: Point

    @property
    def area(self) -> float:
        """The box's area, mm2 (per layer)."""
        return self.box.width * self.box.height


def _pad_box(pad: PadView) -> Box:
    return Box.around(pad.outline.points)


def _tab(fp: FootprintView) -> PadView | None:
    netted = [pad for pad in fp.pads if pad.net]
    if not netted:
        return None
    return max(netted, key=lambda pad: (_pad_box(pad).width * _pad_box(pad).height, pad.number))


def _direction(fp: FootprintView, tab: PadView) -> tuple[float, float]:
    others = [pad.centre for pad in fp.pads if pad is not tab and pad.number != tab.number]
    if not others:
        middle = fp.courtyard_box.centre
    else:
        middle = Point(sum(p.x for p in others) / len(others), sum(p.y for p in others) / len(others))
    dx, dy = tab.centre.x - middle.x, tab.centre.y - middle.y
    if abs(dx) >= abs(dy):
        return (1.0 if dx >= 0 else -1.0, 0.0)
    return (0.0, 1.0 if dy >= 0 else -1.0)


def _apart(first: Box, second: Box, gap: float) -> bool:
    return (
        first.x1 + gap <= second.x0 + _EPSILON
        or second.x1 + gap <= first.x0 + _EPSILON
        or first.y1 + gap <= second.y0 + _EPSILON
        or second.y1 + gap <= first.y0 + _EPSILON
    )


@dataclass(frozen=True)
class _Room:
    obstacles: tuple[Box, ...]
    pads: tuple[Box, ...]
    board: Box | None
    rules: CoolingRules

    def free(self, box: Box) -> bool:
        if self.board is not None:
            inner = self.board
            edge = self.rules.edge
            if box.x0 < inner.x0 + edge - _EPSILON or box.x1 > inner.x1 - edge + _EPSILON:
                return False
            if box.y0 < inner.y0 + edge - _EPSILON or box.y1 > inner.y1 - edge + _EPSILON:
                return False
        gap = self.rules.clearance
        return all(_apart(box, other, gap) for other in (*self.obstacles, *self.pads))


def _grown(box: Box, side: str) -> Box:
    x0, y0, x1, y1 = box.x0, box.y0, box.x1, box.y1
    if side == "x0":
        x0 -= _STEP
    elif side == "x1":
        x1 += _STEP
    elif side == "y0":
        y0 -= _STEP
    else:
        y1 += _STEP
    return Box(x0, y0, x1, y1)


def _sides(direction: tuple[float, float]) -> tuple[str, ...]:
    """The box sides that may grow: forwards first, then the two sides; never back over the pins."""
    if direction[0]:
        return ("x1" if direction[0] > 0 else "x0", "y0", "y1")
    return ("y1" if direction[1] > 0 else "y0", "x0", "x1")


def _grow_box(start: Box, direction: tuple[float, float], room: _Room) -> Box:
    box = start
    target = room.rules.target_area
    growing = list(_sides(direction))
    while growing and box.width * box.height < target - _EPSILON:
        for side in list(growing):
            bigger = _grown(box, side)
            if room.free(bigger):
                box = bigger
            else:
                growing.remove(side)
            if box.width * box.height >= target - _EPSILON:
                break
    return box


def _vias(box: Box, tab: Box, room: _Room) -> tuple[Point, ...]:
    rules = room.rules
    inset = rules.via_size / 2 + _EPSILON
    pitch = rules.via_pitch
    keep = rules.clearance + rules.via_size / 2
    points: list[Point] = []
    reach = rules.via_reach
    x0, x1 = max(box.x0 + inset, tab.x0 - reach), min(box.x1 - inset, tab.x1 + reach)
    y0, y1 = max(box.y0 + inset, tab.y0 - reach), min(box.y1 - inset, tab.y1 + reach)
    centre = tab.centre
    for i in range(ceil((x0 - centre.x) / pitch), floor((x1 - centre.x) / pitch) + 1):
        for j in range(ceil((y0 - centre.y) / pitch), floor((y1 - centre.y) / pitch) + 1):
            point = Point(round(centre.x + i * pitch, 4), round(centre.y + j * pitch, 4))
            dot = Box(point.x, point.y, point.x, point.y)
            if all(_apart(dot, pad, keep) for pad in room.pads):
                points.append(point)
    return tuple(points)


def cooling_layout(board: BoardGeometry, heat: Iterable[str], rules: CoolingRules | None = None) -> tuple[Cooling, ...]:
    """Each heat part's cooling copper where it stands now (see the module text); parts without a netted pad skipped."""
    chosen = rules or CoolingRules()
    outline = board.outline.box if board.outline is not None else None
    out: list[Cooling] = []
    for ref in sorted(heat):
        fp = board.footprint(ref)
        tab = _tab(fp)
        if tab is None:
            continue
        own = tuple(_pad_box(pad) for pad in fp.pads if pad.is_copper and pad.net != tab.net)
        others = tuple(
            _pad_box(pad)
            for other in board.footprints
            if other.reference != ref
            for pad in other.pads
            if pad.is_copper and (pad.net != tab.net or not pad.net)
        )
        # rule 18: an electrolytic's whole body stops the copper, its pads on the tab's net too, since heat
        # reaches it through the copper; it joins the ground pour beyond, through the pour's relief spokes
        cool = tuple(
            other.courtyard_box
            for other in board.footprints
            if other.reference != ref and polarised_kind(other) == "polarised capacitor"
        )
        room = _Room(others + cool, own, outline, chosen)
        box = _grow_box(_pad_box(tab), _direction(fp, tab), room)
        holes = sum(1 for pad in fp.pads if pad.net == tab.net and pad.drill is not None)
        vias = () if holes > 1 else _vias(box, _pad_box(tab), room)
        out.append(Cooling(ref, fp.fp_id, tab.number, tab.net, box, vias, tab.centre))
    return tuple(out)


def keepout_items(coolings: Sequence[Cooling]) -> list[str]:
    """The pre-routing keep-outs: no track of any net over a cooling box, vias allowed."""
    return [
        keepout_item(c.box.polygon(), COPPER_LAYERS, name=f"cooling-keepout {c.reference}", vias=True) for c in coolings
    ]


def via_items(coolings: Sequence[Cooling], rules: CoolingRules | None = None) -> list[str]:
    """The thermal vias as board item lines."""
    chosen = rules or CoolingRules()
    lines: list[str] = []
    for cooling in coolings:
        for point in cooling.vias:
            body = (
                f"(at {point.x:g} {point.y:g}) (size {chosen.via_size:g}) (drill {chosen.via_drill:g})"
                f' (layers "F.Cu" "B.Cu") (net "{cooling.net}")'
            )
            lines.append(f"\t(via {body})\n")
    return lines


def cooling_zones(coolings: Sequence[Cooling], rules: PourRules | None = None) -> list[str]:
    """One solid zone of the tab's net per copper layer over each cooling box."""
    return [
        zone_item(
            c.net,
            layer,
            ZoneShape(c.box.polygon()),
            name=f"cooling {c.reference}",
            rules=rules,
            connection=Connection.SOLID,
            priority=COOLING_PRIORITY,
        )
        for c in coolings
        for layer in COPPER_LAYERS
    ]


def solid_pad(text: str, reference: str, number: str) -> str:
    """The board text with pad ``number`` of ``reference`` joined to every zone solidly (``(zone_connect 2)``).

    Every pad carrying that number is one pin (a tab with its own thermal holes repeats the tab's number), so
    each of them is joined solidly; edits run from the end of the text so earlier offsets stay valid.
    """
    edits: list[tuple[int, int, str]] = []
    for footprint in spans(text).items:
        if footprint.head != "footprint":
            continue
        refs = [
            i.items[2].text
            for i in footprint.items
            if i.head == "property" and len(i.items) > _NAMED and i.items[1].text == "Reference"
        ]
        if refs != [reference]:
            continue
        for pad in footprint.items:
            if pad.head != "pad" or len(pad.items) < _NAMED or pad.items[1].text != number:
                continue
            existing = next((i for i in pad.items if i.head == "zone_connect"), None)
            if existing is not None:
                edits.append((existing.start, existing.end, "(zone_connect 2)"))
            else:
                edits.append((pad.end - 1, pad.end - 1, " (zone_connect 2)"))
    for start, end, insert in sorted(edits, reverse=True):
        text = text[:start] + insert + text[end:]
    return text


def thermal_resistance(footprint: str, area: float) -> float | None:
    """Rule 17's junction-to-air estimate, C/W, for ``area`` mm2 of tab copper; ``None`` without a table.

    Between two tabled areas the value follows the logarithm of the area; past the last it stays there.
    """
    table = next((rows for key, rows in RULE17_TABLES.items() if key in footprint), None)
    if table is None:
        return None
    if area <= table[1][0]:
        (a0, r0), (a1, r1) = table[0], table[1]
        return r0 + (r1 - r0) * (area - a0) / (a1 - a0)
    for (a0, r0), (a1, r1) in pairwise(table[1:]):
        if area <= a1:
            return r0 + (r1 - r0) * (log(area) - log(a0)) / (log(a1) - log(a0))
    return table[-1][1]
