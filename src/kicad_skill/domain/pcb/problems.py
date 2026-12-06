"""Every open problem of a routed board as one list, for whoever proposes the next move (an LLM or a person).

Four sources feed it: KiCad's DRC (rule violations and unconnected items), the placement lint, the ground pads a
filled pour leaves cut off, and the parts outside their ground's pour. Each problem says what is wrong, where, and
which parts and pads it names, so the reader can look at that area and the arms test can count problems.

A problem appears once. An unconnected item that touches a cut-off ground pad is that pad's problem: DRC reports
the same gap from the other side, and counting it twice would reward a repair for closing one gap with two numbers.

DRC items are named by position, never by KiCad's description: that text is localised (a German or French
kicad-cli writes it in that language), so matching it would name nothing on another machine. A position names the
pad whose centre it is, else every part whose courtyard holds it. A problem stands at the first item that names a
part: KiCad lists the board outline among a silk-to-edge violation's items, at the outline's start corner, which is
not where anything is wrong. A violation KiCad reports twice is one problem.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from kicad_skill.domain.check.report import Severity as DrcSeverity
from kicad_skill.domain.pcb.polygon import Point

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from kicad_skill.domain.check.report import DrcReport, Violation
    from kicad_skill.domain.finding import Finding, Severity
    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["GroundGaps", "Problem", "ProblemSource", "board_problems"]

ProblemSource = Literal["drc", "lint", "ground"]

#: How near a DRC item's position must be to a pad's centre to name that pad, mm: KiCad writes both rounded to
#: its internal nanometre grid, so the two agree far closer than any two pads stand apart.
_SAME_POINT = 1e-3

_RANK: dict[Severity, int] = {"error": 0, "warning": 1, "info": 2}
_RATED: dict[DrcSeverity, Severity] = {
    DrcSeverity.ERROR: "error",
    DrcSeverity.WARNING: "warning",
    DrcSeverity.INFO: "info",
}


@dataclass(frozen=True)
class GroundGaps:
    """What the ground pours leave open: pads (reference, number) the fill does not join, parts off their pour."""

    cut_off: tuple[tuple[str, str], ...]
    outside_pour: tuple[str, ...]


@dataclass(frozen=True)
class Problem:
    """One open problem.

    Attributes:
        source: ``drc``, ``lint`` or ``ground`` (the pour analysis).
        kind: the DRC type (``clearance``, ``unconnected``), the lint rule, or ``cut-off-ground-pad`` /
            ``outside-pour``.
        severity: ``error``, ``warning`` or ``info``.
        message: what is wrong, for a person.
        at: where, mm on the board; ``None`` when the source gave no place.
        items: the parts and pads it names (``U1``, ``U1.4``), the part first; empty when it names none.
    """

    source: ProblemSource
    kind: str
    severity: Severity
    message: str
    at: tuple[float, float] | None
    items: tuple[str, ...]


def board_problems(
    board: BoardGeometry, report: DrcReport, *, findings: Sequence[Finding], ground: GroundGaps
) -> tuple[Problem, ...]:
    """Every problem of ``board``, errors first, then warnings, then info; within each, in source order.

    Args:
        board: the board the report and the gaps were taken from.
        report: KiCad's DRC of the filled board.
        findings: the placement lint's findings.
        ground: the cut-off ground pads and the parts outside their pour.

    Example:
        >>> from kicad_skill.domain.check.report import DrcReport
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> board = read_board('''(kicad_pcb (footprint "R" (layer "F.Cu") (at 5 5)
        ...   (property "Reference" "R1" (at 0 0) (layer "F.Fab"))
        ...   (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu") (net "GND"))))''')
        >>> [(p.kind, p.at, p.items) for p in board_problems(
        ...     board, DrcReport(), findings=(), ground=GroundGaps(cut_off=(("R1", "2"),), outside_pour=()))]
        [('cut-off-ground-pad', (6.0, 5.0), ('R1', 'R1.2'))]
    """
    namer = _Namer(board)
    cut = {f"{reference}.{number}" for reference, number in ground.cut_off}
    found = [
        *_ground_problems(board, ground, namer.pads),
        *_drc_problems(report, namer, cut),
        *(Problem("lint", f.rule, f.severity, f.message, f.at, f.items) for f in findings),
    ]
    return tuple(sorted(dict.fromkeys(found), key=lambda problem: _RANK[problem.severity]))


class _Namer:
    """Names a board position: the pad whose centre it is, else the parts whose courtyard holds it."""

    def __init__(self, board: BoardGeometry) -> None:
        self.pads = {
            f"{fp.reference}.{pad.number}": (pad.centre.x, pad.centre.y)
            for fp in board.footprints
            for pad in fp.pads
            if pad.number
        }
        self._courtyards = [(fp.reference, fp.courtyards) for fp in board.footprints]

    def names(self, place: tuple[float, float]) -> tuple[str, ...]:
        """``(REF, REF.N)`` for a pad centre, else ``(REF, ...)`` for the courtyards holding ``place``."""
        at_pad = [name for name, centre in self.pads.items() if _same(centre, place)]
        if at_pad:
            return tuple(dict.fromkeys(part for name in at_pad for part in (name.rsplit(".", 1)[0], name)))
        point = Point(*place)
        return tuple(ref for ref, courtyards in self._courtyards if any(c.contains(point) for c in courtyards))


def _ground_problems(
    board: BoardGeometry, ground: GroundGaps, pads: dict[str, tuple[float, float]]
) -> Iterator[Problem]:
    for reference, number in ground.cut_off:
        name = f"{reference}.{number}"
        message = f"ground pad {name} is cut off from its pour: the fill does not reach it"
        yield Problem("ground", "cut-off-ground-pad", "error", message, pads.get(name), (reference, name))
    places = {fp.reference: (fp.position.x, fp.position.y) for fp in board.footprints}
    for reference in ground.outside_pour:
        message = f"{reference} stands outside its ground's pour; its ground pads are reached by tracks"
        yield Problem("ground", "outside-pour", "warning", message, places.get(reference), (reference,))


def _drc_problems(report: DrcReport, namer: _Namer, cut: set[str]) -> Iterator[Problem]:
    for violation in report.violations:
        if (rated := _RATED.get(violation.severity)) is not None:
            yield _drc_problem(violation, violation.type, rated, namer)
    for violation in report.unconnected_items:
        problem = _drc_problem(violation, "unconnected", "error", namer)
        if not cut.intersection(problem.items):
            yield problem


def _drc_problem(violation: Violation, kind: str, severity: Severity, namer: _Namer) -> Problem:
    places = [(item.pos.x, item.pos.y) for item in violation.items if item.pos is not None]
    named = [(place, namer.names(place)) for place in places]
    items = tuple(dict.fromkeys(name for _, names in named for name in names))
    at = next((place for place, names in named if names), places[0] if places else None)
    texts = "; ".join(item.description for item in violation.items if item.description)
    message = f"{violation.description}: {texts}" if texts else violation.description
    return Problem("drc", kind, severity, message, at, items)


def _same(first: tuple[float, float], second: tuple[float, float]) -> bool:
    return abs(first[0] - second[0]) <= _SAME_POINT and abs(first[1] - second[1]) <= _SAME_POINT
