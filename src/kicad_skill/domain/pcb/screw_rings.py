"""Rings of ground vias in bare copper round the screw holes, so a screw or a stud gets a good ground connection.

Three steps, all on a board's text and geometry; nothing is filled here:

* :func:`screw_holes` finds the holes. A screw hole is round, unplated, without a net, from 2.5 mm on, in a footprint
  without a pad that has a net. The other holes from 2.0 mm on are told apart: naming their part takes them too.
  :func:`without_asking` tells the parts an earlier run was given by name, from the rings the board has.
* :func:`ring_items` plans a ring round each: vias at equal angles, the solder mask opened on both sides as a filled
  circle, and a keep-out for the tracks of every net on both sides, as far out as the opening and the clearance.
* :func:`with_rings` draws the plan, everything of one part in one KiCad group, ``kicad_skill:ring <REF>``. Before a
  second run :func:`cleared_rings` takes the old rings off, so the same board gives the same rings.

**What leaves a whole ring out** (:class:`RingReason`): it would leave the board or the pour of its ground, on either
side; copper of another net lies in the opening or nearer to it than the clearance, where the head of a screw would
short it (KiCad's DRC calls a track there ``solder_mask_bridge``); none of its vias finds room. A single via that meets
something is left out and counted. A ring takes the ground poured round its hole. Rings on different grounds are joined
by a metal case past the net tie: :attr:`RingPlan.nets` tells them.

**Tracks of the ring's own ground** in the keep-out go as a whole, to their far ends. What can be told without filling
is judged here: the track may go (not locked, in no group, with an id) and the outline of its ground's pour
covers, on its layer, every point where it met other copper of its net. What only the fill shows is left to the caller,
who has to check after refilling the zones that

* :attr:`RingTrack.joints` of each removed track are still one piece of copper. The pour may leave a joint bare: a
  pad's thermal relief finds no room, a neighbour cuts the pour, a small island is removed;
* the fill holds each via on both sides, and KiCad still gives it the net it was written with.

**The vias are not locked.** ``route undo`` and ``--reroute`` of the ground net take them away with its other copper;
``ground-vias`` puts them back. A via of the group the user locks is the user's from then on: it stays, and the ring
counts it as standing.

A via smaller than the board's own minimum is not refused here: the caller compares the two. Not seen, as for the
lattice: copper drawings and texts, rules of a ``.kicad_dru`` file, clearances of a single pad or zone, and a
``solder_mask_min_width`` above the clearance. Two zones of one ground that only abut do not hold a ring across their
border together; one of them has to hold all of it.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field, replace
from enum import Enum
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_groups import GroupedItems, board_groups
from kicad_skill.domain.pcb.board_ink import Area as FilledInk
from kicad_skill.domain.pcb.board_ink import mask_openings
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items, delete_copper, item_id
from kicad_skill.domain.pcb.frame import child, is_locked, layer, xy
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import (
    Area,
    Circle,
    LatticeRules,
    Pours,
    Region,
    ViaRoom,
    ViaSize,
    lattice_rules,
    rounded_place,
)
from kicad_skill.domain.pcb.ground_vias import via_body
from kicad_skill.domain.pcb.keep_clear import Shape, disc_shape, filled_shape, on_layer, track_shape
from kicad_skill.domain.pcb.owned_groups import (
    NO_ID,
    ClearedBoard,
    called,
    cleared_groups,
    mm,
    numbered,
    used_ids,
    with_groups,
)
from kicad_skill.domain.pcb.polygon import Point, flatten_circle, point_polygon_distance, point_segment_distance
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, NAME_PREFIX, keepout_item
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.routing.raw_names import with_raw_nets
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Sequence

    from kicad_skill.domain.pcb.board_ink import Shape as InkShape
    from kicad_skill.domain.pcb.copper_lock import CopperItem
    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView, ZoneView
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "RING_PREFIX",
    "Cause",
    "CauseKind",
    "LeftOut",
    "MaskCircle",
    "Ring",
    "RingPlan",
    "RingReason",
    "RingRules",
    "RingTrack",
    "ScrewHole",
    "ScrewHoles",
    "cleared_rings",
    "is_ring_group",
    "is_ring_item",
    "mask_circles",
    "out_of_their_rings",
    "ring_items",
    "ring_rules",
    "screw_holes",
    "with_rings",
    "without_asking",
]

_KEEPOUT = "ring "
#: What the name of a ring's KiCad group starts with; the part's reference follows, or its UUID when it has none.
RING_PREFIX = NAME_PREFIX + _KEEPOUT
_MASKS = ("F.Mask", "B.Mask")
_EPSILON = 1e-6
_SAME = 1e-3  # as near as two places are one
_KEEPOUT_SAGITTA = 0.01
_WRITTEN = 1e-3  # an outline's corners are written with six digits, to a micrometre on a board within a metre


class RingReason(str, Enum):
    """Why a screw hole gets no ring."""

    OFF_BOARD = "off-board"
    """The ring would pass the board's outline, a cut-out or an open edge line, or the board has no closed outline."""
    OFF_POUR = "off-pour"
    """No ground's pour holds the whole ring on both sides."""
    FOREIGN_COPPER = "foreign-copper"
    """Copper of another net lies in the opening or within the clearance round it."""
    TRACK_STAYS = "track-stays"
    """A track of the ring's own ground runs there and must stay: it is locked, in a KiCad group, or without an id."""
    TRACK_CARRIES = "track-carries"
    """A track of the ring's own ground runs there and leads to a place its pour does not reach."""
    NO_VIA = "no-via"
    """None of its vias finds room. The hole's own plated pad is told where it is what fills the place."""
    OTHER_GROUND = "other-ground"
    """The hole is another ground's than the ones asked for: that one's ring is round it and stays, or its pour is."""


class CauseKind(str, Enum):
    """What kind of copper leaves a ring out."""

    PAD = "pad"
    VIA = "via"
    TRACK = "track"
    POUR = "pour"
    RING = "ring"


@dataclass(frozen=True)
class RingRules:
    """How a ring is laid out, mm. The radii are given from the rim of the hole, so they grow with it.

    Attributes:
        count: how many vias, at equal angles.
        via_out: from the rim to the centre of a via.
        open_out: from the rim to the edge of the opening in the solder mask.
        smallest: the smallest hole that is taken for a screw hole by itself.
        named_from: the smallest hole of a named part that gets a ring, and the smallest that is told.
        lattice: the via and the board's clearances, shared with the lattice of ground vias.

    Raises:
        ValueError: one of them is not a positive number.
    """

    count: int = 12
    via_out: float = 1.1
    open_out: float = 1.6
    smallest: float = 2.5
    named_from: float = 2.0
    lattice: LatticeRules = field(default_factory=LatticeRules)

    def __post_init__(self) -> None:
        for name in ("count", "via_out", "open_out", "smallest", "named_from"):
            if not 0 < getattr(self, name) < math.inf:
                raise ValueError(f"{name} must be a positive number, got {getattr(self, name)}")


@dataclass(frozen=True)
class ScrewHole:
    """A hole a screw may go through.

    Attributes:
        reference: its part's reference.
        number: its pad's number, ``""`` for a bare hole.
        centre: where it is, mm.
        diameter: its drill, a slot's longer side, mm.
        net: its pad's net, ``""`` for none.
        part: its part's UUID.
    """

    reference: str
    number: str
    centre: Point
    diameter: float
    net: str = ""
    part: str = ""


@dataclass(frozen=True)
class ScrewHoles:
    """The holes of a board that are large enough for a screw, in file order.

    Attributes:
        taken: those that get a ring: the screw holes, and the holes of the parts that were named.
        others: those that get one only when their part is named (``--hole REF``).
        not_found: the names that gave no hole: no such part, or none of its holes is large enough.
    """

    taken: tuple[ScrewHole, ...] = ()
    others: tuple[ScrewHole, ...] = ()
    not_found: tuple[str, ...] = ()


@dataclass(frozen=True)
class Cause:
    """The copper that leaves a ring out: its kind, its net, where it is and, for a pad, its name (``R1.2``).

    A track is told by where it starts, a pour and a ring by the hole they lie at.
    """

    kind: CauseKind
    net: str
    at: Point
    name: str = ""

    @property
    def message(self) -> str:
        """It in a few words.

        Example:
            >>> Cause(CauseKind.PAD, "VCC", Point(3, 4.5), "R1.2").message
            'pad R1.2 on VCC at 3, 4.5'
        """
        named = f" {self.name}" if self.name else ""
        return f"{self.kind.value}{named} on {self.net or 'no net'} at {mm(self.at.x)}, {mm(self.at.y)}"


@dataclass(frozen=True)
class RingTrack:
    """A track of the ring's own ground that goes, and the points where it met other copper of its net or ended.

    The pour has to join the ``joints`` again; check that once it is filled.
    """

    uuid: str
    layer: str
    joints: tuple[Point, ...]


@dataclass(frozen=True)
class Ring:
    """One ring.

    Attributes:
        hole: the hole it is round.
        net: the ground it lands on.
        opening: the opening in the solder mask.
        keepout: as far as tracks are kept out.
        vias: its new vias.
        lost: how many vias of the full ring found no room.
        standing: how many stand there already, on the ring's ground.
        tracks: the tracks of its own ground that go.
        openings: the mask openings of the user that reach into it; they stay.
    """

    hole: ScrewHole
    net: str
    opening: Circle
    keepout: Circle
    vias: tuple[Point, ...]
    lost: int = 0
    standing: int = 0
    tracks: tuple[RingTrack, ...] = ()
    openings: tuple[str, ...] = ()


@dataclass(frozen=True)
class LeftOut:
    """A hole that gets no ring, and the copper to blame where there is some."""

    hole: ScrewHole
    reason: RingReason
    cause: Cause | None = None


@dataclass(frozen=True)
class RingPlan:
    """The rings of a board, and the holes that get none, by where the holes lie."""

    via: ViaSize = field(default_factory=ViaSize)
    rings: tuple[Ring, ...] = ()
    left_out: tuple[LeftOut, ...] = ()

    @property
    def nets(self) -> tuple[str, ...]:
        """The grounds the rings land on. More than one: a metal case joins them past the net tie."""
        return tuple(sorted({ring.net for ring in self.rings}))

    @property
    def avoid(self) -> tuple[Circle, ...]:
        """The openings, for ``lattice_points``. Its vias keep off the ring's own only on a board that has the rings."""
        return tuple(ring.opening for ring in self.rings)


def ring_rules(project: str | None) -> RingRules:
    """The usual ring with the clearances a ``.kicad_pro`` text asks for; without a readable text the usual ones.

    Example:
        >>> ring_rules('{"net_settings": {"classes": [{"name": "Default", "clearance": 0.3}]}}').lattice.gaps.copper
        0.3
    """
    return RingRules(lattice=lattice_rules(project))


def screw_holes(board: BoardGeometry, rules: RingRules, named: Collection[str] = ()) -> ScrewHoles:
    """The holes of ``board`` a screw may go through; the holes of the parts ``named`` are taken, plated ones too."""
    taken, others = list[ScrewHole](), list[ScrewHole]()
    for fp in board.footprints:
        wired = any(pad.net for pad in fp.pads)
        for pad in fp.pads:
            if pad.drill is None or max(pad.drill) < rules.named_from - _EPSILON:
                continue
            hole = ScrewHole(fp.reference, pad.number, pad.centre, max(pad.drill), pad.net, fp.uuid)
            bare = pad.kind == "np_thru_hole" and pad.drill[0] == pad.drill[1] and not wired
            is_screw = bare and hole.diameter >= rules.smallest - _EPSILON
            (taken if is_screw or fp.reference in named else others).append(hole)
    have = {hole.reference for hole in taken}
    return ScrewHoles(tuple(taken), tuple(others), tuple(name for name in dict.fromkeys(named) if name not in have))


def without_asking(text: str, board: BoardGeometry, rules: RingRules) -> tuple[str, ...]:
    """The parts whose holes were named for a ring by an earlier run, so that the next one lays it unasked.

    Told by the ring group of the part: it holds more rings than the part has holes that get one by themselves. So a
    part with one hole of each kind is not taken for a named one. A group whose part is gone names none.

    Args:
        text: the board, its rings not cleared yet.
        board: the same board, read.
        rules: which holes get a ring by themselves.
    """
    circles = {
        item_id(item) for item in board_span(text).items if item.head == "gr_circle" and layer(item) == _MASKS[0]
    }
    holes = screw_holes(board, rules)
    alone, others = (Counter(hole.reference for hole in some) for some in (holes.taken, holes.others))
    drawn = {
        group.name.removeprefix(RING_PREFIX): len(circles.intersection(group.members))
        for group in board_groups(text)
        if is_ring_group(group.name)
    }
    return tuple(name for name, rings in drawn.items() if name in others and rings > alone[name])


# --- planning


@dataclass(frozen=True)
class _Copper:
    """A pad, via or track that reaches an outer layer."""

    cause: Cause
    shape: Shape


@dataclass(frozen=True)
class _Track:
    """A track with what the board's text says of it."""

    view: TrackView
    shape: Shape
    uuid: str
    stays: bool


@dataclass(frozen=True)
class _Reach:
    """How far a ring round one hole reaches from its centre, mm."""

    via: float
    opening: float
    keepout: float
    on_board: float
    in_pour: float

    @classmethod
    def of(cls, hole: ScrewHole, rules: RingRules) -> _Reach:
        rim, lattice = hole.diameter / 2, rules.lattice
        via, opening = rim + rules.via_out, rim + rules.open_out
        return cls(
            via,
            opening,
            opening + lattice.gaps.widest,
            max(opening, via + lattice.to_edge),
            max(opening, via + lattice.via.diameter / 2),
        )


def _outer(layers: Iterable[str]) -> bool:
    held = tuple(layers)
    return any(on_layer(held, name) for name in COPPER_LAYERS)


def _coppers(board: BoardGeometry) -> Iterator[_Copper]:
    """Every pad, via and track a screw head can touch. A bare hole's pad has no copper."""
    for fp in board.footprints:
        for pad in fp.pads:
            if _outer(pad.layers) and not (pad.kind == "np_thru_hole" and pad.size == pad.drill):
                cause = Cause(CauseKind.PAD, pad.net, pad.centre, f"{fp.reference}.{pad.number}")
                yield _Copper(cause, filled_shape(pad.outline, 0.0, slack=pad.outline_slack))
    for via in board.vias:
        if _outer(via.layers):
            cause = Cause(CauseKind.VIA, via.net, via.position)
            yield _Copper(cause, disc_shape(via.position, via.size, 0.0))
    for track in board.tracks:
        if track.layer in COPPER_LAYERS:
            yield _Copper(Cause(CauseKind.TRACK, track.net, track.start), track_shape(track, 0.0))


def _tracks(text: str, board: BoardGeometry) -> tuple[_Track, ...]:
    """The tracks of ``board`` with their ids; both readers keep them in file order."""
    grouped = GroupedItems.of(text)
    held = grouped.blocks | grouped.others
    items = [item for item in copper_items(text) if item.kind is not CopperKind.VIA]

    def stays(item: CopperItem) -> bool:
        return item.locked or not item.uuid or item.uuid in held

    return tuple(
        _Track(view, track_shape(view, 0.0), item.uuid, stays(item))
        for view, item in zip(board.tracks, items, strict=True)
    )


class _Planner:
    """What the rings of one board are judged by."""

    def __init__(
        self, text: str, board: BoardGeometry, grounds: Collection[str], rules: RingRules, others: Collection[str]
    ) -> None:
        zones = [z for z in (*board.zones, *(z for fp in board.footprints for z in fp.zones)) if z.polygons]
        self._board, self._grounds, self._rules = board, grounds, rules
        self._poured = [zone for zone in zones if not zone.is_keepout]
        self._bare = [zone for zone in zones if "copperpour" in zone.keepout]
        self._under, self._others = (Pours(self._poured, nets, 0.0) for nets in (grounds, others))
        self._copper = tuple(_coppers(board))
        self._tracks = _tracks(text, board)
        self._opened = [
            (called(item), shapes)
            for item in board_span(text).items
            if item.is_list and (shapes := mask_openings(item))
        ]
        self._room = ViaRoom(board, board.outline, grounds, rules.lattice, ()) if board.outline is not None else None

    def ring(self, hole: ScrewHole) -> Ring | LeftOut:
        """The ring round ``hole``, or why there is none."""
        reach = _Reach.of(hole, self._rules)
        if self._room is None or not self._on_board(hole.centre, reach.on_board):
            return LeftOut(hole, RingReason.OFF_BOARD)
        net = self._under.ground_at(hole.centre)
        if net is None:
            return self._off_pour(hole)
        foreign = self._foreign(hole, net, reach.keepout)
        if foreign is not None:
            return LeftOut(hole, RingReason.FOREIGN_COPPER, foreign)
        if not self._in_pour(hole.centre, reach.in_pour):
            return LeftOut(hole, RingReason.OFF_POUR)
        inside = [t for t in self._tracks if self._is_inside(t, hole.centre, net, reach.keepout)]
        kept = self._kept(hole, inside)
        if kept is not None:
            return kept
        full = replace(
            Ring(hole, net, Circle(hole.centre, reach.opening), Circle(hole.centre, reach.keepout), ()),
            tracks=tuple(RingTrack(t.uuid, t.view.layer, self._joints(t)) for t in inside),
            openings=tuple(name for name, shapes in self._opened if _reaches(shapes, hole.centre, reach.opening)),
        )
        return self._with_vias(full, reach.via, self._room)

    def _off_pour(self, hole: ScrewHole) -> LeftOut:
        """Why a hole none of the grounds asked for is poured round gets no ring."""
        other = self._others.ground_at(hole.centre)
        if other is None:
            return LeftOut(hole, RingReason.OFF_POUR)
        return LeftOut(hole, RingReason.OTHER_GROUND, Cause(CauseKind.POUR, other, hole.centre))

    def _on_board(self, centre: Point, reach: float) -> bool:
        board = self._board
        if board.outline is None or not Region(board.outline, reach).holds(centre):
            return False
        lines = [edge for line in board.open_outline for edge in (tuple(pairwise(line)) or ((line[0], line[0]),))]
        return not any(Region(cut, reach).touches(centre) for cut in board.cutouts) and not any(
            point_segment_distance(centre, a, b) < reach - _EPSILON for a, b in lines
        )

    def _in_pour(self, centre: Point, reach: float) -> bool:
        if any(Area.of(zone, reach).touches(centre) for zone in self._bare if _outer(zone.layers)):
            return False
        return Pours(self._poured, self._grounds, reach).ground_at(centre) is not None

    def _foreign(self, hole: ScrewHole, net: str, reach: float) -> Cause | None:
        """The nearest copper of another net within ``reach`` of the hole. Its own pad without a net is part of it."""
        near = [
            (item.shape.distance(hole.centre), item.cause)
            for item in self._copper
            if item.cause.net != net and not (item.cause.at == hole.centre and not item.cause.net)
        ]
        off, cause = min(near, key=lambda found: found[0], default=(math.inf, None))
        if cause is not None and off < reach - _EPSILON:
            return cause
        pour = next((zone for zone in self._poured if self._pours_over(zone, hole.centre, net, reach)), None)
        return Cause(CauseKind.POUR, pour.net, hole.centre) if pour is not None else None

    def _pours_over(self, zone: ZoneView, centre: Point, net: str, reach: float) -> bool:
        """``zone`` is another net's and has the copper somewhere within ``reach``, by its rank against the ground's."""
        if zone.net == net or not Area.of(zone, reach).touches(centre):
            return False
        for name in (name for name in COPPER_LAYERS if on_layer(zone.layers, name)):
            here = (z for z in self._poured if z.net == net and on_layer(z.layers, name))
            own = [z.priority for z in here if Area.of(z, 0.0).holds(centre)]
            if zone.priority >= max(own):
                return True
        return False

    @staticmethod
    def _is_inside(track: _Track, centre: Point, net: str, reach: float) -> bool:
        return (
            track.view.net == net
            and track.view.layer in COPPER_LAYERS
            and track.shape.distance(centre) < reach - _EPSILON
        )

    def _kept(self, hole: ScrewHole, inside: Sequence[_Track]) -> LeftOut | None:
        """Why the tracks ``inside`` the ring cannot all go; ``None`` when they can."""
        for track in inside:
            cause = Cause(CauseKind.TRACK, track.view.net, track.view.start)
            if track.stays:
                return LeftOut(hole, RingReason.TRACK_STAYS, cause)
            if not all(self._poured_at(joint, track.view) for joint in self._joints(track)):
                return LeftOut(hole, RingReason.TRACK_CARRIES, cause)
        return None

    def _poured_at(self, joint: Point, track: TrackView) -> bool:
        bare = (Area.of(zone, 0.0) for zone in self._bare if on_layer(zone.layers, track.layer))
        return self._under.ground_on(track.layer, joint) == track.net and not any(a.touches(joint) for a in bare)

    def _joints(self, track: _Track) -> tuple[Point, ...]:
        """The ends of ``track`` and every place where a track's end, a via or a pad of its net and layer lies on it."""
        net, name = track.view.net, track.view.layer
        others = [p for t in self._board.tracks if (t.net, t.layer) == (net, name) for p in (t.start, t.end)]
        others += [via.position for via in self._board.vias if via.net == net and _outer(via.layers)]
        others += [
            pad.centre
            for fp in self._board.footprints
            for pad in fp.pads
            if pad.net == net and on_layer(pad.layers, name)
        ]
        ends = (track.view.start, track.view.end)
        return tuple(dict.fromkeys((*ends, *(p for p in others if track.shape.distance(p) <= _EPSILON))))

    def _with_vias(self, ring: Ring, radius: float, room: ViaRoom) -> Ring | LeftOut:
        centre, count = ring.hole.centre, self._rules.count
        given, standing = list[Point](), 0
        for k in range(count):
            angle = 2 * math.pi * k / count
            spot = rounded_place(centre.x + radius * math.cos(angle), centre.y + radius * math.sin(angle))
            if room.free_for(spot) == ring.net:
                room.stand(spot, ring.net)
                given.append(spot)
            elif self._stands(spot, ring.net):
                standing += 1
        if not given and not standing:
            return LeftOut(ring.hole, RingReason.NO_VIA, self._own_pad(ring, radius))
        return replace(ring, vias=tuple(given), standing=standing, lost=count - len(given) - standing)

    def _own_pad(self, ring: Ring, radius: float) -> Cause | None:
        """The plated pad of the ring's hole where it takes the place of the vias, ``radius`` from the centre."""
        lattice = self._rules.lattice
        for item in self._copper:
            if item.cause.kind is CauseKind.PAD and item.cause.at == ring.hole.centre:
                own = item.cause.net == ring.net
                need = lattice.to_own_pad if own else lattice.to_foreign((ring.net,), item.cause.net)
                if item.shape.distance(Point(item.cause.at.x + radius, item.cause.at.y)) < need - _EPSILON:
                    return item.cause
        return None

    def _stands(self, spot: Point, net: str) -> bool:
        return any(
            via.net == net and math.dist((via.position.x, via.position.y), (spot.x, spot.y)) < _SAME
            for via in self._board.vias
        )


def _reaches(shapes: Iterable[InkShape], centre: Point, radius: float) -> bool:
    """Some of ``shapes`` lies within ``radius`` of ``centre``."""
    return any(
        point_polygon_distance(centre, shape.polygon) < radius - _EPSILON
        if isinstance(shape, FilledInk)
        else point_segment_distance(centre, shape.a, shape.b) - shape.half < radius - _EPSILON
        for shape in shapes
    )


def ring_items(
    text: str,
    holes: Sequence[ScrewHole],
    grounds: Collection[str],
    rules: RingRules,
    *,
    others: Collection[str] = (),
) -> RingPlan:
    """The rings round ``holes`` on the board ``text``, from which :func:`cleared_rings` took the old ones.

    The holes are taken by where they lie, so where two rings meet the same one gives way whatever the file's order.

    Args:
        text: the board.
        holes: the holes to put a ring round (:attr:`ScrewHoles.taken`).
        grounds: the ground nets that have a pour.
        rules: the ring, the via and the board's clearances (:func:`ring_rules`).
        others: ground nets with a pour that get no ring in this run; a hole in one is told as that ground's.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in the board text is not one.
    """
    planner = _Planner(text, read_board(text), grounds, rules, others)
    ordered = sorted(holes, key=lambda h: (h.centre.x, h.centre.y, h.reference, h.number))
    found = [planner.ring(hole) for hole in ordered]
    return RingPlan(
        rules.lattice.via,
        tuple(ring for ring in found if isinstance(ring, Ring)),
        tuple(one for one in found if isinstance(one, LeftOut)),
    )


# --- on the board


def is_ring_item(item: Span) -> bool:
    """Whether ``item`` of a ring's group is of the ring: a via, a mask circle or the keep-out. A locked one is not."""
    if is_locked(item):
        return False
    if item.head == "zone":
        name = child(item, "name")
        return name is not None and len(name.items) > 1 and name.items[1].text.startswith(RING_PREFIX)
    return item.head == "via" or (item.head == "gr_circle" and layer(item) in _MASKS)


def is_ring_group(name: str) -> bool:
    """Whether a KiCad group of this name holds the ring of a screw hole."""
    return name.startswith(RING_PREFIX)


@dataclass(frozen=True)
class MaskCircle:
    """A round opening drawn on a solder mask, as a ring has one on either side.

    Attributes:
        uuid: its UUID.
        layer: ``F.Mask`` or ``B.Mask``.
        centre: its centre, mm.
        radius: its radius, mm.
    """

    uuid: str
    layer: str
    centre: Point
    radius: float


def mask_circles(text: str) -> tuple[MaskCircle, ...]:
    """The round openings drawn on the board ``text``'s solder masks, whether of a ring or the user's own."""
    items = (item for item in board_span(text).items if item.head == "gr_circle")
    drawn = ((item, layer(item), xy(child(item, "center")), xy(child(item, "end"))) for item in items)
    return tuple(
        MaskCircle(item_id(item), mask, Point(*centre), math.dist(centre, end))
        for item, mask, centre, end in drawn
        if mask in _MASKS and centre and end
    )


def out_of_their_rings(text: str, board: BoardGeometry, parts: Iterable[str]) -> tuple[str, ...]:
    """Those of ``parts`` that have a ring group on the board and do not stand in it.

    A part stands in its rings when a hole of it lies in the middle of every opening of the group: after a turn that
    may be another hole than the one the ring was laid for. A group without an opening shows no place, so no part is
    taken to stand in it.

    Args:
        text: the board.
        board: the same board, read.
        parts: references.
    """
    rings = {group.name: set(group.members) for group in board_groups(text) if is_ring_group(group.name)}
    ringed = [ref for ref in parts if RING_PREFIX + ref in rings]
    circles = mask_circles(text) if ringed else ()

    def stands(ref: str) -> bool:
        holes = [pad.centre for fp in board.footprints if fp.reference == ref for pad in fp.pads if pad.drill]
        middles = [one.centre for one in circles if one.uuid in rings[RING_PREFIX + ref]]
        return bool(middles) and all(any(_is_at(hole, middle) for hole in holes) for middle in middles)

    return tuple(ref for ref in ringed if not stands(ref))


def _is_at(a: Point, b: Point) -> bool:
    return math.dist((a.x, a.y), (b.x, b.y)) <= _SAME


def cleared_rings(text: str, kept: Collection[str] = ()) -> ClearedBoard:
    """``text`` without the rings an earlier run drew; what else is in their groups stays on the board and is named.

    The items with the UUIDs ``kept``, the rings of a ground nobody asked for, stay in their groups as they are. A group
    with no other ring stays whole, whatever else is in it.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    drawn = {item_id(item) for item in board_span(text).items if item.is_list and is_ring_item(item)}
    rings = (set(group.members) for group in board_groups(text) if is_ring_group(group.name))
    whole = (ids for ids in rings if ids.intersection(kept) and not (ids & drawn).difference(kept))
    return cleared_groups(text, is_ring_group, is_ring_item, kept=frozenset(kept).union(*whole))


def with_rings(text: str, plan: RingPlan) -> str:
    """The board ``text`` (:func:`cleared_rings`) with the rings of ``plan`` drawn and the tracks in their way gone.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    used = used_ids(text)
    wanted: dict[str, dict[str, str]] = {group.name: {} for group in board_groups(text) if is_ring_group(group.name)}
    for ring in plan.rings:
        name = ring.hole.reference or ring.hole.part
        bodies = with_raw_nets(_drawn(ring, plan.via, name), text)
        wanted.setdefault(RING_PREFIX + name, {}).update(numbered(bodies, used, space=RING_PREFIX))
    doomed = {track.uuid for ring in plan.rings for track in ring.tracks}
    return with_groups(delete_copper(text, doomed) if doomed else text, wanted)


def _drawn(ring: Ring, via: ViaSize, name: str) -> Iterator[str]:
    """The items of ``ring``, their UUIDs open."""
    for at in ring.vias:
        yield via_body(at, ring.net, via)
    centre, radius = ring.opening.centre, ring.opening.radius
    for mask in _MASKS:
        yield (
            f"\t(gr_circle\n\t\t(center {mm(centre.x)} {mm(centre.y)})\n"
            f"\t\t(end {mm(centre.x + radius)} {mm(centre.y)})\n"
            f"\t\t(stroke\n\t\t\t(width 0)\n\t\t\t(type solid)\n\t\t)\n\t\t(fill yes)\n"
            f'\t\t(layer "{mask}")\n\t\t(uuid "{NO_ID}")\n\t)\n'
        )
    # its corners, once rounded, stay in the circle: the plan looked at no track outside, so none may meet it
    outline = flatten_circle(ring.keepout.centre, ring.keepout.radius - _WRITTEN, sagitta=_KEEPOUT_SAGITTA)
    keepout = keepout_item(outline, COPPER_LAYERS, name=_KEEPOUT + name, vias=True)
    yield keepout.replace(item_id(spans(keepout.strip())), NO_ID)
