"""Reading KiCad's answer to "is each ground's copper one piece without its tracks" (rule 6).

The check itself (:mod:`kicad_skill.adapters.operations.pour_check`) takes a ground net's tracks off a copy of
the board, and takes off the net the pads that lie outside every pour of it (:func:`outside_pads`: parts reached
by a track on purpose, whose islands would otherwise read as splits). KiCad refills and runs its DRC, and the
vias it then reports dangling go too: they only joined tracks. Each unconnected pair the DRC still reports on
the net joins two pieces of its pours that only tracks held together. The pairs are judged as a whole, never
one by one: the DRC reports one pair per link between islands, so a split between two pours can show only as
links to a third island. This module names each end of a pair from the board file by its UUID (the DRC's own
text is in the user's language, so it is never matched).

Example:
    >>> board = '(kicad_pcb (via (at 1 1) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND") (uuid "v")))'
    >>> copper_items(board)["v"]
    CopperItem(kind=<CopperKind.VIA: 'via'>, name='', net='GND')
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.domain.routing.copper import board_span, item_net, item_uuid, net_numbers
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from kicad_skill.domain.check.report import ReportItem, Violation
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "CopperItem",
    "CopperKind",
    "GapEnd",
    "PourGap",
    "copper_items",
    "dangling_vias",
    "outside_pads",
    "pad_uuids",
    "pour_gaps",
]

#: KiCad's untranslated DRC keys this module reads.
_UNCONNECTED = "unconnected_items"
_DANGLING_VIA = "via_dangling"
#: An unconnected pair names two items.
_PAIR = 2
#: ``(property "Reference" "R1" ...)``: the value is the third item.
_PROPERTY_VALUE = 2


class CopperKind(str, Enum):
    """What a DRC item is on the board."""

    ZONE = "zone"
    PAD = "pad"
    VIA = "via"
    TRACK = "track"
    OTHER = "other"


@dataclass(frozen=True)
class CopperItem:
    """One copper item of the board, as a DRC report's UUID names it.

    Attributes:
        kind: zone, pad, via or track.
        name: a zone's name, a pad's ``REF.PAD``; empty for a via or a track.
        net: its net, as KiCad shows its name.
    """

    kind: CopperKind
    name: str
    net: str


@dataclass(frozen=True)
class GapEnd:
    """One end of an unconnected pair: what it is and where the DRC drew the line from.

    Attributes:
        kind: zone, pad, via, track, or other for a UUID the board does not hold.
        name: a zone's name or a pad's ``REF.PAD``; empty otherwise.
        x: the DRC's point on it, mm.
        y: the DRC's point on it, mm.
    """

    kind: CopperKind
    name: str
    x: float
    y: float


@dataclass(frozen=True)
class PourGap:
    """Two pieces of one net's copper that only tracks joined.

    Attributes:
        net: the net.
        ends: the item on each side, as the DRC names them.
    """

    net: str
    ends: tuple[GapEnd, GapEnd]


def _child_text(item: Span, key: str, index: int = 1) -> str:
    found = next((child for child in item.items if child.is_list and child.head == key), None)
    return found.items[index].text if found is not None and len(found.items) > index else ""


def _shown_net(item: Span, numbered: Mapping[str, str]) -> str:
    return unescape_string(item_net(item, numbered))


def _reference(footprint: Span) -> str:
    properties = (c for c in footprint.items if c.is_list and c.head == "property" and len(c.items) > _PROPERTY_VALUE)
    return next((c.items[_PROPERTY_VALUE].text for c in properties if c.items[1].text == "Reference"), "")


def copper_items(text: str) -> dict[str, CopperItem]:
    """Every zone, pad, via and track of the board ``text`` by its UUID.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    board = board_span(text)
    numbered = net_numbers(board)
    items: dict[str, CopperItem] = {}
    for item in board.items:
        if not item.is_list:
            continue
        if item.head == "zone":
            items[item_uuid(item)] = CopperItem(CopperKind.ZONE, _child_text(item, "name"), _shown_net(item, numbered))
        elif item.head == "via":
            items[item_uuid(item)] = CopperItem(CopperKind.VIA, "", _shown_net(item, numbered))
        elif item.head in ("segment", "arc"):
            items[item_uuid(item)] = CopperItem(CopperKind.TRACK, "", _shown_net(item, numbered))
        elif item.head == "footprint":
            reference = _reference(item)
            for pad in (child for child in item.items if child.is_list and child.head == "pad"):
                name = f"{reference}.{pad.items[1].text}"
                items[item_uuid(pad)] = CopperItem(CopperKind.PAD, name, _shown_net(pad, numbered))
    items.pop("", None)
    return items


def outside_pads(board: BoardGeometry, net: str) -> frozenset[str]:
    """The pads of ``net`` (``REF.PAD``) whose centre lies outside every pour outline of the net on their layers.

    Such a pad can only be reached by a track: a part a ground's traced outline left out on purpose.
    """
    pours = [zone for zone in board.zones if zone.net == net and not zone.keepout]
    found: set[str] = set()
    for fp in board.footprints:
        for pad in fp.pads:
            if pad.net != net:
                continue
            layers = {layer for zone in pours for layer in zone.layers if layer in pad.layers or "*.Cu" in pad.layers}
            inside = any(
                polygon.contains(pad.centre)
                for zone in pours
                if layers.intersection(zone.layers)
                for polygon in zone.polygons[:1]
            )
            if not inside:
                found.add(f"{fp.reference}.{pad.number}")
    return frozenset(found)


def dangling_vias(
    violations: Iterable[Violation], items: Mapping[str, CopperItem], nets: Collection[str]
) -> frozenset[str]:
    """The UUIDs of the vias of ``nets`` the DRC reports dangling (joined on one layer or none)."""
    return frozenset(
        found.uuid
        for violation in violations
        if violation.type == _DANGLING_VIA
        for found in violation.items
        if (item := items.get(found.uuid)) is not None and item.kind is CopperKind.VIA and item.net in nets
    )


def _end(found: ReportItem, items: Mapping[str, CopperItem]) -> GapEnd:
    item = items.get(found.uuid)
    x, y = (found.pos.x, found.pos.y) if found.pos is not None else (0.0, 0.0)
    return GapEnd(item.kind, item.name, x, y) if item is not None else GapEnd(CopperKind.OTHER, "", x, y)


def pad_uuids(items: Mapping[str, CopperItem], net: str, names: Collection[str]) -> frozenset[str]:
    """The UUIDs of the pads of ``net`` named ``REF.PAD`` in ``names``; every pad of a repeated number."""
    return frozenset(
        uuid for uuid, item in items.items() if item.kind is CopperKind.PAD and item.net == net and item.name in names
    )


def pour_gaps(
    unconnected: Iterable[Violation], items: Mapping[str, CopperItem], nets: Collection[str]
) -> tuple[PourGap, ...]:
    """The DRC's unconnected pairs on ``nets``, in report order; a pair's net is that of an end the board holds."""
    gaps: list[PourGap] = []
    for violation in unconnected:
        if violation.type != _UNCONNECTED or len(violation.items) != _PAIR:
            continue
        known = [items[found.uuid] for found in violation.items if found.uuid in items]
        if known and known[0].net in nets:
            first, second = (_end(found, items) for found in violation.items)
            gaps.append(PourGap(known[0].net, (first, second)))
    return tuple(gaps)
