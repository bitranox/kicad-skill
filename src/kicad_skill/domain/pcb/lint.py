"""Placement lint of a board: the drawer rules of the placement page a script can measure.

:func:`lint_board` reads a :class:`~kicad_skill.domain.pcb.geometry.BoardGeometry` and returns one
:class:`~kicad_skill.domain.finding.Finding` per breach, rule by rule in the order of :data:`RULES`.
Rule numbers in the messages are those of ``references/pcb-placement.md``.

* ``courtyard-outside-board`` (error, rule 25): a courtyard piece not wholly inside the outline, or
  sharing area with a cut-out. Parts the caller names as overhanging (a pot shaft) are exempt. A
  board with no closed outline gets one finding here and nothing from the other outline rules.
* ``courtyard-overlap`` (error, rule 26): two courtyards on one side share area. Touching is not
  overlapping, as in KiCad's ``courtyards_overlap``. A footprint without a courtyard takes part
  with its fallback box (its drawings and its pads' copper), which KiCad's check leaves out.
* ``courtyard-drawing`` (warning, rule 26): two outlines a part draws on one courtyard layer cross (two
  crossing rectangles). KiCad joins such lines in drawing order, and saving a board reorders them, so the
  courtyard can lose area without a message and ``courtyard-overlap`` (KiCad's too) misses a part standing
  there. An outline that crosses itself or closes nothing is left to KiCad's own ``malformed_courtyard``.
* ``pad-edge-distance`` (warning, rule 22): a pad's copper nearer the board edge (outline or cut-out)
  than 1.5 mm. Connectors, mounting holes and overhanging parts are exempt: rule 21 puts connectors
  on the edge, rule 23 governs holes, and an overhanging part sits at the edge on purpose.
* ``connector-edge`` (info, rule 21): a connector that belongs at an edge whose courtyard keeps more
  than 3 mm from every edge. Which connectors belong there comes from the roles when given, else from
  :func:`~kicad_skill.domain.pcb.connectors.is_edge_connector` (terminal blocks and cable connectors yes,
  pin headers and sockets no).
* ``hole-keepout`` (warning, rule 23): a courtyard nearer a mounting hole's centre than 4.5 mm, on
  either side (the screw head is on one, the nut or standoff on the other).
* ``smd-both-sides`` (info, rule 27): surface-mount parts on both sides, or a through-hole part on
  the bottom.
* ``polarity-orientation`` (info, rule 28): polarised parts of one kind (diodes and LEDs, polarised
  capacitors) on one footprint and side, not all at one angle.
* ``reference-over-pad`` (warning, rule 30): a shown silkscreen reference over a pad's copper on its
  side.
* ``reference-over-courtyard`` (warning, rule 30): a shown silkscreen reference under a part, its own or another:
  over what the part covers on that side (:meth:`~kicad_skill.domain.pcb.geometry.FootprintView.covers`: its
  courtyard, and its body where that reaches past it).
* ``reference-nearer-other`` (info, rule 30): a shown silkscreen reference whose middle stands nearer another
  part's courtyard than its own part's, so it reads as that part's.
* ``reference-outside-board`` (warning, rule 30): a shown silkscreen reference not wholly on the board.
* ``text-under-part`` (warning, rule 30): a silkscreen text of the board itself under a part, in the same sense. The
  print of a footprint is not looked at: a pin 1 mark or a ``K`` is for the assembly. Nor is the ``JLCJLCJLCJLC``
  JLCPCB replaces by its order number, which is put under a part on purpose.
* ``airwire-crossings`` (info, plan 5b): how many pairs of airwires of different nets cross
  (:mod:`kicad_skill.domain.pcb.ratsnest`), ground nets left out (the roles' grounds, else nets named
  as ground); one finding with the count, none at zero. ``Placer.untangle`` lowers it.

A reference's box is an estimate from KiCad's stroke font (:mod:`kicad_skill.domain.pcb.texts`), so
the reference rules can be off by a stroke width near a pad or edge.

Given :class:`~kicad_skill.domain.pcb.roles.Roles`, the role rules of
:mod:`kicad_skill.domain.pcb.role_lint` (decoupling, thermal, blocks, power entry) run after these.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from typing import TYPE_CHECKING

from kicad_skill.domain.finding import Finding, Severity
from kicad_skill.domain.pcb.connectors import is_connector, is_edge_connector
from kicad_skill.domain.pcb.frame import wrap360
from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, PadView, Side, TextView
from kicad_skill.domain.pcb.lint_support import (
    CONNECTOR_EDGE_DISTANCE,
    HOLE_KEEPOUT,
    PAD_EDGE_DISTANCE,
    BoardLintLimits,
    courtyards_overlap,
    hole_centres,
    on_board,
)
from kicad_skill.domain.pcb.lint_support import at as _at
from kicad_skill.domain.pcb.lint_support import is_hole as _is_hole
from kicad_skill.domain.pcb.lint_support import names as _names
from kicad_skill.domain.pcb.lint_support import pad_sides as _pad_sides
from kicad_skill.domain.pcb.lint_support import polarised_kind as _polarised_kind
from kicad_skill.domain.pcb.lint_support import pos as _pos
from kicad_skill.domain.pcb.polygon import (
    Box,
    Crossing,
    Point,
    Polygon,
    boundary_distance,
    point_polygon_distance,
    polygons_overlap,
    segment_crossing,
)
from kicad_skill.domain.pcb.ratsnest import ratsnest
from kicad_skill.domain.pcb.role_lint import ROLE_RULES, role_findings
from kicad_skill.domain.pcb.untangle import ground_nets

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

    from kicad_skill.domain.pcb.roles import Roles

__all__ = [
    "CONNECTOR_EDGE_DISTANCE",
    "GEOMETRY_RULES",
    "HOLE_KEEPOUT",
    "PAD_EDGE_DISTANCE",
    "ROLE_RULES",
    "RULES",
    "BoardLintLimits",
    "Finding",
    "LabelNearerOther",
    "Severity",
    "labels_nearer_others",
    "lint_board",
]

GEOMETRY_RULES = (
    "courtyard-outside-board",
    "courtyard-overlap",
    "courtyard-drawing",
    "pad-edge-distance",
    "connector-edge",
    "hole-keepout",
    "smd-both-sides",
    "polarity-orientation",
    "reference-over-pad",
    "reference-over-courtyard",
    "reference-nearer-other",
    "reference-outside-board",
    "text-under-part",
    "airwire-crossings",
)
RULES = GEOMETRY_RULES + ROLE_RULES
#: The text JLCPCB replaces by its order number.
_ORDER_NUMBER = re.compile(r"(JLC)+")


# --- what a part, pad and text are -----------------------------------------------------------


def _shown_reference(fp: FootprintView) -> TextView | None:
    """The part's reference text when it shows on a silkscreen layer."""
    text = fp.reference_text
    if text is None or text.hidden or "Silk" not in text.layer:
        return None
    return text


def _text_side(text: TextView) -> Side:
    return Side.BACK if text.on_back else Side.FRONT


# --- the board's edge ------------------------------------------------------------------------


def _edge_gap(polygon: Polygon, board: BoardGeometry) -> float:
    """How far the polygon keeps from the nearest board edge, mm; 0 when it is not wholly on the board."""
    if board.outline is None or not on_board(polygon, board):
        return 0.0
    return min(boundary_distance(polygon, edge) for edge in (board.outline, *board.cutouts))


# --- rules -----------------------------------------------------------------------------------


def _courtyard_outside(board: BoardGeometry, overhang: frozenset[str]) -> Iterator[Finding]:
    if board.outline is None:
        yield Finding(
            "courtyard-outside-board",
            "error",
            "the board has no closed outline on Edge.Cuts, so no courtyard, pad or reference was checked against it",
        )
        return
    for fp in board.footprints:
        if fp.reference in overhang or all(on_board(piece, board) for piece in fp.courtyards):
            continue
        yield Finding(
            "courtyard-outside-board",
            "error",
            f"{fp.reference}'s courtyard reaches past the board edge near {_pos(fp.courtyard_box.centre)}; "
            "move it onto the board, or name it as an overhanging part if it is meant to stick out (rule 25)",
            _at(fp.courtyard_box.centre),
            (fp.reference,),
        )


def _courtyard_overlap(board: BoardGeometry) -> Iterator[Finding]:
    for first, second in combinations(board.footprints, 2):
        if not courtyards_overlap(first, second):
            continue
        a, b = first.courtyard_box.centre, second.courtyard_box.centre
        middle = Point((a.x + b.x) / 2, (a.y + b.y) / 2)
        yield Finding(
            "courtyard-overlap",
            "error",
            f"the courtyards of {first.reference} and {second.reference} overlap; move one of them (rule 26)",
            _at(middle),
            (first.reference, second.reference),
        )


def _pieces_cross(first: Polygon, second: Polygon) -> bool:
    """A line of one outline passes through a line of the other."""
    if not first.box.overlaps(second.box):
        return False
    return any(segment_crossing(a, b, c, d) is Crossing.PROPER for a, b in first.edges() for c, d in second.edges())


def _crossing_layer(fp: FootprintView) -> str:
    """The first courtyard layer on which two of the part's outlines cross; empty when none do."""
    for name, pieces in fp.courtyard_layers:
        if any(_pieces_cross(a, b) for a, b in combinations(pieces, 2)):
            return name
    return ""


def _courtyard_drawing(board: BoardGeometry) -> Iterator[Finding]:
    for fp in board.footprints:
        if not (layer_name := _crossing_layer(fp)):
            continue
        yield Finding(
            "courtyard-drawing",
            "warning",
            f"{fp.reference}'s courtyard on {layer_name} is drawn as outlines whose lines cross. KiCad joins them "
            "in drawing order, which saving the board changes, so the courtyard can lose area and the overlap "
            "check miss a part there; redraw it in its footprint as one closed outline (rule 26)",
            _at(fp.courtyard_box.centre),
            (fp.reference,),
        )


def _nearest_pad(fp: FootprintView, board: BoardGeometry) -> tuple[float, PadView] | None:
    gaps = [(_edge_gap(pad.outline, board), pad) for pad in fp.pads if _pad_sides(pad)]
    return min(gaps, key=lambda item: item[0]) if gaps else None


def _pad_edge(board: BoardGeometry, overhang: frozenset[str], limit: float) -> Iterator[Finding]:
    if board.outline is None:
        return
    for fp in board.footprints:
        if is_connector(fp) or _is_hole(fp) or fp.reference in overhang:
            continue
        nearest = _nearest_pad(fp, board)
        if nearest is None or nearest[0] >= limit:
            continue
        gap, pad = nearest
        yield Finding(
            "pad-edge-distance",
            "warning",
            f"{fp.reference} pad {pad.number} is {gap:.2f} mm from the board edge; keep IC and passive pads "
            f"at least {limit:g} mm in, ceramics and ferrites further (rule 22)",
            _at(pad.centre),
            (fp.reference, f"{fp.reference}.{pad.number}"),
        )


def _connector_edge(board: BoardGeometry, edge: frozenset[str], limit: float) -> Iterator[Finding]:
    if board.outline is None:
        return
    for fp in board.footprints:
        if fp.reference not in edge:
            continue
        gap = min(_edge_gap(piece, board) for piece in fp.courtyards)
        if gap <= limit:
            continue
        yield Finding(
            "connector-edge",
            "info",
            f"connector {fp.reference} keeps {gap:.2f} mm from the nearest board edge; a connector sits on an "
            "edge with its mating face or wire entry pointing out (rule 21)",
            _at(fp.courtyard_box.centre),
            (fp.reference,),
        )


def _hole_keepout(board: BoardGeometry, limit: float) -> Iterator[Finding]:
    holes = [(hole, centre) for hole in board.footprints if _is_hole(hole) for centre in hole_centres(hole)]
    for fp in board.footprints:
        if _is_hole(fp):
            continue
        for hole, centre in holes:
            gap = min(point_polygon_distance(centre, piece) for piece in fp.courtyards)
            if gap >= limit:
                continue
            yield Finding(
                "hole-keepout",
                "warning",
                f"{fp.reference}'s courtyard comes within {gap:.2f} mm of mounting hole {hole.reference}'s centre; "
                f"keep {limit:g} mm clear for the screw head or washer and the tool (rule 23)",
                _at(centre),
                (fp.reference, hole.reference),
            )


def _smd_both_sides(board: BoardGeometry) -> Iterator[Finding]:
    by_side = {side: [fp.reference for fp in board.footprints if fp.smd and fp.side is side] for side in Side}
    if by_side[Side.FRONT] and by_side[Side.BACK]:
        yield Finding(
            "smd-both-sides",
            "info",
            f"surface-mount parts on both sides: {len(by_side[Side.FRONT])} on top, "
            f"{len(by_side[Side.BACK])} on the bottom ({_names(by_side[Side.BACK])}); "
            "one side saves an assembly pass (rule 27)",
            items=tuple(by_side[Side.BACK]),
        )
    for fp in board.footprints:
        if fp.through_hole and fp.side is Side.BACK:
            yield Finding(
                "smd-both-sides",
                "info",
                f"{fp.reference} is a through-hole part on the bottom side; through-hole parts go on top (rule 27)",
                _at(fp.position),
                (fp.reference,),
            )


def _polarity(board: BoardGeometry) -> Iterator[Finding]:
    groups: defaultdict[tuple[str, str, Side], list[FootprintView]] = defaultdict(list)
    for fp in board.footprints:
        if (kind := _polarised_kind(fp)) is not None:
            groups[(kind, fp.fp_id, fp.side)].append(fp)
    for (kind, fp_id, _), parts in sorted(groups.items(), key=lambda item: (item[0][0], item[0][1], item[0][2].value)):
        angles = Counter(round(wrap360(fp.angle), 3) for fp in parts)
        if len(angles) == 1:
            continue
        most = max(sorted(angles), key=lambda angle: angles[angle])
        odd = [fp for fp in parts if round(wrap360(fp.angle), 3) != most]
        listed = "; ".join(
            f"{angle:g} deg: {_names(fp.reference for fp in parts if round(wrap360(fp.angle), 3) == angle)}"
            for angle in sorted(angles)
        )
        yield Finding(
            "polarity-orientation",
            "info",
            f"{kind}s on {fp_id or 'one footprint'} face different ways ({listed}); turn "
            f"{_names(fp.reference for fp in odd)} to {most:g} deg so their polarity marks point one way (rule 28)",
            _at(odd[0].position),
            tuple(fp.reference for fp in odd),
        )


def _copper_by_side(board: BoardGeometry) -> dict[Side, list[tuple[FootprintView, PadView]]]:
    found: dict[Side, list[tuple[FootprintView, PadView]]] = {side: [] for side in Side}
    for fp in board.footprints:
        for pad in fp.pads:
            for side in _pad_sides(pad):
                found[side].append((fp, pad))
    return found


def _reference_over_pad(board: BoardGeometry) -> Iterator[Finding]:
    copper = _copper_by_side(board)
    for fp in board.footprints:
        if (text := _shown_reference(fp)) is None:
            continue
        under = [
            f"{owner.reference}.{pad.number}"
            for owner, pad in copper[_text_side(text)]
            if text.outline.box.overlaps(pad.outline.box) and polygons_overlap(text.outline, pad.outline)
        ]
        if under:
            yield Finding(
                "reference-over-pad",
                "warning",
                f"{fp.reference}'s reference text at {_pos(text.position)} lies over the copper of pad "
                f"{_names(under)}; the fab clips silkscreen off pads, so move it beside the part (rule 30)",
                _at(text.position),
                (fp.reference, *under),
            )


@dataclass(frozen=True)
class LabelNearerOther:
    """A shown reference label whose middle stands nearer another part's courtyard than its own part's.

    Attributes:
        reference: the part the label names.
        other: the nearest part on the label's side.
        gap: how far the label's middle stands from ``other``'s courtyard box, mm; 0 inside it.
        own: how far it stands from its own part's, mm.
        position: where the label stands.
        part: which of the board's footprints the label's part is, counted from 0; a reference may stand for several.
        nearer_to: which of them ``other`` is.
    """

    reference: str
    other: str
    gap: float
    own: float
    position: Point
    part: int
    nearer_to: int


def labels_nearer_others(board: BoardGeometry) -> tuple[LabelNearerOther, ...]:
    """Every shown silkscreen reference that stands nearer another part than its own, in the board's order.

    What ``reference-nearer-other`` reports. Distances are to the courtyard's box, on the label's side; a part
    without a courtyard is left out on both ends.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> part = '''(footprint "R" (layer "F.Cu") (at {x} 5)
        ...   (property "Reference" "{ref}" (at {dx} 0) (layer "F.SilkS"))
        ...   (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")))'''
        >>> parts = part.format(ref="C1", x=5, dx=6) + part.format(ref="C2", x=11, dx=0)
        >>> (label,) = labels_nearer_others(read_board(f"(kicad_pcb {parts})"))
        >>> label.reference, label.other, label.gap, label.own
        ('C1', 'C2', 0.0, 4.0)
    """
    found: list[LabelNearerOther] = []
    for index, fp in enumerate(board.footprints):
        if (text := _shown_reference(fp)) is None or not fp.courtyards:
            continue
        centre, side = text.outline.box.centre, _text_side(text)
        own = _reach(centre, fp.courtyard_box)
        nearer = [
            (gap, other.reference, which)
            for which, other in enumerate(board.footprints)
            if other is not fp and other.side is side and other.courtyards
            if (gap := _reach(centre, other.courtyard_box)) < own
        ]
        if nearer:
            gap, name, which = min(nearer)
            found.append(LabelNearerOther(fp.reference, name, gap, own, text.position, index, which))
    return tuple(found)


def _reference_nearer_other(board: BoardGeometry) -> Iterator[Finding]:
    for label in labels_nearer_others(board):
        own, other = label.reference, label.other
        yield Finding(
            "reference-nearer-other",
            "info",
            f"{own}'s reference text at {_pos(label.position)} stands {label.gap:.2f} mm from {other} and "
            f"{label.own:.2f} mm from {own}, so it reads as {other}'s; move it beside its own part (rule 30)",
            _at(label.position),
            (own, other),
        )


def _reach(point: Point, box: Box) -> float:
    """How far ``point`` stands outside ``box``; 0 inside it."""
    return math.hypot(max(box.x0 - point.x, 0.0, point.x - box.x1), max(box.y0 - point.y, 0.0, point.y - box.y1))


def _reference_over_courtyard(board: BoardGeometry) -> Iterator[Finding]:
    for fp in board.footprints:
        if (text := _shown_reference(fp)) is None:
            continue
        if under := _parts_over(text, board):
            where = "its own body" if under == [fp.reference] else f"the body or courtyard of {_names(under)}"
            yield Finding(
                "reference-over-courtyard",
                "warning",
                f"{fp.reference}'s reference text at {_pos(text.position)} lies over {where}; after assembly a "
                "part hides it, so put it next to the part (rule 30)",
                _at(text.position),
                (fp.reference, *under),
            )


def _reference_outside(board: BoardGeometry) -> Iterator[Finding]:
    if board.outline is None:
        return
    for fp in board.footprints:
        if (text := _shown_reference(fp)) is None or on_board(text.outline, board):
            continue
        yield Finding(
            "reference-outside-board",
            "warning",
            f"{fp.reference}'s reference text at {_pos(text.position)} is not wholly on the board; "
            "the fab cannot print past the edge (rule 30)",
            _at(text.position),
            (fp.reference,),
        )


def _parts_over(text: TextView, board: BoardGeometry) -> list[str]:
    """The parts that hide some of ``text`` once they are fitted."""
    side = _text_side(text)
    return [
        fp.reference
        for fp in board.footprints
        if any(polygons_overlap(text.outline, outline) for outline in fp.covers(side))
    ]


def _text_under_part(board: BoardGeometry) -> Iterator[Finding]:
    for text in board.texts:
        if _ORDER_NUMBER.fullmatch(text.text) or not (under := _parts_over(text, board)):
            continue
        yield Finding(
            "text-under-part",
            "warning",
            f'the text "{" ".join(text.text.split())}" at {_pos(text.position)} lies under {_names(under)}; after '
            "assembly nobody can read it, so put it beside the part or on the other side (rule 30)",
            _at(text.position),
            tuple(under),
        )


def _airwire_crossings(board: BoardGeometry, roles: Roles | None) -> Iterator[Finding]:
    count = ratsnest(board, exclude=ground_nets(board, roles)).crossings
    if count:
        yield Finding(
            "airwire-crossings",
            "info",
            f"{count} pair{'s' if count != 1 else ''} of airwires of different nets cross (ground nets left out); "
            "each is a via or a detour once routed: turning parts half a turn can lower it (Placer.untangle)",
            None,
            (),
        )


def lint_board(
    board: BoardGeometry,
    *,
    overhang: Collection[str] = (),
    limits: BoardLintLimits | None = None,
    roles: Roles | None = None,
) -> list[Finding]:
    """Every placement finding of ``board``, rule by rule in the order of :data:`RULES`.

    Args:
        board: the board as :func:`~kicad_skill.domain.pcb.geometry.read_board` reads it.
        overhang: references of parts meant to stick out past the edge (a pot shaft, an edge connector):
            exempt from ``courtyard-outside-board`` and ``pad-edge-distance``, as are the roles' overhang.
        limits: the distances to measure against; the placement page's defaults when not given.
        roles: the parts' roles (:func:`~kicad_skill.domain.pcb.roles.derive_roles`); without them the
            role rules do not run and ``connector-edge`` judges connectors by their footprint.

    Raises:
        ValueError: ``overhang`` names a part the board does not have (a typo would exempt nothing).

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> board = read_board('''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
        ...   (footprint "R" (layer "F.Cu") (at 29 10) (property "Reference" "R1" (at 0 0) (layer "F.Fab"))
        ...     (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd"))))''')
        >>> [f.rule for f in lint_board(board)], lint_board(board, overhang={"R1"})
        (['courtyard-outside-board'], [])
    """
    if unknown := frozenset(overhang) - {fp.reference for fp in board.footprints}:
        raise ValueError(f"overhang names parts the board does not have: {_names(unknown)}")
    chosen = limits or BoardLintLimits()
    exempt: frozenset[str] = frozenset(overhang)
    if roles is not None:
        exempt |= roles.overhang
        edge = roles.edge_connectors
    else:
        edge = frozenset(fp.reference for fp in board.footprints if is_edge_connector(fp))
    return [
        *_courtyard_outside(board, exempt),
        *_courtyard_overlap(board),
        *_courtyard_drawing(board),
        *_pad_edge(board, exempt, chosen.pad_edge_distance),
        *_connector_edge(board, edge, chosen.connector_edge_distance),
        *_hole_keepout(board, chosen.hole_keepout),
        *_smd_both_sides(board),
        *_polarity(board),
        *_reference_over_pad(board),
        *_reference_over_courtyard(board),
        *_reference_nearer_other(board),
        *_reference_outside(board),
        *_text_under_part(board),
        *_airwire_crossings(board, roles),
        *(role_findings(board, roles, chosen) if roles is not None else ()),
    ]
