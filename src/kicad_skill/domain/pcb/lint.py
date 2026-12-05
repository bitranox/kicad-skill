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
* ``pad-edge-distance`` (warning, rule 22): a pad's copper nearer the board edge (outline or cut-out)
  than 1.5 mm. Connectors, mounting holes and overhanging parts are exempt: rule 21 puts connectors
  on the edge, rule 23 governs holes, and an overhanging part sits at the edge on purpose.
* ``connector-edge`` (info, rule 21): a connector (reference ``J`` or ``P`` and a number) whose
  courtyard keeps more than 3 mm from every edge.
* ``hole-keepout`` (warning, rule 23): a courtyard nearer a mounting hole's centre than 4.5 mm, on
  either side (the screw head is on one, the nut or standoff on the other).
* ``smd-both-sides`` (info, rule 27): surface-mount parts on both sides, or a through-hole part on
  the bottom.
* ``polarity-orientation`` (info, rule 28): polarised parts of one kind (diodes and LEDs, polarised
  capacitors) on one footprint and side, not all at one angle.
* ``reference-over-pad`` (warning, rule 30): a shown silkscreen reference over a pad's copper on its
  side.
* ``reference-over-courtyard`` (info, rule 30): a shown silkscreen reference over a courtyard on its
  side, its own (under the part) or another part's.
* ``reference-outside-board`` (warning, rule 30): a shown silkscreen reference not wholly on the board.

A reference's box is an estimate from KiCad's stroke font (:mod:`kicad_skill.domain.pcb.texts`), so
the reference rules can be off by a stroke width near a pad or edge.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from typing import TYPE_CHECKING

from kicad_skill.domain.finding import Finding, Severity
from kicad_skill.domain.pcb.frame import wrap360
from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, PadView, Side, TextView
from kicad_skill.domain.pcb.polygon import (
    Point,
    Polygon,
    boundary_distance,
    point_polygon_distance,
    polygon_inside,
    polygons_overlap,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

__all__ = [
    "CONNECTOR_EDGE_DISTANCE",
    "HOLE_KEEPOUT",
    "PAD_EDGE_DISTANCE",
    "RULES",
    "BoardLintLimits",
    "Finding",
    "Severity",
    "lint_board",
]

RULES = (
    "courtyard-outside-board",
    "courtyard-overlap",
    "pad-edge-distance",
    "connector-edge",
    "hole-keepout",
    "smd-both-sides",
    "polarity-orientation",
    "reference-over-pad",
    "reference-over-courtyard",
    "reference-outside-board",
)
#: Closest a part's pad copper may come to the board edge, mm (rule 22).
PAD_EDGE_DISTANCE = 1.5
#: Farthest a connector's courtyard may keep from the nearest edge, mm (rule 21).
CONNECTOR_EDGE_DISTANCE = 3.0
#: Closest a courtyard may come to a mounting hole's centre, mm: an M3 washer's 7 mm plus room (rule 23).
HOLE_KEEPOUT = 4.5

_CONNECTOR = re.compile(r"[JP]\d+")
_HOLE_REFERENCE = re.compile(r"M?H\d+")
_DIODE = re.compile(r"(D|LED)\d+")
_CAPACITOR = re.compile(r"C\d+")
_POLARISED_CAP = re.compile(r"CP_|Elec|Tantal|Polari[sz]ed", re.IGNORECASE)
_SHOWN_IN_MESSAGE = 6  # names listed before "and N more"


@dataclass(frozen=True)
class BoardLintLimits:
    """The distances the board lint measures against, mm (defaults from the placement page)."""

    pad_edge_distance: float = PAD_EDGE_DISTANCE
    connector_edge_distance: float = CONNECTOR_EDGE_DISTANCE
    hole_keepout: float = HOLE_KEEPOUT


def _pos(point: Point) -> str:
    return f"({point.x:.2f}, {point.y:.2f})"


def _at(point: Point) -> tuple[float, float]:
    return (point.x, point.y)


def _names(names: Iterable[str]) -> str:
    listed = sorted(set(names), key=_natural)
    shown = ", ".join(listed[:_SHOWN_IN_MESSAGE])
    rest = len(listed) - _SHOWN_IN_MESSAGE
    return f"{shown} and {rest} more" if rest > 0 else shown


def _natural(name: str) -> tuple[str, int]:
    """R2 before R10: the name without its trailing number, then the number."""
    prefix = name.rstrip("0123456789")
    digits = name[len(prefix) :]
    return (prefix, int(digits) if digits else -1)


# --- what a part, pad and text are -----------------------------------------------------------


def _is_hole(fp: FootprintView) -> bool:
    return bool(_HOLE_REFERENCE.fullmatch(fp.reference)) or "MountingHole" in fp.fp_id


def _is_connector(fp: FootprintView) -> bool:
    return bool(_CONNECTOR.fullmatch(fp.reference))


def _pad_sides(pad: PadView) -> frozenset[Side]:
    """The outer copper sides the pad has copper on (inner layers left out)."""
    sides: set[Side] = set()
    for name in pad.layers:
        if name in {"*.Cu", "F&B.Cu"}:
            sides |= {Side.FRONT, Side.BACK}
        elif name == "F.Cu":
            sides.add(Side.FRONT)
        elif name == "B.Cu":
            sides.add(Side.BACK)
    return frozenset(sides)


def _shown_reference(fp: FootprintView) -> TextView | None:
    """The part's reference text when it shows on a silkscreen layer."""
    text = fp.reference_text
    if text is None or text.hidden or "Silk" not in text.layer:
        return None
    return text


def _text_side(text: TextView) -> Side:
    return Side.BACK if text.layer.startswith("B.") else Side.FRONT


def _polarised_kind(fp: FootprintView) -> str | None:
    if _DIODE.fullmatch(fp.reference):
        return "diode"
    if _CAPACITOR.fullmatch(fp.reference) and _POLARISED_CAP.search(fp.fp_id):
        return "polarised capacitor"
    return None


# --- the board's edge ------------------------------------------------------------------------


def _on_board(polygon: Polygon, board: BoardGeometry) -> bool:
    """Wholly inside the outline and sharing no area with a cut-out (never, without an outline)."""
    if board.outline is None or not polygon_inside(polygon, board.outline):
        return False
    return not any(polygons_overlap(polygon, cutout) for cutout in board.cutouts)


def _edge_gap(polygon: Polygon, board: BoardGeometry) -> float:
    """How far the polygon keeps from the nearest board edge, mm; 0 when it is not wholly on the board."""
    if board.outline is None or not _on_board(polygon, board):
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
        if fp.reference in overhang or all(_on_board(piece, board) for piece in fp.courtyards):
            continue
        yield Finding(
            "courtyard-outside-board",
            "error",
            f"{fp.reference}'s courtyard reaches past the board edge near {_pos(fp.courtyard_box.centre)}; "
            "move it onto the board, or name it as an overhanging part if it is meant to stick out (rule 25)",
            _at(fp.courtyard_box.centre),
            (fp.reference,),
        )


def _courtyards_overlap(first: FootprintView, second: FootprintView) -> bool:
    if first.side is not second.side or not first.courtyard_box.overlaps(second.courtyard_box):
        return False
    return any(polygons_overlap(a, b) for a in first.courtyards for b in second.courtyards)


def _courtyard_overlap(board: BoardGeometry) -> Iterator[Finding]:
    for first, second in combinations(board.footprints, 2):
        if not _courtyards_overlap(first, second):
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


def _nearest_pad(fp: FootprintView, board: BoardGeometry) -> tuple[float, PadView] | None:
    gaps = [(_edge_gap(pad.outline, board), pad) for pad in fp.pads if _pad_sides(pad)]
    return min(gaps, key=lambda item: item[0]) if gaps else None


def _pad_edge(board: BoardGeometry, overhang: frozenset[str], limit: float) -> Iterator[Finding]:
    if board.outline is None:
        return
    for fp in board.footprints:
        if _is_connector(fp) or _is_hole(fp) or fp.reference in overhang:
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


def _connector_edge(board: BoardGeometry, limit: float) -> Iterator[Finding]:
    if board.outline is None:
        return
    for fp in board.footprints:
        if not _is_connector(fp):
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


def _hole_centres(fp: FootprintView) -> list[Point]:
    drilled = [pad.centre for pad in fp.pads if pad.drill is not None]
    return drilled or [fp.position]


def _hole_keepout(board: BoardGeometry, limit: float) -> Iterator[Finding]:
    holes = [(hole, centre) for hole in board.footprints if _is_hole(hole) for centre in _hole_centres(hole)]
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


def _reference_over_courtyard(board: BoardGeometry) -> Iterator[Finding]:
    for fp in board.footprints:
        if (text := _shown_reference(fp)) is None:
            continue
        side = _text_side(text)
        under = [
            other.reference
            for other in board.footprints
            if other.side is side and any(polygons_overlap(text.outline, piece) for piece in other.courtyards)
        ]
        if under:
            where = "its own body" if under == [fp.reference] else f"the courtyard of {_names(under)}"
            yield Finding(
                "reference-over-courtyard",
                "info",
                f"{fp.reference}'s reference text at {_pos(text.position)} lies over {where}; after assembly a "
                "part hides it, so put it next to the part (rule 30)",
                _at(text.position),
                (fp.reference, *under),
            )


def _reference_outside(board: BoardGeometry) -> Iterator[Finding]:
    if board.outline is None:
        return
    for fp in board.footprints:
        if (text := _shown_reference(fp)) is None or _on_board(text.outline, board):
            continue
        yield Finding(
            "reference-outside-board",
            "warning",
            f"{fp.reference}'s reference text at {_pos(text.position)} is not wholly on the board; "
            "the fab cannot print past the edge (rule 30)",
            _at(text.position),
            (fp.reference,),
        )


def lint_board(
    board: BoardGeometry, *, overhang: Collection[str] = (), limits: BoardLintLimits | None = None
) -> list[Finding]:
    """Every placement finding of ``board``, rule by rule in the order of :data:`RULES`.

    Args:
        board: the board as :func:`~kicad_skill.domain.pcb.geometry.read_board` reads it.
        overhang: references of parts meant to stick out past the edge (a pot shaft, an edge connector):
            exempt from ``courtyard-outside-board`` and ``pad-edge-distance``.
        limits: the distances to measure against; the placement page's defaults when not given.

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
    exempt = frozenset(overhang)
    if unknown := exempt - {fp.reference for fp in board.footprints}:
        raise ValueError(f"overhang names parts the board does not have: {_names(unknown)}")
    chosen = limits or BoardLintLimits()
    return [
        *_courtyard_outside(board, exempt),
        *_courtyard_overlap(board),
        *_pad_edge(board, exempt, chosen.pad_edge_distance),
        *_connector_edge(board, chosen.connector_edge_distance),
        *_hole_keepout(board, chosen.hole_keepout),
        *_smd_both_sides(board),
        *_polarity(board),
        *_reference_over_pad(board),
        *_reference_over_courtyard(board),
        *_reference_outside(board),
    ]
