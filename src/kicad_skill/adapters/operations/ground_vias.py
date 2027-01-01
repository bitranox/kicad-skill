"""Lay the ground vias of a board anew: a row along the edge, an even lattice, rings round the screw holes.

The old ground vias nobody needs where they are go first (:func:`~kicad_skill.domain.pcb.ground_vias.old_ground_vias`
says which stay). Then come the rings (:mod:`~kicad_skill.domain.pcb.screw_rings`) and the lattice
(:mod:`~kicad_skill.domain.pcb.ground_lattice`), KiCad fills the zones, and a new via the fill does not hold on both
sides goes again. A point of a signal track still far from every ground via gets one more where there is room
(:mod:`~kicad_skill.domain.pcb.track_ways`). Last, a piece of a pour that nothing joins gets a via into the rest of it
(:mod:`~kicad_skill.domain.pcb.stitch`).

**The board is written only when it stays as good**: no more DRC errors of any type, unconnected items
or holes too near each other than before, each ground's pour in no more pieces without its tracks, and every routed
block whole (:func:`worse`). KiCad has the last word, so what the places cannot know (copper drawings, the rules of a
``.kicad_dru``, the clearance of a single pad) is judged there.

**A second run changes no place.** What stands before the places are chosen must be the same both times, so no new via
is put where the next run would let it stay: the lattice keeps out of heat zones and off the ends of ground tracks, and
a joining via does so where it can.

``remove`` takes the free vias and the rings away and lays nothing but the joining vias, so the ground tracks can be
routed again. The tracks a ring took away do not come back.
"""

from __future__ import annotations

import re
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, Field, StringConstraints

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import project_text, read_text
from kicad_skill.adapters.operations.block_guard import blocks_not_whole, require_intact_groups
from kicad_skill.adapters.operations.board_errors import CheckedBoard, more_of_a_type, other_errors
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.pour_check import PourCheckData, check_pours, ground_pour_nets
from kicad_skill.adapters.operations.results import (
    Answer,
    Outcome,
    RefusedData,
    Skipped,
    WriteData,
    seconds_since,
    write_data,
)
from kicad_skill.adapters.operations.routing import drc_summary, stage_to_compare
from kicad_skill.adapters.operations.routing_results import DrcSummary
from kicad_skill.domain.pcb.block_copper import without_vias
from kicad_skill.domain.pcb.block_judge import starved_pads
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import Circle, LatticeRules, ViaRoom, ViaSize, lattice_points, lattice_rules
from kicad_skill.domain.pcb.ground_vias import (
    OldVias,
    PourFill,
    StayReason,
    ViaReason,
    heat_zones,
    hole_density,
    in_heat_zone,
    old_ground_vias,
    track_ends,
    unheld_vias,
    via_body,
    via_minimum,
)
from kicad_skill.domain.pcb.keep_clear import on_layer
from kicad_skill.domain.pcb.net_gaps import net_gaps
from kicad_skill.domain.pcb.net_islands import parted_places
from kicad_skill.domain.pcb.owned_groups import ClearedBoard, numbered, used_ids
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.screw_rings import (
    Cause,
    CauseKind,
    LeftOut,
    RingPlan,
    RingReason,
    RingRules,
    ScrewHoles,
    cleared_rings,
    is_ring_group,
    ring_items,
    screw_holes,
    with_rings,
    without_asking,
)
from kicad_skill.domain.pcb.standing_rings import rings_of_others
from kicad_skill.domain.pcb.stitch import StitchRules, stitch_points
from kicad_skill.domain.pcb.track_ways import FAR, far_track_places, track_way
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, insert_items, with_islands_kept
from kicad_skill.domain.routing.raw_names import board_names, with_raw_nets
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.pcb.found_lattice import FoundLattice
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.polygon import Point, Polygon
    from kicad_skill.domain.pcb.screw_rings import Ring, ScrewHole
    from kicad_skill.domain.pcb.standing_rings import StandingRing

__all__ = [
    "DroppedVia",
    "GroundViasData",
    "GroundViasInput",
    "GroundViasState",
    "LaidVias",
    "PlacedVias",
    "RingData",
    "RingLeftOut",
    "ScrewHoleData",
    "TrackWayData",
    "ground_state",
    "lay_again",
    "place_ground_vias",
    "worse",
]

_COMMAND = "board ground-vias"
_HOLES = "hole_to_hole"
#: Sets the UUIDs of these vias apart from another command's.
_SPACE = "kicad_skill:ground-vias"
#: From this many holes per square metre some fabs charge extra.
MANY_HOLES = 150_000
_MAX_NAMES = 500
_VIA = re.compile(r"([0-9]{1,3}(?:\.[0-9]{1,6})?)/([0-9]{1,3}(?:\.[0-9]{1,6})?)")
_ON_END = 1e-3  # as near a track's end as no via's copper may come, mm

_Name = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class GroundViasInput(BaseModel, frozen=True, extra="forbid"):
    """What one run is asked for.

    Attributes:
        nets: the ground nets to lay vias for; every ground with a pour when there is none. The vias and the rings of
            the others stay as they are then.
        spacing: the step of the edge row and the lattice, mm; 2.5 when left out.
        via: the via as ``SIZE/DRILL`` in mm (``0.6/0.3``); that one, or the board's smallest, when left out.
        rings: put rings round the screw holes.
        holes: parts whose holes get a ring too, plated ones included.
        remove: take the free vias and the rings away and lay only the vias that join a pour's pieces.
    """

    nets: tuple[_Name, ...] = Field(default=(), max_length=_MAX_NAMES)
    spacing: float | None = Field(default=None, gt=0, le=1000, allow_inf_nan=False)
    via: str | None = Field(default=None, max_length=40)
    rings: bool = True
    holes: tuple[_Name, ...] = Field(default=(), max_length=_MAX_NAMES)
    remove: bool = False


class NetVias(BaseModel, frozen=True):
    """How many vias of one net."""

    net: str
    vias: int


class StandingVias(BaseModel, frozen=True):
    """How many ground vias of the board stayed for one reason."""

    reason: StayReason
    vias: int


class PlacedVias(BaseModel, frozen=True):
    """How many new vias one net has for one reason."""

    net: str
    reason: ViaReason
    vias: int


class DroppedVia(BaseModel, frozen=True):
    """A place whose via went again, since the filled pour did not hold it on both sides."""

    net: str
    reason: ViaReason
    x: float
    y: float


class ScrewHoleData(BaseModel, frozen=True):
    """A hole a screw may go through: its part, its pad's number and net, where it is and how wide, mm."""

    part: str
    number: str
    net: str
    x: float
    y: float
    diameter: float


class RingData(BaseModel, frozen=True):
    """One ring.

    Attributes:
        hole: the hole it is round.
        net: the ground it is on.
        vias: its new vias on the board made.
        lost: vias of the full ring that found no room, or that the pour did not hold.
        standing: vias of the full ring that stood there already.
        tracks_removed: ground tracks taken away under it.
        openings: openings of the solder mask that are yours and reach into it; they stay.
    """

    hole: ScrewHoleData
    net: str
    vias: int
    lost: int
    standing: int
    tracks_removed: int
    openings: list[str]


class RingLeftOut(BaseModel, frozen=True):
    """A screw hole that got no ring, why, and the copper to blame where there is some.

    A hole with the ring of a ground nobody asked for is one of them (``other-ground``): that ring stays as it is.
    """

    hole: ScrewHoleData
    reason: RingReason
    cause: str


class GroundViasState(BaseModel, frozen=True):
    """How good a board is, its zones refilled.

    Attributes:
        drc: KiCad's DRC of it.
        hole_to_hole: holes nearer to each other than the board's rule, of any severity.
        starved: pads whose thermal relief has too few spokes, ``REF.PAD``, of any severity.
        pour_splits: for each ground how many extra pieces its pour is in without its tracks (``board pour-check``).
    """

    drc: DrcSummary
    hole_to_hole: int
    starved: list[str]
    pour_splits: dict[str, int]


class TrackWayData(BaseModel, frozen=True):
    """The ways from the signal tracks to the next ground via or plated ground pad, mm.

    Attributes:
        median: the middle one.
        worst: the longest, on a track of ``net`` at ``x``, ``y``.
        far_from: a point of a track further than this from any is far.
        far_mm: the length of signal track that is far. On the board made that is where no place was found for a via,
            on a raster of 0.05 mm.
    """

    median: float
    worst: float
    net: str
    x: float
    y: float
    far_from: float
    far_mm: float


class GroundViasData(BaseModel, frozen=True):
    """What ``board ground-vias`` did.

    Attributes:
        board: the board file.
        grounds: the ground nets it laid vias for.
        via: the via, ``SIZE/DRILL`` in mm.
        removed: the old vias taken away, by net, the vias of earlier rings among them: each of ``grounds``, and any
            other net that lost one.
        standing: how many vias of these grounds stayed, by reason.
        placed: the new vias of the board made, by net and reason.
        dropped: the places given up again because the filled pour did not hold them.
        rings: the rings round screw holes.
        rings_left_out: the screw holes without one of this run, and why.
        other_holes: holes wide enough for a screw that get a ring only when their part is named. One with a wide plated
            pad on the ground net needs none.
        before: the board as it was.
        after: the board made.
        new_errors: the errors of the board made that the board had not between the same items, each with its items.
            On a written board they are of types it had as many of before.
        way_before: from the signal tracks to the ground vias on the board as it was; ``None`` without either.
        way_after: the same on the board made.
        holes: the drilled holes of the board made, vias and pads.
        holes_per_m2: the same per square metre of the board.
        notes: what to know or decide about the result.
        not_written: why the board was not written; ``""`` when it was.
        write: the write, or the one the guard refused after the run; ``None`` when none was tried.
        seconds: how long it took.
    """

    board: str
    grounds: list[str]
    via: str
    removed: list[NetVias]
    standing: list[StandingVias]
    placed: list[PlacedVias]
    dropped: list[DroppedVia]
    rings: list[RingData]
    rings_left_out: list[RingLeftOut]
    other_holes: list[ScrewHoleData]
    before: GroundViasState
    after: GroundViasState
    new_errors: list[str]
    way_before: TrackWayData | None
    way_after: TrackWayData | None
    holes: int
    holes_per_m2: int
    notes: list[str]
    not_written: str
    write: WriteData | None
    seconds: float


def worse(before: GroundViasState, after: GroundViasState, *, new: str = "the new vias") -> str:
    """Why a board that is ``after`` must not replace one that was ``before``; ``""`` when it may.

    ``new`` is what the sentence blames.
    """
    counts = (
        ("unconnected items", before.drc.unconnected, after.drc.unconnected),
        ("holes too near each other", before.hole_to_hole, after.hole_to_hole),
        *(
            (f"splits in the pour of {net}", before.pour_splits.get(net, 0), now)
            for net, now in after.pour_splits.items()
        ),
    )
    more = [f"{now} {what}, the board had {was}" for what, was, now in counts if now > was]
    more += more_of_a_type(_but_holes(before.drc.errors_by_type), _but_holes(after.drc.errors_by_type))
    return f"{new} leave {'; '.join(more)}" if more else ""


def _but_holes(errors: Mapping[str, int]) -> dict[str, int]:
    """``errors`` without the holes too near each other, which are counted of any severity."""
    return {kind: count for kind, count in errors.items() if kind != _HOLES}


# --- the request


@dataclass(frozen=True)
class _Run:
    """What a run knows before it changes anything.

    ``keeps_rings``: those of an earlier run stay as they are. ``others``: the grounds with a pour nobody asked for,
    and ``theirs``: the rings that are not of a ground asked for; both empty when every ground is.
    """

    pcb: Path
    text: str
    grounds: tuple[str, ...]
    rules: LatticeRules
    holes: ScrewHoles
    request: GroundViasInput
    notes: tuple[str, ...] = ()
    keeps_rings: bool = False
    others: tuple[str, ...] = ()
    theirs: tuple[StandingRing, ...] = ()


def _via_size(written: str) -> ViaSize:
    match = _VIA.fullmatch(written)
    if match is None:
        raise InputError(f"the via is SIZE/DRILL in mm, such as 0.6/0.3, got {written!r}")
    try:
        return ViaSize(float(match[1]), float(match[2]))
    except ValueError as exc:
        raise InputError(str(exc)) from exc


def _chosen_via(written: str | None, project: str | None) -> tuple[ViaSize, tuple[str, ...]]:
    """The via to place, and what to say of it."""
    least = via_minimum(project)
    if written is not None:
        via = _via_size(written)
        if short := least.short(via):
            raise InputError(f"the via {written} is smaller than the board's rules allow: {short}")
        return via, ()
    usual = ViaSize()
    via = least.raised(usual)
    told = f"the via is {_shown(via)}, the smallest the board's rules allow: {least.short(usual)}"
    return via, (told,) if via != usual else ()


def _shown(via: ViaSize) -> str:
    return f"{via.diameter:g}/{via.drill:g}"


def _lattice_rules(request: GroundViasInput, project: str | None, via: ViaSize) -> LatticeRules:
    usual = replace(lattice_rules(project), via=via)
    spacing = usual.step if request.spacing is None else request.spacing
    least = max(usual.apart, usual.between(request.nets))
    if request.spacing is not None and spacing < least:
        raise InputError(f"the spacing is at least {least:g} mm with this via on this board, got {spacing:g}")
    return replace(usual, step=max(spacing, least))


def _refuse_mixed(request: GroundViasInput) -> None:
    """Refuse options that say nothing together."""
    placing = {"spacing": request.spacing is not None, "no rings": not request.rings, "hole": bool(request.holes)}
    if request.remove and (given := [name for name, is_given in placing.items() if is_given]):
        raise InputError(f"remove lays no lattice and no rings: leave out {', '.join(given)}")
    if request.holes and not request.rings:
        raise InputError("a hole is named for a ring, and no rings are asked for: leave one of the two out")


def _grounds(board: BoardGeometry, asked: Sequence[str]) -> tuple[str, ...]:
    """The grounds to lay vias for, each poured on both outer layers."""
    pads = {pad.net for fp in board.footprints for pad in fp.pads}
    on_board = pads | {item.net for item in (*board.zones, *board.tracks, *board.vias)} - {""}
    if unknown := sorted(set(asked) - on_board):
        raise InputError(f"the board has no net {', '.join(unknown)}")
    pours = [zone for zone in board.zones if zone.is_pour and zone.polygons]
    poured = {zone.net for zone in pours}
    grounds = tuple(sorted(set(asked))) or tuple(net for net in ground_pour_nets(board) if net in poured)
    if not grounds:
        raise InputError(
            "the board has no ground net with a pour: pour one on both outer layers first (route all does)"
        )
    bare = [
        f"{net} on {layer}"
        for net in grounds
        for layer in COPPER_LAYERS
        if not any(zone.net == net and on_layer(zone.layers, layer) for zone in pours)
    ]
    if bare:
        raise InputError(
            f"a ground via needs the pour of its net on both outer layers; there is none of {', '.join(bare)}"
        )
    return grounds


def _screw_holes(text: str, board: BoardGeometry, request: GroundViasInput, rules: LatticeRules) -> ScrewHoles:
    """The holes to lay a ring round: a hole that has one of an earlier run by name wants it again."""
    if request.remove or not request.rings:
        return ScrewHoles()
    ring_rules = RingRules(lattice=rules)
    holes = screw_holes(board, ring_rules, (*request.holes, *without_asking(text, board, ring_rules)))
    if holes.not_found:
        raise InputError(f"no part with a hole for a screw (2 mm or more): {', '.join(holes.not_found)}")
    return holes


def _prepared(pcb: Path, text: str, request: GroundViasInput) -> _Run:
    """Everything that can be refused is refused here, before KiCad runs."""
    _refuse_mixed(request)
    board = read_board(text)
    if board.outline is None:
        raise InputError("the board has no closed outline on Edge.Cuts, so no via can keep its distance to the edge")
    project = project_text(pcb)
    via, notes = _chosen_via(request.via, project)
    rules = _lattice_rules(request, project, via)
    grounds, holes = _grounds(board, request.nets), _screw_holes(text, board, request, rules)
    run = _Run(pcb, text, grounds, rules, holes, request, notes)
    if not request.nets:
        return run
    poured = ground_pour_nets(board)
    others = tuple(net for net in poured if net not in grounds)
    return replace(run, others=others, theirs=rings_of_others(text, board, grounds, {*poured, *grounds}))


# --- laying


@dataclass(frozen=True)
class _New:
    """A new via: its net, what it is for and where it is."""

    net: str
    reason: ViaReason
    at: Point


@dataclass
class _Laid:
    """The board as far as it is made: its text, rings, new vias by UUID, the old ones, and the new ones given up.

    ``stood``: how many vias of each net were left before any was laid.
    """

    text: str
    plan: RingPlan
    new: dict[str, _New]
    old: OldVias
    left_group: tuple[str, ...]
    stood: Counter[str]
    dropped: list[_New] = field(default_factory=list["_New"])


def _bared(run: _Run, cleared: str, holes: Sequence[ScrewHole]) -> tuple[str, RingPlan, OldVias]:
    """``cleared`` without its free ground vias, the rings that then find room, and which vias went and stayed.

    A ring takes ground tracks away, and a via such a track ended on is free then too, so it looks again until no
    further track goes.
    """
    gone: frozenset[str] = frozenset()
    while True:
        old = old_ground_vias(cleared, run.grounds, gone_tracks=gone, hole_gaps=run.rules.hole_gaps)
        bare = without_vias(cleared, old.free)
        rules = RingRules(lattice=run.rules)
        plan = ring_items(bare, holes, run.grounds, rules, others=run.others) if holes else RingPlan()
        now = gone | {track.uuid for ring in plan.rings for track in ring.tracks}
        if now == gone:
            return bare, plan, old
        gone = now


def _with_new(text: str, wanted: Iterable[_New], via: ViaSize) -> tuple[str, dict[str, _New]]:
    """The board ``text`` with the vias ``wanted`` on it, and each by its UUID."""
    vias = list(wanted)
    bodies = with_raw_nets((via_body(one.at, one.net, via) for one in vias), text)
    items = numbered(bodies, used_ids(text), space=_SPACE)
    return insert_items(text, items.values()) if items else text, dict(zip(items, vias, strict=True))


def _start(run: _Run, holes: Sequence[ScrewHole]) -> _Laid:
    """The board with the old vias gone, the rings and the lattice on it, not filled yet."""
    theirs = frozenset[str]().union(*(ring.items for ring in run.theirs))
    cleared = ClearedBoard(run.text) if run.keeps_rings else cleared_rings(run.text, theirs)
    bare, plan, old = _bared(run, cleared.text, holes)
    # drawing none would empty the groups of those that stay
    ringed = bare if run.keeps_rings else with_rings(bare, plan)
    places = [] if run.request.remove else _lattice(run, ringed, plan)
    text, new = _with_new(ringed, places, run.rules.via)
    return _Laid(text, plan, {**_new_ring_vias(bare, ringed, plan), **new}, old, cleared.left_group, _via_count(bare))


def _new_ring_vias(bare: str, ringed: str, plan: RingPlan) -> dict[str, _New]:
    """The vias of the rings of ``plan`` by the UUIDs they have on ``ringed``."""
    if not plan.rings:
        return {}
    stood, asked = used_ids(bare), {(at.x, at.y): ring.net for ring in plan.rings for at in ring.vias}
    vias = [item for item in copper_items(ringed) if item.kind is CopperKind.VIA]
    pairs = zip(vias, read_board(ringed).vias, strict=True)
    return {
        item.uuid: _New(view.net, ViaReason.RING, view.position)
        for item, view in pairs
        if item.uuid not in stood and (view.position.x, view.position.y) in asked
    }


def _lattice(run: _Run, ringed: str, plan: RingPlan) -> list[_New]:
    """The places along the edge, in the lattice and beside signal vias that the next run finds again."""
    board = read_board(ringed)
    avoid = _kept_free(run, board, plan)
    heat = heat_zones(ringed, board)
    return [
        _New(place.net, ViaReason(place.reason.value), place.at)
        for place in lattice_points(board, run.grounds, run.rules, avoid)
        if not in_heat_zone(place.at, place.net, heat)
    ]


def _kept_free(run: _Run, board: BoardGeometry, plan: RingPlan) -> tuple[Circle, ...]:
    """What no new via of the lattice or beside a track may touch: every ring, and the ends of the ground tracks."""
    ends = {at for held in track_ends(board.tracks, run.grounds).values() for at in held}
    theirs = (ring.circle for ring in run.theirs)
    return (*plan.avoid, *theirs, *(Circle(at, _ON_END) for at in sorted(ends, key=lambda p: (p.x, p.y))))


def _filled(run: _Run, text: str) -> tuple[str, DrcReport]:
    """``text`` as KiCad fills and saves it beside the board's project, and its DRC."""
    with tempfile.TemporaryDirectory(prefix="kicad_skill_vias_") as tmp:
        staged = stage_to_compare(run.pcb, Path(tmp), text)
        report = refill_and_check(staged)
        return read_text(staged), report


def _settle(run: _Run, laid: _Laid) -> DrcReport:
    """Fill the zones and take away what they do not hold, until every new via is held; KiCad's DRC of
    that. Each round but the last takes one via at least."""
    while True:
        laid.text, report = _filled(run, laid.text)
        loose = unheld_vias(laid.text, {uuid: one.net for uuid, one in laid.new.items()})
        if not loose:
            return report
        laid.dropped += [laid.new.pop(one.uuid) for one in loose]
        laid.text = without_vias(laid.text, loose)


def _serve_tracks(run: _Run, laid: _Laid, report: DrcReport) -> DrcReport:
    """Put a via near every far point of a signal track that has room for one; KiCad's DRC of the board after that.

    A place is taken where the pours hold a via on both sides once their loose islands count too, and where one side at
    least is no loose island now: the via joins the other to it, so KiCad fills it again. That takes one more fill. A
    via the next fill drops all the same is not asked for again, so this ends.
    """
    if not _track_places(run, laid, None):
        return report
    whole, _ = _filled(run, with_islands_kept(laid.text, run.grounds))
    possible = PourFill(whole, run.grounds)
    while places := _track_places(run, laid, possible):
        laid.text, new = _with_new(laid.text, places, run.rules.via)
        laid.new |= new
        report = _settle(run, laid)
    return report


def _track_places(run: _Run, laid: _Laid, possible: PourFill | None) -> list[_New]:
    """Places near far points of signal tracks; ``possible`` is the fill with its islands, ``None`` not to ask it."""
    board = read_board(laid.text)
    if board.outline is None:
        return []
    fill, heat = PourFill(laid.text, run.grounds), heat_zones(laid.text, board)
    dropped = {one.at for one in laid.dropped}

    def held(at: Point, net: str) -> bool:
        size = run.rules.via.diameter
        if at in dropped or in_heat_zone(at, net, heat) or not fill.layers(at, net, size):
            return False
        return possible is None or possible.holds(at, net, size)

    room = ViaRoom(board, board.outline, run.grounds, run.rules, _kept_free(run, board, laid.plan))
    return [_New(net, ViaReason.TRACK, at) for at, net in far_track_places(board, run.grounds, room, held)]


def _stitch_rules(rules: LatticeRules, net: str) -> StitchRules:
    """The joining via of ``net``, as far from pads and vias as the lattice's rules keep one from its own.

    It stands in the filled copper of ``net``, which KiCad keeps off every other net by the clearance of the two.
    """
    via = rules.via
    apart = max(rules.gaps.between(net, net), rules.pad_room, rules.hole_to_hole - (via.diameter - via.drill))
    return StitchRules(via_size=via.diameter, via_drill=via.drill, clearance=apart)


def _join(run: _Run, laid: _Laid) -> bool:
    """Put a via where a piece of a ground's pour is joined to nothing; whether there was one."""
    joined = False
    board = read_board(laid.text)
    ends = track_ends(board.tracks, run.grounds)
    heat = [area for zone in heat_zones(laid.text, board) for area in zone.polygons[:1]]
    for net in run.grounds:
        rules = _stitch_rules(run.rules, net)
        kept_off = [*heat, *(_dot(at) for at in ends.get(net, ()))]
        # a piece with room only where the next run would keep the via is joined there all the same
        for avoid in (kept_off, ()):
            points = stitch_points(laid.text, net, rules, avoid=avoid)
            laid.text, new = _with_new(laid.text, (_New(net, ViaReason.JOIN, at) for at in points), run.rules.via)
            laid.new |= new
            joined = joined or bool(new)
    return joined


def _dot(at: Point) -> Polygon:
    return Box(at.x - _ON_END, at.y - _ON_END, at.x + _ON_END, at.y + _ON_END).polygon()


def _lay(run: _Run) -> tuple[_Laid, DrcReport]:
    """The board with its new vias, filled by KiCad, and KiCad's DRC of it."""
    theirs = _holes_of_others(run)
    holes, apart = [hole for hole in run.holes.taken if hole not in {one.hole for one in theirs}], list(theirs)
    while True:
        laid = _start(run, holes)
        report = _settle(run, laid)
        if not run.request.remove:
            report = _serve_tracks(run, laid, report)
        if _join(run, laid):
            report = _settle(run, laid)
        parted = _parted_rings(laid)
        if not parted:
            left_out = sorted((*laid.plan.left_out, *apart), key=lambda one: (one.hole.centre.x, one.hole.centre.y))
            laid.plan = replace(laid.plan, left_out=tuple(left_out))
            return laid, report
        # each round takes a hole off the list
        holes = [hole for hole in holes if hole not in {one.hole for one in parted}]
        apart += parted


def _holes_of_others(run: _Run) -> list[LeftOut]:
    """The holes that would get a ring and have one of a ground nobody asked for."""
    return [
        LeftOut(hole, RingReason.OTHER_GROUND, Cause(CauseKind.RING, ring.net, hole.centre))
        for hole in run.holes.taken
        for ring in run.theirs
        if ring.is_round(hole.centre)
    ]


@dataclass(frozen=True)
class LaidVias:
    """A board after its ground vias were laid, filled by KiCad.

    Attributes:
        text: the board.
        report: KiCad's DRC of it.
        placed: the new vias, by net and reason.
    """

    text: str
    report: DrcReport
    placed: tuple[PlacedVias, ...]


def lay_again(pcb: Path, text: str, grounds: Sequence[str], lattice: FoundLattice) -> LaidVias:
    """Lay the ground vias of a board again as it had them; no file is written.

    The rings round the screw holes stay as they are, and no hole gets a new one. Without a lattice only the vias come
    that join a piece of a pour nothing else joins. A via keeps to each net the clearance their two classes ask for.

    Args:
        pcb: the board's file, for its name and the project files beside it.
        text: the board with its new tracks and without its loose ground vias.
        grounds: the grounds to lay them for, each poured on both outer layers.
        lattice: what :func:`~kicad_skill.domain.pcb.found_lattice.found_lattice` read from the board as it was.

    Raises:
        BoardFileError, BoardGeometryError: the text is not a whole board.
        KicadCliError, ReportError: the refill or the DRC could not run or be read.
    """
    project = project_text(pcb)
    via = via_minimum(project).raised(lattice.via or ViaSize())
    gaps = net_gaps(project, {shown: name for name, shown in board_names(text).items()})
    rules = replace(lattice_rules(project), via=via, gaps=gaps)
    step = max(lattice.step or rules.step, rules.apart, rules.between(grounds))
    request = GroundViasInput(rings=False, remove=lattice.step is None)
    run = _Run(pcb, text, tuple(grounds), replace(rules, step=step), ScrewHoles(), request, keeps_rings=True)
    laid, report = _lay(run)
    return LaidVias(laid.text, report, tuple(_counted(laid.new.values())))


def _parted_rings(laid: _Laid) -> list[LeftOut]:
    """The rings that took a track away whose ends the filled pour does not join."""
    found: list[LeftOut] = []
    for ring in laid.plan.rings:
        joints = [[(track.layer, at) for at in track.joints] for track in ring.tracks]
        parted = parted_places(laid.text, ring.net, joints) if joints else ()
        bad = next((track for track, is_parted in zip(ring.tracks, parted, strict=True) if is_parted), None)
        if bad is not None:
            cause = Cause(CauseKind.TRACK, ring.net, bad.joints[0])
            found.append(LeftOut(ring.hole, RingReason.TRACK_CARRIES, cause))
    return found


# --- judging


def ground_state(pcb: Path, text: str, report: DrcReport, grounds: Sequence[str]) -> GroundViasState:
    """How good the filled board ``text`` is, ``report`` being its DRC; its pours are judged beside ``pcb``'s files."""
    with tempfile.TemporaryDirectory(prefix="kicad_skill_vias_") as tmp:
        pours = check_pours(stage_to_compare(pcb, Path(tmp), text), nets=grounds).data
    splits = {one.net: one.splits for one in pours.nets} if isinstance(pours, PourCheckData) else {}
    return GroundViasState(
        drc=drc_summary(report),
        hole_to_hole=len(report.of_type(_HOLES)),
        starved=sorted(f"{ref}.{number}" for ref, number in starved_pads(report, read_board(text))),
        pour_splits=splits,
    )


# --- what the caller is told


def _counted(vias: Iterable[_New]) -> list[PlacedVias]:
    order = list(ViaReason)
    counts = Counter((one.net, one.reason) for one in vias)
    return [
        PlacedVias(net=net, reason=reason, vias=count)
        for (net, reason), count in sorted(counts.items(), key=lambda item: (item[0][0], order.index(item[0][1])))
    ]


def _hole_data(hole: ScrewHole) -> ScrewHoleData:
    x, y = round(hole.centre.x, 4), round(hole.centre.y, 4)
    return ScrewHoleData(part=hole.reference, number=hole.number, net=hole.net, x=x, y=y, diameter=hole.diameter)


def _ring_data(ring: Ring, laid: _Laid) -> RingData:
    stands = {(one.at.x, one.at.y) for one in laid.new.values() if one.reason is ViaReason.RING}
    vias = sum(1 for at in ring.vias if (at.x, at.y) in stands)
    return RingData(
        hole=_hole_data(ring.hole),
        net=ring.net,
        vias=vias,
        lost=ring.lost + len(ring.vias) - vias,
        standing=ring.standing,
        tracks_removed=len(ring.tracks),
        openings=list(ring.openings),
    )


def _via_count(text: str) -> Counter[str]:
    return Counter(via.net for via in read_board(text).vias)


def _removed(run: _Run, laid: _Laid) -> list[NetVias]:
    """The vias that went, for each ground of the run and every other net a cleared ring had vias of."""
    gone = _via_count(run.text) - laid.stood
    more = sorted(gone.keys() - set(run.grounds))
    return [NetVias(net=net, vias=gone[net]) for net in (*run.grounds, *more)]


def _way_data(board: BoardGeometry, grounds: Sequence[str]) -> TrackWayData | None:
    way = track_way(board, grounds)
    if way is None:
        return None
    return TrackWayData(
        median=round(way.median, 2),
        worst=round(way.worst, 2),
        net=way.net,
        x=round(way.at.x, 4),
        y=round(way.at.y, 4),
        far_from=FAR,
        far_mm=round(way.far, 1),
    )


def _notes(run: _Run, laid: _Laid, before: GroundViasState, after: GroundViasState, density: float) -> list[str]:
    notes = list(run.notes)
    if len(nets := sorted({*laid.plan.nets, *(ring.net for ring in run.theirs)})) > 1:
        grounds = " and ".join(nets)
        notes.append(f"the rings lie on {grounds}: a metal case screwed to them joins these grounds at the screws")
    if starved := sorted(set(after.starved) - set(before.starved)):
        notes.append(f"the relief of {', '.join(starved)} has fewer spokes than the board's rule asks for now")
    if run.theirs and (run.request.remove or not run.request.rings):
        kept = " and ".join(sorted({ring.net for ring in run.theirs}))
        notes.append(f"the rings on {kept} stay as they are: only {', '.join(run.grounds)} was asked for")
    if laid.left_group:
        notes.append(f"{len(laid.left_group)} items were taken out of a ring's group before; they stay as they are")
    if density > MANY_HOLES:
        notes.append(
            f"{density:,.0f} holes per square metre: some fabs charge extra above {MANY_HOLES:,}, a wider spacing"
            " leaves fewer"
        )
    return notes


def _data(run: _Run, laid: _Laid, before: GroundViasState, after: GroundViasState) -> GroundViasData:
    board = read_board(laid.text)
    count, density = hole_density(board)
    stays = Counter(one.reason for one in laid.old.stays)
    return GroundViasData(
        board=str(run.pcb),
        grounds=list(run.grounds),
        via=_shown(run.rules.via),
        removed=_removed(run, laid),
        standing=[StandingVias(reason=reason, vias=stays[reason]) for reason in StayReason if stays[reason]],
        placed=_counted(laid.new.values()),
        dropped=[DroppedVia(net=one.net, reason=one.reason, x=one.at.x, y=one.at.y) for one in laid.dropped],
        rings=[_ring_data(ring, laid) for ring in laid.plan.rings],
        rings_left_out=[
            RingLeftOut(hole=_hole_data(one.hole), reason=one.reason, cause=one.cause.message if one.cause else "")
            for one in laid.plan.left_out
        ],
        other_holes=[_hole_data(hole) for hole in run.holes.others],
        before=before,
        after=after,
        new_errors=[],
        way_before=_way_data(read_board(run.text), run.grounds),
        way_after=_way_data(board, run.grounds),
        holes=count,
        holes_per_m2=round(density),
        notes=_notes(run, laid, before, after, density),
        not_written="",
        write=None,
        seconds=0.0,
    )


def place_ground_vias(board: str | Path, request: GroundViasInput | None = None, *, force: bool = False) -> Outcome:
    """Take a board's loose ground vias away and lay them anew: along the edge, in a lattice, round the screw holes.

    Args:
        board: the routed ``.kicad_pcb``, its grounds poured on both outer layers.
        request: the nets, spacing, via, rings and holes, or that vias are only taken away; the usual ones by default.
        force: write over uncommitted changes (a ``.bak`` keeps them); never past a KiCad lock.

    The answer is ``yes`` when the board was written, or when its ground vias stand where they belong already; ``no``
    when the result was worse than the board (``not_written`` says how) or the write was refused.

    Raises:
        InputError: ``board`` is missing or no ``.kicad_pcb``, a block group of it is broken, it has no closed
            outline, a ground has no pour on an outer layer, or the request names what the board does not have, a via
            below its rules or options that exclude each other. Nothing ran then.
        BoardFileError, BoardGeometryError: the file is not a whole board.
        KicadCliError, ReportError: the refill or the DRC could not run or be read.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    read = BoardAsRead(pcb)
    text = read.text
    skipped = require_intact_groups(text, None)
    run = _prepared(pcb, text, request or GroundViasInput())
    before_text, before_report = _filled(run, text)
    before = ground_state(pcb, before_text, before_report, run.grounds)
    laid, report = _lay(run)
    data = _data(run, laid, before, ground_state(pcb, laid.text, report, run.grounds))
    new = other_errors(CheckedBoard(before_text, before_report), CheckedBoard(laid.text, report))

    def answer(verdict: Answer, *lost: Skipped, **changed: object) -> Outcome:
        told = data.model_copy(update={**changed, "new_errors": new, "seconds": seconds_since(started)})
        return Outcome(command=_COMMAND, answer=verdict, data=told, skipped=(*skipped, *lost))

    if why := blocks_not_whole(text, laid.text) or worse(before, data.after):
        return answer(Answer.NO, not_written=why)
    if _same_copper(before_text, laid.text):
        return answer(Answer.YES, not_written="every ground via stands where it belongs already")
    wrote = write_board(read, laid.text.encode("utf-8"), force=force, redrawn=is_ring_group)
    verdict = Answer.YES if wrote.written else Answer.NO
    return answer(verdict, *wrote.skipped, not_written=wrote.not_written, write=wrote.data)


def _same_copper(before: str, after: str) -> bool:
    """Both boards, each as KiCad saved it, hold the same items; only how the zones are filled may differ.

    Whole items are compared, not UUIDs: a via moved by hand keeps its UUID.
    """
    return _without_fills(before) == _without_fills(after)


def _without_fills(text: str) -> Counter[str]:
    items: Counter[str] = Counter()
    for item in spans(text).items:
        parts = [part for part in item.items if part.head != "filled_polygon"] if item.head == "zone" else [item]
        items["\n".join(text[part.start : part.end] for part in parts)] += 1
    return items
