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
* **Thermal vias**: a raster of vias of the tab's net in the tab pad and around it (up to ``via_reach``
  past its edge), inside the box, clear of the part's other pads, and beside the pads a second raster
  between its places. In the pad there is only the first: an open hole there draws the solder away. No hole
  comes nearer to a hole of a pad or of another via than the board's ``min_hole_to_hole``, vias that stand
  on the board already included (:func:`without_standing_vias`): a larger rule gives fewer vias. None when the
  footprint brings its own (more than one plated hole on the tab's net, as a heatsink footprint has).
* **Keep-out**: before anything is routed, a rule area over the box keeps every track out of it
  (vias stay allowed, the thermal vias among them), so no signal cuts the copper in two.

:func:`thermal_resistance` estimates the junction-to-air resistance from the copper area with rule 17's
table, for the packages it has one for (TO-252); other packages get no estimate.

Example:
    >>> round(thermal_resistance("Package_TO_SOT_SMD:TO-252-2", 194.0) or 0, 1)
    60.0
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import pairwise
from math import ceil, floor, hypot, log
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.keep_clear import hole_to_hole_gap
from kicad_skill.domain.pcb.lint_support import polarised_kind
from kicad_skill.domain.pcb.owned_groups import mm
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.zones import (
    COPPER_LAYERS,
    NAME_PREFIX,
    Connection,
    PourRules,
    ZoneShape,
    keepout_item,
    named_areas,
    without_zones,
    zone_item,
    zone_layers,
)
from kicad_skill.domain.sexpr import quoted, spans

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, ViaView
    from kicad_skill.domain.pcb.pads import PadView

__all__ = [
    "COOLING_PRIORITY",
    "RULE17_TABLES",
    "Cooling",
    "CoolingRules",
    "cooling_layout",
    "cooling_rules",
    "cooling_zones",
    "keepout_items",
    "keepout_layers",
    "laid_places",
    "solid_pad",
    "thermal_resistance",
    "via_items",
    "vias_not_standing",
    "with_cooling_laid",
    "without_cooling",
    "without_keepouts",
    "without_standing_vias",
]

#: Rule 17's tables: package keyword, then (copper mm2, C/W) pairs, the minimum pad first.
RULE17_TABLES: dict[str, tuple[tuple[float, float], ...]] = {
    "TO-252": ((0.0, 103.0), (194.0, 60.0), (645.0, 47.0)),
}

#: The cooling zones lie above the ground pours (priority 0, a traced one 1) so their copper is never knocked out.
COOLING_PRIORITY = 2

_ZONE = "cooling "  # then the reference
_KEEPOUT = "cooling-keepout "  # so too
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
        via_pitch: the raster the thermal vias sit on; beside the pads a second one stands half a step off in both
            axes.
        via_reach: how far past the tab pad's edge thermal vias go.
        pad_room: from a via of the second raster to the copper of a pad on the tab's net.
        hole_to_hole: what a thermal via's hole keeps to every other hole, rim to rim: the board's own rule.
    """

    target_area: float = 322.5
    clearance: float = 0.5
    edge: float = 0.5
    via_size: float = 0.6
    via_drill: float = 0.3
    via_pitch: float = 1.2
    via_reach: float = 2.5
    pad_room: float = 0.15
    hole_to_hole: float = 0.25

    def hole_apart(self, radius: float) -> float:
        """From a thermal via's centre to the centre of a hole of ``radius``, at least."""
        return radius + self.via_drill / 2 + self.hole_to_hole


def cooling_rules(project: str | None) -> CoolingRules:
    """The usual rules with the hole distance a ``.kicad_pro`` text asks for; KiCad's own without one.

    Example:
        >>> cooling_rules('{"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.5}}}}').hole_to_hole
        0.5
    """
    return CoolingRules(hole_to_hole=hole_to_hole_gap(project))


@dataclass(frozen=True)
class Cooling:
    """One heat part's cooling copper: its tab pad, the pad's centre and net, the box, the thermal vias.

    ``rules`` are those it was laid out by; the vias are written and judged beside standing ones by the same.
    """

    reference: str
    footprint: str
    tab_pad: str
    net: str
    box: Box
    vias: tuple[Point, ...]
    tab_centre: Point
    rules: CoolingRules = CoolingRules()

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


@dataclass(frozen=True)
class _Hole:
    """A hole that is there already: its centre and radius (half its longer side, for a slot)."""

    at: Point
    radius: float


def _raster(origin: Point, area: Box, pitch: float) -> list[Point]:
    """The points of ``area`` on the square raster through ``origin``."""
    columns = range(ceil((area.x0 - origin.x) / pitch), floor((area.x1 - origin.x) / pitch) + 1)
    rows = range(ceil((area.y0 - origin.y) / pitch), floor((area.y1 - origin.y) / pitch) + 1)
    return [Point(round(origin.x + i * pitch, 4), round(origin.y + j * pitch, 4)) for i in columns for j in rows]


def _clear_of(points: Iterable[Point], pads: Sequence[Box], gap: float) -> list[Point]:
    return [p for p in points if all(_apart(Box(p.x, p.y, p.x, p.y), pad, gap) for pad in pads)]


def _vias(box: Box, tab: Box, room: _Room, joined: Sequence[Box]) -> list[Point]:
    """The places wanted for thermal vias, those of the first raster first; ``joined`` are the pads on the tab's net.

    The first raster runs through the tab's centre, in the pad and beside it. The second stands between its places
    and only beside the pads: an open hole in a pad or at its edge draws the solder away from the part.
    """
    rules = room.rules
    inset, reach = rules.via_size / 2 + _EPSILON, rules.via_reach
    area = Box(
        max(box.x0 + inset, tab.x0 - reach),
        max(box.y0 + inset, tab.y0 - reach),
        min(box.x1 - inset, tab.x1 + reach),
        min(box.y1 - inset, tab.y1 + reach),
    )
    # rounded before the steps are added, so two neighbours stand exactly one step apart
    centre = Point(round(tab.centre.x, 4), round(tab.centre.y, 4))
    half = rules.via_pitch / 2
    first = _raster(centre, area, rules.via_pitch)
    second = _raster(Point(centre.x + half, centre.y + half), area, rules.via_pitch)
    beside = _clear_of(second, joined, rules.pad_room + rules.via_size / 2)
    return _clear_of([*first, *beside], room.pads, rules.clearance + rules.via_size / 2)


def _drillable(wanted: Iterable[Point], holes: Iterable[_Hole], rules: CoolingRules) -> tuple[Point, ...]:
    """The points of ``wanted`` a via can stand on, in order: each as far from every hole and from those before it
    as the board's rule asks."""
    there, kept = list(holes), list[Point]()
    drilled = rules.via_drill / 2
    for point in wanted:
        if all(_between(point, hole.at) >= rules.hole_apart(hole.radius) - _EPSILON for hole in there):
            kept.append(point)
            there.append(_Hole(point, drilled))
    return tuple(kept)


def _between(first: Point, second: Point) -> float:
    return hypot(first.x - second.x, first.y - second.y)


def cooling_layout(board: BoardGeometry, heat: Iterable[str], rules: CoolingRules | None = None) -> tuple[Cooling, ...]:
    """Each heat part's cooling copper where it stands now (see the module text); parts without a netted pad skipped."""
    chosen = rules or CoolingRules()
    pads = [pad for fp in board.footprints for pad in fp.pads]
    holes = [_Hole(pad.centre, max(pad.drill) / 2) for pad in pads if pad.drill is not None]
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
        plated = sum(1 for pad in fp.pads if pad.net == tab.net and pad.drill is not None)
        joined = [_pad_box(pad) for pad in pads if pad.is_copper and pad.net == tab.net]
        vias = () if plated > 1 else _drillable(_vias(box, _pad_box(tab), room, joined), holes, chosen)
        # the next heat part's vias keep the distance to these too
        holes += [_Hole(point, chosen.via_drill / 2) for point in vias]
        out.append(Cooling(ref, fp.fp_id, tab.number, tab.net, box, vias, tab.centre, chosen))
    return tuple(out)


def _zone_name(cooling: Cooling) -> str:
    return f"{_ZONE}{cooling.reference}"


def _keepout_name(cooling: Cooling) -> str:
    return f"{_KEEPOUT}{cooling.reference}"


def laid_places(text: str) -> dict[str, tuple[str, Box]]:
    """The net and the box of the cooling copper that lies on the board ``text``, by the reference of its heat part.

    Its zones tell both. Where they are gone and the keep-out still lies, that tells the box, and the net is ``""``.
    """
    if NAME_PREFIX + _ZONE.strip() not in text:
        return {}
    areas = {**named_areas(text, _KEEPOUT), **named_areas(text, _ZONE)}
    return {ref: (net, Box.around(outline.points)) for ref, (net, outline) in areas.items()}


def without_cooling(text: str, coolings: Sequence[Cooling]) -> str:
    """The board text without the cooling zones and keep-outs an earlier run laid for the parts of ``coolings``.

    They are known by the names :func:`cooling_zones` and :func:`keepout_items` give; every other zone stays. The
    thermal vias carry no name and stay too (:func:`~kicad_skill.domain.pcb.laid_cooling.without_laid_cooling` takes
    them off as well).
    """
    return without_zones(text, [name(cooling) for cooling in coolings for name in (_zone_name, _keepout_name)])


def with_cooling_laid(text: str, coolings: Iterable[Cooling]) -> tuple[Cooling, ...]:
    """Those of ``coolings`` whose part has a cooling zone or a keep-out on the board ``text``."""
    return tuple(cooling for cooling in coolings if without_cooling(text, [cooling]) != text)


def _is_it(cooling: Cooling, point: Point, via: ViaView) -> bool:
    """Whether ``via`` is the thermal via wanted at ``point``: one of the tab's net whose copper would overlap it."""
    return via.net == cooling.net and _between(point, via.position) < via.size


def vias_not_standing(cooling: Cooling, standing: Iterable[ViaView]) -> tuple[Point, ...]:
    """The places of ``cooling`` at which no thermal via stands among ``standing``, those without room included."""
    vias = tuple(standing)
    return tuple(point for point in cooling.vias if not any(_is_it(cooling, point, via) for via in vias))


def _may_stand(cooling: Cooling, point: Point, via: ViaView) -> bool:
    if _is_it(cooling, point, via):
        return False
    apart = _between(point, via.position)
    if via.net != cooling.net and apart < (via.size + cooling.rules.via_size) / 2:
        return True
    return apart >= cooling.rules.hole_apart(via.drill / 2) - _EPSILON


def without_standing_vias(coolings: Sequence[Cooling], standing: Iterable[ViaView]) -> tuple[Cooling, ...]:
    """``coolings`` without the thermal vias a via on the board already leaves no room for.

    Those are the ones whose copper would overlap a via of their net, and those whose hole would come nearer to the
    hole of any via than the board's rule allows. A thermal via that overlaps a via of another net stays: KiCad's
    check must show that short, not a missing via hide it.
    """
    vias = tuple(standing)

    def free(cooling: Cooling, point: Point) -> bool:
        return all(_may_stand(cooling, point, via) for via in vias)

    return tuple(replace(c, vias=tuple(point for point in c.vias if free(c, point))) for c in coolings)


def keepout_items(coolings: Sequence[Cooling], layers: Sequence[str] = COPPER_LAYERS) -> list[str]:
    """The pre-routing keep-outs: no track of any net over a cooling box on ``layers``, vias allowed."""
    if not layers:
        return []
    return [keepout_item(c.box.polygon(), layers, name=_keepout_name(c), vias=True) for c in coolings]


def keepout_layers(text: str, cooling: Cooling) -> tuple[str, ...]:
    """The layers the keep-out of ``cooling`` is on on the board ``text``; none when it is not there."""
    return zone_layers(text, _keepout_name(cooling))


def without_keepouts(text: str, coolings: Sequence[Cooling]) -> str:
    """The board text without the keep-outs of ``coolings``; their zones and thermal vias stay."""
    return without_zones(text, [_keepout_name(cooling) for cooling in coolings])


def via_items(coolings: Sequence[Cooling]) -> list[str]:
    """The thermal vias as board item lines, at the size and drill of the rules they were laid out by."""
    lines: list[str] = []
    for cooling in coolings:
        rules = cooling.rules
        for point in cooling.vias:
            body = (
                f"(at {mm(point.x)} {mm(point.y)}) (size {mm(rules.via_size)}) (drill {mm(rules.via_drill)})"
                f' (layers "F.Cu" "B.Cu") (net {quoted(cooling.net)})'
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
            name=_zone_name(c),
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
