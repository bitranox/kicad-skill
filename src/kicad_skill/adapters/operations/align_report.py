"""What ``board align-parts`` tells of a run: every seed, every placement finished, and the one it wrote or came to.

:mod:`~kicad_skill.adapters.operations.align_parts` builds :class:`AlignPartsData` up along the run, so each way it can
end tells everything known by then: a board on which nothing can move has its standing parts and no seeds, one on which
no placement could be finished has the moves of the best.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.operations.align_finish import FinishReport, SilkOverlap, TrackLook
from kicad_skill.adapters.operations.board_moves import move_entry
from kicad_skill.adapters.operations.results import WriteData
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput
from kicad_skill.domain.finding import Finding, Severity
from kicad_skill.domain.pcb.edge_gaps import EdgeGap
from kicad_skill.domain.pcb.part_kinds import StandReason
from kicad_skill.domain.pcb.row_judge import (
    WORTH_PERCENT,
    Gate,
    Worth,
    bulk_growth,
    kept_findings,
    lacks_plug_room,
    worth_writing,
)
from kicad_skill.domain.pcb.row_problem import PartRole

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kicad_skill.adapters.operations.align_checks import AlignBoard
    from kicad_skill.adapters.operations.align_search import Candidate, SearchResult, SeedResult
    from kicad_skill.adapters.operations.routing_inputs import AlignPartsInput
    from kicad_skill.domain.pcb.plug_room import PlugShortfall
    from kicad_skill.domain.pcb.row_judge import PlacementFigures
    from kicad_skill.domain.pcb.unrouted import TakenNet

__all__ = [
    "AlignPartsData",
    "AloneData",
    "AloneReason",
    "FiguresData",
    "FindingData",
    "FinishedData",
    "MissData",
    "PlugData",
    "SeedData",
    "StandingData",
    "TakenData",
    "chosen_data",
    "found_data",
    "start_data",
    "taken_data",
    "why_no_candidate",
    "why_none_finished",
    "why_not_worth_it",
]

_PLACES = 3
_NAMED = 3  # so many seeds a reason names, the calmest first; `data.seeds` has every one


class AloneReason(str, Enum):
    """Why a part that may move is in no row."""

    AT_ITS_PIN = "a small capacitor stands at the pin it serves"
    NO_ROW = "no row took it"


class StandingData(BaseModel, frozen=True):
    """A part that stays where it is, and why."""

    reference: str
    reason: StandReason


class AloneData(BaseModel, frozen=True):
    """A part in no row, and why."""

    reference: str
    reason: AloneReason


class PlugData(BaseModel, frozen=True):
    """Two parts nearer to each other than a plug of one of them needs.

    Attributes:
        first: one of the two parts.
        second: the other one.
        missing: how much of the room is missing, mm.
        wanted: the room asked for between the two, mm.
        plug: the part whose plug asks for it.
        family: the type of connector that part was taken for. It decides ``wanted`` unless one room was asked for all.
    """

    first: str
    second: str
    missing: float
    wanted: float
    plug: str
    family: str


class FindingData(BaseModel, frozen=True):
    """A finding of the placement lint."""

    rule: str
    severity: Severity
    message: str


class TakenData(BaseModel, frozen=True):
    """The old routing of one net that is gone: how many tracks (arcs among them), vias and teardrops."""

    net: str
    tracks: int
    vias: int
    teardrops: int


class FiguresData(BaseModel, frozen=True):
    """How calm a placement looks and what it keeps.

    Attributes:
        figure: the lines that hold every part, the lines of a kind beyond one, the turned parts and the uneven places,
            added up: lower is calmer.
        lines: how many straight lines hold every part.
        more_lines: how many lines the kinds take beyond one each.
        turned: the parts turned otherwise than most of their kind.
        uneven: three neighbours of one kind whose two gaps differ.
        crossings: the pairs of airwires that cross, grounds left out.
        airwires: the length of those, mm.
        empty: the area of the largest empty rectangle, mm2; the room a plug needs is not empty.
        plug_room_missing: how much plug room is missing at the pairs a move could mend, mm.
        names_left: the reference labels that find no place.
    """

    figure: int
    lines: int
    more_lines: int
    turned: list[str]
    uneven: list[tuple[str, str, str]]
    crossings: int
    airwires: float
    empty: float
    plug_room_missing: float
    names_left: list[str]


class MissData(BaseModel, frozen=True):
    """A condition a placement does not meet: which, what misses it, by how much, and the clause that says it."""

    gate: Gate
    what: str
    by: float | None
    message: str


class SeedData(BaseModel, frozen=True):
    """What one seed came to.

    Attributes:
        seed: the seed.
        seconds: how long it searched.
        passed: its placement meets every condition.
        figures: its placement's figures; ``None`` when it gave none.
        missed: the conditions it does not meet.
        same_as: the seed that found the same placement and stands for it; ``None`` when none did.
        failure: why it gave no placement; ``""`` when it gave one.
    """

    seed: int
    seconds: float
    passed: bool
    figures: FiguresData | None
    missed: list[MissData]
    same_as: int | None
    failure: str


class FinishedData(BaseModel, frozen=True):
    """A placement that was routed and checked: its seed, its figure and how that went, step by step."""

    seed: int
    figure: int
    report: FinishReport


class AlignPartsData(BaseModel, frozen=True):
    """What putting a board's parts in line came to.

    Attributes:
        board: the board.
        place_only: nothing was routed because the caller asked for the placement alone.
        standing: the parts that stay, each with its reason.
        before: the figures of the board as it was; ``None`` when nothing was searched.
        after: those of the placement written, or of the best one when none was; ``None`` when no placement passed.
        seed: the seed that found it.
        worth: what makes it worth moving the parts for; ``None`` when nothing does, and nothing was routed then.
        moves: what moved, each as ``board apply-moves`` reads it.
        rows: the parts of each row, in their order along it.
        standing_alone: the parts in no row that may move.
        plug_room_asked: the one room asked for every plug, mm; ``None`` when each got the room of its type.
        plug_room: the pairs that lack room for a plug and could be moved apart.
        plug_room_standing: those that lack it and both stand.
        bulk_growth: by how much each bulk capacitor lies further from its pin than before, mm; under 0 is nearer.
        kept_findings: what the placement lint found on the board before and still finds.
        seeds: every seed.
        candidates: how many placements passed; two seeds that found the same one count once.
        finished: those that were routed and checked, in that order, each with its steps and why it ended.
        taken_off: the old routing the written board no longer has; what replaced it is in ``look_after``.
        look_before: how the tracks looked; ``None`` when none were on the board or nothing was routed.
        look_after: how the new ones look; ``None`` when no placement was finished.
        new_silk_overlaps: the silk overlaps the board had not, for each two items; ``None`` when nobody looked.
        edge_gap: the gap in the row of ground vias along the edge that grew the most, by more than one via that found
            no place makes; ``None`` when none did, when the board had no such row, or when nobody looked.
        texts_note: what to do about the texts ``board place-texts`` printed and about those of the board itself, which
            stay where they are and may be false now; empty when the board holds none or nothing was written.
        not_written: why nothing was written; ``""`` when the board was.
        write: the write, or the one the guard refused; ``None`` when none was tried.
        seconds: wall time.
    """

    board: str
    place_only: bool
    standing: list[StandingData]
    before: FiguresData | None = None
    after: FiguresData | None = None
    seed: int | None = None
    worth: Worth | None = None
    moves: list[PartMoveInput] = []
    rows: list[list[str]] = []
    standing_alone: list[AloneData] = []
    plug_room_asked: float | None = None
    plug_room: list[PlugData] = []
    plug_room_standing: list[PlugData] = []
    bulk_growth: dict[str, float] = {}
    kept_findings: list[FindingData] = []
    seeds: list[SeedData] = []
    candidates: int = 0
    finished: list[FinishedData] = []
    taken_off: list[TakenData] = []
    look_before: TrackLook | None = None
    look_after: TrackLook | None = None
    new_silk_overlaps: list[SilkOverlap] | None = None
    edge_gap: EdgeGap | None = None
    texts_note: str = ""
    not_written: str = ""
    write: WriteData | None = None
    seconds: float = 0.0


# --- building it


def start_data(board: str, ready: AlignBoard, request: AlignPartsInput) -> AlignPartsData:
    """What is known before anything ran."""
    stands = [StandingData(reference=reference, reason=reason) for reference, reason in ready.standing.items()]
    return AlignPartsData(
        board=board, place_only=request.place_only, standing=stands, plug_room_asked=request.plug_room
    )


def found_data(data: AlignPartsData, result: SearchResult) -> AlignPartsData:
    """``data`` with every seed told of."""
    update = {
        "before": _figures(result.start),
        "seeds": [_seed(one) for one in result.seeds],
        "candidates": len(result.candidates),
    }
    return data.model_copy(update=update)


def chosen_data(
    data: AlignPartsData, result: SearchResult, chosen: Candidate, ready: AlignBoard, *, findings: Iterable[Finding]
) -> AlignPartsData:
    """``data`` with the placement ``chosen``, the one written or the best of those that could not be finished.

    ``findings`` are those of the board as it is told of: finishing it mends some, such as a missing thermal via.
    """
    before, after = result.start, chosen.figures
    at_pins = {
        reference
        for part, reference in zip(ready.problem.parts, ready.problem.references, strict=True)
        if part.role is PartRole.ALONE
    }
    # The figure counts a part in one line only, so it calls a part alone whose row shares its other parts with a line.
    held = {*ready.standing, *(one for row in chosen.rows for one in row)}
    update = {
        "after": _figures(after),
        "seed": chosen.seed,
        "worth": worth_writing(before, after),
        "moves": [entry for entry in map(move_entry, chosen.moves) if isinstance(entry, PartMoveInput)],
        "rows": [list(row) for row in chosen.rows],
        "standing_alone": [
            AloneData(reference=one, reason=AloneReason.AT_ITS_PIN if one in at_pins else AloneReason.NO_ROW)
            for one in after.alignment.alone
            if one not in held
        ],
        "plug_room": _plugs(after.plugs.movable),
        "plug_room_standing": _plugs(after.plugs.standing),
        "bulk_growth": {one: round(by, _PLACES) for one, by in bulk_growth(before, after).items()},
        "kept_findings": [
            FindingData(rule=one.rule, severity=one.severity, message=one.message)
            for one in kept_findings(before.findings, findings)
        ],
    }
    return data.model_copy(update=update)


def taken_data(taken: Iterable[TakenNet]) -> list[TakenData]:
    """What was taken off the board, net by net."""
    return [TakenData(net=one.net, tracks=one.tracks, vias=one.vias, teardrops=one.teardrops) for one in taken]


def _figures(figures: PlacementFigures) -> FiguresData:
    calm = figures.alignment
    return FiguresData(
        figure=calm.total,
        lines=calm.lines,
        more_lines=calm.more_lines,
        turned=list(calm.turned),
        uneven=list(calm.uneven),
        crossings=figures.crossings,
        airwires=round(figures.links, 1),
        empty=round(figures.empty.area, 1),
        plug_room_missing=round(figures.plugs.missing, _PLACES),
        names_left=list(figures.names_left),
    )


def _seed(one: SeedResult) -> SeedData:
    return SeedData(
        seed=one.seed,
        seconds=round(one.seconds, 1),
        passed=one.passed,
        figures=None if one.figures is None else _figures(one.figures),
        missed=[MissData(gate=miss.gate, what=miss.what, by=miss.by, message=miss.message) for miss in one.missed],
        same_as=one.same_as,
        failure=one.failure,
    )


def _plugs(pairs: Iterable[PlugShortfall]) -> list[PlugData]:
    return [
        PlugData(
            first=one.first,
            second=one.second,
            missing=round(one.missing, _PLACES),
            wanted=round(one.wanted, _PLACES),
            plug=one.plug,
            family=one.family,
        )
        for one in pairs
    ]


# --- why nothing was written


@dataclass(frozen=True)
class _Judged:
    """A seed that gave a placement."""

    seed: int
    figure: int
    calmer: bool
    missed: tuple[str, ...]

    @property
    def told(self) -> str:
        return f"seed {self.seed}, figure {self.figure}: {', '.join(self.missed)}"


def _rows_not_made(rows: Sequence[Sequence[str]]) -> str:
    """What stands before "already as calm" where the user asked for ``rows``: that is why they were not made.

    Example:
        >>> _rows_not_made((("R1", "R2"), ("C1", "C2")))
        'the rows asked for (R1,R2; C1,C2) were not made, the gain is too small: '
    """
    if not rows:
        return ""
    names = "; ".join(",".join(row) for row in rows)
    which = f"the row asked for ({names}) was" if len(rows) == 1 else f"the rows asked for ({names}) were"
    return f"{which} not made, the gain is too small: "


def why_no_candidate(result: SearchResult, *, routed: bool, rows: Sequence[Sequence[str]]) -> str:
    """Why no placement of ``result`` is taken: the board is as calm already, or each calmer one misses something."""
    judged = [
        _Judged(one.seed, one.figures.alignment.total, _calmer(one), _missed(one))
        for one in result.seeds
        if one.figures is not None
    ]
    calmer = [one for one in judged if one.calmer]
    best = sorted(calmer or judged, key=lambda one: (one.figure, len(one.missed), one.seed))
    figure = result.start.alignment.total
    if calmer:
        why = (
            f"{len(calmer)} of {len(judged)} placements are calmer than the board (figure {figure}), "
            f"but none keeps everything it has to"
        )
    else:
        why = (
            f"{_rows_not_made(rows)}the board is already as calm as the search can make it: its figure is {figure}, "
            f"and none of the {len(judged)} placements found has a lower one"
        )
    more = f"; and {len(best) - _NAMED} more in data.seeds" if len(best) > _NAMED else ""
    return f"{why}. {'; '.join(one.told for one in best[:_NAMED])}{more}{_unrouted(routed=routed)}"


def _unrouted(*, routed: bool) -> str:
    return "" if routed else ". Nothing was routed: route all routes the board as it stands"


def why_not_worth_it(result: SearchResult, *, routed: bool, rows: Sequence[Sequence[str]]) -> str:
    """Why the first candidate of ``result`` is not worth writing, and which later ones have a lower figure.

    Args:
        result: what the search found.
        routed: whether the board has its routing.
        rows: the rows the user asked for.
    """
    first, before = result.candidates[0], result.start
    was, now = before.alignment.total, first.figures.alignment.total
    lacks, still = before.plugs.missing, first.figures.plugs.missing
    room = (
        f", or when plugs get the room the board lacks: {lacks:.3g} mm is missing, and {still:.3g} mm still would be"
        if lacks_plug_room(before)
        else ""
    )
    lower = [
        f"seed {one.seed}, figure {one.figures.alignment.total}"
        for one in result.candidates[1:]
        if one.figures.alignment.total < now
    ]
    behind = f". Behind it for their plug room or names: {'; '.join(lower)}" if lower else ""
    return (
        f"{_rows_not_made(rows)}the board is already as calm: its figure is {was}, that of the best placement found "
        f"{now} (seed {first.seed}). One is written when its figure is at least {WORTH_PERCENT} % lower"
        f"{room}{behind}{_unrouted(routed=routed)}"
    )


def _calmer(one: SeedResult) -> bool:
    return all(miss.gate is not Gate.CALMER for miss in one.missed)


def _missed(one: SeedResult) -> tuple[str, ...]:
    """The gates a seed misses, each once, with the count of those it misses more often."""
    counted = Counter(miss.gate.value for miss in one.missed)
    return tuple(gate if count == 1 else f"{gate} ({count})" for gate, count in counted.items())


def why_none_finished(tried: Sequence[FinishedData], candidates: int) -> str:
    """Why no placement was written although some passed: where each one tried ended."""
    reasons = [
        f"seed {one.seed} ended at {one.report.failed.step.value}: {one.report.failed.reason}"
        for one in tried
        if one.report.failed is not None
    ]
    left = candidates - len(tried)
    rest = f"; {left} more passed and were not tried (--finish-at-most, MCP request.finish_at_most)" if left else ""
    return f"none of the {len(tried)} placements tried could be finished: {'; '.join(reasons)}{rest}"
