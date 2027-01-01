"""A ``.kicad_pcb`` read as board geometry, without KiCad: outline, footprints, pads, courtyards, texts, zones,
vias and tracks.

Read-only, from the board text alone (:func:`read_board`); KiCad's Python board module is not
needed. Every position is in the board's frame: mm, y pointing down, angles counter-clockwise on
screen, as KiCad writes them. The placement rules this follows are in
:mod:`kicad_skill.domain.pcb.frame`; the KiCad oracle tests check them against ``kicad-cli pcb
export pos`` and ``export ipcd356``, a bottom-side part included.

* **Outline**: every drawing on ``Edge.Cuts``, the board's and the footprints', chained into
  closed polygons; the largest is the board, the others cut-outs. Pieces that close nothing are
  listed in ``open_outline``.
* **Courtyards**: every closed polygon the footprint's courtyard drawing makes, each kept as its
  own polygon (``DRAWN``; a pot's body and shaft are two); the convex hull of its pieces when any
  of them closes nothing (``HULL``); without a courtyard, the box in its own frame around its
  other drawings and its pads' whole copper (``FALLBACK``). The footprint move turns about its
  own box (:func:`kicad_skill.domain.pcb.frame.local_centre`), not this one: ``turns_about`` holds that point.
* **Covers**: what of a part hides print once it is fitted (:meth:`FootprintView.covers`): on its own side its
  courtyards, on the other one the courtyard it draws there, and on both the body its fabrication layer shows where that
  reaches past them. The body is every closed outline of that layer and the convex hull of its lines that close nothing.
  A plug that is put on a connector later is in no footprint, so it is not in here.
* **Tracks**: every ``segment`` and ``arc`` track; an arc keeps its three points and is also
  flattened into a polyline within 0.05 mm of the true arc.
* **Nets**: KiCad 10 names the net on each item; KiCad 9 writes ``(net 3 "N")`` on pads and only
  ``(net 3)`` on vias and zones, which the board's net table resolves (zones also carry
  ``net_name``). Names are shown the way KiCad shows them (``{slash}`` read as ``/``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import (
    COURTYARD_LAYERS,
    SHAPES,
    FootprintFrame,
    FrameError,
    child,
    floats,
    footprint_frame,
    is_locked,
    layer,
    reference,
    shape_points,
    turning_point,
    xy,
)
from kicad_skill.domain.pcb.pads import PadView, read_pad
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, convex_hull, flatten_arc, polygon_inside
from kicad_skill.domain.pcb.shapes import COURTYARD_JOIN, OUTLINE_JOIN, Piece, chain, drawing_piece, pts_corners
from kicad_skill.domain.pcb.texts import TextView, read_reference_text, read_text, text_block
from kicad_skill.domain.sexpr import SexprError, spans, unescape_string

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.frame import XY
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "EDGE_LAYER",
    "BoardGeometry",
    "BoardGeometryError",
    "CourtyardSource",
    "FootprintView",
    "PadView",
    "Side",
    "TextView",
    "TrackView",
    "ViaView",
    "ZoneView",
    "edge_drawings",
    "read_board",
]

#: The layer a board's outline and cut-outs are drawn on.
EDGE_LAYER = "Edge.Cuts"
_BOARD_SHAPES = frozenset({"gr_line", "gr_rect", "gr_arc", "gr_circle", "gr_poly", "gr_curve"})
_NET_ENTRY = 3  # KiCad 9's table entry: (net 3 "NAME")
_MIN_CORNERS = 3
_NO_AREA = 1e-6  # mm squared: a hull this flat is a line, not a body
_TRACKS = frozenset({"segment", "arc"})


class BoardGeometryError(ValueError):
    """The text is not a board this reader can read: not a whole ``.kicad_pcb``, or a number that is not one."""


class Side(str, Enum):
    """The side of the board a footprint is on."""

    FRONT = "F"
    BACK = "B"


class CourtyardSource(str, Enum):
    """Where a footprint's courtyard polygon came from (see the module text)."""

    DRAWN = "drawn"
    HULL = "hull"
    FALLBACK = "fallback"


@dataclass(frozen=True)
class ZoneView:
    """A zone: a copper pour or a keep-out (rule) area.

    Attributes:
        net: the net it pours, as KiCad shows it; ``""`` for none (a keep-out).
        layers: the layers it is on, as written.
        polygons: its outline on the board, mm, then its holes: KiCad reads every polygon after the first as a hole,
            wherever it lies, and writes no second outline.
        keepout: what a keep-out forbids, in the file's words (``tracks``, ``vias``, ``pads``,
            ``copperpour``, ``footprints``); empty for a pour.
        owner: the reference of the footprint holding it; ``""`` for a board zone.
        priority: where pours of different nets overlap, the one with the highest has the copper.
        is_teardrop: KiCad drew it to widen the end of a track; it is no pour of its net.
    """

    net: str
    layers: tuple[str, ...]
    polygons: tuple[Polygon, ...]
    keepout: tuple[str, ...]
    owner: str
    priority: int = 0
    is_teardrop: bool = False

    @property
    def is_keepout(self) -> bool:
        """It forbids something: a rule area, not a pour."""
        return bool(self.keepout)

    @property
    def is_pour(self) -> bool:
        """It pours its net: neither a keep-out nor a teardrop."""
        return not self.is_keepout and not self.is_teardrop


@dataclass(frozen=True)
class ViaView:
    """A via: its position, copper diameter and hole (mm), its layers and net."""

    position: Point
    size: float
    drill: float
    layers: tuple[str, ...]
    net: str


@dataclass(frozen=True)
class TrackView:
    """A track: a straight ``segment`` or an ``arc`` from ``start`` through ``mid`` to ``end``.

    Attributes:
        net: its net, as KiCad shows it.
        layer: its copper layer.
        start: where it starts, mm.
        end: where it ends, mm.
        width: its copper width, mm.
        mid: a point on an arc halfway along it; ``None`` for a straight segment.
        points: its centre line as a polyline from ``start`` to ``end`` (an arc flattened).
    """

    net: str
    layer: str
    start: Point
    end: Point
    width: float
    mid: Point | None
    points: tuple[Point, ...]

    @property
    def is_arc(self) -> bool:
        """It is an arc track."""
        return self.mid is not None


@dataclass(frozen=True)
class FootprintView:
    """One footprint as it lies on the board.

    Attributes:
        reference: its reference designator (``R1``).
        value: its ``Value`` property.
        fp_id: the library id it was placed from (``Resistor_SMD:R_0805_2012Metric``).
        uuid: its UUID (``tstamp`` in older boards).
        side: the side it is on, from its layer.
        position: its origin on the board, mm.
        angle: its turn, degrees in (-180, 180], as written.
        turns_about: the point a move turns it about, mm. It is the middle of :attr:`courtyard_box` only where both
            boxes have one middle; a round courtyard, cut into chords here, is one of those that differ.
        locked: KiCad will not move it.
        attributes: the words of its ``(attr ...)`` (``smd``, ``through_hole``, ``board_only``,
            ``exclude_from_bom``, ``dnp`` ...).
        sheetname: the schematic sheet it comes from, when the board carries it.
        sheetfile: that sheet's file, when the board carries it.
        path: its symbol's path in the schematic, when the board carries it.
        pads: its pads.
        courtyards: its courtyard on the board, one polygon per closed piece (see the module text).
        courtyard_source: where the courtyards came from.
        reference_text: its reference text; ``None`` when it has none.
        zones: the zones it holds (keep-outs), in board coordinates.
        courtyard_layers: each courtyard layer it draws on (``F.CrtYd``, ``B.CrtYd``) with the closed outlines
            drawn there, so a check can judge one layer's pieces without the other side's.
        covered: each side it covers with the outlines that hide print there (see the module text).
    """

    reference: str
    value: str
    fp_id: str
    uuid: str
    side: Side
    position: Point
    angle: float
    turns_about: Point
    locked: bool
    attributes: frozenset[str]
    sheetname: str
    sheetfile: str
    path: str
    pads: tuple[PadView, ...]
    courtyards: tuple[Polygon, ...]
    courtyard_source: CourtyardSource
    reference_text: TextView | None
    zones: tuple[ZoneView, ...]
    courtyard_layers: tuple[tuple[str, tuple[Polygon, ...]], ...] = ()
    covered: tuple[tuple[Side, tuple[Polygon, ...]], ...] = ()

    def covers(self, side: Side) -> tuple[Polygon, ...]:
        """The outlines on ``side`` that hide print under them once the part is fitted; its pads are not among them."""
        return next((outlines for on, outlines in self.covered if on is side), ())

    @property
    def courtyard_box(self) -> Box:
        """The box around all of its courtyard pieces."""
        return Box.around(p for polygon in self.courtyards for p in polygon.points)

    @property
    def smd(self) -> bool:
        """KiCad counts it as a surface-mount part."""
        return "smd" in self.attributes

    @property
    def through_hole(self) -> bool:
        """KiCad counts it as a through-hole part."""
        return "through_hole" in self.attributes

    @property
    def dnp(self) -> bool:
        """It is marked do-not-populate."""
        return "dnp" in self.attributes

    @property
    def board_only(self) -> bool:
        """It exists only on the board, not in the schematic (a logo, a mounting hole)."""
        return "board_only" in self.attributes


@dataclass(frozen=True)
class BoardGeometry:
    """Everything :func:`read_board` reads from a board.

    Attributes:
        outline: the board's outline, the largest closed polygon on ``Edge.Cuts``; ``None`` without one.
        cutouts: every other closed polygon on ``Edge.Cuts``.
        open_outline: ``Edge.Cuts`` polylines that close no polygon (a gap in the outline).
        footprints: every footprint, in file order.
        zones: the board's own zones (pours and keep-outs); footprint zones are on their footprint.
        vias: every via.
        tracks: every track, straight and arc, in file order.
        texts: the board's own texts on the silkscreen (``gr_text``), which KiCad prints even when they are hidden. The
            outline of one with several lines is round all of them.
    """

    outline: Polygon | None
    cutouts: tuple[Polygon, ...]
    open_outline: tuple[tuple[Point, ...], ...]
    footprints: tuple[FootprintView, ...]
    zones: tuple[ZoneView, ...]
    vias: tuple[ViaView, ...]
    tracks: tuple[TrackView, ...]
    texts: tuple[TextView, ...] = ()

    def footprint(self, ref: str) -> FootprintView:
        """The footprint with reference ``ref`` (the first, should two share it).

        Raises:
            KeyError: the board has no footprint ``ref``.
        """
        found = next((fp for fp in self.footprints if fp.reference == ref), None)
        if found is None:
            raise KeyError(f"the board has no footprint {ref}")
        return found


def _atom(span: Span | None, index: int = 1) -> str:
    if span is None or len(span.items) <= index or span.items[index].is_list:
        return ""
    return span.items[index].text


def _words(span: Span | None) -> tuple[str, ...]:
    return tuple(i.text for i in span.items[1:] if not i.is_list) if span is not None else ()


def _property(footprint: Span, name: str) -> str:
    for item in footprint.items:
        match [i.text for i in item.items[1:3] if not i.is_list]:
            case [key, value] if key == name and item.head == "property":
                return value
            case ["value", value] if name == "Value" and item.head == "fp_text":  # KiCad 7 and older
                return value
            case _:
                pass
    return ""


def _net_table(root: Span) -> dict[str, str]:
    """KiCad 9's board-level ``(net 3 "N")`` list: net number to name."""
    table: dict[str, str] = {}
    for item in root.items:
        if item.head == "net" and len(item.items) == _NET_ENTRY and not item.items[1].quoted:
            table[item.items[1].text] = unescape_string(item.items[2].text)
    return table


def _item_net(item: Span, table: dict[str, str]) -> str:
    """The net of a via or zone: a quoted name (KiCad 10), else KiCad 9's ``net_name`` or number."""
    if name := _atom(child(item, "net_name")):
        return unescape_string(name)
    net = child(item, "net")
    if net is None or len(net.items) < _NET_ENTRY - 1:
        return ""
    last = net.items[-1]
    if last.quoted:
        return unescape_string(last.text)
    return table.get(last.text, "")


def _zone_polygons(zone: Span) -> tuple[Polygon, ...]:
    outlines = (pts_corners(item) for item in zone.items if item.head == "polygon")
    return tuple(Polygon(corners) for corners in outlines if len(corners) >= _MIN_CORNERS)


def _zone(zone: Span, table: dict[str, str], owner: str) -> ZoneView:
    keepout = child(zone, "keepout")
    forbidden = tuple(i.head for i in keepout.items[1:] if i.is_list and _atom(i) == "not_allowed") if keepout else ()
    layers = _words(child(zone, "layers")) or _words(child(zone, "layer"))
    priority = floats(child(zone, "priority"))
    return ZoneView(
        net=_item_net(zone, table),
        layers=layers,
        polygons=_zone_polygons(zone),
        keepout=forbidden,
        owner=owner,
        priority=int(priority[0]) if priority else 0,
        is_teardrop=child(child(zone, "attr") or zone, "teardrop") is not None,
    )


def _via(via: Span, table: dict[str, str]) -> ViaView:
    where = xy(child(via, "at")) or (0.0, 0.0)
    size, drill = floats(child(via, "size")), floats(child(via, "drill"))
    return ViaView(
        position=Point(*where),
        size=size[0] if size else 0.0,
        drill=drill[0] if drill else 0.0,
        layers=_words(child(via, "layers")),
        net=_item_net(via, table),
    )


def _point(span: Span, head: str) -> Point:
    where = xy(child(span, head))
    if where is None:
        raise FrameError(f"a {span.head} has no ({head} x y)")
    return Point(*where)


def _track(track: Span, table: dict[str, str]) -> TrackView:
    start, end = _point(track, "start"), _point(track, "end")
    mid = _point(track, "mid") if track.head == "arc" else None
    width = floats(child(track, "width"))
    return TrackView(
        net=_item_net(track, table),
        layer=layer(track),
        start=start,
        end=end,
        width=width[0] if width else 0.0,
        mid=mid,
        points=flatten_arc(start, mid, end) if mid is not None else (start, end),
    )


def _pieces(footprint: Span, frame: FootprintFrame, layers: frozenset[str]) -> list[Piece]:
    def place(local: XY) -> Point:
        return Point(*frame.to_board(local))

    shapes = (item for item in footprint.items if item.head in SHAPES and layer(item) in layers)
    return [piece for shape in shapes if (piece := drawing_piece(shape, place)) is not None]


def _courtyard_pieces(footprint: Span, frame: FootprintFrame, layers: frozenset[str]) -> list[Piece]:
    """The courtyard drawings on ``layers``, without zero-length lines.

    KiCad 10.0.8's DRC passes a courtyard holding a zero-length line (four stock footprints carry
    one), while the same line in ``Edge.Cuts`` makes ``invalid_outline``; so only courtyards drop it.
    """
    return [piece for piece in _pieces(footprint, frame, layers) if piece.closed or len(set(piece.points)) > 1]


def _courtyards(
    footprint: Span, frame: FootprintFrame, pads: tuple[PadView, ...]
) -> tuple[tuple[Polygon, ...], CourtyardSource]:
    pieces = _courtyard_pieces(footprint, frame, COURTYARD_LAYERS)
    if pieces:
        chained = chain(pieces, join=COURTYARD_JOIN)
        if chained.closed and not chained.open:
            return chained.closed, CourtyardSource.DRAWN
        return (convex_hull(p for piece in pieces for p in piece.points),), CourtyardSource.HULL
    drawings = [p for item in footprint.items if item.head in SHAPES for p in shape_points(item)]
    copper = [frame.to_local((p.x, p.y)) for pad in pads for p in pad.outline.points]
    local = drawings + copper or [(0.0, 0.0)]
    corners = Box.around(Point(x, y) for x, y in local).polygon().points
    return (Polygon(tuple(Point(*frame.to_board((p.x, p.y))) for p in corners)),), CourtyardSource.FALLBACK


def _courtyard_layers(footprint: Span, frame: FootprintFrame) -> tuple[tuple[str, tuple[Polygon, ...]], ...]:
    chained = (
        (name, chain(_courtyard_pieces(footprint, frame, frozenset({name})), join=COURTYARD_JOIN).closed)
        for name in sorted(COURTYARD_LAYERS)
    )
    return tuple((name, closed) for name, closed in chained if closed)


def _covered(
    footprint: Span, frame: FootprintFrame, side: Side, courtyards: tuple[Polygon, ...]
) -> tuple[tuple[Side, tuple[Polygon, ...]], ...]:
    """What hides print on each side: the courtyards there, and the body on the fabrication layer past them."""
    found: list[tuple[Side, tuple[Polygon, ...]]] = []
    for on in Side:
        rooms = courtyards
        if on is not side:
            rooms = _outlines(_courtyard_pieces(footprint, frame, frozenset({f"{on.value}.CrtYd"})))
        body = _pieces(footprint, frame, frozenset({f"{on.value}.Fab"}))
        past = _outlines(body) if any(_reaches_past(piece, rooms) for piece in body) else ()
        if outlines := (*rooms, *(one for one in past if not any(polygon_inside(one, room) for room in rooms))):
            found.append((on, outlines))
    return tuple(found)


def _outlines(pieces: list[Piece]) -> tuple[Polygon, ...]:
    """The closed outlines ``pieces`` make, and the convex hull of the lines that close nothing."""
    chained = chain(pieces, join=COURTYARD_JOIN)
    if not chained.open:
        return chained.closed
    hull = convex_hull(point for path in chained.open for point in path)
    return (*chained.closed, hull) if hull.area > _NO_AREA else chained.closed


def _reaches_past(piece: Piece, rooms: tuple[Polygon, ...]) -> bool:
    return any(not any(room.contains(point) for room in rooms) for point in piece.points)


def silk_words(item: Span) -> str:
    """What a text of the board itself on the silkscreen says; ``""`` for any other item.

    Example:
        >>> silk_words(spans('(gr_text "PWR ON" (at 1 1) (layer "B.SilkS"))'))
        'PWR ON'
        >>> silk_words(spans('(gr_text "REV A" (at 1 1) (layer "F.Fab"))'))
        ''
    """
    return _atom(item) if item.head == "gr_text" and layer(item).endswith(".SilkS") else ""


def _board_text(item: Span) -> TextView | None:
    """A text of the board itself on the silkscreen; ``None`` for one on another layer or that says nothing."""
    if not (says := silk_words(item)):
        return None
    shown = read_text(item, says, FootprintFrame(origin=(0.0, 0.0), angle=0.0))
    return replace(shown, outline=text_block(shown)) if "\n" in says else shown


def _footprint(text: str, footprint: Span, table: dict[str, str]) -> FootprintView:
    frame = footprint_frame(footprint)
    ref = reference(footprint)
    pads = tuple(read_pad(text, pad, frame) for pad in footprint.items if pad.head == "pad")
    courtyards, source = _courtyards(footprint, frame, pads)
    side = Side.BACK if layer(footprint).startswith("B.") else Side.FRONT
    return FootprintView(
        reference=ref,
        value=_property(footprint, "Value"),
        fp_id=_atom(footprint) if footprint.items[1].quoted else "",
        uuid=_atom(child(footprint, "uuid")) or _atom(child(footprint, "tstamp")),
        side=side,
        position=Point(*frame.origin),
        angle=frame.angle,
        turns_about=Point(*turning_point(footprint, frame)),
        locked=is_locked(footprint),
        attributes=frozenset(_words(child(footprint, "attr"))),
        sheetname=_atom(child(footprint, "sheetname")),
        sheetfile=_atom(child(footprint, "sheetfile")),
        path=_atom(child(footprint, "path")),
        pads=pads,
        courtyards=courtyards,
        courtyard_source=source,
        reference_text=read_reference_text(footprint, frame),
        zones=tuple(_zone(zone, table, ref) for zone in footprint.items if zone.head == "zone"),
        courtyard_layers=_courtyard_layers(footprint, frame),
        covered=_covered(footprint, frame, side, courtyards),
    )


def edge_drawings(footprint: Span) -> tuple[Piece, ...]:
    """What the ``(footprint ...)`` list draws on ``Edge.Cuts``, on the board; a drawing without its points left out.

    Raises:
        FrameError: the footprint has no position, or a coordinate is not a number.
    """
    return tuple(_pieces(footprint, footprint_frame(footprint), frozenset({EDGE_LAYER})))


def _edge_pieces(root: Span) -> list[Piece]:
    pieces = [
        piece
        for item in root.items
        if item.head in _BOARD_SHAPES and layer(item) == EDGE_LAYER
        if (piece := drawing_piece(item)) is not None
    ]
    for footprint in (item for item in root.items if item.head == "footprint"):
        pieces += edge_drawings(footprint)
    return pieces


def _root(text: str) -> Span:
    try:
        root = spans(text)
    except SexprError as error:
        raise BoardGeometryError(f"the board file does not parse whole: {error}") from None
    if root.head != "kicad_pcb":
        raise BoardGeometryError("not a KiCad board: the file does not start with (kicad_pcb")
    return root


def _read(text: str, root: Span) -> BoardGeometry:
    table = _net_table(root)
    chained = chain(_edge_pieces(root), join=OUTLINE_JOIN)
    by_area = sorted(chained.closed, key=lambda polygon: polygon.area, reverse=True)
    return BoardGeometry(
        outline=by_area[0] if by_area else None,
        cutouts=tuple(by_area[1:]),
        open_outline=chained.open,
        footprints=tuple(_footprint(text, item, table) for item in root.items if item.head == "footprint"),
        zones=tuple(_zone(item, table, "") for item in root.items if item.head == "zone"),
        vias=tuple(_via(item, table) for item in root.items if item.head == "via"),
        tracks=tuple(_track(item, table) for item in root.items if item.head in _TRACKS),
        texts=tuple(shown for item in root.items if (shown := _board_text(item)) is not None),
    )


def read_board(text: str) -> BoardGeometry:
    """The geometry of the board ``text`` (a whole ``.kicad_pcb``).

    Raises:
        BoardGeometryError: the text is not a whole board, or a number in it is not a number.

    Example:
        >>> board = read_board('''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
        ...   (footprint "R" (layer "F.Cu") (at 10 5 90) (property "Reference" "R1")
        ...     (pad "1" smd rect (at 2 0 90) (size 1 1) (layers "F.Cu") (net "A"))))''')
        >>> board.outline.area, board.footprint("R1").pads[0].centre
        (600.0, Point(x=10.0, y=3.0))
    """
    root = _root(text)
    try:
        return _read(text, root)
    except FrameError as error:
        raise BoardGeometryError(str(error)) from None
