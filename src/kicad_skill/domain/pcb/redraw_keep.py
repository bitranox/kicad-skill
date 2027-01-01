"""Which copper of a board stays when its tracks are drawn anew, and why; and the board with that copper alone.

:func:`kept_copper` decides it for every track, arc and via before anything is taken away. What goes is the free copper
of the nets that are drawn, and of the grounds whose pours join them on both sides: their tracks are not needed, and
their free vias are laid anew. Everything else stays, each item with a :class:`KeepReason`, so copper that nothing
would draw again is never lost.

**Drawn** is every net asked for with two pads or more that has no pour. A poured net is not drawn: a ground is joined
by its pour, and the pour of another net need not join its pads, so its copper has to stay.

**Teardrops** are zones KiCad drew round the end of a track. One whose track or via goes would be copper that widens
nothing, so it goes too. A teardrop is told to belong to the track of its net and layer that runs furthest inside it: at
a pad where two tracks meet, the end of each lies in the teardrop of the other. A locked or grouped one stays, as all
that is locked or grouped does, and is told.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.block_copper import without_items
from kicad_skill.domain.pcb.board_groups import GroupedItems
from kicad_skill.domain.pcb.copper_lock import CopperItem, CopperKind, copper_items, item_id
from kicad_skill.domain.pcb.frame import is_locked
from kicad_skill.domain.pcb.geometry import TrackView, ViaView, read_board
from kicad_skill.domain.pcb.ground_vias import old_ground_vias
from kicad_skill.domain.pcb.keep_clear import hole_gaps, on_layer
from kicad_skill.domain.pcb.polygon import Point, point_polygon_distance
from kicad_skill.domain.pcb.redraw_error import RedrawError, RedrawReason
from kicad_skill.domain.pcb.roles import is_ground_net
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, cut_items
from kicad_skill.domain.routing.copper import board_span

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, ZoneView
    from kicad_skill.domain.pcb.keep_clear import HoleGaps
    from kicad_skill.domain.pcb.pads import PadView
    from kicad_skill.domain.pcb.polygon import Polygon
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "KeepReason",
    "KeptCopper",
    "KeptItem",
    "LostTeardrop",
    "TakenItem",
    "board_zones",
    "is_joinable",
    "kept_copper",
]

_PADS_OF_A_NET = 2
#: KiCad draws a teardrop just past the middle of the via it leads to, mm.
_AT_ITS_VIA = 0.01


class KeepReason(str, Enum):
    """Why a track, an arc or a via stays."""

    BLOCK = "block"
    """A routed block's group holds it."""
    GROUP = "group"
    """Another KiCad group holds it."""
    LOCKED = "locked"
    """It is locked, and in no group."""
    OTHER_NET = "other-net"
    """Its net was not asked for."""
    POUR = "pour"
    """Its net has a pour and is no ground, so the pour alone need not join its pads."""
    ONE_SIDE = "one-side"
    """Its net is a ground without a pour on both outer layers, so no ground vias can be laid for it."""
    NOT_DRAWN = "not-drawn"
    """Its net has fewer than two pads, or it is on none: nothing would draw it again."""
    HEAT_ZONE = "heat-zone"
    """A ground via in a heat part's cooling zone."""
    PAD = "pad"
    """A ground via in a pad."""
    TRACK_END = "track-end"
    """A ground via on which a ground track ends that stays."""


@dataclass(frozen=True)
class KeptItem:
    """A track, an arc or a via that stays.

    Attributes:
        place: its place among all of the board's, from 0.
        item: it as the file has it.
        view: it on the board, its net as KiCad shows it.
        reason: why it stays.
    """

    place: int
    item: CopperItem
    view: TrackView | ViaView
    reason: KeepReason


@dataclass(frozen=True)
class TakenItem:
    """A track, an arc or a via that is taken away; the fields are those of :class:`KeptItem`."""

    place: int
    item: CopperItem
    view: TrackView | ViaView


@dataclass(frozen=True)
class LostTeardrop:
    """A teardrop whose track or via is taken away.

    Attributes:
        view: the zone.
        stays: why it stays on the board all the same; ``None`` when it was taken away.
    """

    view: ZoneView
    stays: KeepReason | None


@dataclass(frozen=True)
class KeptCopper:
    """What stays of a board's copper when it is drawn anew.

    Attributes:
        text: the board with that copper alone. Its zones are not filled anew.
        kept: the tracks, arcs and vias that stay, in file order.
        taken: those taken away, in file order.
        teardrops: the teardrops that lost their track or via, in file order.
        drawn: the nets to draw, sorted. One that kept copper joins as a whole is among them.
        relaid: the grounds asked for that are poured on both sides, sorted: without their free tracks and vias, if
            they had any, their pours need vias laid anew.
        one_sided: the grounds asked for whose tracks and vias stay for want of a pour on both sides, sorted.
    """

    text: str
    kept: tuple[KeptItem, ...]
    taken: tuple[TakenItem, ...]
    teardrops: tuple[LostTeardrop, ...]
    drawn: tuple[str, ...]
    relaid: tuple[str, ...]
    one_sided: tuple[str, ...]

    def is_on(self, text: str) -> bool:
        """The board ``text`` holds the copper that stays and no other, in whatever order.

        Raises:
            BoardFileError: the text is not a whole board.
        """
        return Counter(copper_items(text)) == Counter(kept.item for kept in self.kept)


def kept_copper(text: str, nets: Collection[str] = (), *, project: str | None = None) -> KeptCopper:
    """Which tracks, arcs and vias of the board ``text`` stay when ``nets`` are drawn anew, and the board with those.

    Args:
        text: the ``.kicad_pcb`` text.
        nets: the nets to draw, as KiCad shows their names; every net when none is named. A ground that is named gives
            its free tracks and vias like one of a whole board.
        project: the ``.kicad_pro`` text, for how near to a hole a ground via may lie; KiCad's usual gaps without it.

    Raises:
        RedrawError: the board has no net of a name in ``nets``.
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in the board text is not one.
    """
    items = copper_items(text)
    board = read_board(text)
    vias, tracks = iter(board.vias), iter(board.tracks)
    views = [next(vias) if item.kind is CopperKind.VIA else next(tracks) for item in items]
    pairs = list(zip(items, views, strict=True))
    plan = _plan(board, nets)
    grouped = GroupedItems.of(text)
    reasons = [_hold(grouped, item.uuid, locked=item.locked) or plan.reason(view) for item, view in pairs]
    vias_stay = dict(_via_reasons(text, plan.relaid, reasons, views, hole_gaps(project)))
    copper = [(item, view, vias_stay.get(at, reasons[at])) for at, (item, view) in enumerate(pairs)]
    kept = tuple(KeptItem(at, item, view, why) for at, (item, view, why) in enumerate(copper) if why is not None)
    taken = tuple(TakenItem(at, item, view) for at, (item, view, why) in enumerate(copper) if why is None)
    lost = _lost_teardrops(text, board, {*plan.drawn, *plan.relaid}, kept, grouped)
    left = without_items(text, {one.place for one in taken}) if taken else text
    gone = {place for place, drop in lost.items() if drop.stays is None}
    if gone:
        left = cut_items(left, [zone for place, zone in enumerate(_zone_spans(left)) if place in gone])
    return KeptCopper(left, kept, taken, tuple(lost.values()), plan.drawn, plan.relaid, plan.one_sided)


@dataclass(frozen=True)
class _Plan:
    """What becomes of the free copper of each net; the grounds and nets are sorted."""

    asked: frozenset[str]
    poured: frozenset[str]
    drawn: tuple[str, ...]
    relaid: tuple[str, ...]
    one_sided: tuple[str, ...]

    def reason(self, view: TrackView | ViaView) -> KeepReason | None:
        """Why free copper of the net of ``view`` stays; ``None`` when it goes, or may, as a ground's via."""
        net = view.net
        if net in self.drawn or net in self.relaid:
            return None
        if self.asked and net not in self.asked:
            return KeepReason.OTHER_NET
        if net in self.one_sided:
            return KeepReason.ONE_SIDE
        return KeepReason.POUR if net in self.poured else KeepReason.NOT_DRAWN


def _plan(board: BoardGeometry, nets: Collection[str]) -> _Plan:
    pads = Counter(pad.net for part in board.footprints for pad in part.pads if is_joinable(pad))
    known = {pad.net for part in board.footprints for pad in part.pads}
    known |= {item.net for item in (*board.zones, *board.tracks, *board.vias)}
    if unknown := sorted(set(nets) - (known - {""})):
        raise RedrawError(RedrawReason.UNKNOWN_NET, f"the board has no net {', '.join(unknown)}")
    poured = frozenset(zone.net for zone in board_zones(board) if zone.net and zone.is_pour)
    asked = frozenset(nets) or known
    grounds = sorted(net for net in poured & asked if is_ground_net(net))
    both = tuple(net for net in grounds if _poured_on_both_sides(board, net))
    drawn = tuple(sorted(net for net in asked - poured if pads[net] >= _PADS_OF_A_NET))
    return _Plan(frozenset(nets), poured, drawn, both, tuple(net for net in grounds if net not in both))


def _poured_on_both_sides(board: BoardGeometry, net: str) -> bool:
    """Ground vias can be laid for ``net``: the board itself pours it on both outer layers."""
    pours = [zone for zone in board.zones if zone.net == net and zone.polygons and zone.is_pour]
    return all(any(on_layer(zone.layers, layer) for zone in pours) for layer in COPPER_LAYERS)


def _hold(grouped: GroupedItems, uuid: str, *, locked: bool) -> KeepReason | None:
    """What of the user's or of a block's holds an item."""
    # a block's copper is locked as well, and its block says more
    if uuid in grouped.blocks:
        return KeepReason.BLOCK
    if uuid in grouped.others:
        return KeepReason.GROUP
    return KeepReason.LOCKED if locked else None


def _via_reasons(
    text: str,
    grounds: Collection[str],
    reasons: Sequence[KeepReason | None],
    views: Sequence[TrackView | ViaView],
    gaps: HoleGaps,
) -> Iterator[tuple[int, KeepReason]]:
    """Why vias of ``grounds`` that nothing marks stay, by their place on the board."""
    if not grounds:
        return
    # judged on the board without the ground tracks that go: by its UUID one that has none could not be named
    gone = {
        place
        for place, (reason, view) in enumerate(zip(reasons, views, strict=True))
        if reason is None and view.net in grounds and isinstance(view, TrackView)
    }
    places = [place for place in range(len(views)) if place not in gone]
    old = old_ground_vias(without_items(text, gone), grounds, hole_gaps=gaps)
    free, stays = {places[via.index] for via in old.free}, iter(old.stays)
    for place, view in enumerate(views):
        if isinstance(view, ViaView) and view.net in grounds and place not in free:
            why = next(stays).reason
            if reasons[place] is None:
                yield place, KeepReason(why.value)


def _zone_spans(text: str) -> list[Span]:
    return [item for item in board_span(text).items if item.is_list and item.head == "zone"]


def _lost_teardrops(
    text: str, board: BoardGeometry, nets: Collection[str], kept: Sequence[KeptItem], grouped: GroupedItems
) -> Mapping[int, LostTeardrop]:
    """The teardrops of ``nets`` whose track or via goes, by their place among the board's zones."""
    lost: dict[int, LostTeardrop] = {}
    if not any(zone.is_teardrop for zone in board.zones):
        return lost  # a large board is read for nothing
    stays = {id(one.view) for one in kept}
    for place, (span, zone) in enumerate(zip(_zone_spans(text), board.zones, strict=True)):
        if zone.is_teardrop and zone.net in nets and zone.polygons and not _is_held(board, zone, stays):
            lost[place] = LostTeardrop(zone, _hold(grouped, item_id(span), locked=is_locked(span)))
    return lost


def _is_held(board: BoardGeometry, drop: ZoneView, stays: Collection[int]) -> bool:
    """The track of the teardrop ``drop`` stays, and so does what it leads to; ``stays`` are the views that do."""
    shape = drop.polygons[0]
    tracks = [track for track in board.tracks if track.net == drop.net and on_layer(drop.layers, track.layer)]
    runs = [(_run_inside(track, shape), track) for track in tracks]
    length, own = max(runs, key=lambda run: run[0], default=(0.0, None))
    if own is None or not length or id(own) not in stays:
        return False
    vias = [via for via in board.vias if via.net == drop.net and _leads_to(shape, via.position)]
    pads = [pad for part in board.footprints for pad in part.pads if pad.net == drop.net and is_joinable(pad)]
    on_pad = any(pad.outline.contains(via.position) for pad in pads for via in vias)
    return not vias or on_pad or any(id(via) in stays for via in vias)


def _leads_to(shape: Polygon, at: Point) -> bool:
    return point_polygon_distance(at, shape) < _AT_ITS_VIA


def _run_inside(track: TrackView, shape: Polygon) -> float:
    """How much of the middle line of ``track`` lies in ``shape``, mm."""
    return sum(_piece_inside(a, b, shape) for a, b in pairwise(track.points))


def _piece_inside(a: Point, b: Point, shape: Polygon) -> float:
    marks = sorted({0.0, 1.0, *_crossings(a, b, shape)})
    middles = (((start + end) / 2, end - start) for start, end in pairwise(marks))
    inside = sum(part for at, part in middles if shape.contains(Point(a.x + at * (b.x - a.x), a.y + at * (b.y - a.y))))
    return inside * math.dist((a.x, a.y), (b.x, b.y))


def _crossings(a: Point, b: Point, shape: Polygon) -> Iterator[float]:
    """Where between ``a`` (0) and ``b`` (1) the straight crosses an edge of ``shape``."""
    along = (b.x - a.x, b.y - a.y)
    for c, d in shape.edges():
        edge = (d.x - c.x, d.y - c.y)
        across = along[0] * edge[1] - along[1] * edge[0]
        if across:
            at = ((c.x - a.x) * edge[1] - (c.y - a.y) * edge[0]) / across
            on_edge = ((c.x - a.x) * along[1] - (c.y - a.y) * along[0]) / across
            if 0 < at < 1 and 0 <= on_edge <= 1:
                yield at


def is_joinable(pad: PadView) -> bool:
    """A track can end on the pad: it has a net, and copper on an outer layer."""
    return bool(pad.net) and pad.kind != "np_thru_hole" and any(on_layer(pad.layers, on) for on in COPPER_LAYERS)


def board_zones(board: BoardGeometry) -> tuple[ZoneView, ...]:
    """The board's zones and those of its footprints."""
    return (*board.zones, *(zone for part in board.footprints for zone in part.zones))
