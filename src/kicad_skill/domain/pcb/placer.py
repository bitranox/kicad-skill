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
a 0.5 mm grid.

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
from kicad_skill.domain.pcb.geometry import FootprintView, read_board
from kicad_skill.domain.pcb.lint_support import DECOUPLING_WARNING, HOLE_KEEPOUT, PAD_EDGE_DISTANCE, is_hole
from kicad_skill.domain.pcb.polygon import Box, Point, boundary_distance, polygon_inside, polygons_overlap
from kicad_skill.domain.placement import PlacementError, move_footprint
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, PadView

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
]

#: Courtyard to courtyard, mm: room for a track between two parts and for their reference texts.
PART_GAP = 1.0
#: A decoupling capacitor's supply pad to its pin, edge to edge, mm (rule 11 aims at about 2 mm).
DECOUPLE_GAP = 2.0
#: Candidate spots lie on this grid, mm.
GRID = 0.5
_GAP_STEP = 0.5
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
class PlacementSpec:
    """What :meth:`Placer.apply` places, in order: fixed spots, regions, mates, decoupling.

    Attributes:
        fixed: parts moved to a given spot first. Parts named nowhere stay where they are.
        regions: boxes and the parts packed or filled into them.
        mates: parts placed by a pad, after the regions.
        decouple: capacitors and net ties placed at a pin.
        near: parts that :attr:`Fill.NETS` puts nearest a pin (``U1.3``) instead of nearest their signal
            nets: a bulk capacitor shares only supply and ground with the rest (rule 13).
        chain: the power entry chain, input connector first: where a free spot allows, each part sits
            no nearer the connector than the one before it (rule 16).
        away: parts kept from hot parts where a free spot allows.
        quiet_nets: nets :attr:`Fill.NETS` ignores when it looks for a part's neighbours.
        edge_margin: a courtyard's least distance from the board edge, mm (rule 22).
        hole_keepout: a courtyard's least distance from a mounting hole's centre, mm (rule 23).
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
    """What a part being placed must keep clear of: other courtyards grown by the gap, and hole centres."""

    obstacles: tuple[Box, ...]
    holes: tuple[Point, ...]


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

    def __init__(self, text: str) -> None:
        self._text = text
        self._board: BoardGeometry = read_board(text)
        locals_ = {
            frame.reference(item): frame.local_centre(item) for item in spans(text).items if item.head == "footprint"
        }
        self._parts = {fp.reference: _Part(fp, _pivot(fp, locals_.get(fp.reference))) for fp in self._board.footprints}
        self._pose: dict[str, tuple[Point, float]] = {ref: (p.pivot, p.view.angle) for ref, p in self._parts.items()}
        self._placed: list[str] = []
        self._pending: set[str] = set()
        self._spec = PlacementSpec()
        self.notes: list[str] = []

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
        obstacles: list[Box] = []
        holes: list[Point] = []
        for other, part in self._parts.items():
            if other == ref or other in self._pending:
                continue
            if part.view.side is side:
                obstacles.extend(_grown(box, gap) for box in self.boxes(other))
            if is_hole(part.view) and not is_hole(self._parts[ref].view):
                drilled = [self._at(other, pad.centre) for pad in part.view.pads if pad.drill is not None]
                holes.extend(drilled or [self._pose[other][0]])
        return _Field(tuple(obstacles), tuple(holes))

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
        return all(self._on_board(box) for box in boxes)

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
        prefer: Sequence[Callable[[Point, float], bool]] = (),
    ) -> tuple[Point, float] | None:
        """The first free pose by ``key`` meeting every ``prefer`` test, else the first free pose at all.

        The part keeps its angle; only when no spot fits that way is it tried a quarter turn round
        (a 12 mm axial resistor in a 10 mm wide strip).
        """
        field = self._field(ref, gap)
        current = self._pose[ref][1]
        for rotation in (current, frame.wrap360(current + 90.0)):
            spots = sorted(self._spots(ref, region, rotation), key=lambda p, r=rotation: key(p, r))
            for wanted in (prefer, ()) if prefer else ((),):
                for spot in spots:
                    if all(test(spot, rotation) for test in wanted) and self._fits(
                        ref, (spot, rotation), region, field
                    ):
                        return spot, rotation
        return None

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
        once more with its biggest parts first (decoupling again following its IC): small parts placed
        first can split the room so no big part fits, while big parts first leave gaps small parts fill.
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
        biggest = sorted(refs, key=lambda ref: -sum(box.width * box.height for box in self.boxes(ref)))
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

    def _fill_one(self, ref: str, region: Box, gap: float) -> bool:
        target = self._target(ref, region)
        pose = self._first_fit(
            ref,
            region,
            gap=gap,
            key=lambda p, _r: (round(dist((p.x, p.y), (target.x, target.y)), 6), p.y, p.x),
            prefer=self._preferences(ref),
        )
        if pose is None:
            return False
        self.place(ref, *pose)
        for dec in self._spec.decouple:
            if _pin(dec.pin)[0] == ref and dec.cap not in self._placed:
                self.decouple(dec.cap, dec.pin, dec.gap, region=dec.region or region)
        return True

    def _preferences(self, ref: str) -> list[Callable[[Point, float], bool]]:
        tests: list[Callable[[Point, float], bool]] = []
        chain = self._spec.chain
        if ref in chain[1:]:
            earlier = [r for r in chain[1 : chain.index(ref)] if r in self._placed]
            origin = self._pose[chain[0]][0]
            least = max((dist(_xy(self._pose[r][0]), _xy(origin)) for r in earlier), default=0.0)
            tests.append(lambda p, _r: dist(_xy(p), _xy(origin)) >= least)
        for away in self._spec.away:
            if away.ref == ref and away.source in self._parts:
                hot = self.boxes(away.source)
                tests.append(
                    lambda p, r, hot=hot, need=away.distance: (
                        min(_box_gap(a, b) for a in self.boxes(ref, (p, r)) for b in hot) >= need
                    )
                )
        return tests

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
        field = self._field(cap, PART_GAP / 2)
        for spot, rotation in self._decouple_spots(cap, own[0].number, pin, gap):
            if self._fits(cap, (spot, rotation), region, field):
                self.place(cap, spot, rotation)
                return
        self._decouple_fallback(cap, pin, region)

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
            if dec.cap not in self._placed:
                self.decouple(dec.cap, dec.pin, dec.gap, region=dec.region)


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
