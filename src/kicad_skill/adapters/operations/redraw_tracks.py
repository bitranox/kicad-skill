"""``board redraw-tracks``: take a routed board's tracks away and draw them anew, all at once.

The nets are drawn beside each other by the engine added to the router
(:mod:`~kicad_skill.adapters.krt.calm_draw`): straight, with room, few vias and short slants, the supply nets as wide as
there is room for. Locked copper, routed blocks and what :mod:`~kicad_skill.domain.pcb.redraw_keep` names besides stay
as they are. The ground tracks go, since the pours join the ground pads; the ground vias are laid again as the board had
them (:mod:`~kicad_skill.adapters.operations.redraw_run`).

**The board is written only when it stays as good**: every net has its way, there are no more DRC errors of any
type, unconnected items or holes too near each other than before, each ground's pour is in no more pieces without its
tracks, and every routed block is whole. How the tracks look decides nothing here: the figures before and after are told
(:class:`BoardLook`).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Annotated, Final

from pydantic import BaseModel, Field, StringConstraints

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.krt.provision import KrtBuildError, provision
from kicad_skill.adapters.operations.block_guard import require_intact_groups
from kicad_skill.adapters.operations.board_errors import other_errors
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.ground_vias import GroundViasState, PlacedVias
from kicad_skill.adapters.operations.pour_check import ground_pour_nets
from kicad_skill.adapters.operations.redraw_run import Pencil, RedrawPlan, redraw
from kicad_skill.adapters.operations.results import (
    Answer,
    Outcome,
    RefusedData,
    Skipped,
    WriteData,
    seconds_since,
    write_data,
)
from kicad_skill.adapters.operations.routing_inputs import or_say
from kicad_skill.domain.pcb.board_groups import shown_name
from kicad_skill.domain.pcb.found_lattice import is_thinned
from kicad_skill.domain.pcb.geometry import TrackView, ViaView, read_board
from kicad_skill.domain.pcb.keep_clear import board_minimums
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.redraw_asks import DrawingAsks
from kicad_skill.domain.pcb.redraw_error import RedrawError, RedrawReason
from kicad_skill.domain.pcb.redraw_figures import track_figures
from kicad_skill.domain.pcb.redraw_keep import KeepReason, kept_copper
from kicad_skill.domain.pcb.redraw_problem import USUAL_WIDTH, RedrawRules
from kicad_skill.domain.pcb.redraw_widths import SupplyWidth, supply_widths
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.pcb.user_groups import GroupLeft
from kicad_skill.domain.pcb.widen_tracks import DEFAULT_KEEP, WidthCaps, shrunk_pours
from kicad_skill.domain.routing.kept_widths import StoodWidths, stood_widths

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.redraw_run import Candidate, FilledBoard, MadeBoard
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.redraw_figures import Gap, Spot, TrackFigures
    from kicad_skill.domain.pcb.redraw_keep import KeptCopper
    from kicad_skill.domain.pcb.redraw_necks import Neck
    from kicad_skill.domain.pcb.user_groups import GroupLoss

__all__ = [
    "WIDEST_TRACK",
    "BoardLook",
    "CopperCount",
    "GapData",
    "GroupLostData",
    "KeptData",
    "KnownOfBoard",
    "NeckData",
    "NetWidth",
    "RedrawData",
    "RedrawInput",
    "ShrunkPourData",
    "SpotData",
    "redraw_board_tracks",
]

_COMMAND: Final = "board redraw-tracks"
#: The widest track that may be asked for, mm.
WIDEST_TRACK: Final = 10.0
#: The dearest via that may be asked for, in millimetres of track.
_DEAREST_VIA: Final = 1000.0
_DIGITS: Final = 3

_NetName = Annotated[str, StringConstraints(min_length=1, max_length=1024)]

#: How a refusal calls the widths, on the command line and in a tool call.
_WIDTHS: Final = "--width (MCP request.widths)"


_Width = Annotated[
    float,
    Field(gt=0, le=WIDEST_TRACK),
    or_say(f"{_WIDTHS} takes a number of mm from the board's least track width to {WIDEST_TRACK:g}"),
]
_ViaPrice = Annotated[
    float,
    Field(ge=0, le=_DEAREST_VIA),
    or_say(f"--via-price (MCP request.via_price) takes a number of mm from 0 to {_DEAREST_VIA:g}"),
]


class RedrawInput(BaseModel, frozen=True, extra="forbid", allow_inf_nan=False):
    """What is drawn anew, and how.

    Attributes:
        nets: the nets to draw, as KiCad shows their names; every net when empty. The others keep their tracks and
            vias, and are kept clear of. A ground gets its vias laid anew only when it is drawn.
        widths: the track width some nets should have, mm, instead of the usual one: from the board's least track width
            to :data:`WIDEST_TRACK`. A net gets it wherever there is room.
        via_price: what a via of a signal costs, in millimetres of straight track: the higher, the fewer vias and the
            longer the ways round.
    """

    nets: list[_NetName] = Field(default_factory=list[_NetName], max_length=1024)
    widths: dict[_NetName, _Width] = Field(default_factory=dict[_NetName, float], max_length=1024)
    via_price: _ViaPrice = RedrawRules().via


@dataclass(frozen=True)
class KnownOfBoard:
    """What a caller knows that the board to redraw does not tell.

    Attributes:
        roles: the roles only the user knows; the supply nets and what feeds them are told by them too.
        stood: how wide the tracks of its nets stood on an earlier board. A net is drawn no narrower where that width
            has a way.
    """

    roles: GivenRoles | None = None
    stood: StoodWidths = field(default_factory=StoodWidths)


class CopperCount(BaseModel, frozen=True):
    """How many tracks, arcs among them, and how many vias."""

    tracks: int
    vias: int


class KeptData(BaseModel, frozen=True):
    """Copper of one net that stayed for one reason; ``widths`` are its tracks' own, mm, whatever the net gets."""

    net: str
    reason: KeepReason
    tracks: int
    vias: int
    widths: list[float]


class NeckData(BaseModel, frozen=True):
    """A stretch of track narrower than its net should be: where it is, mm, and what stands at its tightest spot."""

    layer: str
    x: float
    y: float
    end_x: float
    end_y: float
    length: float
    width: float
    obstacle: str


class NetWidth(BaseModel, frozen=True):
    """How wide a net became, mm.

    Attributes:
        net: the net.
        wanted: the width it should have.
        drawn: the one its tightest passage let through; its tracks are nowhere narrower.
        reached: its widest new track.
        necks: where it stayed narrower than wanted.
        given_back: why it kept the width it was drawn at although there was room; ``""`` otherwise.
    """

    net: str
    wanted: float
    drawn: float
    reached: float
    necks: list[NeckData]
    given_back: str


class GapData(BaseModel, frozen=True):
    """Less than 0.5 mm between a track or via of ``net`` and ``other``, at ``x``, ``y``."""

    net: str
    layer: str
    other: str
    gap: float
    x: float
    y: float


class SpotData(BaseModel, frozen=True):
    """A place on a track of ``net``."""

    net: str
    layer: str
    x: float
    y: float


class BoardLook(BaseModel, frozen=True):
    """How the tracks of a board look and how good the board is, its zones refilled.

    Attributes:
        signal_vias: the vias of the nets no zone pours.
        length: how long the tracks of those nets are, mm.
        length_back: how much of it is on the back, mm.
        longest_45: the longest straight at 45 degrees, mm.
        narrow_gaps: how many gaps are under 0.5 mm.
        slanted_pads: how often a track crosses the edge of its pad at another angle than 0 or 90 degrees, an arc by
            more than 10.
        slanted_branches: how many branches are not at 90 degrees.
        pour_areas: the filled copper of each ground pour, mm2.
        state: KiCad's DRC, the pads with too few relief spokes and the pieces of the ground pours.
    """

    signal_vias: int
    length: float
    length_back: float
    longest_45: float
    narrow_gaps: int
    slanted_pads: int
    slanted_branches: int
    pour_areas: dict[str, float]
    state: GroundViasState


class ShrunkPourData(BaseModel, frozen=True):
    """A ground pour that keeps less than 95 % of its area, or is gone; that alone refuses no board.

    Attributes:
        net: the ground.
        before: its filled copper on the board as it was, mm2, as in ``before.pour_areas``.
        after: that on the new board, as in ``after.pour_areas``; 0 when it is gone.
        percent: the share it keeps, rounded down.
    """

    net: str
    before: float
    after: float
    percent: float


class GroupLostData(BaseModel, frozen=True):
    """What a group of the user's held on the board before and holds no longer.

    Attributes:
        name: the group's name; ``""`` for an unnamed one.
        uuid: its UUID.
        left: whether it still has members, is empty, or is off the board.
        tracks: how many tracks it lost, arcs among them.
        vias: how many vias.
        groups: how many groups that were inside it.
        others: how many items of any other kind.
    """

    name: str
    uuid: str
    left: GroupLeft
    tracks: int
    vias: int
    groups: int
    others: int


class RedrawData(BaseModel, frozen=True):
    """What drawing a board's tracks anew came to.

    Attributes:
        board: the board.
        nets: the nets drawn.
        kept: the copper of drawn nets and of the others that stayed, by net and reason.
        removed: the tracks and vias taken away.
        added: the tracks and vias of the new board that the old one did not have.
        ground_tracks_removed: how many of the removed tracks were a ground's; its pours join its pads.
        one_sided: the grounds whose tracks and vias stayed because they are not poured on both sides.
        teardrops_removed: teardrops that went with their track or via.
        widths: each net that should have a width, or was drawn narrower than its tracks were.
        ground_ways: the grounds that got ways of their own because the pours left pads apart.
        roomy_pads: the pads the other nets were kept further off, so that their relief spokes fit or, on a ground
            poured on one side, the pour reaches them at all.
        ground_vias: the ground vias laid, by net and reason.
        ground_lattice: the step of the lattice the board's ground vias stood in and the new ones are laid in, mm:
            how far apart two vias of one row stand. Every second row is moved by half a step and lies half a step
            further on, so the nearest neighbours are a step / sqrt(2) apart, a square lattice turned by 45 degrees.
            ``None`` when the board had no lattice, a row along an edge or rings alone being none; then only the vias
            that join the pours are laid.
        arcs: the bends made round.
        angular: the bends no arc fits in.
        drawings: how many drawings were made.
        without_way: the nets the best drawing has no way for.
        touching: the pairs of nets whose tracks still touch in it.
        before: the board as it was.
        after: the best new board; ``None`` when no drawing was whole.
        shrunk_pours: the ground pours of it that keep less than 95 % of the area they had. What keeps a board from
            being written is the area of all of them together, so a small one can give up more.
        new_errors: the errors of it that the board had not between the same items, each with its items. On a written
            board they are of types it had as many of before; every track drawn anew is another item.
        narrow_gaps: the narrow gaps of the new board, the narrowest first.
        slanted_pads: where a new board's track leaves its pad at an angle.
        slanted_branches: where a branch of it is not at 90 degrees.
        groups_lost: what the user's own groups lost by the write; their copper stays, so there is usually nothing.
        not_written: why nothing was written; empty when the board was.
        write: the write, or the one the guard refused after the run; ``None`` when none was tried.
        seconds: wall time.
    """

    board: str
    nets: list[str]
    kept: list[KeptData]
    removed: CopperCount
    added: CopperCount
    ground_tracks_removed: int
    one_sided: list[str]
    teardrops_removed: int
    widths: list[NetWidth]
    ground_ways: list[str]
    roomy_pads: list[str]
    ground_vias: list[PlacedVias]
    ground_lattice: float | None
    arcs: int
    angular: int
    drawings: int
    without_way: list[str]
    touching: list[tuple[str, str]]
    before: BoardLook
    after: BoardLook | None
    shrunk_pours: list[ShrunkPourData]
    new_errors: list[str]
    narrow_gaps: list[GapData]
    slanted_pads: list[SpotData]
    slanted_branches: list[SpotData]
    groups_lost: list[GroupLostData]
    not_written: str
    write: WriteData | None
    seconds: float


# --- the request


def _wanted(
    text: str, project: str | None, request: RedrawInput, known: KnownOfBoard, *, drawn: Collection[str]
) -> dict[str, SupplyWidth]:
    """The width each supply net that is drawn should have, each that stood wider, and each the request gives one.

    None is below the board's least track width, at which the net would be drawn all the same.
    """
    least = board_minimums(project).get("min_track_width", 0.0)
    for net, width in request.widths.items():
        if width < least:
            raise InputError(
                f"the width {width:g} for {net} is below the board's least track width, {least:g} mm: "
                f"{_WIDTHS} takes {least:g} to {WIDEST_TRACK:g} mm"
            )
    board = read_board(text)
    usual = supply_widths(text, project, roles=derive_roles(board, given=known.roles), caps=WidthCaps())
    wanted = {net: usual[net] for net in drawn if net in usual}
    wanted |= _as_they_stood(known.stood, wanted, _own_widths(board, project, drawn))
    for net, width in request.widths.items():
        narrow = usual[net].narrow if net in usual else width
        wanted[net] = SupplyWidth(width, min(width, narrow))
    return {net: SupplyWidth(max(least, one.wanted), max(least, one.narrow)) for net, one in wanted.items()}


def _own_widths(board: BoardGeometry, project: str | None, nets: Iterable[str]) -> dict[str, float]:
    """The width each of ``nets`` is drawn at when nobody asks for one: that of its tracks, else of its class."""
    classes = net_clearances(project)
    today = stood_widths(board, classes).tracks
    return {net: today.get(net) or classes.track_width(net) or USUAL_WIDTH for net in nets}


def _as_they_stood(
    stood: StoodWidths, wanted: Mapping[str, SupplyWidth], own: Mapping[str, float]
) -> dict[str, SupplyWidth]:
    """Those of the nets in ``own`` that stood wider than they would be drawn, with that width.

    What a net falls back to when the nets get into each other's way is what it would have been without.
    """
    without = {net: wanted.get(net) or SupplyWidth(width, width) for net, width in own.items()}
    raised = stood.raised(own, lambda net: without[net].wanted)
    return {net: SupplyWidth(width, without[net].narrow) for net, width in raised.items()}


def _wide_grounds(plan: RedrawPlan, stood: StoodWidths) -> dict[str, float]:
    """The grounds whose tracks stood wider than their classes make a way between their pads, with that width."""
    classes = net_clearances(plan.project)
    return stood.raised(plan.grounds, lambda net: classes.track_width(net) or USUAL_WIDTH)


def _plan(pcb: Path, text: str, request: RedrawInput, known: KnownOfBoard) -> RedrawPlan:
    """What the run needs to know, the request checked against the board."""
    project = project_text(pcb)
    nets = tuple(dict.fromkeys(request.nets))
    try:
        kept = kept_copper(text, nets, project=project)
    except RedrawError as error:
        if error.reason is not RedrawReason.UNKNOWN_NET:
            raise
        raise RedrawError(error.reason, f"{error} (--net, MCP request.nets)") from error
    plan = RedrawPlan(
        pcb=pcb,
        text=text,
        project=project,
        rules=RedrawRules(via=request.via_price),
        nets=nets,
        wanted=_wanted(text, project, request, known, drawn=kept.drawn),
        grounds=ground_pour_nets(read_board(text)),
        kept=kept,
    )
    plan = replace(plan, wide_grounds=_wide_grounds(plan, known.stood))
    try:
        plan.problem(plan.widths, DrawingAsks())  # a board that cannot be drawn is refused before the router is built
    except RedrawError as error:
        if error.reason not in {RedrawReason.UNKNOWN_NET, RedrawReason.NOT_DRAWN}:
            raise
        # the nets to draw are known to be the board's by now, so only a width can name one that is not drawn
        raise RedrawError(error.reason, f"{error} (--width, MCP request.widths)") from error
    return plan


# --- what the caller is told


def _kept(kept: KeptCopper) -> list[KeptData]:
    together: dict[tuple[str, KeepReason], list[TrackView | ViaView]] = {}
    for one in kept.kept:
        together.setdefault((one.view.net, one.reason), []).append(one.view)
    return [
        KeptData(
            net=net,
            reason=reason,
            tracks=len(tracks := [view for view in views if isinstance(view, TrackView)]),
            vias=len(views) - len(tracks),
            widths=sorted({track.width for track in tracks}),
        )
        for (net, reason), views in sorted(together.items(), key=lambda item: (item[0][0], item[0][1].value))
    ]


def _counted(text: str) -> CopperCount:
    board = read_board(text)
    return CopperCount(tracks=len(board.tracks), vias=len(board.vias))


def _look(plan: RedrawPlan, board: FilledBoard) -> tuple[BoardLook, TrackFigures]:
    seen = track_figures(read_board(board.text))
    look = BoardLook(
        signal_vias=seen.vias,
        length=seen.length,
        length_back=seen.length_back,
        longest_45=seen.longest_45,
        narrow_gaps=len(seen.gaps),
        slanted_pads=len(seen.slanted_pads),
        slanted_branches=len(seen.slanted_branches),
        pour_areas={net: round(pour.area, 1) for net, pour in board.pours(plan.grounds).items()},
        state=board.state,
    )
    return look, seen


def _widths(plan: RedrawPlan, best: Candidate) -> list[NetWidth]:
    """The nets of ``best`` with a width they should have, and those drawn narrower than their tracks were."""
    if best.made is None:
        return []
    wanted = {**best.asked, **plan.widths}
    return [
        NetWidth(
            net=net,
            wanted=wanted[net],
            drawn=one.copper.net.width,
            reached=one.reached,
            necks=[_neck(neck) for neck in one.necks],
            given_back=best.made.widened.given_back.get(net, ""),
        )
        for one in best.made.widened.nets
        if (net := one.copper.net.name) in plan.wanted or one.copper.net.width < best.asked[net]
    ]


def _neck(neck: Neck) -> NeckData:
    return NeckData(
        layer=neck.layer,
        x=round(neck.start.x, _DIGITS),
        y=round(neck.start.y, _DIGITS),
        end_x=round(neck.end.x, _DIGITS),
        end_y=round(neck.end.y, _DIGITS),
        length=round(neck.length, _DIGITS),
        width=neck.width,
        obstacle=neck.obstacle,
    )


def _gap(gap: Gap) -> GapData:
    return GapData(net=gap.net, layer=gap.layer, other=gap.other, gap=gap.gap, x=gap.x, y=gap.y)


def _spot(spot: Spot) -> SpotData:
    return SpotData(net=spot.net, layer=spot.layer, x=spot.x, y=spot.y)


def _shrunk(before: BoardLook, after: BoardLook) -> list[ShrunkPourData]:
    return [
        ShrunkPourData(net=one.net, before=one.before, after=one.after, percent=one.percent)
        for one in shrunk_pours(before.pour_areas, after.pour_areas, keep=DEFAULT_KEEP)
    ]


def _lost(loss: GroupLoss) -> GroupLostData:
    return GroupLostData(
        name=loss.name,
        uuid=loss.uuid,
        left=loss.left,
        tracks=loss.tracks,
        vias=loss.vias,
        groups=loss.groups,
        others=loss.others,
    )


def _data(plan: RedrawPlan, best: Candidate, drawings: int) -> RedrawData:
    kept, made = plan.kept, best.made
    left, new = _counted(kept.text), _counted(made.board.text if made else kept.text)
    before = _look(plan, plan.before)[0]
    after, seen = _look(plan, made.board) if made else (None, None)
    taken = [one.view for one in kept.taken]
    gone = [view for view in taken if isinstance(view, TrackView)]
    return RedrawData(
        board=str(plan.pcb),
        nets=list(kept.drawn),
        kept=_kept(kept),
        removed=CopperCount(tracks=len(gone), vias=len(taken) - len(gone)),
        added=CopperCount(tracks=new.tracks - left.tracks, vias=new.vias - left.vias),
        ground_tracks_removed=sum(track.net in kept.relaid for track in gone),
        one_sided=list(kept.one_sided),
        teardrops_removed=sum(drop.stays is None for drop in kept.teardrops),
        widths=_widths(plan, best),
        ground_ways=sorted(best.asks.links),
        roomy_pads=sorted(f"{pad.reference}.{pad.number}" for pad in best.asks.room),
        ground_vias=list(made.placed) if made else [],
        ground_lattice=plan.lattice.step,
        arcs=made.rounded.rounded if made else 0,
        angular=len(made.rounded.left) if made else 0,
        drawings=drawings,
        without_way=list(best.missing),
        touching=list(best.touching),
        before=before,
        after=after,
        shrunk_pours=_shrunk(before, after) if after else [],
        new_errors=other_errors(plan.before.checked, made.board.checked) if made else [],
        narrow_gaps=[_gap(gap) for gap in seen.gaps] if seen else [],
        slanted_pads=[_spot(spot) for spot in seen.slanted_pads] if seen else [],
        slanted_branches=[_spot(spot) for spot in seen.slanted_branches] if seen else [],
        groups_lost=[],
        not_written=best.not_written,
        write=None,
        seconds=0.0,
    )


def _thinned(plan: RedrawPlan, made: MadeBoard) -> tuple[Skipped, ...]:
    """The grounds that lost many of their loose vias and got few back, as where no lattice was recognised in them."""
    views = (one.view for one in plan.kept.taken)
    taken = Counter(view.net for view in views if isinstance(view, ViaView) and view.net in plan.kept.relaid)
    laid: Counter[str] = Counter()
    for some in made.placed:
        laid[some.net] += some.vias
    return tuple(
        Skipped(
            what=f"ground vias of {shown_name(net)}",
            reason=f"{laid[net]} laid for {count} taken away: only a lattice that is recognised is laid again "
            "(data.ground_lattice); board ground-vias --spacing MM lays one",
        )
        for net, count in sorted(taken.items())
        if is_thinned(count, laid[net])
    )


def redraw_board_tracks(
    board: str | Path,
    request: RedrawInput | None = None,
    *,
    settings: KrtSettings,
    force: bool = False,
    known: KnownOfBoard | None = None,
) -> Outcome:
    """Take the tracks of a routed board away and draw them anew, all at once.

    Args:
        board: the routed ``.kicad_pcb``.
        request: the nets, the widths and the price of a via; every net at its usual width by default.
        settings: where the router build is; it is built when it is missing.
        force: write over uncommitted changes (a ``.bak`` keeps them); never past a KiCad lock, and never over a
            change made while the command ran.
        known: what the caller knows that the board does not tell; nothing by default.

    It takes minutes: a run makes up to five drawings of a few minutes each, 6 to 13 minutes in all on boards of about
    50 parts on a busy computer.

    The answer is ``yes`` when the board was written; ``no`` when a net has no way, the new board is worse than the old
    one (``not_written`` says how) or the write was refused.

    Raises:
        InputError: ``board`` is missing or no ``.kicad_pcb``, a block group of it is broken, or a width is below the
            board's least.
        ValueError: ``known.roles`` name a part the board does not have.
        RedrawError: the board cannot be drawn (more than two copper layers, no outline, too large), a net was named
            that it does not have, or a width given for one that is not drawn.
        BoardFileError, BoardGeometryError: the file is not a whole board.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built, or was without the engine.
        ToolError: the engine died, ran past its time or gave no usable answer.
        KicadCliError, ReportError: a refill or a DRC could not run or be read.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    read = BoardAsRead(pcb)
    skipped = require_intact_groups(read.text, None)
    plan = _plan(pcb, read.text, request or RedrawInput(), known or KnownOfBoard())
    installation = provision(settings).installation
    if installation.drawing_problem is not None:
        raise KrtBuildError(f"this router cannot draw a board's tracks anew: {installation.drawing_problem}")
    pencil = Pencil(installation)
    best = redraw(plan, pencil)
    data = _data(plan, best, pencil.drawings)
    if best.made is None or best.not_written:
        told = data.model_copy(update={"seconds": seconds_since(started)})
        return Outcome(command=_COMMAND, answer=Answer.NO, data=told, skipped=skipped)
    skipped = (*skipped, *_thinned(plan, best.made))
    wrote = write_board(read, best.made.board.text.encode("utf-8"), force=force)
    update = {
        "groups_lost": [_lost(loss) for loss in wrote.lost],
        "not_written": wrote.not_written,
        "write": wrote.data,
        "seconds": seconds_since(started),
    }
    answer = Answer.YES if wrote.written else Answer.NO
    return Outcome(
        command=_COMMAND, answer=answer, data=data.model_copy(update=update), skipped=(*skipped, *wrote.skipped)
    )
