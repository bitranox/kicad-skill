"""Straight tracks moved to the middle of the gap they run through, where no copper pour could fill that gap anyway.

A straight piece with foreign copper close on both sides is shifted square to itself until the free room on its two
sides is equal. It keeps its direction, and so do its two neighbours: each joint slides along the neighbour's own
line, which grows or shrinks, so the router's 45 and 90 degree angles stay and round bends can follow.

Only where no pour loses by it: a side counts as blocked when its free room is narrower than the narrowest gap a pour on
that layer can fill (its clearance plus its minimum width), and the piece is moved only when both sides are blocked.
On a layer with no pour, both sides must be within ``HORIZON`` of foreign copper: a track beside open board is not in a
gap.

A piece stays where it is when an end sits on a pad or via of its own net, on a third track (a branch) or on an arc
(round bends already done), when a neighbour runs on in line with it, or when a joint would slide past a neighbour's
far end. The moved piece and both neighbours keep their clearance to all foreign copper, holes, keep-outs and the
board edge (a neighbour already nearer than its clearance gets no nearer).

Pure text in, text out. One call moves each piece at most once and leaves alone a piece near one it already moved;
calling it again moves those.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import TrackView, read_board
from kicad_skill.domain.pcb.keep_clear import KeepClear, OwnCopper, Shape, TrackGaps, own_copper
from kicad_skill.domain.pcb.polygon import Box, Point, segment_distance
from kicad_skill.domain.routing.copper import board_span

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.sexpr import Span

__all__ = ["HORIZON", "CentredPiece", "Centring", "centre_tracks", "pour_reach"]

#: The free room, mm, beyond which a side counts as open board rather than part of a gap.
HORIZON = 1.0

#: Two lines this close to parallel (the sine of their angle) never meet.
_PARALLEL = 1e-12

#: A shift smaller than this, mm, leaves the piece where it is: it is in the middle already.
_LEAST_SHIFT = 0.01

#: A neighbour closer than this angle to the piece's line runs on in line with it, degrees.
_LEAST_ANGLE = 15.0

#: The free room on a side is found to this resolution, mm, by steps of ``_STEP`` and then halving.
_STEP = 0.02
_RESOLUTION = 0.0005

_DIGITS = 4
_PAIR = 2


@dataclass(frozen=True)
class CentredPiece:
    """A piece moved: its net and layer, where it ran, and how far it moved square to itself (mm, to its left)."""

    net: str
    layer: str
    start: Point
    end: Point
    shift: float


@dataclass(frozen=True)
class Centring:
    """The board ``text`` with pieces centred, and those ``moved``."""

    text: str
    moved: tuple[CentredPiece, ...]


def pour_reach(text: str) -> dict[str, float]:
    """The narrowest gap, mm, a copper pour fills on each layer: its clearance plus its minimum width.

    Example:
        >>> zone = '(zone (net "GND") (layer "F.Cu") (connect_pads (clearance 0.3)) (min_thickness 0.25))'
        >>> pour_reach(f"(kicad_pcb {zone})")
        {'F.Cu': 0.55}
    """
    reach: dict[str, float] = {}
    for item in board_span(text).items:
        if not (item.is_list and item.head == "zone") or _child(item, "keepout") is not None:
            continue
        net = _child(item, "net")
        if net is None or len(net.items) < _PAIR or not net.items[1].text:
            continue
        needed = _number(_child(_child(item, "connect_pads"), "clearance")) + _number(_child(item, "min_thickness"))
        for layer in _layers(item):
            reach[layer] = round(min(reach.get(layer, math.inf), needed), 6)
    return reach


def centre_tracks(text: str, *, gaps: TrackGaps | None = None) -> Centring:
    """Move each straight piece of the board ``text`` that runs through a gap no pour can fill to that gap's middle.

    Args:
        text: the board file's text.
        gaps: the clearances every track keeps; the defaults when not given.

    Returns:
        The new text (unchanged when no piece moved) and the pieces moved.

    Raises:
        BoardFileError, BoardGeometryError: the text is not a whole board.
    """
    board = read_board(text)
    spans = [item for item in board_span(text).items if item.is_list and item.head in ("segment", "arc")]
    gaps = gaps or TrackGaps()
    mover = _Mover(board, KeepClear(board, gaps), pour_reach(text), gaps.copper)
    for index in range(len(board.tracks)):
        mover.try_piece(index)
    edits = [(spans[index], end, point) for index, end, point in mover.edits]
    return Centring(_rewrite(text, edits), tuple(mover.moved))


# -- reading the file ------------------------------------------------------------------------------------------------


def _child(item: Span | None, head: str) -> Span | None:
    if item is None:
        return None
    return next((i for i in item.items if i.is_list and i.head == head), None)


def _number(item: Span | None) -> float:
    if item is None or len(item.items) < _PAIR:
        return 0.0
    try:
        return float(item.items[1].text)
    except ValueError:
        return 0.0


def _layers(item: Span) -> list[str]:
    found = _child(item, "layers") or _child(item, "layer")
    return [i.text for i in found.items[1:]] if found is not None else []


# -- the geometry of one move ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Joint:
    """Where a piece meets its one neighbour: the neighbour's index, its far end, and which of its ends is here."""

    neighbour: int
    far: Point
    neighbour_end: str


def _key(point: Point) -> tuple[float, float]:
    return (round(point.x, _DIGITS), round(point.y, _DIGITS))


def _unit(a: Point, b: Point) -> tuple[float, float]:
    length = math.dist((a.x, a.y), (b.x, b.y))
    return ((b.x - a.x) / length, (b.y - a.y) / length)


def _crossing(point: Point, direction: tuple[float, float], a: Point, b: Point) -> Point | None:
    """Where the line through ``point`` along ``direction`` meets the line through a and b."""
    ex, ey = b.x - a.x, b.y - a.y
    det = direction[0] * ey - direction[1] * ex
    if abs(det) < _PARALLEL:
        return None
    t = ((a.x - point.x) * ey - (a.y - point.y) * ex) / det
    return Point(point.x + t * direction[0], point.y + t * direction[1])


def _rounded(point: Point) -> Point:
    return Point(round(point.x, _DIGITS) + 0.0, round(point.y, _DIGITS) + 0.0)


def _margin(a: Point, b: Point, width: float, shapes: Iterable[Shape]) -> float:
    """How much farther than its clearance the segment's copper stays from the nearest shape, mm."""
    least = math.inf
    for shape in shapes:
        for p, q in shape.lines:
            least = min(least, segment_distance(a, b, p, q) - shape.half - shape.slack - shape.gap)
        if shape.solid is not None and (shape.solid.contains(a) or shape.solid.contains(b)):
            least = min(least, -shape.gap)
    return least - width / 2


def _box(points: Sequence[Point], grow: float) -> Box:
    box = Box.around(points)
    return Box(box.x0 - grow, box.y0 - grow, box.x1 + grow, box.y1 + grow)


def _near(shapes: Iterable[Shape], box: Box) -> list[Shape]:
    return [s for s in shapes if s.box.overlaps(Box(box.x0 - s.gap, box.y0 - s.gap, box.x1 + s.gap, box.y1 + s.gap))]


class _Mover:
    """Works out and records the moves of one call, piece by piece."""

    def __init__(self, board: BoardGeometry, keep: KeepClear, reach: dict[str, float], gap: float) -> None:
        self._gap = gap
        self._board = board
        self._keep = keep
        self._reach = reach
        self._ends: dict[tuple[str, str, tuple[float, float]], list[int]] = {}
        for index, one in enumerate(board.tracks):
            for point in (one.start, one.end):
                self._ends.setdefault((one.net, one.layer, _key(point)), []).append(index)
        self._own: dict[tuple[str, str], list[OwnCopper]] = {}
        self._touched: set[int] = set()
        self._claimed: list[Box] = []
        self.edits: list[tuple[int, str, Point]] = []
        self.moved: list[CentredPiece] = []

    def try_piece(self, index: int) -> None:
        piece = self._board.tracks[index]
        if piece.is_arc or index in self._touched:
            return
        joints = [self._joint(index, piece, point) for point in (piece.start, piece.end)]
        if joints[0] is None or joints[1] is None:
            return
        first, last = joints[0], joints[1]
        limit = min(self._reach.get(piece.layer, math.inf), HORIZON)
        shapes = self._keep.foreign(piece.net, piece.layer)
        swept = _near(shapes, _box((piece.start, piece.end), limit + piece.width))
        normal = (-_unit(piece.start, piece.end)[1], _unit(piece.start, piece.end)[0])
        left = self._room(piece, swept, normal, limit)
        right = self._room(piece, swept, (-normal[0], -normal[1]), limit)
        if left is None or right is None or abs(left - right) / 2 < _LEAST_SHIFT:
            return
        self._move(index, piece, (first, last), normal, shift=(left - right) / 2)

    def _joint(self, index: int, piece: TrackView, point: Point) -> _Joint | None:
        """The piece's one straight neighbour at ``point``, when the joint may slide; ``None`` when it holds."""
        at = self._ends.get((piece.net, piece.layer, _key(point)), [])
        others = [i for i in at if i != index]
        if len(others) != 1 or others[0] in self._touched:
            return None
        neighbour = self._board.tracks[others[0]]
        own = self._own.setdefault((piece.net, piece.layer), own_copper(self._board, piece.net, piece.layer))
        if neighbour.is_arc or any(copper.covers(point) for copper in own):
            return None
        mine, theirs = _unit(piece.start, piece.end), _unit(neighbour.start, neighbour.end)
        if abs(mine[0] * theirs[1] - mine[1] * theirs[0]) < math.sin(math.radians(_LEAST_ANGLE)):
            return None
        joined_at_start = _key(neighbour.start) == _key(point)
        far = neighbour.end if joined_at_start else neighbour.start
        return _Joint(others[0], far, "start" if joined_at_start else "end")

    def _room(self, piece: TrackView, shapes: list[Shape], towards: tuple[float, float], limit: float) -> float | None:
        """How far the piece's copper is from the nearest foreign copper that way, mm; ``None`` past ``limit``."""

        def clear(t: float) -> bool:
            a = Point(piece.start.x + t * towards[0], piece.start.y + t * towards[1])
            b = Point(piece.end.x + t * towards[0], piece.end.y + t * towards[1])
            return _margin(a, b, piece.width, shapes) >= 0

        # A side is part of the gap only when its free room, the room plus the clearance kept, is under ``limit``.
        most = limit - self._gap
        if most <= 0 or not clear(0.0):
            return None
        good = 0.0
        while good < most and clear(min(good + _STEP, most)):
            good = min(good + _STEP, most)
        if good >= most:
            return None
        bad = good + _STEP
        while bad - good > _RESOLUTION:
            middle = (good + bad) / 2
            good, bad = (middle, bad) if clear(middle) else (good, middle)
        return good

    def _move(
        self, index: int, piece: TrackView, joints: tuple[_Joint, _Joint], normal: tuple[float, float], *, shift: float
    ) -> None:
        moved = self._fit(piece, joints, normal, _unit(piece.start, piece.end), shift)
        if moved is None:
            return
        start, end = moved
        area = _box((start, end, joints[0].far, joints[1].far), HORIZON + piece.width)
        if any(area.overlaps(claimed) for claimed in self._claimed):
            return
        self._claimed.append(area)
        self._touched.update((index, joints[0].neighbour, joints[1].neighbour))
        self.edits.extend([(index, "start", start), (index, "end", end)])
        self.edits.extend((j.neighbour, j.neighbour_end, p) for j, p in zip(joints, (start, end), strict=True))
        self.moved.append(CentredPiece(piece.net, piece.layer, piece.start, piece.end, round(shift, _DIGITS)))

    def _fit(
        self,
        piece: TrackView,
        joints: tuple[_Joint, _Joint],
        normal: tuple[float, float],
        direction: tuple[float, float],
        shift: float,
    ) -> tuple[Point, Point] | None:
        """The piece's new ends after shifting it, when the shifted piece and both neighbours stay clear."""
        anchor = Point(piece.start.x + shift * normal[0], piece.start.y + shift * normal[1])
        old = (piece.start, piece.end)
        new: list[Point] = []
        for joint, was in zip(joints, old, strict=True):
            point = _crossing(anchor, direction, joint.far, was)
            if point is None:
                return None
            point = _rounded(point)
            along = (was.x - joint.far.x) * (point.x - joint.far.x) + (was.y - joint.far.y) * (point.y - joint.far.y)
            width = self._board.tracks[joint.neighbour].width
            if along <= 0 or math.dist((point.x, point.y), (joint.far.x, joint.far.y)) < width:
                return None
            new.append(point)
        start, end = new
        if (end.x - start.x) * direction[0] + (end.y - start.y) * direction[1] < piece.width:
            return None
        shapes = self._keep.foreign(piece.net, piece.layer)
        if _margin(start, end, piece.width, shapes) < 0:
            return None
        for joint, was, point in zip(joints, old, new, strict=True):
            width = self._board.tracks[joint.neighbour].width
            before = _margin(joint.far, was, width, shapes)
            if _margin(joint.far, point, width, shapes) < min(0.0, before):
                return None
        return start, end


def _rewrite(text: str, edits: Sequence[tuple[Span, str, Point]]) -> str:
    """The text with each ``(start ...)`` or ``(end ...)`` named in ``edits`` set to its new point."""
    places: list[tuple[int, int, str]] = []
    for span, end, point in edits:
        child = next(item for item in span.items if item.is_list and item.head == end)
        places.append((child.items[1].start, child.items[2].end, f"{point.x:.10g} {point.y:.10g}"))
    for start, stop, value in sorted(places, reverse=True):
        text = text[:start] + value + text[stop:]
    return text
