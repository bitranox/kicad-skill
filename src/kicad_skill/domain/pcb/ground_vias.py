"""The ground vias a run of ``board ground-vias`` takes away, and what the zones' fill says of those it puts there.

:mod:`~kicad_skill.domain.pcb.ground_lattice` and :mod:`~kicad_skill.domain.pcb.screw_rings` choose the places; this
module holds the decisions around them, on a board's text and geometry:

* :func:`old_ground_vias`: which ground vias are free, so that they go and are laid anew, and why each other one stays;
* :func:`via_minimum`: the smallest via the board's own rules allow;
* :func:`unheld_vias`: which new vias the filled pours do not hold;
* :func:`hole_density`: the drilled holes per square metre, by which a fab may charge.

A via is written by :func:`via_body` without a UUID of its own; :func:`~kicad_skill.domain.pcb.owned_groups.numbered`
gives it one that follows from its place, net and size, so the same places get the same UUIDs.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.block_copper import LooseVia
from kicad_skill.domain.pcb.board_groups import GroupedItems
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.fill_pieces import FillPiece
from kicad_skill.domain.pcb.frame import child
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import ViaSize
from kicad_skill.domain.pcb.keep_clear import HoleGaps, board_minimums
from kicad_skill.domain.pcb.owned_groups import NO_ID, mm
from kicad_skill.domain.pcb.pad_holes import holes_of
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, NAME_PREFIX, net_fills
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import quoted

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.copper_lock import CopperItem
    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView, ViaView, ZoneView
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "OldVias",
    "PourFill",
    "StandingVia",
    "StayReason",
    "ViaMinimum",
    "ViaReason",
    "heat_zones",
    "hole_density",
    "in_heat_zone",
    "old_ground_vias",
    "track_ends",
    "unheld_vias",
    "via_body",
    "via_minimum",
]

_HEAT = NAME_PREFIX + "cooling "
_EPSILON = 1e-6
_BESIDE = 0.06  # how far outside a via's copper its pour is looked for, mm
_SIDES = ((1, 0), (0, 1), (-1, 0), (0, -1))
_HELD_SIDES = 2
_SQUARE_MM = 1e6  # in a square metre


class StayReason(str, Enum):
    """Why a ground via is not taken away."""

    LOCKED = "locked"
    BLOCK = "block"
    """A routed block's group holds it."""
    GROUP = "group"
    """Another KiCad group holds it."""
    HEAT_ZONE = "heat-zone"
    """It lies in a heat part's cooling zone of its own net, where it carries heat."""
    PAD = "pad"
    """It lies in a pad of its own net, clear of every hole."""
    TRACK_END = "track-end"
    """A track of its net ends on it."""


class ViaReason(str, Enum):
    """What a new ground via is for."""

    EDGE = "edge"
    """In the row along the board's edge."""
    GRID = "grid"
    """In the lattice inside it."""
    SIGNAL = "signal"
    """Beside a signal via, for the current that comes back."""
    TRACK = "track"
    """Near a point of a signal track that is far from every other ground via."""
    RING = "ring"
    """In the ring round a screw hole."""
    JOIN = "join"
    """It joins a piece of the pour that nothing else joins."""


@dataclass(frozen=True)
class StandingVia:
    """A ground via that stays, and why."""

    view: ViaView
    reason: StayReason


@dataclass(frozen=True)
class OldVias:
    """The ground vias of a board: those that are ``free`` to be laid anew, and those that stay; in file order."""

    free: tuple[LooseVia, ...] = ()
    stays: tuple[StandingVia, ...] = ()


@dataclass(frozen=True)
class ViaMinimum:
    """The smallest via a board's rules allow: copper diameter, drill and the copper round the drill, mm."""

    diameter: float = 0.0
    drill: float = 0.0
    ring: float = 0.0

    def short(self, via: ViaSize) -> str:
        """What of ``via`` is below the minimum, in words; ``""`` when it is large enough.

        Example:
            >>> ViaMinimum(0.6, 0.3, 0.15).short(ViaSize(0.5, 0.25))
            'diameter 0.5 mm below 0.6 mm, drill 0.25 mm below 0.3 mm, copper round the hole 0.125 mm below 0.15 mm'
            >>> ViaMinimum(0.6, 0.3, 0.15).short(ViaSize())
            ''
        """
        asked = (
            ("diameter", via.diameter, self.diameter),
            ("drill", via.drill, self.drill),
            ("copper round the hole", (via.diameter - via.drill) / 2, self.ring),
        )
        return ", ".join(f"{name} {mm(has)} mm below {mm(least)} mm" for name, has, least in asked if _less(has, least))

    def raised(self, via: ViaSize) -> ViaSize:
        """``via``, each measure that is below the minimum raised to it.

        Example:
            >>> ViaMinimum(0.5, 0.4, 0.15).raised(ViaSize())
            ViaSize(diameter=0.7, drill=0.4)
        """
        if not self.short(via):
            return via
        drill = max(via.drill, self.drill)
        return ViaSize(round(max(via.diameter, self.diameter, drill + 2 * self.ring), 6), drill)


def _less(has: float, least: float) -> bool:
    return has < least - _EPSILON


def via_minimum(project: str | None) -> ViaMinimum:
    """The smallest via the board rules of a ``.kicad_pro`` text allow; none without a readable text.

    Example:
        >>> via_minimum('{"board": {"design_settings": {"rules": {"min_via_diameter": 0.5}}}}')
        ViaMinimum(diameter=0.5, drill=0.0, ring=0.0)
    """
    rules = board_minimums(project)
    keys = ("min_via_diameter", "min_through_hole_diameter", "min_via_annular_width")
    return ViaMinimum(*(rules.get(key, 0.0) for key in keys))


# --- which vias go


def heat_zones(text: str, board: BoardGeometry) -> tuple[ZoneView, ...]:
    """The cooling zones ``route all`` laid on the board ``text``; ``board`` is that text read."""
    items = [item for item in board_span(text).items if item.is_list and item.head == "zone"]
    return tuple(zone for item, zone in zip(items, board.zones, strict=True) if _zone_name(item).startswith(_HEAT))


def _zone_name(zone: Span) -> str:
    named = child(zone, "name")
    return named.items[1].text if named is not None and len(named.items) > 1 else ""


def in_heat_zone(at: Point, net: str, zones: Iterable[ZoneView]) -> bool:
    """``at`` lies in one of the ``zones`` of ``net``."""
    return any(zone.net == net and any(area.contains(at) for area in zone.polygons[:1]) for zone in zones)


def track_ends(tracks: Iterable[TrackView], nets: Collection[str]) -> dict[str, set[Point]]:
    """Where the tracks on ``nets`` start and end, by their net."""
    ends: defaultdict[str, set[Point]] = defaultdict(set)
    for track in tracks:
        if track.net in nets:
            ends[track.net] |= {track.start, track.end}
    return dict(ends)


def old_ground_vias(
    text: str, grounds: Collection[str], *, gone_tracks: Collection[str] = (), hole_gaps: HoleGaps | None = None
) -> OldVias:
    """Which vias of ``grounds`` on the board ``text`` are free to be laid anew, and why the others stay.

    A pad holds a via of its own net alone, and none that lies in a hole or nearer to one than the board allows: such a
    via was there before the part came to lie on it.

    Args:
        text: the board, the rings round its screw holes taken off.
        grounds: the ground nets, as KiCad shows their names.
        gone_tracks: the UUIDs of tracks that go too, so a via at the end of one is not held by it.
        hole_gaps: how near to a hole the board lets a via lie; KiCad's usual gaps when left out.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in the board text is not one.
    """
    board = read_board(text)
    judge = _Stays(text, board, track_ends(_tracks_left(text, board, gone_tracks), grounds), hole_gaps or HoleGaps())
    views, free, stays = iter(board.vias), list[LooseVia](), list[StandingVia]()
    for index, item in enumerate(copper_items(text)):
        if item.kind is not CopperKind.VIA:
            continue
        view = next(views)
        if view.net not in grounds:
            continue
        reason = judge.reason(item, view)
        if reason is None:
            free.append(LooseVia(index, item.uuid, view))
        else:
            stays.append(StandingVia(view, reason))
    return OldVias(tuple(free), tuple(stays))


def _tracks_left(text: str, board: BoardGeometry, gone: Collection[str]) -> Iterator[TrackView]:
    """The tracks of ``board``, the text read, without those whose UUID is in ``gone``."""
    items = (item for item in copper_items(text) if item.kind is not CopperKind.VIA)
    return (track for item, track in zip(items, board.tracks, strict=True) if item.uuid not in gone)


class _Stays:
    """What a ground via of one board is kept for; ``ends``: where the tracks that stay end, by their net."""

    def __init__(self, text: str, board: BoardGeometry, ends: Mapping[str, set[Point]], hole_gaps: HoleGaps) -> None:
        self._grouped = GroupedItems.of(text)
        pads = [pad for fp in board.footprints for pad in fp.pads]
        self._pads = [pad for pad in pads if pad.is_copper]
        self._holes = holes_of(board.footprints)
        self._heat = heat_zones(text, board)
        self._ends, self._hole_gaps = ends, hole_gaps

    def reason(self, item: CopperItem, via: ViaView) -> StayReason | None:
        """Why ``via``, which the text holds as ``item``, stays; ``None`` when it is free."""
        if held := self._held(item):
            return held
        at = via.position
        if in_heat_zone(at, via.net, self._heat):
            return StayReason.HEAT_ZONE
        if self._is_of_a_pad(via):
            return StayReason.PAD
        ends = self._ends.get(via.net, ())
        if any(math.dist((end.x, end.y), (at.x, at.y)) < via.size / 2 + _EPSILON for end in ends):
            return StayReason.TRACK_END
        return None

    def _is_of_a_pad(self, via: ViaView) -> bool:
        own = any(pad.net == via.net and pad.outline.contains(via.position) for pad in self._pads)
        return own and not any(hole.crowds(via, self._hole_gaps) for hole in self._holes)

    def _held(self, item: CopperItem) -> StayReason | None:
        """What of the user's or of a block's holds it, wherever it lies."""
        if item.locked:
            return StayReason.LOCKED
        if item.uuid in self._grouped.blocks:
            return StayReason.BLOCK
        return StayReason.GROUP if item.uuid in self._grouped.others else None


# --- the new vias


def via_body(at: Point, net: str, via: ViaSize) -> str:
    """A through via as a board item, :data:`~kicad_skill.domain.pcb.owned_groups.NO_ID` in place of its UUID."""
    return (
        f"\t(via\n\t\t(at {mm(at.x)} {mm(at.y)})\n\t\t(size {mm(via.diameter)})\n\t\t(drill {mm(via.drill)})\n"
        f'\t\t(layers "F.Cu" "B.Cu")\n\t\t(net {quoted(net)})\n\t\t(uuid "{NO_ID}")\n\t)\n'
    )


def unheld_vias(text: str, wanted: Mapping[str, str]) -> tuple[LooseVia, ...]:
    """Those of the vias ``wanted`` that the pours of the board ``text`` do not hold.

    A via is held when it is on the net it was written with, and when that net's copper lies just outside its own on
    at least two of its four sides, on each outer layer. One on a piece KiCad took away for an island is not.

    Args:
        text: the board as KiCad filled and saved it.
        wanted: the net each via was written with, by its UUID.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in the board text is not one.
    """
    board = read_board(text)
    vias = [item for item in enumerate(copper_items(text)) if item[1].kind is CopperKind.VIA]
    asked = [
        LooseVia(index, item.uuid, view)
        for (index, item), view in zip(vias, board.vias, strict=True)
        if item.uuid in wanted
    ]
    fill = PourFill(text, set(wanted.values()))
    return tuple(
        one
        for one in asked
        if one.view.net != wanted[one.uuid] or not fill.holds(one.view.position, one.view.net, one.view.size)
    )


class PourFill:
    """The filled copper of the ``nets`` of the board ``text`` on the outer layers, read once for all their vias."""

    def __init__(self, text: str, nets: Collection[str]) -> None:
        self._pieces: dict[tuple[str, str], list[FillPiece]] = {
            (net, layer): [] for net in sorted(nets) for layer in COPPER_LAYERS
        }
        for net in sorted(nets):
            for zone, layer, polygon in net_fills(text, net):
                if layer in COPPER_LAYERS:
                    self._pieces[net, layer].append(FillPiece(zone, layer, polygon))

    def holds(self, at: Point, net: str, diameter: float) -> bool:
        """The copper of ``net`` lies just outside a via at ``at`` on two sides at least, on each outer layer."""
        return self.layers(at, net, diameter) == COPPER_LAYERS

    def layers(self, at: Point, net: str, diameter: float) -> tuple[str, ...]:
        """The outer layers whose copper of ``net`` holds a via at ``at``."""
        away = diameter / 2 + _BESIDE
        around = [Point(at.x + dx * away, at.y + dy * away) for dx, dy in _SIDES]
        return tuple(layer for layer in COPPER_LAYERS if self._sides(self._pieces[net, layer], around) >= _HELD_SIDES)

    @staticmethod
    def _sides(pieces: Sequence[FillPiece], around: Sequence[Point]) -> int:
        return sum(any(piece.box.contains(point) and piece.inside(point) for piece in pieces) for point in around)


def hole_density(board: BoardGeometry) -> tuple[int, float]:
    """The drilled holes of ``board``, vias and pads, and how many that makes per square metre (0 without an outline).

    Example:
        >>> edge = '(gr_rect (start 0 0) (end 20 50) (layer "Edge.Cuts"))'
        >>> hole_density(read_board(f'(kicad_pcb {edge} (via (at 5 5) (size 0.6) (drill 0.3) (net "GND")))'))
        (1, 1000.0)
    """
    pads = (pad for fp in board.footprints for pad in fp.pads)
    count = len(board.vias) + sum(1 for pad in pads if pad.drill is not None)
    if board.outline is None:
        return count, 0.0
    area = board.outline.area - sum(cut.area for cut in board.cutouts)
    return count, count / area * _SQUARE_MM if area > 0 else 0.0
