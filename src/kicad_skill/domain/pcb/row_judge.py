"""Whether a placement whose parts were put into rows is better than the one it came from, and which of several is best.

:func:`placement_figures` measures one placement, the start and every candidate alike; :func:`missed` names each gate a
candidate misses against the start; :func:`rank` orders those that miss none; :func:`worth_writing` says whether the
first of them is worth moving the parts for.

Everything is measured with the :class:`RowTerms` of the start. A capacitor is therefore held to the pin it served
there, not to the one it happens to lie nearest to after the move, and who stands is asked once.

Plug room and the names come first in the rank, before the calm: a board with a header nobody can reach, or with a name
at the wrong part, is not better for being calmer.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import Enum
from itertools import zip_longest
from math import hypot
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.pcb.alignment import alignment_figure
from kicad_skill.domain.pcb.empty_rectangle import largest_empty
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.part_kinds import last_pad, part_order
from kicad_skill.domain.pcb.placement_key import LABEL_RULES, REFUSING_RULES
from kicad_skill.domain.pcb.plug_room import plug_shortfalls
from kicad_skill.domain.pcb.polygon import polygon_distance
from kicad_skill.domain.pcb.ratsnest import ratsnest
from kicad_skill.domain.pcb.untangle import ground_nets

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.finding import Finding
    from kicad_skill.domain.pcb.alignment import AlignmentFigure
    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.copper_fit import CopperMisfit
    from kicad_skill.domain.pcb.empty_rectangle import EmptyRectangle
    from kicad_skill.domain.pcb.geometry import BoardGeometry, Side
    from kicad_skill.domain.pcb.plug_room import PlugShortfalls
    from kicad_skill.domain.pcb.roles import Roles

__all__ = [
    "WORTH_PERCENT",
    "CapacitorGap",
    "Gate",
    "Miss",
    "PlacementFigures",
    "Pose",
    "RowRank",
    "RowTerms",
    "SearchEnd",
    "Worth",
    "bulk_growth",
    "kept_findings",
    "lacks_plug_room",
    "missed",
    "placement_figures",
    "placement_findings",
    "rank",
    "worth_writing",
]

_BULK_NEAR = 10.0  # mm a bulk capacitor may be from its pin, however near it was
_GAP_ROUNDING = 0.005  # mm
_LONGER = 1.05  # the airwires' length against the start's
_NOISE = 1e-6  # what two sums of the same lengths may differ by
_AREA_ROUNDING = 0.01  # mm2 of cooling copper
#: mm a plug may lack more in all, for the last digit of the shifts. One is written to 0.0001 mm, so it is out by half
#: of that along x and along y, and two parts that moved come up to 0.00014 mm nearer to each other. This holds for
#: seven such neighbours of one plug. More than this shows as two figures in the refusal, which tells three decimals.
_PLUG_ROOM_WRITTEN = 0.001
_NO_PLUG_ROOM_MISSING = 0.1  # mm missing in all that counts as none, in the rank and in what a start lacks
#: By how many percent the figure has to be lower. Parts put into rows once more always come out a little otherwise; for
#: two points of thirty the whole board would be routed anew, and its tracks may well come out worse than they were.
WORTH_PERCENT = 10
_INTRUSION = "group-intrusion"


# --- what one placement measures -----------------------------------------------------------------


@dataclass(frozen=True)
class RowTerms:
    """What every placement of one board is measured with, taken from the start.

    Attributes:
        roles: the start's roles.
        standing: the parts that stay (:func:`~kicad_skill.domain.pcb.part_kinds.standing`).
        hot: the hot parts, as :func:`~kicad_skill.domain.pcb.laid_cooling.heat_parts` tells them on the start.
        plug_room: one room for every plug, mm, or ``None`` for the table's.
    """

    roles: Roles
    standing: Collection[str]
    hot: Collection[str]
    plug_room: float | None


@dataclass(frozen=True)
class CapacitorGap:
    """How far a decoupling capacitor's supply pad lies from the pin it serves, edge to edge, mm."""

    capacitor: str
    pin: str
    bulk: bool
    gap: float


@dataclass(frozen=True, order=True)
class Pose:
    """Where a part stands."""

    x: float
    y: float
    angle: float
    side: Side


@dataclass(frozen=True)
class PlacementFigures:
    """What :func:`placement_figures` measures.

    Attributes:
        alignment: how calm it looks.
        empty: the largest empty rectangle.
        crossings: the pairs of airwires that cross, grounds left out.
        links: the length of those airwires, mm, not rounded.
        gaps: every decoupling capacitor's, by its reference.
        plugs: the pairs of parts that lack plug room.
        names_left: the labels that find no place, as the caller found them.
        findings: the placement lint's, those about labels left out.
        cooling: the area of each hot part's cooling copper, mm2, by its reference.
        stands: where the parts that stay are; under one reference as many as have it.
    """

    alignment: AlignmentFigure
    empty: EmptyRectangle
    crossings: int
    links: float
    gaps: tuple[CapacitorGap, ...]
    plugs: PlugShortfalls
    names_left: tuple[str, ...]
    findings: tuple[Finding, ...]
    cooling: Mapping[str, float]
    stands: Mapping[str, tuple[Pose, ...]]


def placement_figures(
    board: BoardGeometry, terms: RowTerms, *, coolings: Iterable[Cooling], names_left: Sequence[str]
) -> PlacementFigures:
    """Measure one placement.

    Args:
        board: the placed board.
        terms: the start's, for the start and every candidate.
        coolings: the cooling copper each hot part gets where it stands on ``board``
            (:func:`~kicad_skill.domain.pcb.cooling.cooling_layout`).
        names_left: the labels that find no place on ``board``.

    Raises:
        ValueError: the board has no outline.
        KeyError: the roles name a part the board does not have.
    """
    roles = terms.roles
    nest = ratsnest(board, exclude=ground_nets(board, roles))
    return PlacementFigures(
        alignment=alignment_figure(board, roles, terms.hot),
        empty=largest_empty(board, plug_room=terms.plug_room),
        crossings=nest.crossings,
        links=nest.length,
        gaps=tuple(_gaps(board, roles)),
        plugs=plug_shortfalls(board, terms.standing, terms.plug_room),
        names_left=tuple(names_left),
        findings=placement_findings(board, roles),
        cooling={cooling.reference: cooling.area for cooling in coolings},
        stands=_stands(board, terms.standing),
    )


def placement_findings(board: BoardGeometry, roles: Roles) -> tuple[Finding, ...]:
    """What the lint finds on ``board``, but for the names: they are placed after the parts.

    Raises:
        ValueError: the board has no outline.
        KeyError: the roles name a part the board does not have.
    """
    found = lint_board(board, roles=roles, overhang=roles.overhang)
    return tuple(finding for finding in found if not finding.rule.startswith(LABEL_RULES))


def _gaps(board: BoardGeometry, roles: Roles) -> Iterator[CapacitorGap]:
    # of several parts of one reference the last in this order, as the engine is told; they stand, so it is one part
    parts = {footprint.reference: footprint for footprint in sorted(board.footprints, key=part_order)}
    for dec in sorted(roles.decoupling, key=lambda dec: dec.capacitor):
        pad = last_pad(parts[dec.capacitor], dec.supply_pad)
        pin = last_pad(parts[dec.serves.reference], dec.serves.pad)
        yield CapacitorGap(
            capacitor=dec.capacitor,
            pin=f"{dec.serves.reference}.{dec.serves.pad}",
            bulk=dec.bulk,
            gap=polygon_distance(pad.outline, pin.outline),
        )


def _stands(board: BoardGeometry, standing: Collection[str]) -> dict[str, tuple[Pose, ...]]:
    found: dict[str, list[Pose]] = {reference: [] for reference in sorted(standing)}
    for footprint in board.footprints:
        if footprint.reference in found:
            at = footprint.position
            found[footprint.reference].append(Pose(at.x, at.y, footprint.angle, footprint.side))
    return {
        reference: tuple(sorted(poses, key=lambda pose: (pose.x, pose.y, pose.angle, pose.side.value)))
        for reference, poses in found.items()
    }


def bulk_growth(before: PlacementFigures, after: PlacementFigures) -> dict[str, float]:
    """By how much each bulk capacitor lies further from its pin than ``before``, mm; less than 0 is nearer."""
    was = {gap.capacitor: gap.gap for gap in before.gaps}
    return {gap.capacitor: gap.gap - was[gap.capacitor] for gap in after.gaps if gap.bulk}


def kept_findings(before: Iterable[Finding], after: Iterable[Finding]) -> tuple[Finding, ...]:
    """The findings of ``after`` that ``before`` had as well, in the words of ``after``.

    No gate asks for them to go, so whoever takes the board of ``after`` for good has to be told of them.
    """
    had = Counter(_same(finding) for finding in before)
    kept: list[Finding] = []
    for finding in after:
        had[_same(finding)] -= 1
        if had[_same(finding)] >= 0:
            kept.append(finding)
    return tuple(kept)


# --- the gates -----------------------------------------------------------------------------------


class Gate(str, Enum):
    """What a placement must not lose against the start."""

    LEGAL = "search ended legal"
    MISFIT = "part fits"
    BESIDE_VIA = "clear of the vias that stay"
    STANDING = "standing part unmoved"
    REFUSED = "no part refused"
    FINDING = "no new lint finding"
    INTRUSION = "parts in other blocks"
    CAPACITOR = "capacitor at its pin"
    BULK = "bulk capacitor near its pin"
    LINKS = "airwire length"
    EMPTY = "empty rectangle"
    PLUG = "plug room"
    CALMER = "calmer"
    COOLING = "cooling area"


@dataclass(frozen=True)
class SearchEnd:
    """How a candidate came out of the search and onto the board; none of it can be read off its figures.

    Nothing here has a default: left out, a gate would pass unasked.

    Attributes:
        legal: the search broke none of the engine's rules.
        broken: by how much it did, in the engine's measure.
        misfits: the moved parts that do not fit where they were put
            (:class:`~kicad_skill.domain.pcb.moves.AppliedMoves`).
        beside_vias: what lies on a via that stays, or too near to one
            (:func:`~kicad_skill.domain.pcb.copper_fit.misfits_beside_vias`). The engine lets a part be as near as the
            start had it, so ``legal`` does not say this.
    """

    legal: bool
    broken: float
    misfits: tuple[str, ...]
    beside_vias: tuple[CopperMisfit, ...]


@dataclass(frozen=True)
class Miss:
    """A gate a candidate misses.

    Attributes:
        gate: which one.
        what: the part, the pair or the finding that misses it; empty where the whole board does.
        by: by how much it goes beyond what is allowed, in the gate's own unit; ``None`` where there is no measure.
        message: the miss as one clause, with its figures.
    """

    gate: Gate
    what: str
    by: float | None
    message: str


def missed(before: PlacementFigures, after: PlacementFigures, end: SearchEnd) -> tuple[Miss, ...]:
    """Every gate the candidate ``after`` misses against the start ``before``, in the order of :class:`Gate`.

    Args:
        before: the start's figures.
        after: the candidate's, measured with the same :class:`RowTerms`.
        end: how the candidate came out of the search.
    """
    return (
        *_missed_by_the_search(end),
        *_moved(before, after),
        *_new_findings(before, after),
        *_far_capacitors(before, after),
        *_long_links(before, after),
        *_more_empty(before, after),
        *_less_plug_room(before, after),
        *_not_calmer(before, after),
        *_less_cooling(before, after),
    )


def _missed_by_the_search(end: SearchEnd) -> Iterator[Miss]:
    if not end.legal:
        yield Miss(Gate.LEGAL, "", end.broken, f"the search ended with its rules broken by {end.broken:g}")
    for reference in end.misfits:
        yield Miss(Gate.MISFIT, reference, None, f"{reference} does not fit where it was put")
    for misfit in end.beside_vias:
        yield Miss(Gate.BESIDE_VIA, misfit.piece, None, misfit.message)


def _moved(before: PlacementFigures, after: PlacementFigures) -> Iterator[Miss]:
    for reference, poses in before.stands.items():
        for was, now in zip_longest(poses, after.stands.get(reference, ())):
            if was is None or now is None:
                yield Miss(Gate.STANDING, reference, None, f"{reference} stands and is not on both boards")
                continue
            by = hypot(now.x - was.x, now.y - was.y)
            if by > _NOISE or abs(now.angle - was.angle) > _NOISE or now.side is not was.side:
                turned = "" if now.angle == was.angle else f" and turned from {was.angle:g} to {now.angle:g} degrees"
                yield Miss(Gate.STANDING, reference, by, f"{reference} stands, but moved by {by:.3f} mm{turned}")


def _new_findings(before: PlacementFigures, after: PlacementFigures) -> Iterator[Miss]:
    refused: list[Miss] = []
    others: list[Miss] = []
    had = Counter(_same(finding) for finding in before.findings)
    for finding in after.findings:
        if finding.rule == _INTRUSION:
            continue
        had[_same(finding)] -= 1
        if had[_same(finding)] < 0:
            gate = Gate.REFUSED if finding.rule in REFUSING_RULES else Gate.FINDING
            what = f"{finding.rule} {' '.join(finding.items)}".rstrip()
            (refused if gate is Gate.REFUSED else others).append(Miss(gate, what, None, finding.message))
    yield from (*refused, *others)
    was, now = (_intrusions(figures) for figures in (before, after))
    if len(now) > len(was):
        what = ", ".join((Counter(now) - Counter(was)).elements())
        text = f"{len(now)} parts lie in another block, {len(was)} before; new: {what}"
        yield Miss(Gate.INTRUSION, what, float(len(now) - len(was)), text)


def _same(finding: Finding) -> tuple[str, str, tuple[str, ...]]:
    """What makes two findings one: a message holds figures, which change with every move."""
    return finding.rule, finding.severity, finding.items


def _intrusions(figures: PlacementFigures) -> list[str]:
    return [" ".join(finding.items) for finding in figures.findings if finding.rule == _INTRUSION]


def _far_capacitors(before: PlacementFigures, after: PlacementFigures) -> Iterator[Miss]:
    was = {gap.capacitor: gap.gap for gap in before.gaps}
    for bulk, gate in ((False, Gate.CAPACITOR), (True, Gate.BULK)):
        for gap in (gap for gap in after.gaps if gap.bulk is bulk):
            most = max(_BULK_NEAR, was[gap.capacitor]) if bulk else was[gap.capacitor]
            if gap.gap > most + _GAP_ROUNDING:
                text = f"{gap.capacitor} lies {gap.gap:.3f} mm from {gap.pin}, at most {most:.3f} mm is allowed"
                yield Miss(gate, gap.capacitor, gap.gap - most, text)


def _long_links(before: PlacementFigures, after: PlacementFigures) -> Iterator[Miss]:
    most = _LONGER * before.links
    if after.links > most + _NOISE:
        text = f"the airwires are {after.links:.1f} mm long, {before.links:.1f} before; at most {most:.1f} is allowed"
        yield Miss(Gate.LINKS, "", after.links - most, text)


def _more_empty(before: PlacementFigures, after: PlacementFigures) -> Iterator[Miss]:
    by = after.empty.area - before.empty.area
    if by > _NOISE:
        box = after.empty.box
        where = f"from ({box.x0:.2f}, {box.y0:.2f}) to ({box.x1:.2f}, {box.y1:.2f})"
        text = f"the empty rectangle {where} has {after.empty.area:.1f} mm2, the largest before {before.empty.area:.1f}"
        yield Miss(Gate.EMPTY, where, by, text)


def _less_plug_room(before: PlacementFigures, after: PlacementFigures) -> Iterator[Miss]:
    """Each plug that lacks more than it did by more than rounding, whatever another one gained; beside which part it
    lacks it is free."""
    was = {lack.plug: lack.missing for lack in before.plugs.lacks}
    for lack in after.plugs.lacks:
        had = was.get(lack.plug, 0.0)
        if lack.missing > had + _PLUG_ROOM_WRITTEN:
            text = f"{lack.plug} ({lack.family}) lacks {lack.missing:.3f} mm of plug room, {had:.3f} before"
            yield Miss(Gate.PLUG, lack.plug, lack.missing - had, text)


def _not_calmer(before: PlacementFigures, after: PlacementFigures) -> Iterator[Miss]:
    was, now = before.alignment.total, after.alignment.total
    if now < was or (now == was and after.plugs.missing < before.plugs.missing - _NOISE):
        return
    text = (
        f"the figure is {now}, {was} before: {after.alignment.lines} lines, {after.alignment.more_lines} more than one "
        f"for a kind, {len(after.alignment.turned)} turned parts, {len(after.alignment.uneven)} uneven places"
    )
    yield Miss(Gate.CALMER, "", float(now - was), text)


def _less_cooling(before: PlacementFigures, after: PlacementFigures) -> Iterator[Miss]:
    for reference, was in sorted(before.cooling.items()):
        now = after.cooling.get(reference, 0.0)
        if now < was - _AREA_ROUNDING:
            text = f"the cooling copper of {reference} has {now:.1f} mm2, {was:.1f} before"
            yield Miss(Gate.COOLING, reference, was - now, text)


# --- whether it is worth it ----------------------------------------------------------------------


class Worth(str, Enum):
    """What makes a placement worth moving the parts of a board for."""

    CALMER = f"the figure is at least {WORTH_PERCENT} % lower"
    PLUG_ROOM = "plugs get the room the board lacked"


def worth_writing(before: PlacementFigures, after: PlacementFigures) -> Worth | None:
    """Why ``after``, a placement that misses no gate, is worth writing over ``before``; ``None`` when it is not.

    A figure :data:`WORTH_PERCENT` lower is. So is one that is no higher where plug room was missing and no longer is.
    """
    was, now = before.alignment.total, after.alignment.total
    if now < was and 100 * (was - now) >= WORTH_PERCENT * was:
        return Worth.CALMER
    return Worth.PLUG_ROOM if now <= was and lacks_plug_room(before) and not lacks_plug_room(after) else None


def lacks_plug_room(figures: PlacementFigures) -> bool:
    """Whether 0.1 mm or more is missing in all at the pairs a move can mend."""
    return figures.plugs.missing >= _NO_PLUG_ROOM_MISSING


# --- the rank ------------------------------------------------------------------------------------


class RowRank(NamedTuple):
    """The order of the candidates, the first field first; lower is better.

    Attributes:
        plug_room: the plug room missing in all, mm, to 0.01; less than 0.1 mm counts as none.
        names: the labels that find no place.
        figure: how calm it looks.
        empty: the area of the largest empty rectangle, mm2.
        seed: the search's seed, so that no two are equal.
    """

    plug_room: float
    names: int
    figure: int
    empty: float
    seed: int


def rank(figures: PlacementFigures, seed: int) -> RowRank:
    """The place of a candidate among the others of its board."""
    missing = figures.plugs.missing
    return RowRank(
        plug_room=round(missing, 2) if lacks_plug_room(figures) else 0.0,
        names=len(figures.names_left),
        figure=figures.alignment.total,
        empty=figures.empty.area,
        seed=seed,
    )
