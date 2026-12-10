"""Changes to finished sheets: a list of symbol and label moves and symbol turns applied to a copy of a design.

A generator draws its design the same way every run; a change list (``sheet-changes.json``) records the
moves a person or a review made on top of it. :func:`apply_changes` applies the list to a deep copy of
the design (the symbol library, the netlist and the library symbols shared, never copied), so the
caller's design never changes and a second call applies the list once again, not twice.

Entries run in list order, each against the drawing the earlier ones left. Each entry ends in one of three
ways (:class:`ChangeStatus`):

* ``applied``: the move is drawn;
* ``stale``: the entry names a sheet, part, unit or label that is not where it says (the generator draws
  it elsewhere now, or the list names something that does not exist); nothing is drawn;
* ``refused``: the move would damage the drawing (:class:`Refusal`); the sheet is put back exactly as it
  was before the entry. The later entries still run, so one pass reports every refusal.

A symbol move takes the wire ends on the symbol's pins along; a wire left diagonal gets one corner, the
one keeping its original direction from its fixed end tried first, then the other, at most 16
combinations per entry (:func:`~kicad_skill.domain.schematic.drag.corner_choices`). The labels, power
symbols, power flags and no-connect flags on its pins move with it. A label (or hierarchical label, or
power symbol) on a wire's middle, a tee included, may only slide along that wire, its ends included, and no
wire changes; anywhere else (a wire end, a pin) it takes the point it sits on along, with the wire ends and
everything else there, the same way as a symbol's pins.

A move is refused when its symbol's body lands on another's or leaves the frame it sat in (one outside
every frame: the page's drawing area); otherwise each corner choice is drawn and checked in turn, the
first that adds no diagonal wire, no two wires on one stretch, no wire end on another wire's middle and no
``problems()`` line the drawing before the entry did not have is kept. When none passes, the move is
refused: with the failing check's reason when the move needs no corner, else as ``no-clean-corners``
naming the direction-keeping choice's reason.

A symbol turn (:class:`SymbolTurn`) never drags: its pins' wires are deleted up to their far points, the symbol
is turned about its origin, and each pin is routed back on the grid
(:mod:`~kicad_skill.domain.schematic.reroute`). A symbol with more than
:data:`~kicad_skill.domain.schematic.reroute.TURN_MAX_PINS` wired pins is refused before any search. The turn is
kept only when its body lands on no other body and stays in its frame, every pin found a route, the drawing
passes the move checks above, and against the drawing before the entry it adds no lint error and no wire
crossing, its wires are shorter than :data:`~kicad_skill.domain.schematic.reroute.TURN_LENGTH_FACTOR` times the
wires it deleted or else the lint gets strictly lower (:func:`lint_lower`: errors, then warnings, then crossings),
and it adds no stretch of wire running 1.27 mm beside another; otherwise it is refused with the first failing
check's reason, never dragged instead. All turns of one list take their route searches from one budget of
``search_steps`` steps (:data:`~kicad_skill.domain.schematic.reroute.LIST_SEARCH_STEPS` by default); a turn that
needs a step after the budget is used up is refused (``route-budget-spent``), so a list's routing time is bounded
whatever it holds.

Time: each corner choice tried costs the geometry checks of one sheet (quadratic in its wires) and,
when those pass, one ``problems()`` of the whole design; an entry that needs no corner tries one choice,
one that does at most 16. A turn costs at most
:data:`~kicad_skill.domain.schematic.reroute.TURN_MAX_ATTEMPTS` routings of its pins (one search per pin each)
and two lint counts of the whole design; the searches of all a list's turns together take at most
``search_steps`` steps. A stale entry costs a lookup. Memory: one copy of the design, plus the
entry's candidate drawing of one sheet while it is checked, plus one outcome per entry; the list's length
is capped by its file reader.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeAlias, TypeVar

from kicad_skill.domain.schematic.drag import (
    Box,
    body_overlap,
    corner_choices,
    diagonal_count,
    diagonal_wire,
    drag_wires,
    left_frame,
    wire_on_wire,
    wire_overlap,
)
from kicad_skill.domain.schematic.geometry import Point, inside, key, on_grid, to_sheet
from kicad_skill.domain.schematic.reroute import (
    LIST_SEARCH_STEPS,
    TURN_LENGTH_FACTOR,
    TURN_MAX_PINS,
    Field,
    RouteJob,
    SearchBudget,
    SearchSpent,
    Unrouted,
    merge_straight,
    parallel_run,
    rip_up,
    route_jobs,
    turned,
    wired_points,
)
from kicad_skill.domain.schematic.sheet import PAPER, Placed, Sheet, free_area
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from kicad_skill.domain.schematic.drag import Segment
    from kicad_skill.domain.schematic.hierarchy import SchematicBase
    from kicad_skill.domain.schematic.lint import PartView

__all__ = [
    "ChangeOutcome",
    "ChangeStatus",
    "ChangedDesign",
    "LabelMove",
    "LintKey",
    "Refusal",
    "SheetChange",
    "SymbolMove",
    "SymbolTurn",
    "TurnAngle",
    "apply_changes",
    "lint_key",
    "lint_lower",
]

S = TypeVar("S", bound=Sheet)


def _pos(p: Point) -> str:
    return f"({number(p[0])}, {number(p[1])})"


def _require_grid(what: str, *values: float) -> None:
    if not all(on_grid((v, 0.0)) for v in values):
        raise ValueError(f"{what}: every coordinate and shift must lie on the 1.27 mm grid, got {values}")


@dataclass(frozen=True)
class SymbolMove:
    """Move unit ``unit`` of part ``ref`` on sheet ``sheet`` by ``dx``, ``dy`` mm.

    Attributes:
        sheet: the sheet's file name (``mcu.kicad_sch``); the root's own file for the root sheet.
        ref: the part's reference.
        unit: the unit, 1 for a single-unit part.
        at: the symbol's origin where the generator puts it; an entry whose symbol sits elsewhere is stale.
        dx: the shift right, mm, on the grid.
        dy: the shift down, mm, on the grid.

    Raises:
        ValueError: ``unit`` is below 1, or ``at``, ``dx`` or ``dy`` is off the 1.27 mm grid.
    """

    sheet: str
    ref: str
    unit: int
    at: Point
    dx: float
    dy: float

    def __post_init__(self) -> None:
        if self.unit < 1:
            raise ValueError(f"{self.ref}: unit {self.unit} is below 1")
        _require_grid(f"move of {self.ref}", *self.at, self.dx, self.dy)


@dataclass(frozen=True)
class LabelMove:
    """Move the label, hierarchical label or power symbol ``net`` at ``at`` on sheet ``sheet`` by ``dx``, ``dy``.

    Attributes:
        sheet: the sheet's file name; the root's own file for the root sheet.
        net: the name it shows.
        at: its connection point where the generator puts it; an entry whose label sits elsewhere is stale.
        dx: the shift right, mm, on the grid.
        dy: the shift down, mm, on the grid.

    Raises:
        ValueError: ``at``, ``dx`` or ``dy`` is off the 1.27 mm grid.
    """

    sheet: str
    net: str
    at: Point
    dx: float
    dy: float

    def __post_init__(self) -> None:
        _require_grid(f"move of label {self.net}", *self.at, self.dx, self.dy)


#: A quarter turn, counterclockwise on the sheet.
TurnAngle: TypeAlias = Literal[90, 180, 270]
_ANGLES = (90, 180, 270)


@dataclass(frozen=True)
class SymbolTurn:
    """Turn unit ``unit`` of part ``ref`` on sheet ``sheet`` by ``angle`` degrees about its origin.

    The turn is counterclockwise on the sheet whether or not the symbol is mirrored; its wires are deleted and
    routed again.

    Attributes:
        sheet: the sheet's file name; the root's own file for the root sheet.
        ref: the part's reference.
        unit: the unit, 1 for a single-unit part.
        at: the symbol's origin where the generator puts it; an entry whose symbol sits elsewhere is stale.
        angle: 90, 180 or 270.

    Raises:
        ValueError: ``unit`` is below 1, ``at`` is off the 1.27 mm grid, or ``angle`` is not a quarter turn.
    """

    sheet: str
    ref: str
    unit: int
    at: Point
    angle: TurnAngle

    def __post_init__(self) -> None:
        if self.unit < 1:
            raise ValueError(f"{self.ref}: unit {self.unit} is below 1")
        if self.angle not in _ANGLES:
            raise ValueError(f"turn of {self.ref}: angle {self.angle} is not 90, 180 or 270")
        _require_grid(f"turn of {self.ref}", *self.at)


SheetChange: TypeAlias = SymbolMove | LabelMove | SymbolTurn


class ChangeStatus(str, Enum):
    """How one entry of a change list ended."""

    APPLIED = "applied"
    STALE = "stale"
    REFUSED = "refused"


class Refusal(str, Enum):
    """Why an entry was refused: the damage its move would do."""

    CONNECTIONS_CHANGED = "connections-changed"
    BODY_OVERLAP = "body-overlap"
    WIRE_OVERLAP = "wire-overlap"
    WIRE_ON_WIRE = "wire-on-wire"
    DIAGONAL = "diagonal"
    LEFT_FRAME = "left-frame"
    OFF_WIRE_LABEL = "off-wire-label"
    NO_CLEAN_CORNERS = "no-clean-corners"
    TURN_TOO_MANY_PINS = "turn-too-many-pins"
    NO_ROUTE = "no-route"
    TURN_NEW_LINT_ERROR = "turn-new-lint-error"
    TURN_NEW_CROSSING = "turn-new-crossing"
    TURN_TOO_LONG = "turn-too-long"
    TURN_PARALLEL_RUN = "turn-parallel-run"
    ROUTE_BUDGET_SPENT = "route-budget-spent"


@dataclass(frozen=True)
class ChangeOutcome:
    """What became of the entry at ``index`` (0-based) of the list.

    ``refusal`` is set only for a refused entry; ``detail`` says what was found, empty for an applied one.
    """

    index: int
    change: SheetChange
    status: ChangeStatus
    refusal: Refusal | None
    detail: str


@dataclass(frozen=True)
class LintKey:
    """The readability lint of a whole design, counted: errors, warnings, and wire crossings (info)."""

    errors: int
    warnings: int
    crossings: int


@dataclass(frozen=True)
class ChangedDesign(Generic[S]):
    """A copy of a design with a change list applied, what became of each entry, and the lint around it."""

    design: SchematicBase[S]
    outcomes: tuple[ChangeOutcome, ...]
    lint_before: LintKey
    lint_after: LintKey

    def _with(self, status: ChangeStatus) -> tuple[ChangeOutcome, ...]:
        return tuple(o for o in self.outcomes if o.status is status)

    @property
    def applied(self) -> tuple[ChangeOutcome, ...]:
        """The entries drawn, in list order."""
        return self._with(ChangeStatus.APPLIED)

    @property
    def stale(self) -> tuple[ChangeOutcome, ...]:
        """The entries whose sheet, part or label is not where they say, in list order."""
        return self._with(ChangeStatus.STALE)

    @property
    def refused(self) -> tuple[ChangeOutcome, ...]:
        """The entries whose move would damage the drawing, in list order."""
        return self._with(ChangeStatus.REFUSED)


def lint_key(design: SchematicBase[Any]) -> LintKey:
    """The design's lint findings counted: errors, warnings and ``crossings`` findings."""
    found = design.lint()
    return LintKey(
        errors=sum(f.severity == "error" for f in found),
        warnings=sum(f.severity == "warning" for f in found),
        crossings=sum(f.rule == "crossings" for f in found),
    )


def lint_lower(after: LintKey, before: LintKey) -> bool:
    """Whether ``after`` is strictly lower than ``before``: fewer errors, else as many and fewer warnings, else as
    many of both and fewer crossings (the order the user ranked them in)."""
    return (after.errors, after.warnings, after.crossings) < (before.errors, before.warnings, before.crossings)


def _counts(lint: LintKey) -> str:
    return f"({lint.errors}, {lint.warnings}, {lint.crossings})"


@dataclass(frozen=True)
class _Verdict:
    """An entry's end: stale or refused with its reason, or applied (``status`` alone)."""

    status: ChangeStatus
    refusal: Refusal | None = None
    detail: str = ""


_APPLIED = _Verdict(ChangeStatus.APPLIED)


def _stale(detail: str) -> _Verdict:
    return _Verdict(ChangeStatus.STALE, None, detail)


def _refused(refusal: Refusal, detail: str) -> _Verdict:
    return _Verdict(ChangeStatus.REFUSED, refusal, detail)


def _shared(design: SchematicBase[Any]) -> dict[int, Any]:
    """A deepcopy memo that keeps the library, the netlist, its parts and the loaded symbols shared."""
    shared: list[object] = [design.library, design.netlist, *design.netlist.parts.values()]
    for _, sheet in _sheets(design, ""):
        shared += [u.symbol for u in sheet.content.units]
    return {id(o): o for o in shared}


def _sheets(design: SchematicBase[S], root_file: str) -> list[tuple[str, S]]:
    return [(root_file, design.root), *((symbol.file, child) for symbol, child in design.children)]


def _by_file(design: SchematicBase[S], root_file: str) -> dict[str, S]:
    sheets = _sheets(design, root_file)
    if any(file == root_file for file, _ in sheets[1:]):
        raise ValueError(f"{root_file} is the file of a sheet; give the root another name")
    return dict(sheets)


def _unit_box(view: PartView) -> Box | None:
    points = [p.at for p in view.pins]
    if view.outline is not None:
        points += [(view.outline[0], view.outline[1]), (view.outline[2], view.outline[3])]
    if not points:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _bodies(views: Sequence[PartView]) -> dict[str, Box]:
    return {f"{v.ref} unit {v.unit}": v.outline for v in views if v.outline is not None}


def _box_of(views: Sequence[PartView], ref: str, unit: int) -> Box | None:
    return _unit_box(next(v for v in views if (v.ref, v.unit) == (ref, unit)))


def _frames(sheet: Sheet) -> list[tuple[Box, str]]:
    frames = [((a[0], a[1], b[0], b[1]), f"its frame {title!r}") for a, b, title in sheet.content.frames]
    return [*frames, (free_area(sheet.paper), "the drawing area")]


class _Pass(Generic[S]):
    """The state one apply_changes call carries from entry to entry."""

    def __init__(self, design: SchematicBase[S], root_file: str, budget: SearchBudget) -> None:
        self.design = design
        self.sheets = _by_file(design, root_file)
        self.known = set(design.problems())
        self.budget = budget  # one for the whole list: every turn's searches take from it

    def run(self, change: SheetChange) -> _Verdict:
        sheet = self.sheets.get(change.sheet)
        if sheet is None:
            return _stale(f"the design has no sheet file {change.sheet}")
        before = sheet.content
        if isinstance(change, SymbolMove):
            verdict = self._symbol(sheet, change)
        elif isinstance(change, SymbolTurn):
            verdict = self._turn(sheet, change)
        else:
            verdict = self._label(sheet, change)
        if verdict.status is not ChangeStatus.APPLIED:
            sheet.content = before
        return verdict

    def _symbol(self, sheet: Sheet, change: SymbolMove) -> _Verdict:
        index = _unit_index(sheet, change)
        if isinstance(index, _Verdict):
            return index
        units = sheet.content.units
        unit = units[index]
        moves = {at: _shift(at, change) for at in unit.placed.pins.values()}
        placed = Placed(unit.placed.ref, {n: moves[at] for n, at in unit.placed.pins.items()}, unit.placed.names)
        moved = replace(unit, at=_shift(unit.at, change), placed=placed)
        views = sheet.geometry().parts
        sheet.content = replace(sheet.content, units=[*units[:index], moved, *units[index + 1 :]])
        moved_views = sheet.geometry().parts
        found = body_overlap(_bodies(views), _bodies(moved_views))
        if found is not None:
            return _refused(Refusal.BODY_OVERLAP, found)
        box_before, box_after = _box_of(views, change.ref, change.unit), _box_of(moved_views, change.ref, change.unit)
        if box_before is not None and box_after is not None:
            found = left_frame(box_before, box_after, _frames(sheet))
            if found is not None:
                return _refused(Refusal.LEFT_FRAME, found)
        return self._drag(sheet, moves)

    def _turn(self, sheet: Sheet, change: SymbolTurn) -> _Verdict:
        index = _unit_index(sheet, change)
        if isinstance(index, _Verdict):
            return index
        unit = sheet.content.units[index]
        wired = wired_points(sheet.content.wires, unit.placed.pins.values())
        if len(wired) > TURN_MAX_PINS:
            detail = f"{change.ref} unit {change.unit} has {len(wired)} wired pins"
            return _refused(Refusal.TURN_TOO_MANY_PINS, f"{detail}; a turn takes at most {TURN_MAX_PINS}")
        return self._rerouted(sheet, wired, lambda: _turn_units(sheet, [index], None, change.angle))

    def _rerouted(self, sheet: Sheet, starts: Sequence[Point], turn: Callable[[], set[str]]) -> _Verdict:
        """Rip up the wires at ``starts``, ``turn`` the units (it names the ones it turned), route the pins back.

        ``turn`` moves the units, and everything on their pins, in ``sheet.content``; the leads' starts and far
        points are followed through the pin points it moved.
        """
        start = sheet.content
        lint_before = lint_key(self.design)
        views = sheet.geometry().parts
        ripped = rip_up(start.wires, starts=starts, stops=_items(sheet))
        pins_before = _pin_points(sheet)
        sheet.content = replace(start, wires=list(ripped.kept))
        names = turn()
        pins_after = _pin_points(sheet)
        moved = {at: pins_after[pin] for pin, at in pins_before.items()}
        found = self._landed(sheet, views, names)
        if found is not None:
            return found
        jobs = [RouteJob(moved.get(lead.start, lead.start), moved.get(lead.far, lead.far)) for lead in ripped.leads]
        width, height = PAPER[sheet.paper]
        taken = self.budget.used
        field = Field.of(sheet.geometry(), page=(0.0, 0.0, width, height))
        routed = route_jobs(field, jobs, wires=ripped.kept, budget=self.budget)
        if isinstance(routed, Unrouted):
            return _refused(Refusal.NO_ROUTE, routed.detail())
        if isinstance(routed, SearchSpent):
            budget = f"the turns of one list may take {self.budget.steps} route search steps"
            took = f"the entries before this one took {taken} and this turn needed more"
            return _refused(Refusal.ROUTE_BUDGET_SPENT, f"{budget}; {took}")
        held = [*pins_after.values(), *(t.at for t in sheet.content.tags), *(p for p, _ in sheet.content.flags)]
        wires = merge_straight([*ripped.kept, *routed.wires], routed.wires, held=held)
        sheet.content = replace(sheet.content, wires=wires)
        verdict = self._checked(sheet, start.wires)
        if verdict.status is not ChangeStatus.APPLIED:
            return verdict
        return _readable(lint_before, lint_key(self.design), (ripped.removed, routed.length), (start.wires, wires))

    def _landed(self, sheet: Sheet, views: Sequence[PartView], names: set[str]) -> _Verdict | None:
        """A refusal when a turned unit's body lands on another's or leaves its frame; None when none does."""
        landed = sheet.geometry().parts
        found = body_overlap(_bodies(views), _bodies(landed))
        if found is not None:
            return _refused(Refusal.BODY_OVERLAP, found)
        for view in views:
            if f"{view.ref} unit {view.unit}" not in names:
                continue
            box_before, box_after = _box_of(views, view.ref, view.unit), _box_of(landed, view.ref, view.unit)
            if box_before is not None and box_after is not None:
                found = left_frame(box_before, box_after, _frames(sheet))
                if found is not None:
                    return _refused(Refusal.LEFT_FRAME, found)
        return None

    def _label(self, sheet: Sheet, change: LabelMove) -> _Verdict:
        at = key(change.at)
        tag = next((t for t in sheet.content.tags if t.name == change.net and t.at == at), None)
        if tag is None:
            return _stale(f"no label {change.net} at {_pos(at)} on {change.sheet}")
        target = _shift(at, change)
        wires = sheet.content.wires
        middle = next(((a, b) for a, b in wires if inside(at, a, b)), None)
        if middle is None:
            return self._drag(sheet, {at: target})
        if not inside(target, *middle) and target not in (key(middle[0]), key(middle[1])):
            detail = f"{change.net} sits on the middle of the wire {_pos(middle[0])}-{_pos(middle[1])}"
            return _refused(Refusal.OFF_WIRE_LABEL, f"{detail} and may only slide along it")
        tags = [replace(t, at=target) if t is tag else t for t in sheet.content.tags]
        sheet.content = replace(sheet.content, tags=tags)
        return self._checked(sheet, wires)

    def _drag(self, sheet: Sheet, moves: Mapping[Point, Point]) -> _Verdict:
        """Draw the corner choices for ``moves`` in turn, each from the drawing before; keep the first clean one.

        The wire ends on a moved point move, and so do the labels, power symbols, power flags and no-connect
        flags there.
        """
        start = sheet.content

        def drawn(choice: int) -> _Verdict:
            sheet.content = replace(
                start,
                wires=drag_wires(start.wires, moves, choice=choice),
                tags=[replace(t, at=moves[t.at]) if t.at in moves else t for t in start.tags],
                no_connects=[moves.get(p, p) for p in start.no_connects],
                flags=[(moves.get(p, p), rotation) for p, rotation in start.flags],
            )
            return self._checked(sheet, start.wires)

        count = diagonal_count(start.wires, moves)
        tries = (drawn(choice) for choice in corner_choices(count))
        first = next(tries)
        if first.status is ChangeStatus.APPLIED or count == 0:
            return first
        for verdict in tries:
            if verdict.status is ChangeStatus.APPLIED:
                return verdict
        reason = first.refusal.value if first.refusal is not None else ""
        detail = f"none of {len(corner_choices(count))} corner choices is clean; the first: {reason}: {first.detail}"
        return _refused(Refusal.NO_CLEAN_CORNERS, detail)

    def _checked(self, sheet: Sheet, wires_before: Sequence[Segment]) -> _Verdict:
        """The sheet's drawing as it stands, checked against ``wires_before`` and the problems known so far."""
        wires = sheet.content.wires
        checks: list[tuple[Refusal, Callable[[], str | None]]] = [
            (Refusal.DIAGONAL, lambda: diagonal_wire(wires_before, wires)),
            (Refusal.WIRE_OVERLAP, lambda: wire_overlap(wires_before, wires)),
            (Refusal.WIRE_ON_WIRE, lambda: wire_on_wire(wires_before, wires)),
            (Refusal.CONNECTIONS_CHANGED, self._new_problem),
        ]
        for refusal, check in checks:
            found = check()
            if found is not None:
                return _refused(refusal, found)
        return _APPLIED

    def _new_problem(self) -> str | None:
        found = self.design.problems()
        new = [p for p in found if p not in self.known]
        if new:
            return new[0]
        self.known = set(found)
        return None


def _unit_index(sheet: Sheet, change: SymbolMove | SymbolTurn) -> int | _Verdict:
    """The index of the unit ``change`` names on ``sheet``, or a stale verdict when it is not there."""
    units = sheet.content.units
    index = next((i for i, u in enumerate(units) if (u.part.ref, u.unit) == (change.ref, change.unit)), None)
    if index is None:
        return _stale(f"{change.ref} unit {change.unit} is not on {change.sheet}")
    at = units[index].at
    if at != key(change.at):
        return _stale(f"{change.ref} unit {change.unit} sits at {_pos(at)}, not at {_pos(change.at)}")
    return index


def _items(sheet: Sheet) -> list[Point]:
    """Every point something other than a wire connects at: pins, labels, power symbols, flags, sheet pins."""
    content = sheet.content
    points = [at for u in content.units for at in u.placed.pins.values()]
    points += [t.at for t in content.tags] + [p for p, _ in content.flags] + list(content.no_connects)
    return points + [pin.at for s in content.sheets for pin in s.pins]


def _pin_points(sheet: Sheet) -> dict[tuple[str, int, str], Point]:
    """Each pin's point by (reference, unit, number)."""
    return {(u.part.ref, u.unit, n): at for u in sheet.content.units for n, at in u.placed.pins.items()}


def _turn_units(sheet: Sheet, indices: Sequence[int], about: Point | None, angle: int) -> set[str]:
    """Turn the units at ``indices`` counterclockwise by ``angle`` about ``about`` (None: each about its origin).

    A mirrored symbol's stored rotation goes the other way, so every unit turns the same way on the sheet. The
    labels, power symbols, flags and no-connect flags on their pins go along and turn with them, so a label's text
    still points away from its pin. Returns the units turned, named as the body checks name them (``R2 unit 1``).
    """
    content = sheet.content
    units = list(content.units)
    moves: dict[Point, Point] = {}
    for index in indices:
        unit = units[index]
        at = turned(unit.at, unit.at if about is None else about, angle)
        rotation = (unit.rotation + (-angle if unit.mirror else angle)) % 360
        pins = {p.number: to_sheet(at, rotation, p.at, mirror=unit.mirror) for p in unit.symbol.unit_pins(unit.unit)}
        moves.update({unit.placed.pins[n]: pins[n] for n in unit.placed.pins})
        placed = Placed(unit.placed.ref, {n: pins[n] for n in unit.placed.pins}, unit.placed.names)
        units[index] = replace(unit, at=at, rotation=rotation, placed=placed)
    sheet.content = replace(
        content,
        units=units,
        tags=[
            replace(t, at=moves[t.at], rotation=(t.rotation + angle) % 360) if t.at in moves else t
            for t in content.tags
        ],
        no_connects=[moves.get(p, p) for p in content.no_connects],
        flags=[(moves[p], (r + angle) % 360) if p in moves else (p, r) for p, r in content.flags],
    )
    return {f"{units[i].part.ref} unit {units[i].unit}" for i in indices}


def _readable(
    lint_before: LintKey, lint_after: LintKey, lengths: tuple[float, float], wires: tuple[Sequence[Segment], ...]
) -> _Verdict:
    """The turn's readability checks: no new lint error or crossing, short enough or cleaner, no new parallel run.

    A turn drawing :data:`TURN_LENGTH_FACTOR` times the wire it deleted, or more, is kept only when the lint gets
    strictly lower (:func:`lint_lower`), as the user chose: "A turn whose drawn wires stay under 1.5x the deleted
    ones is kept as built; a longer one is kept only when the sheet's lint count (errors, then warnings, then
    crossings) gets strictly lower." ``lint_before`` and ``lint_after`` count the whole design, the drawing before
    the entry and after it; their difference is the turned sheet's, since every other sheet is as it was and the
    design-wide rules (``net-name-case``, ``hierarchical-label-once``) look at names only, which a turn changes
    none of.
    """
    # The lengths are float sums of grid steps: at 0.01 mm a turn of exactly the factor reads as exactly that.
    removed, drawn = (round(length, 2) for length in lengths)
    limit = round(TURN_LENGTH_FACTOR * removed, 2)
    if lint_after.errors > lint_before.errors:
        return _refused(Refusal.TURN_NEW_LINT_ERROR, f"lint errors {lint_before.errors} -> {lint_after.errors}")
    if lint_after.crossings > lint_before.crossings:
        return _refused(Refusal.TURN_NEW_CROSSING, f"wire crossings {lint_before.crossings} -> {lint_after.crossings}")
    if drawn > 0 and drawn >= limit and not lint_lower(lint_after, lint_before):
        # removed > 0 here: every lead ripped up is a run of positive length, and nothing is drawn without a lead
        detail = f"it draws {number(drawn)} mm of wire for {number(removed)} mm deleted"
        ratio = f"{number(round(drawn / removed, 2))} times as long"
        rule = f"past {number(TURN_LENGTH_FACTOR)} times a turn must lower the lint (errors, warnings, crossings)"
        went = f"which went from {_counts(lint_before)} to {_counts(lint_after)}"
        return _refused(Refusal.TURN_TOO_LONG, f"{detail}, {ratio}; {rule}, {went}")
    found = parallel_run(*wires)
    return _APPLIED if found is None else _refused(Refusal.TURN_PARALLEL_RUN, found)


def _shift(p: Point, change: SymbolMove | LabelMove) -> Point:
    return key((p[0] + change.dx, p[1] + change.dy))


def apply_changes(
    design: SchematicBase[S],
    changes: Sequence[SheetChange],
    *,
    root_file: str,
    search_steps: int = LIST_SEARCH_STEPS,
) -> ChangedDesign[S]:
    """A copy of ``design`` with ``changes`` applied in order, and what became of each entry.

    Args:
        design: the generator's design; never changed.
        changes: the entries, applied in this order, each against the drawing the earlier ones left.
        root_file: the root sheet's file name, the name entries use for the root sheet.
        search_steps: the route search steps all turns of the list may take together; a turn needing one more is
            refused.

    Returns:
        The changed copy, one outcome per entry in list order, and the lint counted before and after.

    Raises:
        ValueError: ``root_file`` is the file of a child sheet, or ``search_steps`` is below 0.
    """
    budget = SearchBudget(search_steps)
    copied = copy.deepcopy(design, _shared(design))
    run = _Pass(copied, root_file, budget)
    before = lint_key(copied)
    outcomes: list[ChangeOutcome] = []
    for index, change in enumerate(changes):
        verdict = run.run(change)
        outcomes.append(ChangeOutcome(index, change, verdict.status, verdict.refusal, verdict.detail))
    return ChangedDesign(copied, tuple(outcomes), before, lint_key(copied))
