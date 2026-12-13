"""Changes to finished sheets: symbol, label, text, flag and block moves and turns, applied to a copy of a design.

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
symbols, power flags and no-connect flags on its pins move with it, and so does a power flag on a wire of
its own leaving one of them (:meth:`~kicad_skill.domain.schematic.sheet.Sheet.power_flag`): its wire and the
flag go along as one piece, by the same shift, so the flag stays at the free end of a straight wire; a turn
turns them with the pin. A label (or hierarchical label, or
power symbol) on a wire's middle, a tee included, may only slide along that wire, its ends included, and no
wire changes; anywhere else (a wire end, a pin) it takes the point it sits on along, with the wire ends and
everything else there, the same way as a symbol's pins.

A move is refused when its symbol's body lands on another's or leaves the frame it sat in (one outside
every frame: the page's drawing area); otherwise each corner choice is drawn and checked in turn, the
first that adds no diagonal wire, no two wires on one stretch, no wire end on another wire's middle and no
``problems()`` line the drawing before the entry did not have is kept. When none passes, the move is
refused: with the failing check's reason when the move needs no corner, else as ``no-clean-corners``
naming the direction-keeping choice's reason.

A text move (:class:`FieldMove`) shifts a part's reference or value text and nothing else: no wire changes and no
connection. It is refused when the text then lies over other text, a part's body (its own too), a power symbol, a
label or a wire (``field-overlap``, the obstacles of the lint's ``text-overlap``), or stands more than
:data:`~kicad_skill.domain.schematic.lint.FIELD_DISTANCE` from its own body or nearer another part's body than its
own (``field-far``, the lint's ``field-distance``), or lies over a pin's line, its own part's or another's
(``field-over-pin``: the drawer sets a corner text off every part's pin lines where a corner is clear and any other
text outside its own part's pins, and Layout keeps every text off other parts, so a review may not put one there).
The shift stays with the unit, so a later move or turn of the symbol carries the text along, and so does the spot the
text stood at when it was moved (:class:`~kicad_skill.domain.schematic.sheet.Corner`): a pin line a later entry puts
there never sends the text, shift and all, to the body's other corner. Every later entry of another kind is refused
when it leaves a moved text where a text entry would be refused, the detail naming that text.

A flag move (:class:`FlagMove`) slides the point where a ``PWR_FLAG``'s own wire leaves its line along that line (a
flag drawn on the point itself, ``stub=0``, slides that point and gets a wire of its own,
:data:`~kicad_skill.domain.schematic.sheet.FLAG_STUB` long); the wire is drawn again from the new point toward the
flag's graphic, as long as before, and the flag stands at its end, so the flag never lands on a bend, a pin or a
junction. It is refused when two or more flags stand at its point (``flags-share-point``: each would need its own
wire, and the entry names only the point), when the new point is off every wire through the old one
(``off-line-flag``), when the flag's graphic then stands closer than
:data:`~kicad_skill.domain.schematic.lint.POWER_CLEARANCE` to a part's body (``flag-near-body``, the lint's
``power-near-body``), when the flag with its wire leaves a frame it sat in or the drawing area (``left-frame``, as a
symbol move), or by the move checks above.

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

A block entry (:class:`BlockChange`) moves several units as one (:mod:`~kicad_skill.domain.schematic.blocks`): the
units of a netlist block, or of the parts it lists, move rigidly with the wires that join only them, the labels,
power symbols and flags on those, the block's own frame and the free texts in it. A block whose name or parts
match no unit on its sheet, or that is centred elsewhere than its entry says, is stale. For a move the wires that
cross the block's boundary are dragged as for a symbol move; for a turn (about the block's centre) they are ripped
up and routed again as for a symbol turn, the pin cap counted over the block's pins on those wires. Either way the
block's units and frame must land on no other body and keep to the frame (or the drawing area) they sat in.

Time: each corner choice tried costs the geometry checks of one sheet (quadratic in its wires) and,
when those pass, one ``problems()`` of the design (the changed sheet's own, the others' kept, and the
design-wide connections); an entry that needs no corner tries one choice,
one that does at most 16. A block entry first groups its sheet's wires (quadratic in them). A turn costs at
most
:data:`~kicad_skill.domain.schematic.reroute.TURN_MAX_ATTEMPTS` routings of its pins (one search per pin each)
and two lint counts of the design, each linting again only the sheets changed since the last (a
:class:`~kicad_skill.domain.schematic.hierarchy.SheetMemo` per list), plus the design-wide name rules; the searches of
all a list's turns together take at most
``search_steps`` steps. A stale entry costs a lookup. Memory: one copy of the design, plus the
entry's candidate drawing of one sheet while it is checked, plus one outcome per entry; the list's length
is capped by its file reader.
"""

from __future__ import annotations

import copy
import math
from collections import Counter
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeAlias, TypeVar

from kicad_skill.domain.schematic.blocks import block_centre, block_names, grouping, joint_box, own_frames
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
from kicad_skill.domain.schematic.geometry import Point, inside, key, on_grid, on_wire, to_sheet
from kicad_skill.domain.schematic.hierarchy import SheetMemo
from kicad_skill.domain.schematic.lint import FieldName, field_box, field_strays, near_bodies, text_clash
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
from kicad_skill.domain.schematic.sheet import FLAG_STUB, PAPER, Placed, Sheet, flag_end, free_area
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from kicad_skill.domain.schematic.blocks import Grouping
    from kicad_skill.domain.schematic.drag import Segment
    from kicad_skill.domain.schematic.hierarchy import SchematicBase
    from kicad_skill.domain.schematic.lint import FieldView, PartView, PowerView, SheetGeometry

__all__ = [
    "BlockAngle",
    "BlockChange",
    "ChangeOutcome",
    "ChangeStatus",
    "ChangedDesign",
    "FieldMove",
    "FieldName",
    "FlagMove",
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


@dataclass(frozen=True)
class FieldMove:
    """Move the reference or value text of unit ``unit`` of part ``ref`` on sheet ``sheet`` by ``dx``, ``dy`` mm.

    Attributes:
        sheet: the sheet's file name; the root's own file for the root sheet.
        ref: the part's reference.
        unit: the unit, 1 for a single-unit part.
        field: the reference or the value.
        at: the symbol's origin where the generator puts it; an entry whose symbol sits elsewhere is stale.
        dx: the shift right, mm, on the grid.
        dy: the shift down, mm, on the grid.

    Raises:
        ValueError: ``field`` names neither text, ``unit`` is below 1, or ``at``, ``dx`` or ``dy`` is off the
            1.27 mm grid.
    """

    sheet: str
    ref: str
    unit: int
    field: FieldName
    at: Point
    dx: float
    dy: float

    def __post_init__(self) -> None:
        # The public constructor is a boundary: a caller's "value" becomes the member, an unknown name is refused.
        object.__setattr__(self, "field", FieldName(self.field))
        if self.unit < 1:
            raise ValueError(f"{self.ref}: unit {self.unit} is below 1")
        _require_grid(f"move of {self.ref}'s {self.field.value}", *self.at, self.dx, self.dy)


@dataclass(frozen=True)
class FlagMove:
    """Slide the ``PWR_FLAG`` standing at ``at`` on sheet ``sheet`` along its line by ``dx``, ``dy`` mm.

    What moves is the point where the flag's own wire leaves the line; the wire and the flag follow.

    Attributes:
        sheet: the sheet's file name; the root's own file for the root sheet.
        at: where the flag stands where the generator puts it; an entry whose flag stands elsewhere is stale.
        dx: the shift right, mm, on the grid.
        dy: the shift down, mm, on the grid.

    Raises:
        ValueError: ``at``, ``dx`` or ``dy`` is off the 1.27 mm grid.
    """

    sheet: str
    at: Point
    dx: float
    dy: float

    def __post_init__(self) -> None:
        _require_grid(f"move of the power flag at {_pos(self.at)}", *self.at, self.dx, self.dy)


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


#: A block entry's turn: 0 for none, else a quarter turn counterclockwise about the block's centre.
BlockAngle: TypeAlias = Literal[0, 90, 180, 270]


@dataclass(frozen=True)
class BlockChange:
    """Move the units of block ``block`` (or of the parts ``parts``) on sheet ``sheet`` as one.

    The block turns by ``angle`` about its centre ``at``, then shifts by ``dx``, ``dy`` mm.

    Attributes:
        sheet: the sheet's file name; the root's own file for the root sheet.
        block: the block's name as the board side names it (the parts' sheet path normalised: ``mcu`` for SKiDL's
            ``/mcu1/``), or None when ``parts`` names the members.
        parts: the members' references, or ``()`` when ``block`` names them.
        at: the centre of the members' joint body box (their outlines), on the grid, where the generator draws
            the block; an entry whose block is centred elsewhere is stale.
        dx: the shift right, mm, on the grid.
        dy: the shift down, mm, on the grid.
        angle: 0, or 90, 180 or 270 degrees counterclockwise about ``at``.

    Raises:
        ValueError: neither or both of ``block`` and ``parts`` given, ``block`` empty, a reference listed twice,
            ``at``, ``dx`` or ``dy`` off the 1.27 mm grid, or ``angle`` not 0 or a quarter turn.
    """

    sheet: str
    block: str | None
    parts: tuple[str, ...]
    at: Point
    dx: float
    dy: float
    angle: BlockAngle = 0

    def __post_init__(self) -> None:
        if (self.block is None) == (not self.parts):
            raise ValueError("a block entry names a block or lists parts, exactly one of the two")
        if self.block == "":
            raise ValueError("a block entry's block name is empty")
        if len(set(self.parts)) != len(self.parts):
            raise ValueError(f"block entry lists a part twice: {', '.join(self.parts)}")
        if self.angle not in (0, *_ANGLES):
            raise ValueError(f"block {self.name}: angle {self.angle} is not 0, 90, 180 or 270")
        _require_grid(f"block {self.name}", *self.at, self.dx, self.dy)

    @property
    def name(self) -> str:
        """The block's name, or its parts joined by ``+``."""
        return self.block if self.block is not None else "+".join(self.parts)


SheetChange: TypeAlias = SymbolMove | LabelMove | SymbolTurn | BlockChange | FieldMove | FlagMove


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
    FIELD_OVERLAP = "field-overlap"
    FIELD_FAR = "field-far"
    FIELD_OVER_PIN = "field-over-pin"
    OFF_LINE_FLAG = "off-line-flag"
    FLAG_NEAR_BODY = "flag-near-body"
    FLAGS_SHARE_POINT = "flags-share-point"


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


def lint_key(design: SchematicBase[Any], *, memo: SheetMemo | None = None) -> LintKey:
    """The design's lint findings counted: errors, warnings and ``crossings`` findings.

    Args:
        design: the design.
        memo: each sheet's own findings kept from an earlier count, for a caller that replaces a sheet's content
            rather than changing it (:class:`~kicad_skill.domain.schematic.hierarchy.SheetMemo`); none by default.
    """
    found = design.lint(memo=memo)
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


def _flag_view(layout: SheetGeometry, at: Point) -> PowerView:
    """The power flag standing at ``at`` as ``layout`` draws it."""
    return next(p for p in layout.powers if p.flag and key(p.at) == at)


def _flag_box(view: PowerView, wire: Segment) -> Box:
    """The box around a flag: its graphic and its ``wire`` (a point at both ends for a flag with none)."""
    xs, ys = [wire[0][0], wire[1][0]], [wire[0][1], wire[1][1]]
    if view.outline is not None:
        xs += [view.outline[0], view.outline[2]]
        ys += [view.outline[1], view.outline[3]]
    return min(xs), min(ys), max(xs), max(ys)


def _frames(sheet: Sheet) -> list[tuple[Box, str]]:
    frames = [((a[0], a[1], b[0], b[1]), f"its frame {title!r}") for a, b, title in sheet.content.frames]
    return [*frames, (free_area(sheet.paper), "the drawing area")]


class _Pass(Generic[S]):
    """The state one apply_changes call carries from entry to entry.

    Every change it makes gives a sheet a new ``content`` (``replace``), never changes one in place, so one
    :class:`~kicad_skill.domain.schematic.hierarchy.SheetMemo` serves the whole pass: a lint count or a
    ``problems()`` works out again only the sheets an entry changed, not the whole design.
    """

    def __init__(self, design: SchematicBase[S], root_file: str, budget: SearchBudget) -> None:
        self.design = design
        self.sheets = _by_file(design, root_file)
        self.memo = SheetMemo()
        self.known = set(design.problems(memo=self.memo))
        self.budget = budget  # one for the whole list: every turn's searches take from it
        self.blocks = block_names(design.netlist)

    def run(self, change: SheetChange) -> _Verdict:
        sheet = self.sheets.get(change.sheet)
        if sheet is None:
            return _stale(f"the design has no sheet file {change.sheet}")
        before = sheet.content
        if isinstance(change, SymbolMove):
            verdict = self._symbol(sheet, change)
        elif isinstance(change, SymbolTurn):
            verdict = self._turn(sheet, change)
        elif isinstance(change, BlockChange):
            verdict = self._block(sheet, change)
        elif isinstance(change, FieldMove):
            verdict = self._field(sheet, change)
        elif isinstance(change, FlagMove):
            verdict = self._flag(sheet, change)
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
        stubs = _stub_moves(sheet, moves)  # before the unit moves: a pin moved onto a flag's point hides its wire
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
        return self._drag(sheet, moves, stubs=stubs)

    def _field(self, sheet: Sheet, change: FieldMove) -> _Verdict:
        """Shift the text, then refuse it where the lint would report it: over something, or away from its part."""
        index = _unit_index(sheet, change)
        if isinstance(index, _Verdict):
            return index
        units = sheet.content.units
        unit = units[index]
        corner = sheet.field_corner(index, change.field)
        shifts = unit.shifts.plus(change.field, change.dx, change.dy, corner=corner)
        sheet.content = replace(
            sheet.content, units=[*units[:index], replace(unit, shifts=shifts), *units[index + 1 :]]
        )
        layout = sheet.geometry()
        part = next(v for v in layout.parts if (v.ref, v.unit) == (change.ref, change.unit))
        found = _text_refusal(layout, part, part.field(change.field))
        return _APPLIED if found is None else found

    def _flag(self, sheet: Sheet, change: FlagMove) -> _Verdict:
        """Slide the flag's leaving point along its line and draw its wire and the flag again from there."""
        at = key(change.at)
        rotations = [r for p, r in sheet.content.flags if p == at]
        if not rotations:
            return _stale(f"no power flag at {_pos(at)} on {change.sheet}")
        if len(rotations) > 1:
            # each flag would need its own wire, and the entry names only the point they share
            turned = " and ".join(map(str, rotations))
            stand = f"{len(rotations)} power flags stand at {_pos(at)}, at rotations {turned}"
            detail = f"{stand}; a flag entry moves one flag, so draw them apart first"
            return _refused(Refusal.FLAGS_SHARE_POINT, detail)
        (rotation,) = rotations
        wires = sheet.content.wires
        stub = _own_wire(_Meeting.of(sheet), at, rotation)
        leaves, length = (stub.leaves, stub.length) if stub is not None else (at, FLAG_STUB)
        own = None if stub is None else _undirected(stub.segment)
        target = _shift(leaves, change)
        lines = [(a, b) for a, b in wires if _undirected((a, b)) != own and on_wire(leaves, a, b)]
        on_line = any(on_wire(target, a, b) for a, b in lines)
        if target != leaves and not on_line:
            detail = f"the flag's wire leaves its line at {_pos(leaves)}, and {_pos(target)} is on no wire through it"
            return _refused(Refusal.OFF_LINE_FLAG, detail)
        end = flag_end(target, rotation, length)
        before = _flag_box(_flag_view(sheet.geometry(), at), (leaves, at))
        sheet.content = replace(
            sheet.content,
            wires=[*(w for w in wires if _undirected(w) != own), (target, end)],
            flags=[(end, r) if p == at else (p, r) for p, r in sheet.content.flags],
        )
        layout = sheet.geometry()
        flag = _flag_view(layout, end)
        crowded = near_bodies(flag, layout.parts)
        if crowded:
            return _refused(Refusal.FLAG_NEAR_BODY, crowded[0].message)
        lost = left_frame(before, _flag_box(flag, (target, end)), _frames(sheet))
        if lost is not None:
            return _refused(Refusal.LEFT_FRAME, lost)
        return self._checked(sheet, wires, tee=target)

    def _turn(self, sheet: Sheet, change: SymbolTurn) -> _Verdict:
        index = _unit_index(sheet, change)
        if isinstance(index, _Verdict):
            return index
        unit = sheet.content.units[index]
        wired = wired_points(sheet.content.wires, unit.placed.pins.values())
        if len(wired) > TURN_MAX_PINS:
            detail = f"{change.ref} unit {change.unit} has {len(wired)} wired pins"
            return _refused(Refusal.TURN_TOO_MANY_PINS, f"{detail}; a turn takes at most {TURN_MAX_PINS}")
        return self._rerouted(sheet, wired, lambda: _turn_units(sheet, [index], None, change.angle), angle=change.angle)

    def _block(self, sheet: Sheet, change: BlockChange) -> _Verdict:
        members = _members(self.blocks, sheet, change)
        if isinstance(members, _Verdict):
            return members
        views = sheet.geometry().parts
        block = _block_of(sheet, change.name, members, views)
        centre = block_centre(joint_box(block.bodies))
        if centre != key(change.at):
            detail = f"block {change.name} on {change.sheet} is centred at {_pos(centre)}"
            return _stale(f"{detail}, not at {_pos(change.at)}")
        carry = _Carry(centre, change.angle, (change.dx, change.dy))
        if change.angle == 0:
            return self._block_move(sheet, block, carry, views)
        return self._block_turn(sheet, block, carry, views)

    def _block_move(self, sheet: Sheet, block: _Block, carry: _Carry, views: Sequence[PartView]) -> _Verdict:
        """Carry the block, then drag the wires that cross its boundary as a symbol move drags them."""
        start = sheet.content
        moves = {p: carry(p) for p in block.group.boundary_pins}
        stubs = _stub_moves(sheet, moves)  # before the carry, as for a symbol move
        _carry_block(sheet, block, carry)
        found = self._block_landed(sheet, views, block)
        if found is not None:
            return found
        mine = [(key(a), key(b)) in block.group.wires for a, b in start.wires]
        wires = sheet.content.wires
        sheet.content = replace(sheet.content, wires=[w for w, m in zip(wires, mine, strict=True) if not m])
        carried = [w for w, m in zip(wires, mine, strict=True) if m]
        # a tee the block carried along is not new
        return self._drag(sheet, moves, stubs=stubs, carried=carried, before=wires)

    def _block_turn(self, sheet: Sheet, block: _Block, carry: _Carry, views: Sequence[PartView]) -> _Verdict:
        """Turn the block about its centre; rip up and route again the wires that cross its boundary."""
        edge = block.group.boundary_pins
        if len(edge) > TURN_MAX_PINS:
            detail = f"block {block.name} has {len(edge)} wired pins on its boundary"
            return _refused(Refusal.TURN_TOO_MANY_PINS, f"{detail}; a turn takes at most {TURN_MAX_PINS}")
        start = sheet.content
        _carry_block(sheet, block, carry)
        found = self._block_landed(sheet, views, block)
        sheet.content = start
        if found is not None:
            return found
        before = _carried_wires(start.wires, block, carry)
        return self._rerouted(sheet, edge, lambda: _carry_block(sheet, block, carry), angle=carry.angle, before=before)

    def _block_landed(self, sheet: Sheet, views: Sequence[PartView], block: _Block) -> _Verdict | None:
        """A refusal when the carried block's units or frame land on another body or leave the frame they sat in."""
        landed = sheet.geometry().parts
        frames = _frames(sheet)
        own_after = {
            f"frame {title!r}": _frame_box(sheet.content.frames[i])
            for i, (_, title) in zip(block.own, block.frames, strict=True)
        }
        own_before = {f"frame {title!r}": box for box, title in block.frames}
        found = body_overlap({**_bodies(views), **own_before}, {**_bodies(landed), **own_after})
        if found is not None:
            return _refused(Refusal.BODY_OVERLAP, found)
        after = [_member_box(landed, sheet, i) for i in block.indices]
        before = joint_box([*block.boxes, *own_before.values()])
        others = [f for i, f in enumerate(frames) if i not in block.own]
        found = left_frame(before, joint_box([*after, *own_after.values()]), others)
        return None if found is None else _refused(Refusal.LEFT_FRAME, found)

    def _rerouted(
        self,
        sheet: Sheet,
        starts: Sequence[Point],
        turn: Callable[[], set[str]],
        *,
        angle: int,
        before: Sequence[Segment] | None = None,
    ) -> _Verdict:
        """Rip up the wires at ``starts``, ``turn`` the units (it names the ones it turned), route the pins back.

        ``turn`` moves the units, and everything on their pins, in ``sheet.content`` (a block's turn moves the
        block's own wires too); the leads' starts and far points are followed through the pin points it moved, and
        the routes are drawn among the wires as ``turn`` left them. A power flag on a wire of its own leaving one of
        ``starts`` is not ripped up: its wire and the flag turn ``angle`` with the pin. The checks compare the
        drawing with ``before``: the sheet's wires before the entry, the block's own carried along (by default the
        sheet's wires as they are), so a tee or a run the block carried along unchanged is not new.
        """
        start = sheet.content
        baseline = start.wires if before is None else before
        lint_before = lint_key(self.design, memo=self.memo)
        views = sheet.geometry().parts
        stubs = _flag_stubs(sheet, starts)
        own = {_undirected(s.wire.segment) for s in stubs}
        loose = [w for w in start.wires if _undirected(w) not in own]
        ripped = rip_up(loose, starts=starts, stops=_items(sheet))
        pins_before = _pin_points(sheet)
        sheet.content = replace(start, wires=list(ripped.kept))
        names = turn()
        pins_after = _pin_points(sheet)
        moved = {at: pins_after[pin] for pin, at in pins_before.items()}
        _turn_stubs(sheet, stubs, moved, angle)
        found = self._landed(sheet, views, names)
        if found is not None:
            return found
        jobs = [RouteJob(moved.get(lead.start, lead.start), moved.get(lead.far, lead.far)) for lead in ripped.leads]
        width, height = PAPER[sheet.paper]
        taken = self.budget.used
        kept = sheet.content.wires
        field = Field.of(sheet.geometry(), page=(0.0, 0.0, width, height))
        routed = route_jobs(field, jobs, wires=kept, budget=self.budget)
        if isinstance(routed, Unrouted):
            return _refused(Refusal.NO_ROUTE, routed.detail())
        if isinstance(routed, SearchSpent):
            budget = f"the turns of one list may take {self.budget.steps} route search steps"
            took = f"the entries before this one took {taken} and this turn needed more"
            return _refused(Refusal.ROUTE_BUDGET_SPENT, f"{budget}; {took}")
        held = [*pins_after.values(), *(t.at for t in sheet.content.tags), *(p for p, _ in sheet.content.flags)]
        wires = merge_straight([*kept, *routed.wires], routed.wires, held=held)
        sheet.content = replace(sheet.content, wires=wires)
        verdict = self._checked(sheet, baseline)
        if verdict.status is not ChangeStatus.APPLIED:
            return verdict
        lint_after = lint_key(self.design, memo=self.memo)
        return _readable(lint_before, lint_after, (ripped.removed, routed.length), (baseline, wires))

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
            moves = {at: target}
            return self._drag(sheet, moves, stubs=_stub_moves(sheet, moves))
        if not on_wire(target, *middle):
            detail = f"{change.net} sits on the middle of the wire {_pos(middle[0])}-{_pos(middle[1])}"
            return _refused(Refusal.OFF_WIRE_LABEL, f"{detail} and may only slide along it")
        tags = [replace(t, at=target) if t is tag else t for t in sheet.content.tags]
        sheet.content = replace(sheet.content, tags=tags)
        return self._checked(sheet, wires)

    def _drag(
        self,
        sheet: Sheet,
        moves: Mapping[Point, Point],
        *,
        stubs: Mapping[Point, Point],
        carried: Sequence[Segment] = (),
        before: Sequence[Segment] | None = None,
    ) -> _Verdict:
        """Draw the corner choices for ``moves`` in turn, each from the drawing before; keep the first clean one.

        The wire ends on a moved point move, and so do the labels, power symbols, power flags and no-connect
        flags there; a power flag on a wire of its own leaving a moved point moves with its wire by the same
        shift, to where ``stubs`` (:func:`_stub_moves`) puts it. The caller finds ``stubs`` in the drawing before
        any part of the entry moved: a pin moved onto a flag's point makes that point no longer the flag's alone, so
        found afterwards the flag would stay on the pin. ``carried`` wires are already where they go (a block's own)
        and are drawn as they are; ``before`` is the sheet's wires before the entry when the sheet's drawing is not
        (the sheet's own by default).
        """
        start = sheet.content
        wires_before = start.wires if before is None else before
        moves = {**moves, **stubs}

        def drawn(choice: int) -> _Verdict:
            sheet.content = replace(
                start,
                wires=[*carried, *drag_wires(start.wires, moves, choice=choice)],
                tags=[replace(t, at=moves[t.at]) if t.at in moves else t for t in start.tags],
                no_connects=[moves.get(p, p) for p in start.no_connects],
                flags=[(moves.get(p, p), rotation) for p, rotation in start.flags],
            )
            return self._checked(sheet, wires_before)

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

    def _checked(self, sheet: Sheet, wires_before: Sequence[Segment], *, tee: Point | None = None) -> _Verdict:
        """The sheet's drawing as it stands, checked against ``wires_before`` and the problems known so far.

        ``tee`` is the one point where the entry means to start a tee (a flag's wire leaving its line).
        """
        wires = sheet.content.wires
        checks: list[tuple[Refusal, Callable[[], str | None]]] = [
            (Refusal.DIAGONAL, lambda: diagonal_wire(wires_before, wires)),
            (Refusal.WIRE_OVERLAP, lambda: wire_overlap(wires_before, wires)),
            (Refusal.WIRE_ON_WIRE, lambda: wire_on_wire(wires_before, wires, tee=tee)),
        ]
        for refusal, check in checks:
            found = check()
            if found is not None:
                return _refused(refusal, found)
        spoiled = _moved_texts(sheet)
        if spoiled is not None:
            return spoiled
        # last: a clean drawing makes its problems the known ones
        problem = self._new_problem()
        return _APPLIED if problem is None else _refused(Refusal.CONNECTIONS_CHANGED, problem)

    def _new_problem(self) -> str | None:
        found = self.design.problems(memo=self.memo)
        new = [p for p in found if p not in self.known]
        if new:
            return new[0]
        self.known = set(found)
        return None


def _text_refusal(layout: SheetGeometry, part: PartView, field: FieldView) -> _Verdict | None:
    """Why ``part``'s text ``field`` may not stand where ``layout`` draws it, the lint's reasons; None when it may."""
    clash = text_clash(layout, part.ref, field)
    if clash is not None:
        return _refused(Refusal.FIELD_OVERLAP, clash)
    over = _over_pin(layout.parts, part.ref, field)
    if over is not None:
        return _refused(Refusal.FIELD_OVER_PIN, over)
    stray = next((s for s in field_strays(part, layout.parts) if s.field == field), None)
    return None if stray is None else _refused(Refusal.FIELD_FAR, stray.message)


def _moved_texts(sheet: Sheet) -> _Verdict | None:
    """The first text a review moved that may no longer stand where it is (:func:`_text_refusal`); None if none.

    A text entry is judged where it puts the text; a later entry that lands a body, a pin line, a wire, a label or
    another text on it, or takes its part away from it, spoils that judgement and is refused for it.
    """
    units = sheet.content.units
    moved = [(u.part.ref, u.unit, name) for u in units for name in FieldName if u.shifts.corner(name) is not None]
    if not moved:
        return None
    layout = sheet.geometry()
    for ref, unit, name in moved:
        part = next(v for v in layout.parts if (v.ref, v.unit) == (ref, unit))
        found = _text_refusal(layout, part, part.field(name))
        if found is not None:
            return replace(found, detail=f"it would spoil the moved text of {ref} unit {unit}: {found.detail}")
    return None


def _over_pin(parts: Sequence[PartView], ref: str, field: FieldView) -> str | None:
    """Where ``ref``'s moved text ``field`` lies over a part's pin line (:meth:`~.lint.PinLine.under`); else None."""
    box = field_box(field)
    for part in parts:
        for pin in part.pins:
            if pin.line.under(box):
                return f"{ref} text {field.text!r} at {_pos(field.at)} lies over the line of pin {pin.ref}.{pin.number}"
    return None


def _unit_index(sheet: Sheet, change: SymbolMove | SymbolTurn | FieldMove) -> int | _Verdict:
    """The index of the unit ``change`` names on ``sheet``, or a stale verdict when it is not there."""
    units = sheet.content.units
    index = next((i for i, u in enumerate(units) if (u.part.ref, u.unit) == (change.ref, change.unit)), None)
    if index is None:
        return _stale(f"{change.ref} unit {change.unit} is not on {change.sheet}")
    at = units[index].at
    if at != key(change.at):
        return _stale(f"{change.ref} unit {change.unit} sits at {_pos(at)}, not at {_pos(change.at)}")
    return index


@dataclass(frozen=True)
class _FlagWire:
    """A power flag's own wire, each end by its role.

    Attributes:
        leaves: the point where the wire leaves the flag's line.
        flag: the point where the flag stands, the wire's free end.
    """

    leaves: Point
    flag: Point

    @property
    def segment(self) -> Segment:
        """The wire as drawn from the point it leaves to the flag."""
        return self.leaves, self.flag

    @property
    def length(self) -> float:
        """The wire's length, mm."""
        return math.dist(self.leaves, self.flag)


@dataclass(frozen=True)
class _Stub:
    """A power flag on a wire of its own: the wire and the flag's rotation."""

    wire: _FlagWire
    rotation: int

    @property
    def length(self) -> float:
        """The flag's wire's length, mm."""
        return self.wire.length


def _flag_wire(wires: Sequence[Segment], at: Point, rotation: int) -> _FlagWire | None:
    """The wire ending at ``at`` that runs from there away from the flag's graphic, its flag end at ``at``.

    Only the direction is checked; :func:`_own_wire` decides whether that wire is the flag's own.
    """
    for a, b in wires:
        for here, there in ((key(a), key(b)), (key(b), key(a))):
            if here == at and there != at and flag_end(there, rotation, math.dist(a, b)) == at:
                return _FlagWire(leaves=there, flag=here)
    return None


def _undirected(wire: Segment) -> Segment:
    """``wire`` on the grid with its ends in one order, so a wire compares equal whichever end it was drawn from.

    :func:`_flag_wire` gives a flag's own wire from the point it leaves to the flag's point, and a generator may have
    drawn it the other way round (``stub=0``, the wire its own).
    """
    a, b = key(wire[0]), key(wire[1])
    return (a, b) if a <= b else (b, a)


@dataclass(frozen=True)
class _Meeting:
    """What meets each point of a sheet, counted once however many flags a pass then looks at.

    Attributes:
        wires: the sheet's wires, their ends on the grid.
        ends: how many wires end at each point (a wire ending there at both ends counts once).
        items: how many pins, labels, power symbols, flags, no-connect flags and sheet pins stand at each point.
    """

    wires: list[Segment]
    ends: Counter[Point]
    items: Counter[Point]

    @classmethod
    def of(cls, sheet: Sheet) -> _Meeting:
        wires = [(key(a), key(b)) for a, b in sheet.content.wires]
        return cls(wires, Counter(p for w in wires for p in set(w)), Counter(_items(sheet)))


def _own_wire(meeting: _Meeting, at: Point, rotation: int) -> _FlagWire | None:
    """The flag at ``at``'s own wire, on the sheet ``meeting`` counts; None when it has none.

    A wire is the flag's own when it runs from the flag's point away from its graphic and the point holds nothing
    else: no other wire end, no wire through it, no pin, label, no-connect flag or sheet pin. A flag drawn on a bend
    or a wire end of its line (``stub=0``) has none, even where one of the line's wires runs that way.
    """
    wires = meeting.wires
    if meeting.ends[at] != 1 or meeting.items[at] != 1 or any(inside(at, a, b) for a, b in wires):
        return None
    return _flag_wire(wires, at, rotation)


def _flag_stubs(sheet: Sheet, joins: Collection[Point]) -> list[_Stub]:
    """The power flags standing at the free end of a wire of their own that leaves one of ``joins``.

    The wire is the flag's alone (:func:`_own_wire`), so it goes where the flag goes.
    """
    keyed = {key(p) for p in joins}
    meeting = _Meeting.of(sheet)
    stubs: list[_Stub] = []
    for at, rotation in sheet.content.flags:
        wire = _own_wire(meeting, at, rotation)
        if wire is not None and wire.leaves in keyed and wire.flag not in keyed:
            stubs.append(_Stub(wire, rotation))
    return stubs


def _stub_moves(sheet: Sheet, moves: Mapping[Point, Point]) -> dict[Point, Point]:
    """Where each flag on a wire of its own leaving a point of ``moves`` goes: shifted as that point is."""
    shifted: dict[Point, Point] = {}
    for stub in _flag_stubs(sheet, moves):
        join, at = stub.wire.leaves, stub.wire.flag
        new = moves[join]
        shifted[at] = key((at[0] + new[0] - join[0], at[1] + new[1] - join[1]))
    return shifted


def _turn_stubs(sheet: Sheet, stubs: Sequence[_Stub], moved: Mapping[Point, Point], angle: int) -> None:
    """Draw each flag's own wire again off its pin where ``moved`` took it, turned ``angle``, the flag at its end."""
    content = sheet.content
    wires, flags = list(content.wires), list(content.flags)
    for stub in stubs:
        join, at = stub.wire.leaves, stub.wire.flag
        start = moved.get(join, join)
        rotation = (stub.rotation + angle) % 360
        end = flag_end(start, rotation, stub.length)
        wires.append((start, end))
        flags = [(end, rotation) if (p, r) == (at, stub.rotation) else (p, r) for p, r in flags]
    sheet.content = replace(content, wires=wires, flags=flags)


def _items(sheet: Sheet) -> list[Point]:
    """Every point something other than a wire connects at: pins, labels, power symbols, flags, sheet pins."""
    content = sheet.content
    points = [at for u in content.units for at in u.placed.pins.values()]
    points += [t.at for t in content.tags] + [p for p, _ in content.flags] + list(content.no_connects)
    return points + [pin.at for s in content.sheets for pin in s.pins]


def _pin_points(sheet: Sheet) -> dict[tuple[str, int, str], Point]:
    """Each pin's point by (reference, unit, number)."""
    return {(u.part.ref, u.unit, n): at for u in sheet.content.units for n, at in u.placed.pins.items()}


def _turn_units(
    sheet: Sheet,
    indices: Sequence[int],
    place: Callable[[Point], Point] | None,
    angle: int,
    *,
    along: Collection[Point] = (),
) -> set[str]:
    """Turn the units at ``indices`` counterclockwise by ``angle``, each about its origin.

    ``place`` then takes each unit's origin where it goes (None: it stays), and the points ``along`` with it (a
    block's own wire points), so what sits there goes along too.

    A mirrored symbol's stored rotation goes the other way, so every unit turns the same way on the sheet. The
    labels, power symbols, flags and no-connect flags on their pins go along and turn with them, so a label's text
    still points away from its pin. Returns the units turned, named as the body checks name them (``R2 unit 1``).
    """
    content = sheet.content
    units = list(content.units)
    moves: dict[Point, Point] = {}
    for index in indices:
        unit = units[index]
        at = unit.at if place is None else place(unit.at)
        rotation = (unit.rotation + (-angle if unit.mirror else angle)) % 360
        pins = {p.number: to_sheet(at, rotation, p.at, mirror=unit.mirror) for p in unit.symbol.unit_pins(unit.unit)}
        moves.update({unit.placed.pins[n]: pins[n] for n in unit.placed.pins})
        placed = Placed(unit.placed.ref, {n: pins[n] for n in unit.placed.pins}, unit.placed.names)
        units[index] = replace(unit, at=at, rotation=rotation, placed=placed)
    if place is not None:
        moves.update({p: place(p) for p in along if p not in moves})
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


def _members(blocks: Mapping[str, str], sheet: Sheet, change: BlockChange) -> list[int] | _Verdict:
    """The indices of the units ``change`` names on ``sheet``; stale when it names none, or a part not there."""
    units = sheet.content.units
    if change.block is not None:
        found = [i for i, u in enumerate(units) if blocks.get(u.part.ref) == change.block]
        return found or _stale(f"no unit of block {change.block} is on {change.sheet}")
    refs = {u.part.ref for u in units}
    missing = [r for r in change.parts if r not in refs]
    if missing:
        return _stale(f"{missing[0]} has no unit on {change.sheet}")
    wanted = set(change.parts)
    return [i for i, u in enumerate(units) if u.part.ref in wanted]


@dataclass(frozen=True)
class _Block:
    """A block entry's members on its sheet, what goes along with them, and where they sat before the entry.

    Attributes:
        name: the block's name, or its parts joined by ``+``.
        indices: the members' indices in the sheet's units.
        boxes: each member's box (outline and pins; its origin for a unit with neither), for the frames.
        bodies: each member's body (its outline; its box for a unit with none), whose joint box centres the block.
        group: the block's own wires and points, and its pins on the wires that cross its boundary.
        own: the indices of the block's own frames in the sheet's frames.
        frames: those frames' boxes and titles before the entry.
    """

    name: str
    indices: tuple[int, ...]
    boxes: tuple[Box, ...]
    bodies: tuple[Box, ...]
    group: Grouping
    own: tuple[int, ...]
    frames: tuple[tuple[Box, str], ...]


def _frame_box(frame: tuple[Point, Point, str]) -> Box:
    (x0, y0), (x1, y1), _ = frame
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _member_box(views: Sequence[PartView], sheet: Sheet, index: int) -> Box:
    """The box of the unit at ``index`` on ``sheet`` as ``views`` draw it; its origin for a unit with no box."""
    unit = sheet.content.units[index]
    box = _box_of(views, unit.part.ref, unit.unit)
    return box if box is not None else (*unit.at, *unit.at)


def _block_of(sheet: Sheet, name: str, indices: Sequence[int], views: Sequence[PartView]) -> _Block:
    content = sheet.content
    chosen = set(indices)
    others = [i for i in range(len(content.units)) if i not in chosen]
    boxes = [_member_box(views, sheet, i) for i in indices]
    member_pins = [at for i in indices for at in content.units[i].placed.pins.values()]
    other_pins = [at for i in others for at in content.units[i].placed.pins.values()]
    other_pins += [pin.at for s in content.sheets for pin in s.pins]
    frames = [_frame_box(f) for f in content.frames]
    own = own_frames(frames, boxes, [_member_box(views, sheet, i) for i in others])
    items = [t.at for t in content.tags] + [p for p, _ in content.flags] + list(content.no_connects)
    group = grouping(content.wires, member_pins=member_pins, other_pins=other_pins, items=items)
    held = tuple((frames[i], content.frames[i][2]) for i in own)
    outlines = _bodies(views)
    units = [content.units[i] for i in indices]
    bodies = tuple(outlines.get(f"{u.part.ref} unit {u.unit}", box) for u, box in zip(units, boxes, strict=True))
    return _Block(name, tuple(indices), tuple(boxes), bodies, group, tuple(own), held)


@dataclass(frozen=True)
class _Carry:
    """Where a block entry takes a point: turned ``angle`` about ``about``, then shifted by ``shift``."""

    about: Point
    angle: int
    shift: Point

    def __call__(self, p: Point) -> Point:
        q = turned(p, self.about, self.angle) if self.angle else key(p)
        return key((q[0] + self.shift[0], q[1] + self.shift[1]))

    def frame(self, frame: tuple[Point, Point, str]) -> tuple[Point, Point, str]:
        x0, y0, x1, y1 = _frame_box((self(frame[0]), self(frame[1]), frame[2]))
        return (x0, y0), (x1, y1), frame[2]


def _within(p: Point, box: Box) -> bool:
    return box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]


def _carried_wires(wires: Sequence[Segment], block: _Block, carry: _Carry) -> list[Segment]:
    """``wires`` with the block's own carried along and every other as it is."""
    return [(carry(a), carry(b)) if (key(a), key(b)) in block.group.wires else (a, b) for a, b in wires]


def _carry_block(sheet: Sheet, block: _Block, carry: _Carry) -> set[str]:
    """Carry the block's units, own wires and what sits on them, own frames and their free texts; name the units."""
    names = _turn_units(sheet, block.indices, carry, carry.angle, along=block.group.points)
    content = sheet.content
    sheet.content = replace(
        content,
        wires=_carried_wires(content.wires, block, carry),
        frames=[carry.frame(f) if i in block.own else f for i, f in enumerate(content.frames)],
        texts=[
            (v, carry(at)) if any(_within(at, box) for box, _ in block.frames) else (v, at) for v, at in content.texts
        ],
    )
    return names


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
        rule = f"at {number(TURN_LENGTH_FACTOR)} times or more a turn must lower the lint (errors, warnings, crossings)"
        went = f"which went from {_counts(lint_before)} to {_counts(lint_after)}"
        return _refused(Refusal.TURN_TOO_LONG, f"{detail}, {ratio}; {rule}, {went}")
    found = parallel_run(*wires)
    return _APPLIED if found is None else _refused(Refusal.TURN_PARALLEL_RUN, found)


def _shift(p: Point, change: SymbolMove | LabelMove | FlagMove) -> Point:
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
    before = lint_key(copied, memo=run.memo)
    outcomes: list[ChangeOutcome] = []
    for index, change in enumerate(changes):
        verdict = run.run(change)
        outcomes.append(ChangeOutcome(index, change, verdict.status, verdict.refusal, verdict.detail))
    return ChangedDesign(copied, tuple(outcomes), before, lint_key(copied, memo=run.memo))
