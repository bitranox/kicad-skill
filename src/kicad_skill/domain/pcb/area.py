"""What surrounds one place on a board, for whoever proposes a move there (an LLM or a person).

The window is the square of side ``2 * radius`` around the place. It lists the parts whose courtyard reaches into
it (where each stands, its courtyard box, whether it is locked, its block and its roles), the nets there (their pads
in the window, and how many track segments, vias and zones of each reach in), the board area in the window and how
much of it no courtyard covers, and the lint findings placed in it.

The free floor is counted on a grid of cells about 0.25 mm wide, by the cell centres: a free floor says room exists,
not that a given part fits there; the nearest spot a part fits is :func:`~kicad_skill.domain.pcb.moves.nearest_fit`'s
question. A zone counts by its outline, not its fill: a pour the fill leaves short of the window still counts.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.lint_support import natural
from kicad_skill.domain.pcb.polygon import Box, Crossing, Point, polygons_intersect, polygons_overlap, segment_crossing

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from kicad_skill.domain.finding import Finding
    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, TrackView
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["Area", "AreaNet", "AreaPart", "board_area"]

#: The free-floor grid's target cell width, mm: fine against a 0402 part (1 x 0.5 mm), coarse enough that a 20 mm
#: window is 6400 cells.
_CELL = 0.25

Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class AreaPart:
    """A part whose courtyard reaches into the window.

    Attributes:
        reference: the part.
        value: its value.
        side: ``F`` (top) or ``B`` (bottom).
        centre: its courtyard centre, mm: the point a move turns it about and a nearest fit places.
        angle: its angle, degrees.
        locked: KiCad holds it in place; a move naming it is refused.
        box: its courtyard box ``(x0, y0, x1, y1)``, mm.
        block: its schematic block; ``""`` for none.
        roles: what the roles say of it (``heat source``, ``decoupling for U1.8``, ``decoupled by C1, C2``).
    """

    reference: str
    value: str
    side: str
    centre: tuple[float, float]
    angle: float
    locked: bool
    box: Rect
    block: str
    roles: tuple[str, ...]


@dataclass(frozen=True)
class AreaNet:
    """A net with copper in the window.

    Attributes:
        name: the net.
        pads: its pads in the window (``U1.8``).
        tracks: its track segments that reach into the window.
        vias: its vias in the window.
        zone: a zone of the net (a pour) reaches into the window, by its outline.
    """

    name: str
    pads: tuple[str, ...]
    tracks: int
    vias: int
    zone: bool


@dataclass(frozen=True)
class Area:
    """The window around a place and what is in it.

    Attributes:
        box: the window ``(x0, y0, x1, y1)``, mm.
        parts: the parts whose courtyard reaches into it, by reference.
        nets: the nets with copper in it, by name.
        board_mm2: the board area in the window.
        free_mm2: the part of it no courtyard covers.
        findings: the lint findings placed in the window.
    """

    box: Rect
    parts: tuple[AreaPart, ...]
    nets: tuple[AreaNet, ...]
    board_mm2: float
    free_mm2: float
    findings: tuple[Finding, ...]


def board_area(
    board: BoardGeometry,
    centre: tuple[float, float],
    radius: float,
    *,
    roles: Roles | None = None,
    findings: Sequence[Finding] = (),
) -> Area:
    """What lies in the square of side ``2 * radius`` around ``centre`` on ``board``.

    Args:
        board: the board.
        centre: the place, mm.
        radius: half the window's side, mm.
        roles: the board's roles, for each part's block and role tags; without them only the board's sheet names.
        findings: the lint's findings; those placed in the window are kept.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> board = read_board('(kicad_pcb (gr_rect (start 0 0) (end 10 10) (layer "Edge.Cuts")))')
        >>> area = board_area(board, (5, 5), 2)
        >>> area.box, area.board_mm2, area.free_mm2
        ((3.0, 3.0, 7.0, 7.0), 16.0, 16.0)
    """
    x, y, half = float(centre[0]), float(centre[1]), float(radius)
    window = Box(x - half, y - half, x + half, y + half)
    shape = window.polygon()
    inside = tuple(fp for fp in board.footprints if any(polygons_overlap(c, shape) for c in fp.courtyards))
    board_cells, free_cells, cell_area = _floor(board, window, inside)
    return Area(
        box=(window.x0, window.y0, window.x1, window.y1),
        parts=tuple(_part(fp, roles) for fp in sorted(inside, key=lambda fp: natural(fp.reference))),
        nets=tuple(_nets(board, window)),
        board_mm2=round(board_cells * cell_area, 2),
        free_mm2=round(free_cells * cell_area, 2),
        findings=tuple(f for f in findings if f.at is not None and window.contains(Point(*f.at))),
    )


def _floor(board: BoardGeometry, window: Box, parts: Sequence[FootprintView]) -> tuple[int, int, float]:
    """The cells of ``window`` on the board, those of them no courtyard covers, and one cell's area."""
    across = max(1, round((window.x1 - window.x0) / _CELL))
    down = max(1, round((window.y1 - window.y0) / _CELL))
    width, height = (window.x1 - window.x0) / across, (window.y1 - window.y0) / down
    courtyards = [c for fp in parts for c in fp.courtyards]
    on_board = free = 0
    for row in range(down):
        for column in range(across):
            point = Point(window.x0 + (column + 0.5) * width, window.y0 + (row + 0.5) * height)
            if not _on_board(board, point):
                continue
            on_board += 1
            free += not any(c.contains(point) for c in courtyards)
    return on_board, free, width * height


def _on_board(board: BoardGeometry, point: Point) -> bool:
    """Inside the outline and outside every cut-out; a board with no outline counts as everywhere."""
    if board.outline is not None and not board.outline.contains(point):
        return False
    return not any(cutout.contains(point) for cutout in board.cutouts)


def _part(fp: FootprintView, roles: Roles | None) -> AreaPart:
    box = fp.courtyard_box
    middle = box.centre
    return AreaPart(
        reference=fp.reference,
        value=fp.value,
        side=fp.side.value,
        centre=(round(middle.x, 4), round(middle.y, 4)),
        angle=fp.angle,
        locked=fp.locked,
        box=(box.x0, box.y0, box.x1, box.y1),
        block=(roles.blocks.get(fp.reference, "") if roles is not None else "") or fp.sheetname,
        roles=_tags(fp.reference, roles) if roles is not None else (),
    )


def _tags(reference: str, roles: Roles) -> tuple[str, ...]:
    """What ``roles`` says of one part, in a fixed order."""
    flags = (
        (roles.heat_sources, "heat source"),
        (roles.precision_analog, "precision analog"),
        (roles.edge_connectors, "edge connector"),
        (roles.overhang, "overhang"),
    )
    tags = [tag for members, tag in flags if reference in members]
    if reference in roles.power_entry:
        tags.append(f"power entry {roles.power_entry.index(reference) + 1} of {len(roles.power_entry)}")
    tags.extend(
        f"{'bulk' if cap.bulk else 'decoupling'} for {cap.serves.name}"
        for cap in roles.decoupling
        if cap.capacitor == reference
    )
    served_by = sorted((c.capacitor for c in roles.decoupling if c.serves.reference == reference), key=natural)
    if served_by:
        tags.append(f"decoupled by {', '.join(dict.fromkeys(served_by))}")
    return tuple(tags)


def _nets(board: BoardGeometry, window: Box) -> Iterator[AreaNet]:
    pads: dict[str, list[str]] = {}
    for fp in board.footprints:
        for pad in fp.pads:
            if pad.net and pad.number and window.contains(pad.centre):
                pads.setdefault(pad.net, []).append(f"{fp.reference}.{pad.number}")
    tracks = _count(t.net for t in board.tracks if t.net and _track_meets(t, window))
    vias = _count(v.net for v in board.vias if v.net and window.contains(v.position))
    shape = window.polygon()
    zoned = {z.net for z in board.zones if z.net and any(polygons_intersect(p, shape) for p in z.polygons)}
    for name in sorted({*pads, *tracks, *vias, *zoned}):
        named = tuple(sorted(pads.get(name, ()), key=_pad_key))
        yield AreaNet(name, named, tracks.get(name, 0), vias.get(name, 0), name in zoned)


def _count(names: Iterator[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in names:
        counts[name] = counts.get(name, 0) + 1
    return counts


def _pad_key(name: str) -> tuple[tuple[str, int], tuple[str, int]]:
    reference, _, number = name.rpartition(".")
    return natural(reference), natural(number)


def _track_meets(track: TrackView, window: Box) -> bool:
    """Some piece of the track lies in the window: an end inside it, or a piece crossing one of its edges."""
    points = track.points or (track.start, track.end)
    if any(window.contains(p) for p in points):
        return True
    edges = list(window.polygon().edges())
    return any(segment_crossing(a, b, c, d) is not Crossing.NONE for a, b in pairwise(points) for c, d in edges)
