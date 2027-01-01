"""Place a board's parts in its text: by courtyard centre, packed into regions, mated to a pad, at a pin.

:class:`Placer` holds a ``.kicad_pcb`` text and moves footprints in it, one
:func:`~kicad_skill.domain.placement.move_footprint` call per placement, so a locked part is refused
and the keep-outs inside a footprint move with it. It never writes a file and never flips a part to
the other side. Every position is a courtyard centre (the centre :func:`move_footprint` turns about)
and every rotation an absolute footprint angle.

Free space is judged on courtyard boxes at the rotation a part would take: a spot is free when the
box keeps ``gap`` from every other courtyard box on the same side, ``edge_margin`` from the board
edge and cut-outs, and ``hole_keepout`` from a mounting hole's centre (rule 23). Parts that a spec
or a call is about to place do not count as obstacles until they are placed. Candidate spots lie on
a 0.5 mm grid. Each part also takes the box its reference label will need
(:mod:`~kicad_skill.domain.pcb.label_room`): a spot is free only when one of the part's label boxes
is free there too, and no courtyard comes near a label box already kept, so every reference finds a
spot afterwards (:attr:`PlacementSpec.label_room` turns this off).

* :meth:`Placer.place`: one part to a centre and rotation.
* :meth:`Placer.pack`: parts into a region, each at the first free spot in reading order (top row
  first, left first): pwm's ``shelf_pack`` generalised so a fixed part inside the region is stepped
  around rather than overlapped. :class:`RegionFullError` names every part that found no spot.
* :meth:`Placer.fill`: parts into a region, each at the free spot nearest the parts it shares a
  signal net with, among those already placed (supply and ground nets join everything, so a spec
  lists them in ``quiet_nets``).
* :meth:`Placer.mate`: a part so one of its pads lands at an offset from another part's pad.
* :meth:`Placer.decouple`: a capacitor (or a net tie) at an IC pin, its pad on the pin's net facing
  the pin (rule 12), ``gap`` from it edge to edge (rule 11 aims at about 2 mm). It tries the side
  facing away from the IC first, then the two sides beside the pin, widening the gap in 0.5 mm steps
  up to 5 mm, rule 11's warning limit; with no free spot there it takes the free spot nearest the pin
  and says so in :attr:`Placer.notes`.
* :meth:`Placer.apply`: a whole :class:`PlacementSpec`: fixed spots, then regions, then mates, then
  the decoupling still left. A capacitor whose IC a region places is decoupled right after that IC,
  before the region's next part: rule 4 gives the spot at a pin to the small capacitor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from math import ceil, dist, floor
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb import frame
from kicad_skill.domain.pcb.connectors import is_connector
from kicad_skill.domain.pcb.geometry import FootprintView, read_board
from kicad_skill.domain.pcb.label_room import Label, label_boxes, label_clear, label_gap, label_ink, label_on_board
from kicad_skill.domain.pcb.lint_support import (
    DECOUPLING_WARNING,
    HOLE_KEEPOUT,
    PAD_EDGE_DISTANCE,
    is_hole,
)
from kicad_skill.domain.pcb.polygon import Box, Point, boundary_distance, polygon_inside, polygons_overlap
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.silk import (
    LABEL_SIDES,
    ReferencePlacement,
    SilkLimits,
    place_references,
    sides_toward,
    span_of,
)
from kicad_skill.domain.pcb.untangle import UntangleResult, UntangleScope, plan_untangle
from kicad_skill.domain.placement import PlacementError, move_footprint
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, PadView
    from kicad_skill.domain.pcb.roles import Roles

__all__ = [
    "DECOUPLE_GAP",
    "GRID",
    "PART_GAP",
    "Away",
    "Decouple",
    "Fill",
    "Mate",
    "PlacementSpec",
    "Placer",
    "Region",
    "RegionFullError",
    "Spot",
    "Tether",
    "chain_rank",
]

#: Courtyard to courtyard, mm: room for a track between two parts and for their reference texts.
PART_GAP = 1.0
#: A decoupling capacitor's supply pad to its pin, edge to edge, mm (rule 11 aims at about 2 mm).
DECOUPLE_GAP = 2.0
#: Candidate spots lie on this grid, mm.
GRID = 0.5
_GAP_STEP = 0.5
_CELL_TRIES = 400  # free spots an IC tries for one that seats all its capacitors, before it gives up on that
_TURNS = (0.0, 90.0, 180.0, 270.0)
_EPSILON = 1e-6


class RegionFullError(PlacementError):
    """Parts that found no free spot in their region; ``refs`` names them, in the order they were tried."""

    def __init__(self, region: Box, refs: Sequence[str]) -> None:
        self.refs = tuple(refs)
        super().__init__(
            f"no free spot in the region ({region.x0:g}, {region.y0:g})-({region.x1:g}, {region.y1:g}) for "
            f"{', '.join(self.refs)}; give the region more room or fewer parts"
        )


class Fill(str, Enum):
    """How a region takes its parts: in reading order (:meth:`Placer.pack`) or by their nets (:meth:`Placer.fill`)."""

    ROWS = "rows"
    NETS = "nets"


@dataclass(frozen=True)
class Spot:
    """Where one part goes: its courtyard centre, mm, and its angle; ``None`` keeps the angle it has."""

    x: float
    y: float
    rotation: float | None = None


@dataclass(frozen=True)
class Region:
    """A box of the board and the parts placed into it, in the order given."""

    box: Box
    refs: tuple[str, ...]
    fill: Fill = Fill.ROWS
    gap: float = PART_GAP
    overflow: Box | None = None  # where a NETS part that finds no spot in ``box`` may go instead


@dataclass(frozen=True)
class Mate:
    """Part ``ref``'s pad ``pad`` goes ``offset`` mm from pad ``anchor`` (``U2.4``), the part turned to ``rotation``."""

    ref: str
    pad: str
    anchor: str
    offset: tuple[float, float] = (0.0, 0.0)
    rotation: float | None = None


@dataclass(frozen=True)
class Decouple:
    """Capacitor (or net tie) ``cap`` at pin ``pin`` (``U2.8``), ``gap`` mm from it, inside ``region`` when given."""

    cap: str
    pin: str
    gap: float = DECOUPLE_GAP
    region: Box | None = None


@dataclass(frozen=True)
class Away:
    """Keep ``ref``'s courtyard ``distance`` mm from ``source``'s where a free spot allows (rule 18)."""

    ref: str
    source: str
    distance: float


@dataclass(frozen=True)
class Tether:
    """Keep the moved part's pad ``pad`` within ``most`` mm of ``pin`` (``U1.3``), pad edge to pad edge (rule 13)."""

    pad: str
    pin: str
    most: float


@dataclass(frozen=True)
class PlacementSpec:
    """What :meth:`Placer.apply` places, in order: fixed spots, regions, mates, decoupling.

    Attributes:
        fixed: parts moved to a given spot first. Parts named nowhere stay where they are.
        regions: boxes and the parts packed or filled into them.
        mates: parts placed by a pad, after the regions.
        decouple: capacitors and net ties placed at a pin.
        near: parts that :attr:`Fill.NETS` puts nearest a pin (``U1.3``) instead of nearest their signal
            nets: a bulk capacitor shares only supply and ground with the rest (rule 13).
        chain: the power entry chain in netlist order, input connector first, regulator last (rule
            16). :attr:`Fill.NETS` lays it as a path: the regulator first, as far from the connector
            as the parts between need, then each part at the free spot nearest the chain part
            before it, edge to edge, and among those nearest the regulator; where a free spot
            allows, no nearer the connector than the part before it and no farther from the
            regulator.
        away: parts kept from hot parts where a free spot allows.
        quiet_nets: nets :attr:`Fill.NETS` ignores when it looks for a part's neighbours.
        edge_margin: a courtyard's least distance from the board edge, mm (rule 22).
        hole_keepout: a courtyard's least distance from a mounting hole's centre, mm (rule 23).
        label_room: keep room beside each part for its reference label while packing and filling
            (:mod:`~kicad_skill.domain.pcb.label_room`); off packs parts a courtyard gap apart and
            leaves the labels to find what room is left.
    """

    fixed: Mapping[str, Spot] = field(default_factory=lambda: {})
    regions: tuple[Region, ...] = ()
    mates: tuple[Mate, ...] = ()
    decouple: tuple[Decouple, ...] = ()
    near: Mapping[str, str] = field(default_factory=lambda: {})
    chain: tuple[str, ...] = ()
    away: tuple[Away, ...] = ()
    quiet_nets: frozenset[str] = frozenset()
    edge_margin: float = PAD_EDGE_DISTANCE
    hole_keepout: float = HOLE_KEEPOUT
    label_room: bool = True

    def refs(self) -> frozenset[str]:
        """Every part the spec moves."""
        moved = {*self.fixed, *(r for region in self.regions for r in region.refs)}
        return frozenset({*moved, *(m.ref for m in self.mates), *(d.cap for d in self.decouple)})


@dataclass(frozen=True)
class _Part:
    """A footprint as the board was read, with the centre it turns about."""

    view: FootprintView
    pivot: Point


def _pivot(view: FootprintView, local: tuple[float, float] | None) -> Point:
    if local is None:
        return view.position
    x, y = frame.FootprintFrame(origin=(view.position.x, view.position.y), angle=view.angle).to_board(local)
    return Point(x, y)


def _grid(low: float, high: float) -> list[float]:
    """Grid values from ``low`` to ``high``, both ends included when they fall on the grid."""
    first, last = ceil(low / GRID - _EPSILON), floor(high / GRID + _EPSILON)
    return [round(i * GRID, 6) for i in range(first, last + 1)]


@dataclass(frozen=True)
class _Field:
    """What a part being placed must keep clear of: other courtyards grown by the gap, hole centres, labels.

    ``courtyards`` are the same courtyards as ``obstacles``, not grown: a label box keeps its own
    gap from them. ``labels`` are the label boxes kept for the other parts.
    """

    obstacles: tuple[Box, ...]
    holes: tuple[Point, ...]
    courtyards: tuple[Box, ...] = ()
    labels: tuple[Label, ...] = ()


def _grown(box: Box, by: float) -> Box:
    return Box(box.x0 - by, box.y0 - by, box.x1 + by, box.y1 + by)


def _apart(first: Box, second: Box) -> bool:
    """The boxes share no area; touching edges are apart."""
    return (
        first.x1 <= second.x0 + _EPSILON
        or second.x1 <= first.x0 + _EPSILON
        or first.y1 <= second.y0 + _EPSILON
        or second.y1 <= first.y0 + _EPSILON
    )


def _box_point_gap(box: Box, point: Point) -> float:
    dx = max(box.x0 - point.x, 0.0, point.x - box.x1)
    dy = max(box.y0 - point.y, 0.0, point.y - box.y1)
    return (dx * dx + dy * dy) ** 0.5


def _box_gap(first: Box, second: Box) -> float:
    dx = max(first.x0 - second.x1, 0.0, second.x0 - first.x1)
    dy = max(first.y0 - second.y1, 0.0, second.y0 - first.y1)
    return (dx * dx + dy * dy) ** 0.5


@dataclass(frozen=True)
class _Seat:
    """A capacitor at a pin: its pad on the pin's net, its other pad, and the pin's centre and copper box."""

    cap: str
    supply: str
    ground: str
    pin_centre: Point
    pin_box: Box


class Placer:
    """A board text and the placements made in it (see the module text).

    Example:
        >>> board = '''(kicad_pcb (footprint "R" (layer "F.Cu") (at 5 5) (property "Reference" "R1")
        ...   (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd"))))'''
        >>> placer = Placer(board)
        >>> placer.place("R1", Point(10, 20), 90)
        >>> placer.text().split("\\n")[0]
        '(kicad_pcb (footprint "R" (layer "F.Cu") (at 10 20 90) (property "Reference" "R1")'
    """

    def __init__(self, text: str, *, spec: PlacementSpec | None = None) -> None:
        self._text = text
        self._board: BoardGeometry = read_board(text)
        locals_ = {
            frame.reference(item): frame.local_centre(item) for item in spans(text).items if item.head == "footprint"
        }
        self._parts = {fp.reference: _Part(fp, _pivot(fp, locals_.get(fp.reference))) for fp in self._board.footprints}
        self._pose: dict[str, tuple[Point, float]] = {ref: (p.pivot, p.view.angle) for ref, p in self._parts.items()}
        self._placed: list[str] = []
        self._pending: set[str] = set()
        self._spec = spec or PlacementSpec()
        self.notes: list[str] = []
        self._inks = {ref: label_ink(part.view) for ref, part in self._parts.items()}
        self._labels: dict[str, tuple[tuple[Point, float], Label]] = {}
        self._fitted: dict[tuple[str, tuple[Point, float]], Label] = {}
        self._unkept: dict[tuple[str, tuple[Point, float]], Label | None] = {}
        self._silk = SilkLimits()

    # --- what the board holds now ------------------------------------------------------------

    def text(self) -> str:
        """The board text with every placement made so far."""
        return self._text

    def unplaced(self, refs: Iterable[str]) -> tuple[str, ...]:
        """The given references this placer has not placed yet, in the order given."""
        return tuple(ref for ref in refs if ref not in self._placed)

    def centre(self, ref: str) -> Point:
        """The part's courtyard centre now."""
        self._part(ref)
        return self._pose[ref][0]

    def rotation(self, ref: str) -> float:
        """The part's footprint angle now."""
        self._part(ref)
        return self._pose[ref][1]

    def _part(self, ref: str) -> _Part:
        if ref not in self._parts:
            raise PlacementError(f"the board has no footprint {ref}")
        return self._parts[ref]

    def _at(self, ref: str, point: Point, pose: tuple[Point, float] | None = None) -> Point:
        """Where a point of the part as read lies with the part at ``pose`` (its present pose by default)."""
        part = self._parts[ref]
        centre, rotation = pose or self._pose[ref]
        x, y = frame.turn((point.x, point.y), rotation - part.view.angle, (part.pivot.x, part.pivot.y))
        return Point(x + centre.x - part.pivot.x, y + centre.y - part.pivot.y)

    def boxes(self, ref: str, pose: tuple[Point, float] | None = None) -> list[Box]:
        """The boxes around each courtyard piece of the part, at ``pose`` or where it is now."""
        pieces = self._part(ref).view.courtyards
        if not pieces:
            centre = (pose or self._pose[ref])[0]
            return [Box(centre.x, centre.y, centre.x, centre.y)]
        return [Box.around(self._at(ref, p, pose) for p in piece.points) for piece in pieces]

    def pad(self, ref: str, number: str) -> PadView:
        """The part's pad ``number`` as read (its board position is :meth:`pad_centre`)."""
        found = [pad for pad in self._part(ref).view.pads if pad.number == number]
        if not found:
            raise PlacementError(f"{ref} has no pad {number}")
        return found[0]

    def pad_centre(self, ref: str, number: str, pose: tuple[Point, float] | None = None) -> Point:
        """Where the part's pad centre lies, at ``pose`` or now."""
        return self._at(ref, self.pad(ref, number).centre, pose)

    def pad_box(self, ref: str, number: str, pose: tuple[Point, float] | None = None) -> Box:
        """The box around the pad's copper, at ``pose`` or now."""
        return Box.around(self._at(ref, p, pose) for p in self.pad(ref, number).outline.points)

    # --- single placements -------------------------------------------------------------------

    def place(self, ref: str, centre: Point, rotation: float | None = None) -> None:
        """Move ``ref`` so its courtyard centre is ``centre`` and its angle ``rotation`` (kept when ``None``).

        Raises:
            PlacementError: the board has no such part, or it is locked or holds an item a move cannot place.
        """
        part = self._part(ref)
        angle = self._pose[ref][1] if rotation is None else rotation
        origin = self._at(ref, part.view.position, (centre, angle))
        turn = frame.wrap180(angle - self._pose[ref][1])
        self._text = move_footprint(self._text, ref, to=(origin.x, origin.y), rotate=turn).text
        self._pose[ref] = (centre, angle)
        self._reserve_label(ref)
        self._pending.discard(ref)
        if ref not in self._placed:
            self._placed.append(ref)

    def mate(
        self, ref: str, pad: str, anchor: str, offset: tuple[float, float] = (0.0, 0.0), rotation: float | None = None
    ) -> None:
        """Place ``ref`` so its pad ``pad`` lies ``offset`` mm from pad ``anchor`` (``U2.4``) as it is now.

        Raises:
            PlacementError: a part or pad is missing, or ``anchor`` is not written ``REF.PAD``.
        """
        anchor_ref, anchor_pad = _pin(anchor)
        target = self.pad_centre(anchor_ref, anchor_pad)
        angle = self._pose[ref][1] if rotation is None else rotation
        here = self.pad_centre(ref, pad, (Point(0.0, 0.0), angle))
        self.place(ref, Point(target.x + offset[0] - here.x, target.y + offset[1] - here.y), angle)

    # --- free space --------------------------------------------------------------------------

    def _field(self, ref: str, gap: float) -> _Field:
        side = self._parts[ref].view.side
        courtyards: list[Box] = []
        labels: list[Label] = []
        holes: list[Point] = []
        for other, part in self._parts.items():
            if other == ref or other in self._pending:
                continue
            if part.view.side is side:
                courtyards.extend(self.boxes(other))
                if self._spec.label_room and (label := self._label(other)) is not None:
                    labels.append(label)
            if is_hole(part.view) and not is_hole(self._parts[ref].view):
                drilled = [self._at(other, pad.centre) for pad in part.view.pads if pad.drill is not None]
                holes.extend(drilled or [self._pose[other][0]])
        obstacles = tuple(_grown(box, gap) for box in courtyards)
        return _Field(obstacles, tuple(holes), tuple(courtyards), tuple(labels))

    def _on_board(self, box: Box) -> bool:
        outline, margin = self._board.outline, self._spec.edge_margin
        if outline is None:
            return True
        polygon = box.polygon()
        if not polygon_inside(polygon, outline) or boundary_distance(polygon, outline) < margin - _EPSILON:
            return False
        return all(
            not polygons_overlap(polygon, cut) and boundary_distance(polygon, cut) >= margin - _EPSILON
            for cut in self._board.cutouts
        )

    def _fits(self, ref: str, pose: tuple[Point, float], region: Box | None, field: _Field) -> bool:
        boxes = self.boxes(ref, pose)
        if region is not None and not all(_inside(box, region) for box in boxes):
            return False
        if any(not _apart(box, other) for box in boxes for other in field.obstacles):
            return False
        keepout = self._spec.hole_keepout
        if any(_box_point_gap(box, hole) < keepout - _EPSILON for box in boxes for hole in field.holes):
            return False
        if not all(self._on_board(box) for box in boxes):
            return False
        around = label_gap(self._silk)
        if any(not _apart(box, _grown(label.box, around)) for box in boxes for label in field.labels):
            return False
        return self._free_label(ref, pose, field)

    # --- label room --------------------------------------------------------------------------

    def _label_choices(self, ref: str, pose: tuple[Point, float]) -> Iterator[Label]:
        """The label boxes :mod:`~kicad_skill.domain.pcb.label_room` tries for ``ref`` at ``pose``, in order."""
        ink = self._inks[ref]
        if ink is None:
            return
        view = self._parts[ref].view
        courtyard = Box.around(p for box in self.boxes(ref, pose) for p in _corners(box))
        span = span_of([self._at(ref, pad.centre, pose) for pad in view.pads] or [courtyard.centre])
        outline = self._board.outline
        sides = (
            sides_toward(courtyard, outline.box.centre) if is_connector(view) and outline is not None else LABEL_SIDES
        )
        for box in label_boxes(ink.box, courtyard, span, sides, self._silk.offsets[0]):
            yield Label(box, ink.height)

    def _label_fits(self, label: Label, field: _Field) -> bool:
        board = self._board
        if not label_on_board(label.box, board.outline, board.cutouts, self._silk.edge):
            return False
        return label_clear(label, courtyards=field.courtyards, labels=field.labels, gap=label_gap(self._silk))

    def _free_label(self, ref: str, pose: tuple[Point, float], field: _Field) -> bool:
        """True when ``ref`` shows no label or one of its label boxes at ``pose`` is free (kept for :meth:`place`)."""
        if self._inks[ref] is None or not self._spec.label_room:
            return True
        label = next((label for label in self._label_choices(ref, pose) if self._label_fits(label, field)), None)
        if label is None:
            return False
        self._fitted[(ref, pose)] = label
        return True

    def _reserve_label(self, ref: str) -> None:
        """Keep a label box for ``ref`` where it now stands: the one its fit found, else the first free one.

        A part put somewhere without a fit (a fixed spot, a mate, an untangle turn) takes the first
        free label box, or the first on the board when none is free.
        """
        pose = self._pose[ref]
        label = self._fitted.get((ref, pose))
        self._fitted.clear()
        if label is None:
            field = self._field(ref, PART_GAP)
            choices = list(self._label_choices(ref, pose))
            label = next((c for c in choices if self._label_fits(c, field)), None) or self._preferred(choices)
        if label is not None:
            self._labels[ref] = (pose, label)

    def _preferred(self, choices: Sequence[Label]) -> Label | None:
        """The first label box on the board, else the first of all."""
        board = self._board
        on_board = [c for c in choices if label_on_board(c.box, board.outline, board.cutouts, self._silk.edge)]
        return (on_board or [*choices, None])[0]

    def _label(self, ref: str) -> Label | None:
        """The label box kept for ``ref`` where it stands now, else the first one on the board there.

        A part moved only in the placer's bookkeeping (a capacitor seat being tried) has no box kept
        for that spot, so its preferred one stands in, unkept.
        """
        pose = self._pose[ref]
        kept = self._labels.get(ref)
        if kept is not None and kept[0] == pose:
            return kept[1]
        if (ref, pose) not in self._unkept:
            self._unkept[(ref, pose)] = self._preferred(list(self._label_choices(ref, pose)))
        return self._unkept[(ref, pose)]

    def _spots(self, ref: str, region: Box, rotation: float) -> list[Point]:
        """Grid centres where the part's courtyard box at ``rotation`` lies inside ``region``."""
        own = Box.around(p for box in self.boxes(ref, (Point(0.0, 0.0), rotation)) for p in _corners(box))
        xs = _grid(region.x0 - own.x0, region.x1 - own.x1)
        ys = _grid(region.y0 - own.y0, region.y1 - own.y1)
        return [Point(x, y) for y in ys for x in xs]

    def _first_fit(
        self,
        ref: str,
        region: Box,
        *,
        gap: float,
        key: Callable[[Point, float], tuple[float, ...]],
        prefer: Sequence[Sequence[Callable[[Point, float], bool]]] = (),
    ) -> tuple[Point, float] | None:
        """The first free pose by ``key`` meeting every test of the first ``prefer`` tier that any meets.

        Each tier holds fewer tests than the one before; after the last, any free pose does.

        The part keeps its angle; only when no spot fits that way is it tried a quarter turn round
        (a 12 mm axial resistor in a 10 mm wide strip).
        """
        return next(self._poses(ref, region, gap=gap, key=key, tiers=(*prefer, ())), None)

    def _poses(
        self,
        ref: str,
        region: Box,
        *,
        gap: float,
        key: Callable[[Point, float], tuple[float, ...]],
        tiers: Sequence[Sequence[Callable[[Point, float], bool]]],
    ) -> Iterator[tuple[Point, float]]:
        """Every free pose in :meth:`_first_fit`'s order that passes a tier, each once.

        An empty tier passes every pose: callers end ``tiers`` with one to fall back on any free pose, and
        leave it out when the tests are hard limits.
        """
        field = self._field(ref, gap)
        current = self._pose[ref][1]
        seen: set[tuple[Point, float]] = set()
        for rotation in (current, frame.wrap360(current + 90.0)):
            spots = sorted(self._spots(ref, region, rotation), key=lambda p, r=rotation: key(p, r))
            for wanted in tiers:
                for spot in spots:
                    pose = (spot, rotation)
                    if pose in seen or not all(test(spot, rotation) for test in wanted):
                        continue
                    if self._fits(ref, pose, region, field):
                        seen.add(pose)
                        yield pose

    # --- regions -----------------------------------------------------------------------------

    def pack(self, region: Box, refs: Sequence[str], *, gap: float = PART_GAP) -> None:
        """Each part at the first free spot in reading order: top row first, left first.

        Raises:
            RegionFullError: names every part that found no free spot; the others are placed.
        """
        self._pending |= set(refs) - set(self._placed)
        missed = [ref for ref in refs if not self._pack_one(ref, region, gap)]
        if missed:
            raise RegionFullError(region, missed)

    def _pack_one(self, ref: str, region: Box, gap: float) -> bool:
        def reading(spot: Point, rotation: float) -> tuple[float, ...]:
            own = self.boxes(ref, (spot, rotation))
            return (round(min(b.y0 for b in own), 6), round(min(b.x0 for b in own), 6))

        pose = self._first_fit(ref, region, gap=gap, key=reading)
        if pose is None:
            return False
        self.place(ref, *pose)
        return True

    def fill(self, region: Box, refs: Sequence[str], *, gap: float = PART_GAP, overflow: Box | None = None) -> None:
        """Each part at the free spot nearest the placed parts it shares a signal net with.

        A part with no placed neighbour goes to the free spot nearest the region's centre. Decoupling
        in :meth:`apply`'s spec follows each IC at once. When a part finds no spot, the region is filled
        once more with its biggest parts first (decoupling again following its IC; the power entry
        chain still first, regulator leading): small parts placed first can split the room so no big part
        fits, while big parts first leave gaps small parts fill.
        A part that still finds no spot goes to the free spot of ``overflow`` nearest its target, when
        given, and :attr:`notes` names it.

        Raises:
            RegionFullError: names every part that found no free spot on the second try (nor in
                ``overflow``); the others are placed.
        """
        self._pending |= set(refs) - set(self._placed)
        missed = [ref for ref in refs if not self._fill_one(ref, region, gap)]
        if not missed:
            return
        cells = {dec.cap for dec in self._spec.decouple if _pin(dec.pin)[0] in refs}
        self._pending |= set(refs) | cells
        chain = self._spec.chain
        biggest = sorted(
            refs,
            key=lambda ref: (
                (0, chain_rank(chain, ref), 0.0)
                if ref in chain
                else (1, 0, -sum(box.width * box.height for box in self.boxes(ref)))
            ),
        )
        self.notes.append(
            f"region ({region.x0:g}, {region.y0:g})-({region.x1:g}, {region.y1:g}) was filled biggest first"
        )
        missed = [ref for ref in biggest if not self._fill_one(ref, region, gap)]
        if missed and overflow is not None:
            spilled = [ref for ref in missed if self._fill_one(ref, overflow, gap)]
            missed = [ref for ref in missed if ref not in spilled]
            if spilled:
                self.notes.append(f"{', '.join(spilled)} found no spot in their region and went outside it")
        if missed:
            raise RegionFullError(region, missed)

    def _neighbours(self, ref: str) -> list[Point]:
        nets = {pad.net for pad in self._parts[ref].view.pads if pad.net} - self._spec.quiet_nets
        return [
            self._pose[other][0]
            for other, part in self._parts.items()
            if other != ref and other not in self._pending and nets & {pad.net for pad in part.view.pads}
        ]

    def _target(self, ref: str, region: Box) -> Point:
        """Where :meth:`fill` wants the part: at its ``near`` pin, else amid its placed signal neighbours."""
        if ref in self._spec.near:
            return self.pad_centre(*_pin(self._spec.near[ref]))
        near = self._neighbours(ref)
        if not near:
            return region.centre
        return Point(sum(p.x for p in near) / len(near), sum(p.y for p in near) / len(near))

    def _awaits(self, ref: str) -> bool:
        """Not placed yet, or taken up again by a refill (pending though placed once)."""
        return ref not in self._placed or ref in self._pending

    def _in_place(self, ref: str) -> bool:
        return ref in self._parts and ref not in self._pending

    def _chain_ends(self, ref: str) -> tuple[str | None, str | None]:
        """The chain parts in place nearest before and after ``ref``; ``(None, None)`` off the chain."""
        chain = self._spec.chain
        if ref not in chain[1:]:
            return None, None
        at = chain.index(ref)
        before = next((r for r in reversed(chain[:at]) if self._in_place(r)), None)
        after = next((r for r in chain[at + 1 :] if self._in_place(r)), None)
        return before, after

    def _key(self, ref: str, region: Box) -> Callable[[Point, float], tuple[float, ...]]:
        """How :meth:`fill` ranks the free spots for ``ref``: as a chain part, the regulator, or by its nets."""
        before, after = self._chain_ends(ref)
        if before is None:
            return self._nearest_key(ref, region)
        between = [r for r in self._spec.chain[1:-1] if r in self._parts and not self._in_place(r)]
        if ref == self._spec.chain[-1] and between:
            return self._regulator_key(ref, before, between, region)
        return self._chain_key(ref, before, after)

    def _regulator_key(
        self, ref: str, before: str, between: Sequence[str], region: Box
    ) -> Callable[[Point, float], tuple[float, ...]]:
        """The regulator laid ahead of the chain parts between: as far from the part before as they need.

        That reach is the parts between stacked one after another, as they are turned, along the axis
        from the part before into the region (x or y, whichever is longer), :data:`PART_GAP` apart: the
        parts laid after it then have a direct way to fill that keeps their order, and the regulator
        still ends the chain.
        """
        axis = _axis(region.centre, self._pose[before][0])
        own = [Box.around(p for box in self.boxes(r) for p in _corners(box)) for r in between]
        reach = PART_GAP + sum((box.width if axis[0] else box.height) + PART_GAP for box in own)
        first = self.boxes(before)

        def key(spot: Point, rotation: float) -> tuple[float, ...]:
            span = min(_box_gap(a, b) for a in self.boxes(ref, (spot, rotation)) for b in first)
            return (round(abs(span - reach), 6), round(dist(_xy(spot), _xy(self._pose[before][0])), 6), spot.y, spot.x)

        return key

    def _chain_key(self, ref: str, before: str, after: str | None) -> Callable[[Point, float], tuple[float, ...]]:
        """Nearest the part before, edge to edge; among those, nearest the next chain part in place.

        So the chain fills the way from the connector's end, each part beside the one before it and
        turned towards the regulator. Ranking by the sum of the two distances instead lets a long
        part bridge the whole way at once and leaves the parts after it no room in order (a 13 mm
        axial diode between a fuse and a TO-220 did). A tie left goes nearest the connector, which
        winds a chain with no end in place round the connector rather than along a strip.
        """
        first = self.boxes(before)
        last = self.boxes(after) if after is not None else []
        connector = _xy(self._pose[self._spec.chain[0]][0])

        def key(spot: Point, rotation: float) -> tuple[float, ...]:
            own = self.boxes(ref, (spot, rotation))
            near = min(_box_gap(a, b) for a in own for b in first)
            onward = min((_box_gap(a, b) for a in own for b in last), default=0.0)
            return (round(near, 6), round(onward, 6), round(dist(_xy(spot), connector), 6), spot.y, spot.x)

        return key

    def _nearest_key(self, ref: str, region: Box) -> Callable[[Point, float], tuple[float, ...]]:
        target = self._target(ref, region)
        return lambda p, _r: (round(dist(_xy(p), _xy(target)), 6), p.y, p.x)

    def _fill_one(self, ref: str, region: Box, gap: float) -> bool:
        key = self._key(ref, region)
        cells = [d for d in self._spec.decouple if _pin(d.pin)[0] == ref and self._awaits(d.cap)]
        poses = self._poses(ref, region, gap=gap, key=key, tiers=(*self._preferences(ref), ()))
        first = next(poses, None)
        if first is None:
            return False
        seats = self._seats(ref, first, cells, region)
        tries = 1
        while seats is None and tries < _CELL_TRIES and (pose := next(poses, None)) is not None:
            tries += 1
            if (seats := self._seats(ref, pose, cells, region)) is not None:
                first = pose
        self.place(ref, *first)
        if seats is None:
            for dec in cells:
                self.decouple(dec.cap, dec.pin, dec.gap, region=dec.region or region)
            return True
        for cap, seat in seats.items():
            self.place(cap, *seat)
        return True

    def _seats(
        self, ref: str, pose: tuple[Point, float], cells: Sequence[Decouple], region: Box
    ) -> dict[str, tuple[Point, float]] | None:
        """Where each cell would sit, facing its pin, with ``ref`` at ``pose``; ``None`` if one finds no seat.

        Rule 4 gives the spot at a pin to the small capacitor, so an IC with capacitors to seat takes
        the first spot that leaves each of them room at its pin. Nothing is moved: the poses are tried
        in the placer's bookkeeping and put back.
        """
        saved = {ref: self._pose[ref], **{d.cap: self._pose[d.cap] for d in cells}}
        pending = set(self._pending)
        self._pose[ref] = pose
        self._pending.discard(ref)
        self._pending |= {d.cap for d in cells}
        seats: dict[str, tuple[Point, float]] | None = {}
        try:
            for dec in cells:
                seat = self._facing_seat(dec.cap, dec.pin, dec.gap, dec.region or region)
                if seat is None:
                    seats = None
                    break
                seats[dec.cap] = seat
                self._pose[dec.cap] = seat
                self._pending.discard(dec.cap)
        finally:
            self._pose.update(saved)
            self._pending = pending
        return seats

    def _preferences(self, ref: str) -> list[list[Callable[[Point, float], bool]]]:
        """The soft rules for ``ref`` as tiers, the weakest rule dropped first.

        Strongest to weakest: a chain part no nearer the connector than the part before it (rule 16,
        what the lint checks), no farther from the regulator than that part, and away from hot parts
        (rule 18, an estimate).
        """
        ranked: list[Callable[[Point, float], bool]] = []
        before, _ = self._chain_ends(ref)
        if before is not None:
            origin = _xy(self._pose[self._spec.chain[0]][0])
            least = dist(_xy(self._pose[before][0]), origin)
            ranked.append(lambda p, _r: dist(_xy(p), origin) >= least)
            end = self._spec.chain[-1]
            if end != ref and self._in_place(end):
                regulator = _xy(self._pose[end][0])
                most = dist(_xy(self._pose[before][0]), regulator)
                ranked.append(lambda p, _r: dist(_xy(p), regulator) <= most)
        for away in self._spec.away:
            if away.ref == ref and away.source in self._parts:
                hot = self.boxes(away.source)
                ranked.append(
                    lambda p, r, hot=hot, need=away.distance: (
                        min(_box_gap(a, b) for a in self.boxes(ref, (p, r)) for b in hot) >= need
                    )
                )
        return [ranked[:n] for n in range(len(ranked), 0, -1)]

    # --- thermal window ----------------------------------------------------------------------

    def keep_cool(
        self,
        ref: str,
        *,
        hot: Sequence[str],
        least: float,
        tether: Tether | None = None,
        ignoring: Collection[str] = (),
    ) -> bool:
        """Move ``ref`` to the free pose nearest where it stands that keeps it in its thermal window.

        The window: its courtyard at least ``least`` mm from every part in ``hot`` (rule 18), and with a
        ``tether`` its pad within reach of the pin it serves (rule 13). The part keeps its side and, where a
        spot allows, its angle. Parts in ``ignoring`` do not block a spot during this search (a caller that
        has a placer place them again afterwards); the next search sees them again.

        Returns:
            ``True`` when it moved, ``False`` when it already stood in the window.

        Raises:
            PlacementError: no free pose on the board lies in the window, or the board has no outline; the
                part stays where it is.
        """
        hot_boxes = [box for source in hot for box in self.boxes(source)]

        def cool(spot: Point, rotation: float) -> bool:
            return all(_box_gap(a, b) >= least - _EPSILON for a in self.boxes(ref, (spot, rotation)) for b in hot_boxes)

        def held(spot: Point, rotation: float) -> bool:
            if tether is None:
                return True
            pin = self.pad_box(*_pin(tether.pin))
            return _box_gap(self.pad_box(ref, tether.pad, (spot, rotation)), pin) <= tether.most + _EPSILON

        here = self._pose[ref]
        if cool(*here) and held(*here):
            return False
        outline = self._board.outline
        if outline is None:
            raise PlacementError(f"the board has no outline to find {ref} a spot in")
        origin = _xy(here[0])
        saved = self._pending
        self._pending = saved | set(ignoring)
        try:
            pose = self._window_pose(ref, outline.box, origin, (cool, held))
        finally:
            self._pending = saved
        if pose is None:
            reach = f" and within {tether.most:g} mm of {tether.pin}" if tether is not None else ""
            raise PlacementError(f"no free spot keeps {ref} {least:g} mm from {', '.join(hot)}{reach}")
        self.place(ref, *pose)
        return True

    def nearest_free(self, ref: str, target: Point, *, gap: float = PART_GAP) -> tuple[Point, float] | None:
        """The free pose for ``ref`` whose courtyard centre lies nearest ``target``, or ``None`` when none is free.

        A pose is the courtyard centre and the angle; the part keeps its side and tries its own angle and a quarter
        turn, each searched on its own, and the nearer of the two wins (a single search yields every pose of the
        first angle before any of the second, so its first pose is only the nearest at the part's own angle).
        Nothing is placed: the caller decides what to do with the pose.

        Raises:
            PlacementError: ``ref`` is not on the board, or the board has no outline.
        """
        outline = self._board.outline
        if outline is None:
            raise PlacementError(f"the board has no outline to find {ref} a spot in")
        self._part(ref)
        aim = _xy(target)
        field = self._field(ref, gap)
        poses: list[tuple[Point, float]] = []
        current = self._pose[ref][1]
        for rotation in (current, frame.wrap360(current + 90.0)):
            spots = sorted(self._spots(ref, outline.box, rotation), key=lambda p: dist(_xy(p), aim))
            pose = next(
                ((spot, rotation) for spot in spots if self._fits(ref, (spot, rotation), outline.box, field)), None
            )
            if pose is not None:
                poses.append(pose)
        return min(poses, key=lambda pose: dist(_xy(pose[0]), aim), default=None)

    def _window_pose(
        self, ref: str, region: Box, origin: tuple[float, float], tests: Sequence[Callable[[Point, float], bool]]
    ) -> tuple[Point, float] | None:
        """The free pose nearest ``origin`` that passes every test, or ``None``."""
        poses = self._poses(ref, region, gap=PART_GAP, key=lambda p, _r: (dist(_xy(p), origin),), tiers=(tests,))
        return next(poses, None)

    # --- decoupling --------------------------------------------------------------------------

    def decouple(self, cap: str, pin: str, gap: float = DECOUPLE_GAP, *, region: Box | None = None) -> None:
        """Put ``cap`` at ``pin`` (``U2.8``): its pad on the pin's net faces the pin, ``gap`` mm from it.

        Raises:
            PlacementError: a part or pad is missing, ``cap`` has no pad on the pin's net, or no free
                spot exists anywhere in ``region`` (or on the board).
        """
        ic, number = _pin(pin)
        net = self.pad(ic, number).net
        own = [pad for pad in self._part(cap).view.pads if pad.number and pad.net == net]
        if not own:
            raise PlacementError(f"{cap} has no pad on {pin}'s net {net or '(none)'}")
        self._pending.add(cap)
        seat = self._facing_seat(cap, pin, gap, region)
        if seat is not None:
            self.place(cap, *seat)
            return
        self._decouple_fallback(cap, pin, region)

    def _facing_seat(self, cap: str, pin: str, gap: float, region: Box | None) -> tuple[Point, float] | None:
        """The first free pose facing ``pin`` within rule 11's 5 mm, or ``None``."""
        net = self.pad(*_pin(pin)).net
        supply = next(pad.number for pad in self._part(cap).view.pads if pad.number and pad.net == net)
        field = self._field(cap, PART_GAP / 2)
        return next(
            (pose for pose in self._decouple_spots(cap, supply, pin, gap) if self._fits(cap, pose, region, field)),
            None,
        )

    def _decouple_spots(self, cap: str, supply: str, pin: str, gap: float) -> Iterator[tuple[Point, float]]:
        ic, number = _pin(pin)
        others = [p.number for p in self._parts[cap].view.pads if p.number and p.number != supply]
        seat = _Seat(
            cap, supply, others[0] if others else supply, self.pad_centre(ic, number), self.pad_box(ic, number)
        )
        outward = _axis(seat.pin_centre, self._pose[ic][0])
        steps = int(max(DECOUPLING_WARNING - gap, 0.0) / _GAP_STEP + _EPSILON) + 1
        for step in range(steps):
            reach = gap + step * _GAP_STEP
            for direction in (outward, (outward[1], -outward[0]), (-outward[1], outward[0])):
                yield self._facing(seat, direction, reach)

    def _facing(self, seat: _Seat, direction: tuple[float, float], reach: float) -> tuple[Point, float]:
        """The pose that puts the cap beyond the pin along ``direction``, its supply pad nearer the pin."""
        rotation = max(_TURNS, key=lambda turn: self._along(seat, turn, direction))
        origin = (Point(0.0, 0.0), rotation)
        pad_half = _half(self.pad_box(seat.cap, seat.supply, origin), direction)
        offset = self.pad_centre(seat.cap, seat.supply, origin)
        span = _half(seat.pin_box, direction) + reach + pad_half
        x = seat.pin_centre.x + direction[0] * span - offset.x
        y = seat.pin_centre.y + direction[1] * span - offset.y
        return Point(round(x, 6), round(y, 6)), rotation

    def _along(self, seat: _Seat, rotation: float, direction: tuple[float, float]) -> float:
        """How far the cap's supply-to-ground pad vector points along ``direction`` at ``rotation``."""
        origin = (Point(0.0, 0.0), rotation)
        a, b = self.pad_centre(seat.cap, seat.supply, origin), self.pad_centre(seat.cap, seat.ground, origin)
        return round((b.x - a.x) * direction[0] + (b.y - a.y) * direction[1], 6) - rotation * 1e-9

    def _decouple_fallback(self, cap: str, pin: str, region: Box | None) -> None:
        ic, number = _pin(pin)
        target = self.pad_centre(ic, number)
        area = region or (self._board.outline.box if self._board.outline is not None else None)
        pose = None
        if area is not None:
            pose = self._first_fit(
                cap, area, gap=PART_GAP / 2, key=lambda p, _r: (round(dist(_xy(p), _xy(target)), 6), p.y, p.x)
            )
        if pose is None:
            raise PlacementError(f"no free spot for {cap} near {pin}")
        self.place(cap, *pose)
        self.notes.append(f"{cap} found no free spot facing {pin} within 5 mm; it went to the nearest free spot")

    # --- untangle ----------------------------------------------------------------------------

    def untangle(
        self,
        refs: Collection[str] | None = None,
        *,
        fixed: Collection[str] = (),
        exclude_nets: Collection[str] | None = None,
        include_ground: bool = False,
        roles: Roles | None = None,
    ) -> UntangleResult:
        """Turn parts half a turn about their courtyard centre where that lowers the airwire crossings (plan 5b).

        :func:`~kicad_skill.domain.pcb.untangle.plan_untangle` decides; the kept turns are made here, one
        footprint move each. A part's decoupling and bulk caps turn with it, about its centre; a part whose caps
        cannot come along is not turned (``no_room``). Run it after placing and before routing.

        Args:
            refs: the parts that may turn; every part when ``None``.
            fixed: parts that never turn (a pot, an overhanging part).
            exclude_nets: the nets left out of the count; ground nets when ``None``.
            include_ground: count the ground nets too (``exclude_nets``, when given, still wins).
            roles: the parts' roles; derived from the board when not given.

        Returns:
            Crossings and airwire length before and after, the parts turned, and the turned ICs and
            polarised parts to review.
        """
        board = read_board(self._text)
        chosen = roles if roles is not None else derive_roles(board)
        exclude: frozenset[str] | None = None
        if exclude_nets is not None:
            exclude = frozenset(exclude_nets)
        elif include_ground:
            exclude = frozenset()
        pivots = {ref: pose[0] for ref, pose in self._pose.items()}
        scope = UntangleScope(
            refs=frozenset(refs) if refs is not None else None,
            fixed=frozenset(fixed),
            exclude=exclude,
        )
        result = plan_untangle(board, chosen, pivots=pivots, scope=scope)
        # Replayed step by step, not by result.turned: a cap's half turn about its IC moves its centre,
        # and a later step can turn that cap again about its new centre.
        for step in result.steps:
            pivot = self._pose[step.reference][0]
            for member in (step.reference, *step.along):
                centre, angle = self._pose[member]
                mirrored = Point(2 * pivot.x - centre.x, 2 * pivot.y - centre.y)
                self.place(member, mirrored, frame.wrap360(angle + 180.0))
        return result

    # --- reference texts ---------------------------------------------------------------------

    def place_references(self, limits: SilkLimits | None = None) -> ReferencePlacement:
        """Put every shown reference beside its part (rule 30, :func:`~kicad_skill.domain.pcb.silk.place_references`).

        Run it after the parts are placed: a later :meth:`place` carries a part's reference with it.
        """
        placed = place_references(self._text, limits=limits)
        self._text = placed.text
        return placed

    # --- a whole spec ------------------------------------------------------------------------

    def apply(self, spec: PlacementSpec) -> None:
        """Place everything ``spec`` names (see :class:`PlacementSpec`), stopping at the first refusal.

        Raises:
            PlacementError: a part is missing or locked, a pad is missing, or a decoupling capacitor
                found no spot.
            RegionFullError: a region could not take all its parts; the parts of later steps stay unplaced.
        """
        unknown = sorted(spec.refs() - set(self._parts))
        if unknown:
            raise PlacementError(f"the spec names parts the board does not have: {', '.join(unknown)}")
        self._spec = spec
        self._pending = set(spec.refs()) - set(spec.fixed)
        for ref, spot in spec.fixed.items():
            self.place(ref, Point(spot.x, spot.y), spot.rotation)
        for region in spec.regions:
            if region.fill is Fill.NETS:
                self.fill(region.box, region.refs, gap=region.gap, overflow=region.overflow)
            else:
                self.pack(region.box, region.refs, gap=region.gap)
        for mate in spec.mates:
            self.mate(mate.ref, mate.pad, mate.anchor, mate.offset, mate.rotation)
        for dec in spec.decouple:
            if self._awaits(dec.cap):
                self.decouple(dec.cap, dec.pin, dec.gap, region=dec.region)


def chain_rank(chain: Sequence[str], ref: str) -> int:
    """Where ``ref`` comes when the chain is laid: the regulator (its last part) first, then netlist order.

    The regulator is the chain's biggest part and seats its own capacitors (rule 5); laid first, next
    to the connector where they fit, it leaves the parts between to fill the way from one to the other.
    """
    return 0 if ref == chain[-1] else chain.index(ref) + 1


def _pin(name: str) -> tuple[str, str]:
    ref, dot, number = name.partition(".")
    if not dot or not ref or not number:
        raise PlacementError(f"name a pin as REF.PAD, such as U2.8, not {name!r}")
    return ref, number


def _xy(point: Point) -> tuple[float, float]:
    return (point.x, point.y)


def _corners(box: Box) -> Iterator[Point]:
    yield Point(box.x0, box.y0)
    yield Point(box.x1, box.y1)


def _inside(box: Box, region: Box) -> bool:
    return (
        box.x0 >= region.x0 - _EPSILON
        and box.y0 >= region.y0 - _EPSILON
        and box.x1 <= region.x1 + _EPSILON
        and box.y1 <= region.y1 + _EPSILON
    )


def _axis(pin: Point, body: Point) -> tuple[float, float]:
    """The axis direction from the part's centre out through the pin (x or y, whichever is larger)."""
    dx, dy = pin.x - body.x, pin.y - body.y
    if abs(dx) >= abs(dy):
        return (1.0 if dx >= 0 else -1.0, 0.0)
    return (0.0, 1.0 if dy >= 0 else -1.0)


def _half(box: Box, direction: tuple[float, float]) -> float:
    return box.width / 2 if direction[0] else box.height / 2
