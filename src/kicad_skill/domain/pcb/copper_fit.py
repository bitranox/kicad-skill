"""Whether what moved lies clear where the move put it: a routed block's copper, and any pad beside a via that stays.

KiCad gives a via or a loose track that touches copper of another net that net when it loads the board, and then its
DRC finds nothing wrong, so a touch is found here, by geometry. How close copper may come without touching depends on
the board's rules; that is left to the DRC the judge of a move counts.

A block's copper is its tracks, arcs and vias and the pads of its parts. What it may not touch is copper of another
net, or of none, that is not its own, that of another block that moved included: pads (KiCad writes a mounting hole as
a pad on every copper layer), tracks and vias; and the board's edge, cut-outs counted. A keep-out is no copper: KiCad's
DRC reports what lies in one. The old ground vias in the block's way (:func:`vias_in_the_way`) and the copper that is
routed again are taken off the board before it is asked about.

Some vias hold their place against what moved (:class:`StandingVia`): the thermal vias of a heat part that stays,
against every moved pad and all carried copper, and locked ground vias, against the pads of parts moved without a
routed block. They are no old ground vias to be laid anew elsewhere, so here a piece that keeps less than the clearance
of the two nets is a misfit as well (:func:`misfits_beside_vias`).

Example:
    >>> line = '(segment (start {} 0) (end {} 0) (width 0.2) (layer "F.Cu") (net "{}") (uuid "{}"))'
    >>> board = f'(kicad_pcb {line.format(0, 4, "A", "s1")} {line.format(3, 9, "B", "s2")})'
    >>> from kicad_skill.domain.pcb.board_groups import BoardGroup, RoutedBlock
    >>> block = RoutedBlock("a", BoardGroup("block:a", "g1", ("s1",)), footprints=(), copper=("s1",))
    >>> [misfit.message for misfit in copper_misfits(board, [block])]
    ['the track of net A at (0, 0) lies on the track of net B at (3, 0)']
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from itertools import pairwise, product
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.block_copper import loose_ground_vias
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, flatten_arc, segment_distance

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from kicad_skill.domain.pcb.block_copper import LooseVia
    from kicad_skill.domain.pcb.board_groups import RoutedBlock
    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, TrackView, ViaView
    from kicad_skill.domain.pcb.net_clearances import NetClearances

__all__ = ["CopperMisfit", "StandingVia", "copper_misfits", "misfits_beside_vias", "vias_in_the_way"]

#: How finely an arc is flattened, mm, and how close counts as a touch: twice that, so no touching arc is missed.
_ARC_SAGITTA = 0.002
_TOUCH = 2 * _ARC_SAGITTA
#: What a gap may miss of the clearance and still keep it, mm: rounding, below KiCad's own allowance.
_ROUNDING = 1e-4
#: The layers of a piece that is on every copper layer.
_EVERY: frozenset[str] = frozenset()


@dataclass(frozen=True)
class CopperMisfit:
    """One piece of what moved and what it lies on, each as a message names it.

    With a ``gap`` it lies on nothing, but nearer to it than that clearance, mm.
    """

    piece: str
    on: str
    gap: float = 0.0

    @property
    def message(self) -> str:
        """The misfit as one clause."""
        where = f"nearer than {self.gap:g} mm to" if self.gap else "on"
        return f"{self.piece} lies {where} {self.on}"


@dataclass(frozen=True)
class StandingVia:
    """A via that does not give way to what moved.

    Attributes:
        view: where it is, its size and its net.
        heat_part: the heat part whose thermal via it is; ``""`` for a locked ground via.
    """

    view: ViaView
    heat_part: str = ""

    @property
    def name(self) -> str:
        """The via as a message names it."""
        what = f"a thermal via of {self.heat_part}" if self.heat_part else f"the locked via {_of_net(self.view.net)}"
        return f"{what} at {_place(self.view.position)}"


@dataclass(frozen=True)
class _Piece:
    """Copper as lines of a width, filled when ``solid``; on every copper layer when ``layers`` is empty."""

    name: str
    net: str
    layers: frozenset[str]
    lines: tuple[tuple[Point, Point], ...]
    half: float
    box: Box
    solid: Polygon | None = None

    def meets(self, other: _Piece, gap: float = 0.0) -> bool:
        """The two touch, or come closer than ``gap`` mm, on a layer both are on."""
        return self._within(other, _TOUCH + gap)

    def crowds(self, other: _Piece, clearance: float) -> bool:
        """The two keep less than ``clearance`` mm on a layer both are on; exactly that much is enough."""
        return self._within(other, max(clearance - _ROUNDING, _TOUCH))

    def _within(self, other: _Piece, gap: float) -> bool:
        if self.layers and other.layers and not self.layers & other.layers:
            return False
        reach = self.half + other.half + gap
        near = Box(self.box.x0 - reach, self.box.y0 - reach, self.box.x1 + reach, self.box.y1 + reach)
        if not near.overlaps(other.box):
            return False
        return (
            self.holds(other)
            or other.holds(self)
            or any(segment_distance(a, b, c, d) <= reach for a, b in self.lines for c, d in other.lines)
        )

    def holds(self, other: _Piece) -> bool:
        """``other`` starts inside its filled outline."""
        return self.solid is not None and self.solid.contains(other.lines[0][0])


def _place(point: Point) -> str:
    return f"({point.x:g}, {point.y:g})"


def _of_net(net: str) -> str:
    return f"of net {net}" if net else "of no net"


def _track(track: TrackView) -> _Piece:
    points: Sequence[Point] = track.points
    if track.mid is not None:
        points = flatten_arc(track.start, track.mid, track.end, sagitta=_ARC_SAGITTA)
    name = f"the track {_of_net(track.net)} at {_place(track.start)}"
    lines = tuple(pairwise(points))
    return _Piece(name, track.net, frozenset({track.layer}), lines, track.width / 2, Box.around(points))


def _via(via: ViaView) -> _Piece:
    at = via.position
    name = f"the via {_of_net(via.net)} at {_place(at)}"
    return _Piece(name, via.net, _EVERY, ((at, at),), via.size / 2, Box.around([at]))


def _pads(part: FootprintView) -> Iterator[_Piece]:
    """Its pads that are on a copper layer, a mounting hole's among them."""
    for pad in part.pads:
        if pad.is_copper:
            name = f"{part.reference}.{pad.number}" if pad.number else f"a pad of {part.reference}"
            layers = _EVERY if {"*.Cu", "F&B.Cu"} & set(pad.layers) else frozenset(pad.layers)
            edges = tuple(pad.outline.edges())
            yield _Piece(name, pad.net, layers, edges, pad.outline_slack, pad.outline.box, pad.outline)


def _copper(text: str, board: BoardGeometry) -> Iterator[tuple[str, _Piece]]:
    """Each track, arc and via of the board with its UUID: the tracks and arcs first, as the board view has them."""
    items = copper_items(text)
    tracks = [item.uuid for item in items if item.kind is not CopperKind.VIA]
    vias = [item.uuid for item in items if item.kind is CopperKind.VIA]
    yield from zip(tracks, map(_track, board.tracks), strict=True)
    yield from zip(vias, map(_via, board.vias), strict=True)


def _off_board(piece: _Piece, board: BoardGeometry) -> bool:
    """It crosses or lies past the board's edge or a cut-out's; never without an outline."""
    if board.outline is None:
        return False
    start = piece.lines[0][0]
    edges = [edge for shape in (board.outline, *board.cutouts) for edge in shape.edges()]
    return (
        not board.outline.contains(start)
        or any(hole.contains(start) for hole in board.cutouts)
        or any(segment_distance(a, b, c, d) <= piece.half for a, b in piece.lines for c, d in edges)
    )


@dataclass(frozen=True)
class _Side:
    """The copper of one moved block, or of all that is in none: tracks, arcs and vias, then pads."""

    copper: tuple[_Piece, ...]
    pads: tuple[_Piece, ...]


def _sides(text: str, board: BoardGeometry, blocks: Sequence[RoutedBlock]) -> tuple[_Side, ...]:
    """One side per block, in order, then the rest of the board."""
    copper_of = {ident: at for at, block in enumerate(blocks) for ident in block.copper}
    part_of = {reference: at for at, block in enumerate(blocks) for reference in block.footprints}
    copper: list[list[_Piece]] = [[] for _ in range(len(blocks) + 1)]
    pads: list[list[_Piece]] = [[] for _ in range(len(blocks) + 1)]
    for ident, piece in _copper(text, board):
        copper[copper_of.get(ident, len(blocks))].append(piece)
    for part in board.footprints:
        pads[part_of.get(part.reference, len(blocks))].extend(_pads(part))
    return tuple(_Side(tuple(own), tuple(ends)) for own, ends in zip(copper, pads, strict=True))


def _pairs(sides: Sequence[_Side]) -> Iterator[tuple[_Piece, _Piece]]:
    """Each piece of a moved block with each of the blocks after it and of the rest, so no two pieces meet twice.

    A moved pad against another pad is the courtyards' to judge, as it is for every other moved part.
    """
    for at, side in enumerate(sides[:-1]):
        for other in sides[at + 1 :]:
            yield from product(side.copper, (*other.copper, *other.pads))
            yield from product(side.pads, other.copper)


def copper_misfits(text: str, blocks: Sequence[RoutedBlock]) -> tuple[CopperMisfit, ...]:
    """What the copper of the moved ``blocks`` lies on where it may not, on the board ``text`` after the moves.

    Two moved blocks may have come together, so each is judged against the others too. The board comes without the
    copper that gives way or is routed again.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in it is not one.
    """
    board = read_board(text)
    sides = _sides(text, board, blocks)
    own = [piece for side in sides[:-1] for piece in side.copper]
    found = [CopperMisfit(piece.name, "the board's edge or past it") for piece in own if _off_board(piece, board)]
    found += [CopperMisfit(a.name, b.name) for a, b in _pairs(sides) if (not a.net or a.net != b.net) and a.meets(b)]
    return tuple(found)


def vias_in_the_way(
    text: str,
    blocks: Sequence[RoutedBlock],
    *,
    gap: float,
    parts: Collection[str] = (),
    spared: Collection[int] = (),
) -> tuple[LooseVia, ...]:
    """The loose ground vias of the board ``text`` that touch what moved or lie closer to it than ``gap`` mm.

    What moved is the copper and the pads of ``blocks``, and the pads of ``parts``, which may be in a block or in none.

    ``gap`` is the largest clearance the project asks for, so a via goes too that a narrower net class would let stand.
    The vias ``spared``, by their index among the board's copper, are none of them: thermal vias of a part that stays.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in it is not one.
    """
    board = read_board(text)
    sides = _sides(text, board, blocks)[:-1]
    own = [piece for side in sides for piece in (*side.copper, *side.pads)]
    own += [piece for part in board.footprints if part.reference in parts for piece in _pads(part)]
    return tuple(
        via
        for via in loose_ground_vias(text)
        if via.index not in spared
        and any(piece.net != via.view.net and piece.meets(_via(via.view), gap) for piece in own)
    )


def misfits_beside_vias(
    text: str,
    blocks: Sequence[RoutedBlock],
    vias: Sequence[StandingVia],
    *,
    parts: Collection[str],
    clearances: NetClearances,
) -> tuple[CopperMisfit, ...]:
    """What moved on the board ``text`` and lies on one of ``vias`` or keeps less than the clearance of the two nets.

    A thermal via is held against the copper and the pads of the carried ``blocks`` and the pads of ``parts``; a locked
    ground via against the pads of those ``parts`` in none of the blocks, whose own copper :func:`copper_misfits`
    judges. Copper on the via's net joins it.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in it is not one.
    """
    if not vias:
        return ()
    board = read_board(text)
    carried = [piece for side in _sides(text, board, blocks)[:-1] for piece in (*side.copper, *side.pads)]
    lone = set(parts) - {reference for block in blocks for reference in block.footprints}
    pads = [piece for part in board.footprints if part.reference in lone for piece in _pads(part)]
    # by net pair: matching a net against the project's patterns costs more than the geometry
    between = cache(clearances.between)
    return tuple(
        CopperMisfit(piece.name, via.name, 0.0 if piece.meets(stands) else between(piece.net, stands.net))
        for via, stands in ((via, _via(via.view)) for via in vias)
        for piece in ((*carried, *pads) if via.heat_part else pads)
        if piece.net != stands.net and piece.crowds(stands, between(piece.net, stands.net))
    )
