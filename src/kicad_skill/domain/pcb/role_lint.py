"""The board lint's role rules: the placement rules that need to know what each part is for.

:func:`role_findings` measures a board against its :class:`~kicad_skill.domain.pcb.roles.Roles`;
:func:`~kicad_skill.domain.pcb.lint.lint_board` runs it after the geometry rules when it is given
roles. Rule numbers in the messages are those of ``references/pcb-placement.md``. Every distance is
edge to edge between copper or courtyard outlines unless a rule says otherwise.

* ``decoupling-distance`` (rule 11): a small decoupling capacitor's supply pad more than 5 mm from the
  supply pin it serves is a warning, more than 8 mm an error; a bulk one (10 uF and more) is a
  warning past 12 mm. A small capacitor farther than 10 mm from every supply pin decouples nothing,
  so this rule leaves it to ``decoupling-missing``.
* ``decoupling-missing`` (error, rule 11): a supply pin with no small capacitor of its net within
  10 mm. A bulk capacitor alone does not count (rule 10 asks for a 100 nF at every pin).
* ``decoupling-orientation`` (info, rule 12): a small capacitor within 10 mm of its pin whose ground
  pad lies nearer the pin than its supply pad, centre to centre.
* ``decoupling-order`` (warning, rule 13): of the capacitors serving one pin, a bigger one sits nearer
  the pin than the smallest. Capacitors whose value does not read are left out.
* ``thermal-distance`` (warning, rule 18): a precision analog part or an electrolytic capacitor whose
  courtyard comes within 10 mm of a heat source's. The placement page gives no distance; 10 mm is an
  estimate for the sources' "as far as the zones allow".
* ``thermal-vias`` (info, rule 17): a heat source whose biggest copper pad (its tab) has no via, and
  no drilled pad of another part, on the pad's net within 1 mm of the pad.
* ``group-intrusion`` (warning, plan 5a): a part whose courtyard centre lies inside another block's
  area, the convex hull of that block's courtyards. Parts in no block (mounting holes, parts at the
  root sheet) are neither checked nor counted, and neither are connectors and overhanging parts:
  the case, a cable or a programmer fixes where they sit (rule 21), so a block's terminal on the far
  edge, or its ISP header in a corner, would stretch its area over its neighbours. A part that shares
  a signal net (not a ground or supply net) with the other block may sit at its border, and so may
  the decoupling capacitor of such a part: neither is an intrusion there.
* ``group-spread`` (warning, plan 5a): a block of two or more such parts whose area (the hull of their
  courtyards) is more than 3 times the sum of their courtyards' areas. Parts packed edge to edge cover
  about their courtyard area, and with as much again left between them for the tracks about twice
  that; 3 leaves half as much room again before the block counts as spread out.
* ``power-entry-order`` (warning, rule 16): along the caller's power entry chain (input connector
  first, netlist order), a part whose courtyard centre is nearer the connector's than the part before
  it in the chain.
* ``connector-edge`` (rule 21) and the overhang exemptions take their parts from the roles too; those
  rules live in :mod:`kicad_skill.domain.pcb.lint`.
"""

from __future__ import annotations

from itertools import pairwise
from math import dist
from typing import TYPE_CHECKING

from kicad_skill.domain.finding import Finding
from kicad_skill.domain.pcb.connectors import is_connector
from kicad_skill.domain.pcb.lint_support import (
    BoardLintLimits,
    at,
    names,
    natural,
    polarised_kind,
    pos,
)
from kicad_skill.domain.pcb.polygon import Point, Polygon, convex_hull, point_polygon_distance, polygon_distance

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, PadView
    from kicad_skill.domain.pcb.roles import Decoupling, Roles, SupplyPin

__all__ = ["ROLE_RULES", "bordered_blocks", "grouped_parts", "role_findings"]

ROLE_RULES = (
    "decoupling-distance",
    "decoupling-missing",
    "decoupling-orientation",
    "decoupling-order",
    "thermal-distance",
    "thermal-vias",
    "group-intrusion",
    "group-spread",
    "power-entry-order",
)

_MICRO = 1e-6
_NANO = 1e-9
_MIN_CHAIN = 2
_MIN_SPREAD_MEMBERS = 2


def _value(farads: float | None) -> str:
    """``100n``, ``47u``, or ``?`` for a value that did not read."""
    if farads is None:
        return "?"
    if farads >= _MICRO:
        return f"{farads / _MICRO:g}u"
    if farads >= _NANO:
        return f"{farads / _NANO:g}n"
    return f"{farads / 1e-12:g}p"


class _Pads:
    """Every pad of the board by (reference, number), and its footprint by reference."""

    def __init__(self, board: BoardGeometry) -> None:
        self.footprints: dict[str, FootprintView] = {fp.reference: fp for fp in board.footprints}
        self.pads: dict[tuple[str, str], PadView] = {
            (fp.reference, pad.number): pad for fp in board.footprints for pad in fp.pads
        }

    def pin(self, pin: SupplyPin) -> PadView:
        return self.pads[(pin.reference, pin.pad)]

    def supply(self, dec: Decoupling) -> PadView:
        return self.pads[(dec.capacitor, dec.supply_pad)]

    def ground(self, dec: Decoupling) -> PadView:
        return self.pads[(dec.capacitor, dec.ground_pad)]

    def gap(self, dec: Decoupling) -> float:
        """The capacitor's supply pad to the pin it serves, edge to edge, mm."""
        return polygon_distance(self.supply(dec).outline, self.pin(dec.serves).outline)


# --- decoupling ------------------------------------------------------------------------------


def _decoupling_distance(roles: Roles, pads: _Pads, limits: BoardLintLimits) -> Iterator[Finding]:
    for dec in roles.decoupling:
        gap = pads.gap(dec)
        if dec.bulk:
            if gap <= limits.bulk_decoupling_warning:
                continue
            severity, limit, kind = "warning", limits.bulk_decoupling_warning, "bulk capacitor"
        elif gap > limits.decoupling_missing or gap <= limits.decoupling_warning:
            continue
        elif gap > limits.decoupling_error:
            severity, limit, kind = "error", limits.decoupling_error, "decoupling capacitor"
        else:
            severity, limit, kind = "warning", limits.decoupling_warning, "decoupling capacitor"
        where = pads.supply(dec).centre
        yield Finding(
            "decoupling-distance",
            severity,
            f"{kind} {dec.capacitor} ({_value(dec.farads)}) has its supply pad {gap:.2f} mm from "
            f"{dec.serves.name}, the pin it serves; keep it within {limit:g} mm, edge to edge "
            f"({'rule 13' if dec.bulk else 'rule 11, about 2 mm aimed'})",
            at(where),
            (dec.capacitor, dec.serves.name),
        )


def _decoupling_missing(roles: Roles, pads: _Pads, limits: BoardLintLimits) -> Iterator[Finding]:
    small = [dec for dec in roles.decoupling if not dec.bulk]
    for pin in roles.supply_pins:
        outline = pads.pin(pin).outline
        gaps = sorted(
            (polygon_distance(pads.supply(dec).outline, outline), dec.capacitor) for dec in small if dec.net == pin.net
        )
        if gaps and gaps[0][0] <= limits.decoupling_missing:
            continue
        nearest = f"; the nearest, {gaps[0][1]}, is {gaps[0][0]:.2f} mm away" if gaps else ""
        yield Finding(
            "decoupling-missing",
            "error",
            f"supply pin {pin.name} ({pin.net}) has no small capacitor within {limits.decoupling_missing:g} mm"
            f"{nearest}; give it its own 100 nF at the pin (rules 10 and 11)",
            at(pads.pin(pin).centre),
            (pin.reference, pin.name),
        )


def _decoupling_orientation(roles: Roles, pads: _Pads, limits: BoardLintLimits) -> Iterator[Finding]:
    for dec in roles.decoupling:
        if dec.bulk or pads.gap(dec) > limits.decoupling_missing:
            continue
        pin = pads.pin(dec.serves).centre
        supply, ground = pads.supply(dec).centre, pads.ground(dec).centre
        if dist((ground.x, ground.y), (pin.x, pin.y)) > dist((supply.x, supply.y), (pin.x, pin.y)):
            continue
        yield Finding(
            "decoupling-orientation",
            "info",
            f"{dec.capacitor}'s ground pad faces {dec.serves.name}; turn it so its supply pad faces the pin and "
            "its ground pad points away, the ground via right beyond it (rule 12)",
            at(supply),
            (dec.capacitor, dec.serves.name),
        )


def _decoupling_order(roles: Roles, pads: _Pads) -> Iterator[Finding]:
    by_pin: dict[str, list[tuple[float, Decoupling]]] = {}
    for dec in roles.decoupling:
        if dec.farads is not None:
            by_pin.setdefault(dec.serves.name, []).append((pads.gap(dec), dec))
    for pin_name, served in sorted(by_pin.items(), key=lambda item: natural(item[0])):
        nearest = min(served, key=lambda item: (item[0], natural(item[1].capacitor)))[1]
        smallest = min(served, key=lambda item: (item[1].farads or 0.0, item[0]))[1]
        if nearest.farads is None or smallest.farads is None or nearest.farads <= smallest.farads:
            continue
        yield Finding(
            "decoupling-order",
            "warning",
            f"{nearest.capacitor} ({_value(nearest.farads)}) sits nearer {pin_name} than "
            f"{smallest.capacitor} ({_value(smallest.farads)}); the smallest capacitor goes nearest the pin, "
            "the bulk further out (rule 13)",
            at(pads.supply(nearest).centre),
            (pin_name, nearest.capacitor, smallest.capacitor),
        )


# --- thermal ---------------------------------------------------------------------------------


def _courtyard_gap(first: FootprintView, second: FootprintView) -> float:
    return min(polygon_distance(a, b) for a in first.courtyards for b in second.courtyards)


def _thermal_distance(roles: Roles, pads: _Pads, limits: BoardLintLimits) -> Iterator[Finding]:
    electrolytic = {ref for ref, fp in pads.footprints.items() if polarised_kind(fp) == "polarised capacitor"}
    sensitive = sorted((roles.precision_analog | electrolytic) - roles.heat_sources, key=natural)
    for hot_ref in sorted(roles.heat_sources, key=natural):
        hot = pads.footprints[hot_ref]
        for ref in sensitive:
            gap = _courtyard_gap(hot, pads.footprints[ref])
            if gap >= limits.thermal_distance:
                continue
            kind = "electrolytic" if ref in electrolytic else "precision analog part"
            yield Finding(
                "thermal-distance",
                "warning",
                f"{kind} {ref} sits {gap:.2f} mm from {hot_ref}, which runs hot; keep it out of the hot part's "
                f"copper and as far away as the zones allow ({limits.thermal_distance:g} mm is an estimate, "
                "rule 18)",
                at(pads.footprints[ref].courtyard_box.centre),
                (ref, hot_ref),
            )


def _vias_at(tab: PadView, board: BoardGeometry, reach: float) -> int:
    """Vias, and drilled pads other than the tab itself, on the tab's net within ``reach`` of its copper."""
    vias = [v.position for v in board.vias if v.net == tab.net]
    drilled = [
        p.centre
        for fp in board.footprints
        for p in fp.pads
        if p is not tab and p.drill is not None and p.net == tab.net
    ]
    return sum(1 for point in (*vias, *drilled) if point_polygon_distance(point, tab.outline) <= reach)


def _thermal_vias(roles: Roles, board: BoardGeometry, pads: _Pads, limits: BoardLintLimits) -> Iterator[Finding]:
    for ref in sorted(roles.heat_sources, key=natural):
        copper = [pad for pad in pads.footprints[ref].pads if pad.number and pad.net]
        if not copper:
            continue
        tab = max(copper, key=lambda pad: (pad.outline.area, pad.number))
        if _vias_at(tab, board, limits.thermal_via_reach):
            continue
        yield Finding(
            "thermal-vias",
            "info",
            f"{ref}'s tab pad {tab.number} ({tab.net}) has no via within {limits.thermal_via_reach:g} mm; "
            "thermal vias in and around the tab pad join the copper on the other layer (rule 17)",
            at(tab.centre),
            (ref, f"{ref}.{tab.number}"),
        )


# --- blocks ----------------------------------------------------------------------------------


def _hull(members: list[FootprintView]) -> Polygon:
    return convex_hull(point for fp in members for piece in fp.courtyards for point in piece.points)


def grouped_parts(roles: Roles, board: BoardGeometry) -> dict[str, list[FootprintView]]:
    """Each block's parts that its grouping places: connectors and overhanging parts sit where the outside puts them."""
    footprints = {fp.reference: fp for fp in board.footprints}
    fixed = roles.edge_connectors | roles.overhang
    found: dict[str, list[FootprintView]] = {}
    for ref, block in roles.blocks.items():
        if block and ref not in fixed and not is_connector(footprints[ref]):
            found.setdefault(block, []).append(footprints[ref])
    return found


def _signal_nets(fp: FootprintView, roles: Roles) -> frozenset[str]:
    quiet = roles.grounds | {pin.net for pin in roles.supply_pins}
    return frozenset(pad.net for pad in fp.pads if pad.net and pad.net not in quiet)


def bordered_blocks(roles: Roles, members: Mapping[str, Sequence[FootprintView]]) -> set[tuple[str, str]]:
    """(part, block) pairs where the part may sit at that block's border: it shares a signal net with the block.

    A decoupling capacitor goes with the IC it serves (rule 11), so it borders wherever that IC does.

    Args:
        roles: the board's roles.
        members: the parts of each block, as :func:`grouped_parts` tells them.
    """
    reach: dict[str, frozenset[str]] = {
        block: frozenset(net for fp in parts for net in _signal_nets(fp, roles)) for block, parts in members.items()
    }
    found = {
        (fp.reference, other)
        for parts in members.values()
        for fp in parts
        for other, nets in reach.items()
        if _signal_nets(fp, roles) & nets
    }
    found |= {
        (dec.capacitor, block) for dec in roles.decoupling for ref, block in set(found) if ref == dec.serves.reference
    }
    return found


def _group_intrusion(roles: Roles, board: BoardGeometry) -> Iterator[Finding]:
    members = grouped_parts(roles, board)
    hulls = {block: _hull(parts) for block, parts in members.items()}
    borders = bordered_blocks(roles, members)
    for block, parts in sorted(members.items()):
        for fp in parts:
            centre = fp.courtyard_box.centre
            for other in sorted(hulls):
                if other == block or (fp.reference, other) in borders or not hulls[other].contains(centre):
                    continue
                owners = sorted((p.reference for p in members[other]), key=natural)
                yield Finding(
                    "group-intrusion",
                    "warning",
                    f"{fp.reference} of block '{block}' sits at {pos(centre)}, inside the area of block "
                    f"'{other}' ({names(owners)}); keep each schematic block's parts together (rules 2 and 3)",
                    at(centre),
                    (fp.reference, *owners),
                )


def _group_spread(roles: Roles, board: BoardGeometry, limits: BoardLintLimits) -> Iterator[Finding]:
    for block, parts in sorted(grouped_parts(roles, board).items()):
        if len(parts) < _MIN_SPREAD_MEMBERS:
            continue
        hull = _hull(parts)
        own = sum(piece.area for fp in parts for piece in fp.courtyards)
        if own <= 0 or hull.area <= limits.group_spread * own:
            continue
        refs = sorted((fp.reference for fp in parts), key=natural)
        yield Finding(
            "group-spread",
            "warning",
            f"block '{block}' ({names(refs)}) spreads over {hull.area:.0f} mm2, {hull.area / own:.1f} times its "
            f"parts' {own:.0f} mm2 of courtyard; pull its parts together (rules 2 and 3)",
            at(hull.box.centre),
            tuple(refs),
        )


# --- power entry -----------------------------------------------------------------------------


def _power_entry_order(roles: Roles, pads: _Pads) -> Iterator[Finding]:
    chain = roles.power_entry
    if len(chain) <= _MIN_CHAIN:
        return
    origin = pads.footprints[chain[0]].courtyard_box.centre

    def reach(ref: str) -> float:
        centre: Point = pads.footprints[ref].courtyard_box.centre
        return dist((centre.x, centre.y), (origin.x, origin.y))

    for before, ref in pairwise(chain[1:]):
        if reach(ref) >= reach(before):
            continue
        yield Finding(
            "power-entry-order",
            "warning",
            f"{ref} sits {reach(ref):.1f} mm from {chain[0]}, nearer than {before} ({reach(before):.1f} mm), "
            f"which comes before it in the power entry order; place the chain in netlist order from the "
            "input connector (rule 16)",
            at(pads.footprints[ref].courtyard_box.centre),
            (ref, before, chain[0]),
        )


def role_findings(board: BoardGeometry, roles: Roles, limits: BoardLintLimits) -> list[Finding]:
    """Every role rule's findings, rule by rule in the order of :data:`ROLE_RULES`."""
    pads = _Pads(board)
    return [
        *_decoupling_distance(roles, pads, limits),
        *_decoupling_missing(roles, pads, limits),
        *_decoupling_orientation(roles, pads, limits),
        *_decoupling_order(roles, pads),
        *_thermal_distance(roles, pads, limits),
        *_thermal_vias(roles, board, pads, limits),
        *_group_intrusion(roles, board),
        *_group_spread(roles, board, limits),
        *_power_entry_order(roles, pads),
    ]
