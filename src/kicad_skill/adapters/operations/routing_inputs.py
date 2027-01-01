"""What an MCP client sends to ask for a route or a footprint move, checked at the boundary.

The CLI reads the same values from its options; both end in the domain's
:class:`~kicad_skill.domain.routing.rules.RouteRequest` and
:class:`~kicad_skill.domain.placement.FootprintMove`, whose own checks (sizes above 0, a drill
smaller than its via, a move that moves something) apply to both.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from enum import Enum
from typing import TYPE_CHECKING, Annotated, Any, cast

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Discriminator,
    Field,
    StringConstraints,
    Tag,
    ValidationError,
    WrapValidator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MODEL
from kicad_skill.domain.placement import FootprintMove, Pivot, PlacementError
from kicad_skill.domain.routing.order import SUPPLY_WIDTH
from kicad_skill.domain.routing.rules import (
    Escalation,
    PowerNet,
    RouteAction,
    RouteRequest,
    RouteRules,
    RouteScope,
    ScopeKind,
)

if TYPE_CHECKING:
    from pydantic import ValidatorFunctionWrapHandler

__all__ = [
    "MAX_MOVED_PARTS",
    "AlignPartsInput",
    "BlockMoveInput",
    "DrawInput",
    "DrawLegInput",
    "DrawRouteInput",
    "FootprintMoveInput",
    "Keep",
    "KeepAwayInput",
    "KeepOutInput",
    "MoveEntries",
    "MoveEntryInput",
    "MovesInput",
    "PartMoveInput",
    "PlaceAutoInput",
    "RepairSearch",
    "ReviewPlacementInput",
    "RoleFilesInput",
    "RouteAgainInput",
    "RouteBlocksInput",
    "RouteRequestInput",
    "RouteRulesInput",
    "SteerInput",
    "SteerPassInput",
    "footprint_move",
    "or_say",
    "usual_jobs",
]

#: Room for any reference designator or net pattern a board holds; a longer value is refused.
_NAME = 256


def or_say(takes: str) -> WrapValidator:
    """The one message for every number a field does not take, with the option and the whole range in it."""

    def checked(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        try:
            return handler(value)
        except ValidationError:
            raise PydanticCustomError("out_of_range", "{takes}", {"takes": takes}) from None

    return WrapValidator(checked)


class RepairSearch(str, Enum):
    """How place-auto repairs a seed that routes with a ground pad cut off.

    ``first-clean`` stops at the first repair that leaves nothing open, unchecked and unnarrowed, and no more parts off
    their pour than the first routing did; ``all`` tries every repair (each turn of each part, then the placement
    with room) and keeps the best, to compare the methods;
    ``none`` tries no repair, so the seed stays as the router left it (the board an LLM repairs from).
    """

    FIRST_CLEAN = "first-clean"
    ALL = "all"
    NONE = "none"


class RouteRulesInput(BaseModel, frozen=True, extra="forbid"):
    """Per-run rules in mm; a size left out keeps the board's Default net class value.

    Attributes:
        track_width: track width.
        clearance: copper clearance.
        via_size: via outer diameter.
        via_drill: via drill.
        power_nets: power-net pattern (fnmatch, such as ``VCC*``) to its track width; with the
            ``components`` scope, each of the parts' nets a pattern matches is routed too.
        escalation: ``off`` keeps every size exact; ``board`` or ``fab`` let the router narrow a
            net that does not fit, down to the board's or the fab's minimum.
        rip_existing: patterns of routed nets the router may rip up when they block.
    """

    track_width: float | None = None
    clearance: float | None = None
    via_size: float | None = None
    via_drill: float | None = None
    power_nets: dict[str, float] = Field(default_factory=dict[str, float], max_length=64)
    escalation: Escalation = Escalation.OFF
    rip_existing: list[str] = Field(default_factory=list[str], max_length=256)

    def to_rules(self) -> RouteRules:
        """The domain's rules; raises ``RouteRequestError`` for a size that is not above 0."""
        return RouteRules(
            track_width=self.track_width,
            clearance=self.clearance,
            via_size=self.via_size,
            via_drill=self.via_drill,
            power_nets=tuple(PowerNet(pattern=p, width=w) for p, w in self.power_nets.items()),
            escalation=self.escalation,
            rip_existing=tuple(self.rip_existing),
        )


class RouteRequestInput(BaseModel, frozen=True, extra="forbid"):
    """Which nets to route and how.

    Attributes:
        scope: ``all`` nets, the ``nets`` named, or the nets of the ``components`` named.
        names: net names or patterns, or component references; empty for ``all``.
        reroute: delete the scope's tracks and vias first, then route it again (after moving a
            part, or to route it with other rules).
        rules: the rules of the route run.
        one_pass: with scope ``all``, route every net in one run instead of in order (supply, signals,
            ground through its pour).
        roles: with scope ``all``, a ``roles.toml`` naming the heat parts (they get cooling copper) and the
            power entry chain.
        supply_width: with scope ``all``, the width of supply and ground tracks no power-net pattern names, mm.
    """

    scope: ScopeKind = ScopeKind.ALL
    names: list[str] = Field(default_factory=list[str], max_length=1024)
    reroute: bool = False
    rules: RouteRulesInput = Field(default_factory=RouteRulesInput)
    one_pass: bool = False
    roles: str | None = Field(default=None, max_length=4096)
    supply_width: float = Field(default=SUPPLY_WIDTH, gt=0)

    def to_request(self) -> RouteRequest:
        """The domain's request; raises ``RouteRequestError`` for an empty scope or a bad size."""
        action = RouteAction.REROUTE if self.reroute else RouteAction.ROUTE
        scope = RouteScope(kind=self.scope, names=tuple(self.names))
        return RouteRequest(action=action, scope=scope, rules=self.rules.to_rules())


class Keep(str, Enum):
    """Which result is written: only one judged better, or any (to look at)."""

    BETTER = "better"
    ALWAYS = "always"


class RoleFilesInput(BaseModel, frozen=True, extra="forbid"):
    """The files a board command reads part roles from beside the board.

    Attributes:
        roles: a ``roles.toml`` naming the blocks, heat parts and connectors the board alone does not show; a ground
            is told by its net's name alone.
        netlist: the board's ``.net``, whose sheet paths name each part's block.
    """

    roles: str | None = Field(default=None, max_length=4096)
    netlist: str | None = Field(default=None, max_length=4096)


class RouteAgainInput(RoleFilesInput, frozen=True, extra="forbid"):
    """How a moved part of a routed block is routed again and judged; for any other part none of it applies.

    Attributes:
        keep: write only a better result, or any.
    """

    keep: Keep = Keep.BETTER

    def given(self) -> tuple[str, ...]:
        """Which of these the caller named.

        Example:
            >>> RouteAgainInput().given(), RouteAgainInput(keep=Keep.BETTER, netlist="b.net").given()
            ((), ('netlist', 'keep'))
        """
        named = {name for name in self.model_fields_set if getattr(self, name) is not None}
        return tuple(name for name in RouteAgainInput.model_fields if name in named)


class FootprintMoveInput(RouteAgainInput, frozen=True, extra="forbid"):
    """Turn a footprint, then put its origin somewhere.

    Attributes:
        reference: the footprint's reference designator, such as ``R8``.
        x: the new origin's x in mm; give it with ``y``, or neither.
        y: the new origin's y in mm.
        rotate: degrees, positive counter-clockwise on screen.
        about: ``centre`` turns about the courtyard's centre; ``origin`` about the footprint's
            origin, as KiCad's own rotate does.
    """

    reference: str = Field(max_length=_NAME)
    x: float | None = None
    y: float | None = None
    rotate: float = 0.0
    about: Pivot = Pivot.CENTRE

    def to_move(self) -> FootprintMove:
        """The domain's move; raises ``PlacementError`` for x without y, or a move that moves nothing."""
        return footprint_move(reference=self.reference, x=self.x, y=self.y, rotate=self.rotate, about=self.about)


def footprint_move(*, reference: str, x: float | None, y: float | None, rotate: float, about: Pivot) -> FootprintMove:
    """The domain's move from separate coordinates, refusing one coordinate without the other.

    Raises:
        PlacementError: only one of ``x`` and ``y`` is given, or nothing would move.
    """
    if (x is None) != (y is None):
        raise PlacementError("give x and y together (the new origin), or neither")
    to = (x, y) if x is not None and y is not None else None
    return FootprintMove(reference=reference, to=to, rotate=rotate, about=about)


#: ``place_simple``'s ``--seeds`` list: numbers and ranges joined by commas, such as ``0-3`` or ``0,2,5-7``.
SEED_LIST = r"\d+(-\d+)?(,\d+(-\d+)?)*"

#: Seeds a run may place in parallel: each is its own process holding a copy of the board.
_MAX_JOBS = 64


# A model name reaches the agent's command line as one argument; a leading letter or digit keeps it from being
# read as an option. Names look like opus, claude-opus-5-5 or claude-opus-5-5[1m].
_MODEL = r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]*$"


class PlaceAutoInput(BaseModel, frozen=True, extra="forbid"):
    """A placement run with KiCadRoutingTools' placer, as the CLI and the MCP tool take it.

    Attributes:
        netlist: the board's ``.net``; its sheet paths name each part's schematic block.
        roles: a ``roles.toml`` naming heat parts, the power entry chain, and blocks the netlist lacks.
        fixed: references that stay where they are; parts in no block stay anyway.
        seeds: the seeds to place (``0-3``, ``0,2,5``); ``None`` for the placer's default twelve.
        jobs: seeds placed in parallel.
        repair_search: stop at the first clean ground repair, try them all and keep the best, or try none
            (the seed as the router left it).
        repair_llm: let Claude Code, run headless, repair the chosen board when ``board problems`` lists an error
            there (needs the ``claude`` command, logged in).
        llm_model: the model it runs on.
        llm_max_usd: the most it may spend, US dollars; ``None`` takes the configured cap (``[llm] max_usd``).
        place_only: place the seeds and route none of them: each is judged by its placement key and the best written;
            the routing options (``repair_search``, ``repair_llm``, ``llm_model``, ``llm_max_usd``) set away from
            their defaults are refused with it rather than ignored; one given at its default changes nothing and is
            taken.
    """

    netlist: str | None = Field(default=None, max_length=4096)
    roles: str | None = Field(default=None, max_length=4096)
    fixed: tuple[Annotated[str, StringConstraints(min_length=1, max_length=_NAME)], ...] = Field(
        default=(), max_length=1024
    )
    seeds: str | None = Field(default=None, max_length=_NAME, pattern=rf"^{SEED_LIST}$")
    jobs: int = Field(default=4, ge=1, le=_MAX_JOBS)
    repair_search: RepairSearch = RepairSearch.FIRST_CLEAN
    repair_llm: bool = False
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, max_length=64, pattern=_MODEL)
    llm_max_usd: float | None = Field(default=None, gt=0, le=1000)
    place_only: bool = False

    def routing_options_set(self) -> tuple[str, ...]:
        """The options only a routed seed reads (the ground repair search, the LLM repair with its model and cap)
        that are set away from their defaults, by field name, in the order the fields are declared."""
        default = PlaceAutoInput()
        differs = {
            "repair_search": self.repair_search != default.repair_search,
            "repair_llm": self.repair_llm != default.repair_llm,
            "llm_model": self.llm_model != default.llm_model,
            "llm_max_usd": self.llm_max_usd != default.llm_max_usd,
        }
        return tuple(name for name, changed in differs.items() if changed)


#: The largest shift a move may ask for, in mm, either way: beyond any board this skill is meant for.
_MAX_SHIFT = 1000.0

_Shift = tuple[
    Annotated[float, Field(ge=-_MAX_SHIFT, le=_MAX_SHIFT)], Annotated[float, Field(ge=-_MAX_SHIFT, le=_MAX_SHIFT)]
]
_Reference = Annotated[str, StringConstraints(min_length=1, max_length=_NAME)]

#: The most parts one list of moves names: a part move and a block named by its name count one each, a block given
#: as a list counts its parts. With a list of at least two parts, no entry costs more JSON values per part named than
#: a part move, so a review's longest change list stays under the JSON value cap a part-move list is sized for.
MAX_MOVED_PARTS = 256


def usual_jobs(cores: int | None) -> int:
    """How many seeds ``board align-parts`` runs at once unless told: four, or one for each core where there are fewer.

    Example:
        >>> usual_jobs(2), usual_jobs(16), usual_jobs(None)
        (2, 4, 1)
    """
    return min(4, cores or 1)


#: A search keeps one core busy, so more at once than there are cores would only wait for each other.
_CORES = os.cpu_count() or 1


def _whole_row(value: Any) -> Any:
    """``value`` unless it is a list of parts that makes no row; what a list may hold is asked after this."""
    if not isinstance(value, list | tuple):
        return value
    named = [str(one) for one in cast("Sequence[object]", value)]
    if not any(one.strip() for one in named):
        wrong = "it names no part"
    elif not all(one.strip() for one in named):
        wrong = f"number {next(n for n, one in enumerate(named, 1) if not one.strip())} has no name"
    elif len(named) == 1:
        wrong = "it names one part only"
    else:
        return named
    takes = f"--row (MCP request.rows) takes two parts or more, as R1,R2,R3: {wrong}"
    raise PydanticCustomError("no_row", "{takes}", {"takes": takes})


_Row = Annotated[tuple[_Reference, ...], Field(max_length=MAX_MOVED_PARTS), BeforeValidator(_whole_row)]
_Seeds = Annotated[int, Field(ge=1, le=64), or_say("--seeds (MCP request.seeds) takes a whole number from 1 to 64")]
_Jobs = Annotated[
    int,
    Field(ge=1, le=_CORES),
    or_say(f"--jobs (MCP request.jobs) takes a whole number from 1 to {_CORES}, the cores of this computer"),
]
_FinishAtMost = Annotated[
    int,
    Field(ge=1, le=12),
    or_say("--finish-at-most (MCP request.finish_at_most) takes a whole number from 1 to 12"),
]
_PlugRoom = Annotated[
    float, Field(ge=0, le=10), or_say("--plug-room (MCP request.plug_room) takes a number of mm from 0 to 10")
]
_RowGap = Annotated[
    float, Field(ge=0, le=10), or_say("--row-gap (MCP request.row_gap) takes a number of mm from 0 to 10")
]
_KeepStart = Annotated[
    float, Field(ge=0, le=100), or_say("--keep-start (MCP request.keep_start) takes a number from 0 to 100")
]


class AlignPartsInput(RoleFilesInput, frozen=True, extra="forbid", allow_inf_nan=False):
    """How the parts of a placed board are put in line, as the CLI and the MCP tool take it.

    Attributes:
        fixed: references that stay where they are, beside those that stay anyway.
        rows: parts to hold in one row each, two or more; all others are free to form rows of their own.
        plug_room: mm to keep free at each side of what something is plugged into, one number for every type and beside
            every neighbour; ``None`` takes the room the table asks for by the type of the connector.
        row_gap: the least gap between two courtyards of a row, mm.
        keep_start: what a mm away from where a part stands now costs, in mm of airwire: more keeps the parts nearer.
        seeds: how many searches are made, numbered from 0; the same number finds the same placement again.
        jobs: how many of them run at once, each on a core of its own. Finishing is not made faster by it.
        finish_at_most: how many of the placements found are routed and checked at most, the best first.
        place_only: write the best placement without its tracks, and route nothing.
    """

    fixed: tuple[_Reference, ...] = Field(default=(), max_length=1024)
    rows: tuple[_Row, ...] = Field(default=(), max_length=64)
    plug_room: _PlugRoom | None = None
    row_gap: _RowGap = 0.5
    keep_start: _KeepStart = 0.6
    seeds: _Seeds = 12
    jobs: _Jobs = usual_jobs(_CORES)
    finish_at_most: _FinishAtMost = 4
    place_only: bool = False


class PartMoveInput(BaseModel, frozen=True, extra="forbid"):
    """One part to move, as the CLI's moves file and the MCP tool take it.

    Attributes:
        reference: the part.
        shift: mm to shift it by, ``[x, y]`` (y points down on the board).
        rotate: degrees to turn it about its courtyard centre, counter-clockwise on screen; the turn comes first.
        caps_along: move its decoupling caps with it, as one group.
    """

    reference: _Reference
    shift: _Shift = (0.0, 0.0)
    rotate: float = Field(default=0.0, ge=-360.0, le=360.0)
    caps_along: bool = True


def _absent(value: object) -> bool:
    """Whether a field holds no value, so the moves file it is written to leaves the key out."""
    return value is None


class BlockMoveInput(BaseModel, frozen=True, extra="forbid"):
    """A group of parts to move as one rigid piece, as the CLI's moves file and the MCP tool take it.

    Attributes:
        block: a block of the board by its name, as ``board area`` names each part's block (from the netlist's
            sheets, a roles file's ``[blocks]`` or the board's sheet names); give it or ``parts``.
        parts: the parts, two or more; give them or ``block``.
        shift: mm to shift the group by, ``[x, y]`` (y points down on the board).
        rotate: degrees to turn the group about the centre of the box around all its courtyards, counter-clockwise
            on screen; the turn comes first.
        caps_along: move each part's decoupling caps with it.
    """

    block: _Reference | None = Field(default=None, exclude_if=_absent)
    parts: tuple[_Reference, ...] | None = Field(
        default=None, min_length=2, max_length=MAX_MOVED_PARTS, exclude_if=_absent
    )
    shift: _Shift = (0.0, 0.0)
    rotate: float = Field(default=0.0, ge=-360.0, le=360.0)
    caps_along: bool = True

    @model_validator(mode="after")
    def _block_or_parts(self) -> BlockMoveInput:
        """The group is named one way: a block or a list of parts."""
        if (self.block is None) == (self.parts is None):
            raise ValueError("name a block or list the parts, one of the two")
        return self

    @property
    def named(self) -> int:
        """How many parts the entry names: one for a block by its name, else the parts listed."""
        return 1 if self.parts is None else len(self.parts)


def _move_kind(value: object) -> str | None:
    """Which kind of move an entry is, by the key naming what it moves; ``None`` when it names nothing."""
    if isinstance(value, PartMoveInput):
        return "part"
    if isinstance(value, BlockMoveInput):
        return "block"
    if isinstance(value, Mapping):
        if "reference" in value:
            return "part"
        if "block" in value or "parts" in value:
            return "block"
    return None


#: One entry of a moves file: a part by its reference, or a block by its name or its parts.
MoveEntryInput = Annotated[
    Annotated[PartMoveInput, Tag("part")] | Annotated[BlockMoveInput, Tag("block")],
    Discriminator(
        _move_kind,
        custom_error_type="move_kind",
        custom_error_message="a move names a part (reference), a block by its name (block) or its parts (parts)",
    ),
]


def _named_at_most(moves: tuple[MoveEntryInput, ...]) -> tuple[MoveEntryInput, ...]:
    """``moves``, refused when they name more than :data:`MAX_MOVED_PARTS` parts in all."""
    named = sum(1 if isinstance(move, PartMoveInput) else move.named for move in moves)
    if named > MAX_MOVED_PARTS:
        raise ValueError(f"the moves name {named} parts in all; at most {MAX_MOVED_PARTS}")
    return moves


#: A list of moves as a moves file and a review's call hold it, in order.
MoveEntries = Annotated[tuple[MoveEntryInput, ...], AfterValidator(_named_at_most)]


class RouteBlocksInput(RoleFilesInput, frozen=True, extra="forbid"):
    """Which blocks ``board route-blocks`` routes or takes away, beside the files that name each part's block.

    Attributes:
        blocks: the blocks to route; empty for every block not routed yet.
        margin: how far a block's area reaches past its parts' courtyards, mm; ``None`` for the board's floor (its
            copper edge clearance plus one track width).
        remove: blocks to take away instead, each with its group and its own copper; nothing is routed then.
        clear_loose: delete the tracks and vias outside every block group instead, ground copper left out; nothing is
            routed then.
    """

    blocks: tuple[Annotated[str, StringConstraints(min_length=1, max_length=_NAME)], ...] = Field(
        default=(), max_length=1024
    )
    margin: float | None = Field(default=None, gt=0, le=100, allow_inf_nan=False)
    remove: tuple[Annotated[str, StringConstraints(min_length=1, max_length=_NAME)], ...] = Field(
        default=(), max_length=1024
    )
    clear_loose: bool = False


class MovesInput(BaseModel, frozen=True, extra="forbid"):
    """A set of part moves to apply to a routed board and judge.

    Attributes:
        moves: the moves, applied in order; the fit is judged after all of them.
        roles: a ``roles.toml`` naming the blocks, heat parts and connectors the board alone does not show; a ground
            is told by its net's name alone.
        netlist: the board's ``.net``, whose sheet paths name each part's block.
        keep: write only a better result, or any.
    """

    moves: MoveEntries = Field(min_length=1, max_length=256)
    roles: str | None = Field(default=None, max_length=4096)
    netlist: str | None = Field(default=None, max_length=4096)
    keep: Keep = Keep.BETTER


class ReviewPlacementInput(BaseModel, frozen=True, extra="forbid"):
    """A placement review by Claude Code, as the CLI and the MCP tool take it.

    Attributes:
        roles: a ``roles.toml`` naming the blocks, heat parts and connectors the board alone does not show; a ground
            is told by its net's name alone.
        netlist: the board's ``.net``, whose sheet paths name each part's block; the agent's board problems, board area
            and board judge-moves read it (board nearest-fit takes none).
        llm_model: the model the agent runs on.
        llm_max_usd: the most the run may spend, US dollars; ``None`` takes the configured cap (``[llm] max_usd``).
    """

    roles: str | None = Field(default=None, max_length=4096)
    netlist: str | None = Field(default=None, max_length=4096)
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, max_length=64, pattern=_MODEL)
    llm_max_usd: float | None = Field(default=None, gt=0, le=1000)


#: A copper layer name as KiCad writes it: the outer layers and up to 30 inner ones.
_COPPER_LAYER = r"^(F|B|In[1-9][0-9]?)\.Cu$"

_Coordinate = Annotated[float, Field(ge=-_MAX_SHIFT, le=_MAX_SHIFT)]


class DrawLegInput(BaseModel, frozen=True, extra="forbid"):
    """A polyline on one copper layer, as a routes file and the MCP tool give it.

    Attributes:
        layer: the copper layer (``F.Cu``, ``B.Cu``, ``In1.Cu``).
        points: the polyline's points ``[x, y]``, mm, y pointing down.
    """

    layer: Annotated[str, StringConstraints(pattern=_COPPER_LAYER)]
    points: tuple[tuple[_Coordinate, _Coordinate], ...] = Field(min_length=2, max_length=512)


class DrawRouteInput(BaseModel, frozen=True, extra="forbid"):
    """One net's hand-drawn copper.

    Attributes:
        net: the net, as the board names it.
        width: the track width, mm.
        legs: the polylines; each starts where the one before ends, on another layer, with a via there.
        radius: the arc radius at corners, mm; by default 3 x the width.
        replace: take the net's existing tracks and arcs off first (its vias stay).
    """

    net: Annotated[str, StringConstraints(min_length=1, max_length=_NAME)]
    width: float = Field(ge=0.05, le=10.0)
    legs: tuple[DrawLegInput, ...] = Field(min_length=1, max_length=32)
    radius: float | None = Field(default=None, gt=0.0, le=50.0)
    replace: bool = False


class DrawInput(BaseModel, frozen=True, extra="forbid"):
    """Hand-drawn routes to write into a board and judge.

    Attributes:
        routes: the routes, one net each.
        roles: the ``roles.toml`` the board's other commands take. It has to fit the board and changes nothing here: the
            copper cost leaves out the grounds, told by their nets' names alone.
        keep: write only a better result, or any.
    """

    routes: tuple[DrawRouteInput, ...] = Field(min_length=1, max_length=64)
    roles: str | None = Field(default=None, max_length=4096)
    keep: Keep = Keep.BETTER


_NetName = Annotated[str, StringConstraints(min_length=1, max_length=_NAME)]


class SteerPassInput(BaseModel, frozen=True, extra="forbid"):
    """One router run of a steered routing.

    Attributes:
        nets: the nets routed, exact names.
        layers: the copper layers the run may use; empty for all of the board's.
        width: the track width, mm; by default the board's net classes.
        reroute: take the nets' copper off first (KiCadRoutingTools undoes the whole net, vias included).
    """

    nets: tuple[_NetName, ...] = Field(min_length=1, max_length=256)
    layers: tuple[Annotated[str, StringConstraints(pattern=_COPPER_LAYER)], ...] = Field(default=(), max_length=32)
    width: float | None = Field(default=None, ge=0.05, le=10.0)
    reroute: bool = True


class KeepOutInput(BaseModel, frozen=True, extra="forbid"):
    """A rectangle no routed copper may reach: corners ``(x0, y0)`` and ``(x1, y1)``, mm, y down."""

    x0: _Coordinate
    y0: _Coordinate
    x1: _Coordinate
    y1: _Coordinate


class KeepAwayInput(BaseModel, frozen=True, extra="forbid"):
    """Keep the nets ``first`` and ``second`` ``gap`` mm apart where the router can (a cost, not a wall)."""

    first: tuple[_NetName, ...] = Field(min_length=1, max_length=64)
    second: tuple[_NetName, ...] = Field(min_length=1, max_length=64)
    gap: float = Field(gt=0.0, le=10.0)


class SteerInput(BaseModel, frozen=True, extra="forbid"):
    """A steered routing to run on a board and judge.

    Attributes:
        passes: the router runs, in order.
        keepouts: rectangles no routed copper of these passes may reach.
        keep_away: net groups the router keeps apart where it can.
        roles: the ``roles.toml`` the board's other commands take. It has to fit the board and changes nothing here: the
            copper cost leaves out the grounds, told by their nets' names alone.
        keep: write only a better result, or any.
    """

    passes: tuple[SteerPassInput, ...] = Field(min_length=1, max_length=32)
    keepouts: tuple[KeepOutInput, ...] = Field(default=(), max_length=64)
    keep_away: tuple[KeepAwayInput, ...] = Field(default=(), max_length=16)
    roles: str | None = Field(default=None, max_length=4096)
    keep: Keep = Keep.BETTER
