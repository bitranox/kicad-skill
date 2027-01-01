"""Place a board with KiCadRoutingTools' placer, route every seed, and keep the one that routes best.

1. The roles come from the board, the netlist (its sheet paths name each part's schematic block) and the
   caller's ``roles.toml``. The fixed parts are the caller's plus every part in no block (mounting holes,
   fiducials): the placer refuses a movable part that belongs to no group.
2. The groups are the schematic blocks in signal order (:func:`placement_groups`), handed to KRT's
   ``place_simple``, which places each of its seeds (:func:`placed_seeds`). The placer's copy carries each
   supply pin's type the roles found (:func:`with_pin_types`), as KiCad's update from the schematic would
   write it: KRT holds a cap to a supply pin only when it knows the pin by type, and the bulk caps are
   exempt, so each supply pin needs a non-bulk cap within rule 11's distance; each bulk cap is held within
   rule 13's distance of the pin it serves instead, and each net tie within 2 mm of the IC ground pin where the
   two grounds meet (rule 8). The written board keeps those pin types.
3. Each seed is routed for real by the ordered ``route all`` on a copy, after every ground but the one that
   pours the rest gets a pour outline traced from its parts (:func:`traced_grounds`, :func:`ground_outline`),
   its pieces joined by strips of ground copper where the other grounds' pour stays whole (rule 6).
   A seed that routes with a ground pad cut off from its ground (:func:`cut_off_pads`: walled in by its
   neighbours and its own pins) is repaired in this order, stopping at the first clean result: the pad's part
   turned by 180, 90 and 270 degrees where its courtyard still fits, its connections deleted and routed again
   and the ground pours drawn and filled anew (:func:`reroute_part`); then the seed placed again with the part
   held and room kept free beside the pad (:func:`reach_areas`), routed with the ground pass allowed to narrow
   where the supply width still cannot pass (:attr:`OrderRequest.ground_neck`). The best result stands, one
   with full-width ground tracks before one with the same score that narrowed.
4. Seeds rank by :func:`seed_key`: unconnected items, then DRC errors (KiCad's DRC after a refill), then a pour cut
   in two, then the parts of a traced ground left outside its pour, then the errors of KRT's floorplan grade, then
   track length plus 10 mm per signal via. Only the best routed board is kept in memory.
5. The best board's reference labels are placed (:func:`label_run`): each nearer its own part than any other, off
   every body, pad and other label. Only Reference text moves, so the seed's judgement still holds. The board is
   then written through the guard, refused like any write (a file open in KiCad, uncommitted changes without
   ``force``); a label with no such spot stays where it was, and :class:`LabelData` names it.
6. With ``place_only`` (``--place-only``) no seed is routed: each placed seed, its electrolytics moved into their
   window as in step 2, gets the ground pour outlines step 3 traces (``route all`` pours through them later) and
   is judged by its placement key, as ``board judge-moves`` judges an unrouted board
   (:func:`placed_only_seed`); the best key is written as in step 5, with no ground repair and no LLM step. The
   routing options set away from their defaults are refused with it (:func:`place_request`): nothing would read
   them. One given at its default value is taken, since it asks for nothing a run without it would not do, and the
   CLI hands every option's value over, so a default given cannot be told from one left out.
"""

from __future__ import annotations

import logging
import tempfile
import time
from dataclasses import dataclass, replace
from enum import Enum
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Protocol

from pydantic import BaseModel, Field

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.krt.placer import (
    HoleKeepout,
    NearPin,
    PlacedSeed,
    PlacerOptions,
    ReservedArea,
    groups_document,
    placed_seeds,
)
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.operations.board_score import PlacementKeyData
from kicad_skill.adapters.operations.board_texts import texts_note
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.llm_repair import (
    GivenBoard,
    LlmRepairData,
    LlmRepairRequest,
    llm_ready,
    repair_with_llm,
)
from kicad_skill.adapters.operations.llm_runner import AgentRunError, AgentSettings
from kicad_skill.adapters.operations.place_guard import refuse_block_groups, refuse_shared_references, tracks_in_the_way
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.route_order import PartReroute, order_request, reroute_part, route_board_ordered
from kicad_skill.adapters.operations.routing import run_failure, stage_to_compare
from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput, RepairSearch
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.domain.pcb.floorplan import NET_TIE_HOLD, POWER_CHAIN_HOLD, net_tie_anchor, plan_blocks
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_reach import ReachArea, reach_areas
from kicad_skill.domain.pcb.ground_split import GroundOutline, Joining, ground_outline
from kicad_skill.domain.pcb.groups import placement_groups
from kicad_skill.domain.pcb.lint_support import (
    BULK_DECOUPLING_WARNING,
    HOLE_KEEPOUT,
    hole_centres,
    is_hole,
    natural,
    part_fits,
    polarised_kind,
)
from kicad_skill.domain.pcb.net_islands import cut_off_pads
from kicad_skill.domain.pcb.pintypes import with_pin_types
from kicad_skill.domain.pcb.placement_key import placement_key
from kicad_skill.domain.pcb.roles import decoupling_of, derive_roles
from kicad_skill.domain.pcb.shared_references import lock_footprints, shared_references
from kicad_skill.domain.pcb.silk import RELAXED_LIMITS, place_references
from kicad_skill.domain.pcb.thermal_window import CoolResult, keep_electrolytics_cool
from kicad_skill.domain.pcb.zones import (
    COPPER_LAYERS,
    TRACED_POUR_PRIORITY,
    ZoneShape,
    insert_items,
    remove_named,
    zone_item,
)
from kicad_skill.domain.placement import PlacementError, turn_group
from kicad_skill.domain.routing.judge import PlacementGrade, SeedKey, copper_cost, seed_key, traced_grounds
from kicad_skill.domain.routing.raw_names import with_raw_nets
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.adapters.krt.provision import KrtInstallation
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.llm_config import LlmSettings
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.routing.order import OrderRequest
    from kicad_skill.domain.write_guard import Decision

#: Progress of a run, a line per seed routed and per repair tried: a run takes minutes per seed.
logger = logging.getLogger(__name__)

__all__ = [
    "TURNS",
    "KeyedSeed",
    "LabelData",
    "LabelledBoard",
    "PlaceData",
    "PlaceRequest",
    "PlaceSeedData",
    "PlacerStepData",
    "RepairMethod",
    "RepairSearch",
    "RepairTry",
    "SeedJudging",
    "SeedPlaces",
    "SeedRoutes",
    "Turn",
    "cool_seed",
    "ground_room",
    "judged_seeds",
    "label_run",
    "locked_around",
    "net_tie_ties",
    "place_board_auto",
    "place_request",
    "placed_only_seed",
    "placer_options",
    "power_chain_ties",
    "repair_failure",
    "seed_rank",
    "turned_board",
    "unrouted_seed",
    "with_ground_outlines",
]

_COMMAND = "board place-auto"
#: The floorplan rank of a seed KRT could not grade: after any count KRT gives.
_UNGRADED = 2**31


@dataclass(frozen=True)
class PlaceRequest:
    """What a placement run is given.

    Attributes:
        order: the ordered route's rules, the caller's roles (``roles.toml``) and the board's netlist (its sheet
            paths give the blocks; ``None`` when the board carries them): every seed is routed with them, and every
            roles derivation that judges the placement (the blocks, the caps, the ``place_only`` key) reads the roles
            file and the netlist. The router's own derivation and a routed seed's copper cost take the ground nets
            by name from the board and the roles file: a ground only the netlist names has no pad to route or pour.
        fixed: references that stay where they are.
        seeds: ``place_simple``'s ``--seeds`` list (``"0-3"``); ``None`` for its default twelve.
        jobs: seeds placed in parallel.
        repair_search: stop at the first clean ground repair, try them all and keep the best, or try none
            (the seed as the router left it).
        llm: how the LLM repair step runs on the chosen board; ``None`` leaves it out.
        place_only: route no seed: judge each by its placement key and write the best (module text, step 6).
    """

    order: OrderRequest
    fixed: tuple[str, ...] = ()
    seeds: str | None = None
    jobs: int = 4
    repair_search: RepairSearch = RepairSearch.FIRST_CLEAN
    llm: LlmRepairRequest | None = None
    place_only: bool = False


def place_request(args: PlaceAutoInput, *, llm: LlmSettings) -> PlaceRequest:
    """The run's request from the CLI's or the MCP tool's arguments, the roles file and the netlist read when named.

    ``llm`` is the configuration's ``[llm]`` section; its cap applies unless ``args`` names one.

    Raises:
        InputError: ``place_only`` with a routing option set away from its default (nothing would read it), or the
            roles file is not an existing ``.toml`` file, or the netlist not an existing ``.net`` file.
    """
    ignored = args.routing_options_set()
    if args.place_only and ignored:
        named = ", ".join(f"--{name.replace('_', '-')} ({name})" for name in ignored)
        raise InputError(f"--place-only (place_only) routes no seed, so it cannot take {named}: nothing would read it")
    order = order_request(RouteRules(), roles_file=args.roles, netlist_file=args.netlist)
    return PlaceRequest(
        order=order,
        fixed=args.fixed,
        seeds=args.seeds,
        jobs=args.jobs,
        repair_search=args.repair_search,
        llm=LlmRepairRequest(
            roles_file=args.roles,
            netlist_file=args.netlist,
            settings=AgentSettings(
                model=args.llm_model,
                max_usd=llm.max_usd if args.llm_max_usd is None else args.llm_max_usd,
            ),
        )
        if args.repair_llm
        else None,
        place_only=args.place_only,
    )


class PlacerStepData(BaseModel, frozen=True):
    """One tool run of the placer chain: the tool, its exit code and its last output lines."""

    tool: str
    returncode: int
    log: str


class LabelData(BaseModel, frozen=True):
    """The reference labels placed on the written board.

    Attributes:
        placed: labels placed.
        total: labels looked at (a hidden one is not).
        unchanged: references with no spot that reads as their own part's; their labels stayed where they were. One that
            several parts have, or a part without one, is told with the part's place (``C1 at (25, 20)``).
        across: those of ``unchanged`` whose label lies across another text, line or label of the silkscreen.
        not_read: silkscreen and mask items whose ink cannot be told, one entry per kind and layer; a label may lie on
            one.
    """

    placed: int
    total: int
    unchanged: list[str]
    across: list[str] = Field(default_factory=list[str])
    not_read: list[str] = Field(default_factory=list[str])


@dataclass(frozen=True)
class LabelledBoard:
    """A board with its reference labels placed, and the label run that placed them.

    Attributes:
        labels: the label run; ``None`` when none ran.
        text: the board with the labels placed.
    """

    labels: LabelData | None
    text: str


def label_run(text: str, *, limits: SilkLimits, refs: Sequence[str] | None = None) -> LabelledBoard:
    """The reference labels of the board ``text`` placed: those of ``refs``, or every one when ``None``.

    The strict limits first; a packed board then falls back on :data:`~kicad_skill.domain.pcb.silk.RELAXED_LIMITS`.
    ``limits`` are the board's own (:func:`~kicad_skill.adapters.silk_rules.board_silk_limits`).
    """
    run = place_references(text, limits=limits, relaxed=RELAXED_LIMITS, refs=refs)
    labels = LabelData(
        placed=len(run.moved),
        total=len(run.moved) + len(run.left),
        unchanged=list(run.left),
        across=list(run.across),
        not_read=list(run.not_read),
    )
    return LabelledBoard(labels, run.text)


class RepairMethod(str, Enum):
    """A repair of a cut-off ground pad: the part turned, the seed placed again with room, or only the neck."""

    TURN = "turn"
    ROOM = "room"
    NECK = "neck"


class RepairTry(BaseModel, frozen=True):
    """One repair tried on a seed, and how it came out.

    Attributes:
        method: what was done.
        target: the part and angle (``J5 180``), the pads given room (``J5.6``), or ``""`` for the neck alone.
        fits: ``False`` for a turn whose courtyard did not fit (or a locked part); nothing was routed then.
        unconnected: unconnected items after it; ``None`` when nothing was routed.
        drc_errors: DRC errors after it; ``None`` when nothing was routed.
        ground_necked: ground nets narrowed in it.
        cost: track length plus 10 mm per signal via; ``None`` when nothing was routed.
        seconds: wall time of its routing.
        kept: the repair whose routing stands.
    """

    method: RepairMethod
    target: str
    fits: bool
    unconnected: int | None = None
    drc_errors: int | None = None
    ground_necked: list[str] = []
    cost: float | None = None
    seconds: float = 0.0
    kept: bool = False


class PlaceSeedData(BaseModel, frozen=True):
    """One seed, routed and judged, or (``place_only``) placed and judged by its placement key.

    A field only routing fills is ``None`` for a seed that was not routed (an illegal seed, every seed of a
    ``place_only`` run), never a zero that reads like a measurement.

    Attributes:
        seed: the seed number.
        unconnected: unconnected items after a refill; ``None`` when routing failed or the seed was not routed.
        drc_errors: DRC errors; ``None`` when routing failed or the seed was not routed.
        track_mm: total track length, mm; ``None`` when the seed was not routed.
        signal_vias: vias neither on a ground nor on a net with a zone of its own; ``None`` when not routed.
        cost: track length plus 10 mm per signal via; ``None`` when the seed was not routed.
        outside_pour: parts of a traced ground outside its pour, their ground pads reached by routed tracks:
            left out so the other ground's pour stays one piece, or in a piece no strip of ground copper could
            join to the rest (rule 6); ``None`` when no outline was traced (an illegal seed).
        pour_strips: strips of ground copper that join a traced ground's pieces into one; ``None`` when no outline
            was traced.
        pour_split: a traced pour still cuts another ground's pour in two (no single part left out joins it);
            ``None`` when no outline was traced.
        seconds: wall time spent on the seed after the placer: its routing and repairs, or (``place_only``) its
            outlines and key.
        illegal: the parts the placer left illegal in the seed; such a seed is not routed.
        moved_to_window: electrolytics moved before routing into their window: far enough from every heat
            source (rule 18) and, for a bulk one, near enough to its pin (rule 13); KRT then placed the rest
            of the seed again around them.
        outside_window: electrolytics outside that window: no spot inside it, or KRT could not place the rest
            around them; they stayed where KRT first put them.
        ground_turned: the part turned so its cut-off ground pad joins its ground, with the angle (``J5 180``);
            empty when no turn stands.
        ground_reserved: ground pads (``J5.6``) the first routing left cut off, beside which this result was
            placed again with room kept free; empty when that placement does not stand.
        ground_necked: ground nets whose ground pass narrowed the track where the supply width could not pass.
        ground_repairs: every repair tried on a cut-off ground pad, in order, the one that stands marked ``kept``.
        key: its placement key (``place_only``), what the seeds rank by then; ``None`` for a routed seed and for an
            illegal one.
        krt_floorplan_errors: the errors KRT's floorplan grade found in the seed as KRT placed it, before its
            electrolytics were moved into their window or a ground repair moved a part (unmet ``proximity`` claims,
            a supply pin's cap beyond the decap limit); ``None`` when KRT could not grade it.
        krt_floorplan_rules: the rules behind ``krt_floorplan_errors``, as KRT names them.
    """

    seed: int
    unconnected: int | None
    drc_errors: int | None
    track_mm: float | None
    signal_vias: int | None
    cost: float | None
    seconds: float
    outside_pour: list[str] | None
    pour_strips: int | None
    pour_split: bool | None
    illegal: list[str]
    moved_to_window: list[str]
    outside_window: list[str]
    ground_turned: str
    ground_reserved: list[str]
    ground_necked: list[str]
    ground_repairs: list[RepairTry]
    key: PlacementKeyData | None = None
    krt_floorplan_errors: int | None = None
    krt_floorplan_rules: list[str] = []


class PlaceData(BaseModel, frozen=True):
    """A placement run: the groups, the fixed parts, every seed's result and the one written.

    Attributes:
        board: the ``.kicad_pcb``.
        groups: each group's name and parts.
        fixed: the parts that stayed where they were.
        traced_grounds: the grounds whose pour outline was traced from their parts.
        steps: the placer chain's tool runs.
        seeds: every placed seed, routed (or with ``place_only`` keyed) and judged, best first.
        chosen: the seed written; ``None`` when none was placed legally or the guard refused the write.
        labels: the label step on the written board; ``None`` when nothing was written.
        llm: the LLM repair step on the chosen seed; ``None`` when it was not asked for (never with ``place_only``)
            or no seed was routed.
        write: the board write, or the one the guard refused after the run; ``None`` when none was tried.
        seconds: wall time of the whole run.
        texts_note: what to do about the texts ``board place-texts`` printed and about those of the board itself, which
            stay where they are and may be false now; empty when the board holds none or nothing was written.
        not_placed: when the placer placed nothing and the board has tracks or vias, which it takes no board with: what
            deletes them; else empty. The placer's own refusal is the log of the last of ``steps``.
        not_written: why the guard refused to write the best seed, which ``seeds`` lists first; else empty.
    """

    board: str
    groups: dict[str, list[str]]
    fixed: list[str]
    traced_grounds: list[str]
    steps: list[PlacerStepData]
    seeds: list[PlaceSeedData]
    chosen: int | None
    labels: LabelData | None
    llm: LlmRepairData | None = None
    write: WriteData | None
    seconds: float
    not_placed: str = ""
    not_written: str = ""
    texts_note: str = ""


def _roles(text: str, request: PlaceRequest) -> tuple[BoardGeometry, Roles]:
    geo = read_board(text)
    return geo, request.order.roles(geo)


def _fixed(geo: BoardGeometry, roles: Roles, asked: tuple[str, ...]) -> tuple[str, ...]:
    references = {fp.reference for fp in geo.footprints}
    unknown = sorted(set(asked) - references)
    if unknown:
        raise InputError(f"the board has no part {', '.join(unknown)} to fix")
    blockless = {ref for ref in references if not roles.blocks.get(ref, "")}
    if blockless == references:
        raise InputError(
            "no part of the board belongs to a schematic block: pass --netlist (its sheet paths name each"
            " part's block) or list the blocks under [blocks] in --roles"
        )
    fixed = set(asked) | blockless
    if fixed == references:
        raise InputError("every part in a block is fixed: nothing to place")
    return tuple(sorted(fixed))


def placer_options(
    request: PlaceRequest, fixed: tuple[str, ...], *, board: BoardGeometry, roles: Roles
) -> PlacerOptions:
    """How the placer runs: the fixed parts, the request's seeds and jobs, the bulk caps, the net ties and the power
    entry chain.

    The bulk caps are exempt from the decap limit, so each supply pin needs a non-bulk cap within it (rule
    11), and each is held within rule 13's distance of the pin it serves. Each movable net tie is held at the
    IC pin rule 8 names (:func:`net_tie_ties`), and each power entry part at the one before it
    (:func:`power_chain_ties`). Every part but a mounting hole keeps its courtyard :data:`HOLE_KEEPOUT` from
    each hole's screw (rule 23).
    """
    bulk = sorted((d for d in roles.decoupling if d.bulk), key=lambda d: d.capacitor)
    near = tuple(
        NearPin(d.capacitor, d.supply_pad, d.serves.reference, d.serves.pad, BULK_DECOUPLING_WARNING) for d in bulk
    )
    return PlacerOptions(
        fixed=fixed,
        jobs=request.jobs,
        seeds=request.seeds,
        decap_exempt=tuple(d.capacitor for d in bulk),
        near=near + net_tie_ties(board, roles, fixed=fixed) + power_chain_ties(board, roles, fixed=fixed),
        holes=tuple(
            HoleKeepout(fp.reference, (c.x, c.y), HOLE_KEEPOUT)
            for fp in board.footprints
            if is_hole(fp)
            for c in hole_centres(fp)
        ),
    )


def net_tie_ties(board: BoardGeometry, roles: Roles, *, fixed: tuple[str, ...] = ()) -> tuple[NearPin, ...]:
    """Each movable net tie held within :data:`NET_TIE_HOLD` of the IC pin it goes to (rule 8).

    The measured pad is the net tie's pad on that pin's net, so the tie sits with that side at the pin. A net
    tie with no such pin, or a fixed one, gets no claim.

    Args:
        board: the board.
        roles: its roles, for the blocks.
        fixed: parts that stay where they are.

    Returns:
        One claim per held net tie, by reference.
    """
    ties: list[NearPin] = []
    for fp in board.footprints:
        anchor = net_tie_anchor(fp, board, roles)
        if anchor is None or fp.reference in fixed:
            continue
        pad = next(pad.number for pad in fp.pads if pad.net == anchor.net)
        ties.append(NearPin(fp.reference, pad, anchor.reference, anchor.number, NET_TIE_HOLD))
    return tuple(sorted(ties, key=lambda tie: tie.ref))


def power_chain_ties(board: BoardGeometry, roles: Roles, *, fixed: tuple[str, ...] = ()) -> tuple[NearPin, ...]:
    """Each movable power entry part held within :data:`POWER_CHAIN_HOLD` of the chain part before it (rule 16).

    The pads measured are the two parts' pads on the first net they share other than a ground, so the chain runs in
    netlist order from the input connector. A bulk capacitor in the chain is left out on both sides: rule 13 already
    holds it at the pin it serves, and a chain claim would pull the hot regulator after it up against the
    electrolytic (rule 18); the part after it is held to the chain part before it. A fixed part gets no claim but
    still holds the next one, and neighbours that share no net but a ground get none.

    Args:
        board: the board.
        roles: its roles, for the chain, the grounds and the bulk caps.
        fixed: parts that stay where they are.

    Returns:
        One claim per held chain part, by reference.
    """
    bulk = {d.capacitor for d in roles.decoupling if d.bulk}
    chain = [ref for ref in roles.power_entry if ref not in bulk]
    ties: list[NearPin] = []
    for before, ref in pairwise(chain):
        if ref in fixed:
            continue
        held, at = board.footprint(ref), board.footprint(before)
        shared = sorted({pad.net for pad in held.pads} & {pad.net for pad in at.pads} - roles.grounds - {""})
        if not shared:
            continue
        net = shared[0]
        pad = min((p.number for p in held.pads if p.net == net), key=natural)
        near_pad = min((p.number for p in at.pads if p.net == net), key=natural)
        ties.append(NearPin(ref, pad, before, near_pad, POWER_CHAIN_HOLD))
    return tuple(sorted(ties, key=lambda tie: tie.ref))


def with_ground_outlines(text: str, traced: tuple[str, ...], grounds: frozenset[str]) -> tuple[str, GroundOutline]:
    """The board text with a traced pour outline for each ground in ``traced``, its pieces joined by strips where
    the other grounds stay whole, and a summary: ``left_out`` names every part outside its pour (left out, or in a
    piece no strip joined), ``joined`` the strips, ``split`` a pour that still cuts another in two."""
    geo = read_board(text)
    outlines = [(net, ground_outline(geo, net, others=grounds - {net}, join=Joining())) for net in traced]
    items = [
        zone_item(net, layer, ZoneShape(piece), name=f"place {net}", priority=TRACED_POUR_PRIORITY)
        for net, outline in outlines
        for piece in outline.pieces
        for layer in COPPER_LAYERS
    ]
    summary = GroundOutline(
        (),
        left_out=tuple(ref for _, outline in outlines for ref in (*outline.left_out, *outline.apart)),
        split=any(outline.split for _, outline in outlines),
        joined=sum(outline.joined for _, outline in outlines),
    )
    return (insert_items(text, with_raw_nets(items, text)) if items else text), summary


@dataclass(frozen=True)
class _SeedRouter:
    """What every seed is routed with: the board, the request, the router, the traced grounds and every ground."""

    pcb: Path
    request: PlaceRequest
    settings: KrtSettings
    traced: tuple[str, ...]
    grounds: frozenset[str]

    def route(self, seed: int, placed: CoolResult, *, neck: bool = False) -> tuple[PlaceSeedData, bytes | None]:
        """Route one seed's board on a copy and judge it; the routed bytes when the router wrote a result.

        With ``neck`` the ground pass may narrow where the supply width cannot pass (:attr:`OrderRequest.ground_neck`).
        """
        started = time.monotonic()
        order = replace(self.request.order, ground_neck=neck)
        with tempfile.TemporaryDirectory(prefix="kicad_skill_seed_") as tmp:
            poured, outline = with_ground_outlines(placed.text, self.traced, self.grounds)
            staged = stage_to_compare(self.pcb, Path(tmp), poured)
            outcome = route_board_ordered(staged, order=order, settings=self.settings, force=True, keep_partial=True)
            routed = staged.read_bytes()
        return self._judged(_Routed(seed, placed, outline, outcome, routed, started))

    def turned(
        self, seed: int, routed: str, placed: CoolResult, turn: Turn
    ) -> tuple[PlaceSeedData, bytes | None] | None:
        """The routed seed with one part turned about its centre, its caps along, connections and pours made again.

        ``None`` when one of the turned parts is locked or its courtyard does not fit (:func:`part_fits`).
        """
        started = time.monotonic()
        moved = turned_board(routed, turn)
        if moved is None:
            return None
        again = PartReroute(turn.reference, self.request.order, force=True, keep_partial=True, along=turn.along)
        with tempfile.TemporaryDirectory(prefix="kicad_skill_turn_") as tmp:
            poured, outline = with_ground_outlines(moved, self.traced, self.grounds)
            staged = stage_to_compare(self.pcb, Path(tmp), poured)
            outcome = reroute_part(staged, again, settings=self.settings)
            text = staged.read_bytes()
        result, written = self._judged(_Routed(seed, placed, outline, outcome, text, started))
        return result.model_copy(update={"ground_turned": turn.target}), written

    def _judged(self, run: _Routed) -> tuple[PlaceSeedData, bytes | None]:
        data = run.outcome.data
        drc = data.drc if isinstance(data, RouteData) else None
        if isinstance(data, RouteData) and drc is None:
            logger.warning("seed %d: routing failed: %s", run.seed, run_failure(data))
        geo = read_board(run.routed.decode("utf-8"))
        # Ground nets by name, without the netlist: the cost leaves ground copper out, and a ground only the netlist
        # names has no pad on the board, so the router laid no copper on it; the netlist would change nothing here.
        cost = copper_cost(geo, derive_roles(geo, given=self.request.order.given).grounds)
        result = PlaceSeedData(
            seed=run.seed,
            unconnected=drc.unconnected if drc is not None else None,
            drc_errors=drc.errors if drc is not None else None,
            track_mm=round(cost.track_mm, 1),
            signal_vias=cost.signal_vias,
            outside_pour=list(run.outline.left_out),
            pour_strips=run.outline.joined,
            pour_split=run.outline.split,
            cost=round(cost.cost, 1),
            seconds=seconds_since(run.started),
            illegal=[],
            moved_to_window=list(run.placed.moved),
            outside_window=list(run.placed.stuck),
            ground_turned="",
            ground_reserved=[],
            ground_necked=list(data.order.ground_necked) if isinstance(data, RouteData) and data.order else [],
            ground_repairs=[],
        )
        written = isinstance(data, RouteData) and data.write is not None and data.write.written
        return result, run.routed if drc is not None and written else None


@dataclass(frozen=True)
class _Routed:
    """One routing of a seed, ready to judge: the placement it started from, the outline, the outcome and bytes."""

    seed: int
    placed: CoolResult
    outline: GroundOutline
    outcome: Outcome
    routed: bytes
    started: float


def locked_around(board: BoardGeometry, roles: Roles, *, fixed: tuple[str, ...]) -> tuple[str, ...]:
    """What the second placement of a seed locks: the fixed parts, the heat parts and every electrolytic."""
    present = {fp.reference for fp in board.footprints}
    electrolytics = {fp.reference for fp in board.footprints if polarised_kind(fp) == "polarised capacitor"}
    return tuple(sorted({*fixed, *(roles.heat_sources & present), *electrolytics}, key=natural))


def cool_seed(text: str, request: PlaceRequest, fixed: tuple[str, ...]) -> CoolResult:
    """The seed's board with its electrolytics moved into their thermal window, before it is routed.

    KRT holds a bulk capacitor within reach of its pin but has no minimum distance (it refuses one by design),
    so it leaves the capacitor beside a hot regulator, packed in by the parts around. The movable parts
    (everything :func:`locked_around` does not lock) do not block a spot here: a moved capacitor may land on
    them, and KRT then places them again around it (:class:`_Replacer`). The roles are read from the seed
    itself: which pin a capacitor serves follows where the placer put it.
    """
    board, roles = _roles(text, request)
    movable = {fp.reference for fp in board.footprints} - set(locked_around(board, roles, fixed=fixed))
    return keep_electrolytics_cool(text, roles, fixed=fixed, ignoring=movable)


@dataclass(frozen=True)
class _Replacer:
    """KRT's second placement of one seed, around its heat parts and the electrolytics moved into their window."""

    installation: KrtInstallation
    pcb: Path
    groups: dict[str, object]
    request: PlaceRequest
    fixed: tuple[str, ...]

    def around(self, seed: int, cooled: CoolResult, original: str) -> CoolResult:
        """The seed placed again with ``locked_around`` held where ``cooled`` has them.

        When that placement fails or leaves parts illegal, the seed as KRT first placed it, with the moved
        capacitors reported outside their window.
        """
        board, roles = _roles(cooled.text, self.request)
        options = placer_options(
            replace(self.request, seeds=str(seed), jobs=1),
            locked_around(board, roles, fixed=self.fixed),
            board=board,
            roles=roles,
        )
        with placed_seeds(self.installation, self.pcb, self.groups, options, text=cooled.text) as run:
            placed = next(iter(run.seeds), None)
            if placed is not None and not placed.illegal:
                return CoolResult(placed.board.read_text(encoding="utf-8"), cooled.moved, cooled.stuck)
        return CoolResult(original, (), (*cooled.moved, *cooled.stuck))

    def reserving(self, seed: int, placed: CoolResult, areas: list[ReachArea]) -> CoolResult | None:
        """The seed placed again with ``locked_around`` and each area's owner held, and the areas kept free.

        ``None`` when that placement fails or leaves parts illegal.
        """
        board, roles = _roles(placed.text, self.request)
        held = {*locked_around(board, roles, fixed=self.fixed), *(area.owner for area in areas)}
        options = replace(
            placer_options(
                replace(self.request, seeds=str(seed), jobs=1),
                tuple(sorted(held, key=natural)),
                board=board,
                roles=roles,
            ),
            reserved=tuple(
                ReservedArea(a.name, (a.box.x0, a.box.y0, a.box.x1, a.box.y1), allow=(a.owner,)) for a in areas
            ),
        )
        with placed_seeds(self.installation, self.pcb, self.groups, options, text=placed.text) as run:
            again = next(iter(run.seeds), None)
            if again is not None and not again.illegal:
                return CoolResult(again.board.read_text(encoding="utf-8"), placed.moved, placed.stuck)
        return None


class SeedRoutes(Protocol):
    """What :func:`ground_room` routes with: the seed router (a stand-in in tests)."""

    @property
    def grounds(self) -> frozenset[str]:
        """Every ground net of the board."""
        ...

    def route(self, seed: int, placed: CoolResult, *, neck: bool = False) -> tuple[PlaceSeedData, bytes | None]:
        """Route a seed and judge it; the routed bytes when a result was written."""
        ...

    def turned(
        self, seed: int, routed: str, placed: CoolResult, turn: Turn
    ) -> tuple[PlaceSeedData, bytes | None] | None:
        """The routed seed with a part and its caps turned and routed again; ``None`` when they do not fit."""
        ...


class SeedPlaces(Protocol):
    """What :func:`ground_room` places again with: the KRT re-placement (a stand-in in tests)."""

    @property
    def request(self) -> PlaceRequest:
        """The run's request."""
        ...

    @property
    def fixed(self) -> tuple[str, ...]:
        """The parts that stay where they are."""
        ...

    def reserving(self, seed: int, placed: CoolResult, areas: list[ReachArea]) -> CoolResult | None:
        """The seed placed again with the areas kept free; ``None`` when that fails."""
        ...


#: The turns tried on a part whose ground pad is cut off, in order: a half turn first, as it keeps the footprint's
#: outline where it was.
TURNS = (180, 90, 270)


@dataclass(frozen=True)
class Turn:
    """A part to turn by ``angle`` about its centre, with the decoupling caps that turn along with it.

    Example:
        >>> Turn("U1", 180, along=("C1", "C2")).target
        'U1+C1+C2 180'
    """

    reference: str
    angle: int
    along: tuple[str, ...] = ()

    @property
    def parts(self) -> tuple[str, ...]:
        """The part and its caps."""
        return (self.reference, *self.along)

    @property
    def target(self) -> str:
        """How the repair record names it: the parts joined by ``+``, then the angle."""
        return f"{'+'.join(self.parts)} {self.angle}"


def turned_board(routed: str, turn: Turn) -> str | None:
    """The routed board with the turn's parts turned as one group, the placement's ``place`` zones dropped.

    ``None`` when one of the parts is locked, or any of them, the part or a cap, no longer fits (:func:`part_fits`).
    """
    try:
        moved = turn_group(remove_named(routed, ["place"]), turn.reference, turn.angle, along=turn.along).text
    except PlacementError:
        return None
    geo = read_board(moved)
    return moved if all(part_fits(geo, reference) for reference in turn.parts) else None


def _stands(seed: PlaceSeedData, first: PlaceSeedData) -> bool:
    """Whether a repair ends the first-clean search: clean, and no more parts off their pour than ``first`` left.

    A clean routing that pushed parts off their pour is no fix of a ground: the search goes on, and the ranking
    (:func:`_repair_key`) weighs it against the rest. Measured against ``first``, not zero, because a part a ground
    can never reach (a pot on the board edge) stays off it in every repair, and requiring zero would try every turn.
    """
    clean = seed.unconnected == 0 and seed.drc_errors == 0 and not seed.ground_necked
    return clean and len(seed.outside_pour or ()) <= len(first.outside_pour or ())


def _repair_key(seed: PlaceSeedData) -> tuple[int, int, int, int, float]:
    """Unconnected items, DRC errors, parts outside their pour, ground nets narrowed, cost: a part kept on its pour
    beats one reached by tracks, and a full-width ground beats a narrowed one."""
    rank = _rank(seed)
    return (rank.unconnected, rank.drc_errors, rank.outside_pour, len(seed.ground_necked), rank.cost)


def _better(
    held: tuple[PlaceSeedData, bytes | None], tried: tuple[PlaceSeedData, bytes | None]
) -> tuple[PlaceSeedData, bytes | None]:
    """The better routing by :func:`_repair_key`; ``held`` on a tie, and over one the router wrote nothing for."""
    if tried[1] is None:
        return held
    if held[1] is None:
        return tried
    return tried if _repair_key(tried[0]) < _repair_key(held[0]) else held


Routing = tuple[PlaceSeedData, bytes | None]


def _record(method: RepairMethod, target: str, result: Routing | None) -> RepairTry:
    """One repair as tried; a turn that did not fit has no result."""
    if result is None:
        return RepairTry(method=method, target=target, fits=False)
    seed = result[0]
    return RepairTry(
        method=method,
        target=target,
        fits=True,
        unconnected=seed.unconnected,
        drc_errors=seed.drc_errors,
        ground_necked=list(seed.ground_necked),
        cost=seed.cost,
        seconds=seed.seconds,
    )


def _outcome(record: RepairTry) -> str:
    if not record.fits:
        return "does not fit"
    return f"{record.unconnected} unconnected, {record.drc_errors} DRC errors, {record.seconds:.0f} s"


@dataclass
class _Repairs:
    """The repairs of one seed so far: the best routing, and each try with its routing (``None``: did not fit)."""

    seed: int
    best: Routing
    tries: list[tuple[RepairTry, Routing | None]]

    def add(self, method: RepairMethod, target: str, result: Routing | None) -> None:
        record = _record(method, target, result)
        self.tries.append((record, result))
        logger.info("seed %d: ground repair %s %s: %s", self.seed, method.value, target, _outcome(record))
        if result is not None:
            self.best = _better(self.best, result)

    def kept(self) -> Routing:
        """The best routing, its record listing every repair tried and which one stands."""
        records = [record.model_copy(update={"kept": result is self.best}) for record, result in self.tries]
        return self.best[0].model_copy(update={"ground_repairs": records}), self.best[1]


def ground_room(router: SeedRoutes, again: SeedPlaces, seed: int, placed: CoolResult) -> Routing:
    """Route a seed; when a ground pad comes out cut off, turn its part, then place again with room, and keep the best.

    Each part owning a cut-off pad and not held by the second placement (:func:`locked_around`) is turned by each
    of :data:`TURNS` that fits, on the routed board, with its connections and the pours made again. With
    :attr:`RepairSearch.FIRST_CLEAN` the first clean turn that leaves no more parts off their pour than the first
    routing did stands at once; with :attr:`RepairSearch.ALL` every repair is tried and the best kept. Then the
    seed is placed again with room beside the pads and routed with the ground pass allowed to narrow; when that
    placement fails, the seed as it was is routed again with it. The result lists every repair tried in
    ``ground_repairs``. With :attr:`RepairSearch.NONE` nothing is tried: the first routing stands as the router left
    it.
    """
    first = router.route(seed, placed)
    logger.info(
        "seed %d: routed: %d unconnected, %d DRC errors, %.0f s",
        seed,
        first[0].unconnected,
        first[0].drc_errors,
        first[0].seconds,
    )
    if first[1] is None or not first[0].unconnected or again.request.repair_search is RepairSearch.NONE:
        return first
    text = first[1].decode("utf-8")
    pads = [pad for net in sorted(router.grounds) for pad in cut_off_pads(text, net)]
    if not pads:
        return first
    board, roles = _roles(placed.text, again.request)
    held = set(locked_around(board, roles, fixed=again.fixed))
    owners = [reference for reference in dict.fromkeys(reference for reference, _ in pads) if reference not in held]
    caps = decoupling_of(roles)
    repairs = _Repairs(seed, first, [])
    every = again.request.repair_search is RepairSearch.ALL
    for turn in (Turn(reference, angle, caps.get(reference, ())) for reference in owners for angle in TURNS):
        # A cap the placement holds cannot follow its part, and a part never turns away from its caps.
        tried = None if held.intersection(turn.along) else router.turned(seed, text, placed, turn)
        repairs.add(RepairMethod.TURN, turn.target, tried)
        if not every and tried is not None and tried[1] is not None and _stands(tried[0], first[0]):
            return repairs.kept()
    areas = reach_areas(read_board(text), pads)
    roomy = again.reserving(seed, placed, areas) if areas else None
    second, routed_again = router.route(seed, roomy or placed, neck=True)
    if roomy is None:
        repairs.add(RepairMethod.NECK, "", (second, routed_again))
        return repairs.kept()
    joined = [f"{reference}.{number}" for reference, number in pads]
    repairs.add(
        RepairMethod.ROOM, ", ".join(joined), (second.model_copy(update={"ground_reserved": joined}), routed_again)
    )
    return repairs.kept()


def unrouted_seed(seed: PlacedSeed) -> PlaceSeedData | None:
    """The record of a seed left unrouted because the placer left parts of it illegal; ``None`` for a legal seed.

    Routing such a seed spends minutes on a board that cannot be built; the record keeps it in the report.
    """
    if not seed.illegal:
        return None
    return PlaceSeedData(
        seed=seed.seed,
        unconnected=None,
        drc_errors=None,
        track_mm=None,
        signal_vias=None,
        cost=None,
        seconds=0.0,
        outside_pour=None,
        pour_strips=None,
        pour_split=None,
        illegal=list(seed.illegal),
        moved_to_window=[],
        outside_window=[],
        ground_turned="",
        ground_reserved=[],
        ground_necked=[],
        ground_repairs=[],
    )


def _floorplan_rank(seed: PlaceSeedData) -> int:
    """KRT's floorplan errors, a seed KRT could not grade after every graded one."""
    return _UNGRADED if seed.krt_floorplan_errors is None else seed.krt_floorplan_errors


def _rank(seed: PlaceSeedData) -> SeedKey:
    grade = PlacementGrade(
        floorplan_errors=_floorplan_rank(seed),
        pour_split=bool(seed.pour_split),
        outside_pour=len(seed.outside_pour or ()),
    )
    if seed.unconnected is None or seed.drc_errors is None or seed.cost is None:
        return seed_key(2**31, 2**31, seed.cost or 0.0, grade=grade)
    return seed_key(seed.unconnected, seed.drc_errors, seed.cost, grade=grade)


def seed_rank(seed: PlaceSeedData) -> tuple[float, ...]:
    """What the seeds rank by: a keyed (``place_only``) seed by its placement key, a routed one by :func:`_rank`.

    Both start with what makes a board unusable (refused misfits and lint errors; unconnected items and DRC errors),
    so the written seed is clean when the first two are zero. Both then put a seed whose traced pour cuts another
    ground's pour in two after every seed that does not, then count the parts of a traced ground left outside its
    pour: on pwm-pump-controller's 29 mm board (2026-12-14) the placement key alone chose a seed with nine analog
    parts off the analog pour over seeds that kept them on it, and with that counted, a seed whose analog pour cut
    the digital pour in two over seeds whose pours stayed whole. Both then count the errors KRT's floorplan grade
    found in the seed (a seed KRT could not grade after every graded one as well poured), before the rest of the key:
    on the 31 mm board (2026-12-15) a seed that broke six of KRT's proximity claims was written over one that broke
    one. Counted before the pour, those errors wrote a 73 x 33 mm seed with nine analog parts off the analog pour
    over one with a single part off it and a single error.

    Args:
        seed: a seed's record, keyed or routed.

    Returns:
        The tuple to compare, lower better.
    """
    if seed.key is None:
        return _rank(seed)
    refused, errors, *rest = seed.key.rank()
    return (refused, errors, int(bool(seed.pour_split)), len(seed.outside_pour or ()), _floorplan_rank(seed), *rest)


class KeyedSeed(NamedTuple):
    """A ``place_only`` seed as judged: its record, and its board with the traced ground outlines."""

    record: PlaceSeedData
    board: bytes


def placed_only_seed(
    seed: int, placed: CoolResult, *, traced: tuple[str, ...], grounds: frozenset[str], order: OrderRequest
) -> KeyedSeed:
    """A ``place_only`` seed: its board with the traced ground outlines, judged by its placement key, and its bytes.

    The key is the one ``board judge-moves`` reports for the board as written when it is given the same roles file and
    netlist (roles from the board, ``order.given`` and ``order.netlist``, the label rules left out, so placing the
    labels afterwards leaves it as it is); what only routing measures is ``None``.

    Args:
        seed: the seed number.
        placed: the seed's board, its electrolytics moved into their window.
        traced: the grounds whose pour outline is traced from their parts (``route all`` pours through them).
        grounds: every ground net.
        order: the caller's roles file (``order.given``) and the board's netlist (``order.netlist``).
    """
    started = time.monotonic()
    poured, outline = with_ground_outlines(placed.text, traced, grounds)
    geo = read_board(poured)
    key = placement_key(geo, roles=order.roles(geo))
    result = PlaceSeedData(
        seed=seed,
        unconnected=None,
        drc_errors=None,
        track_mm=None,
        signal_vias=None,
        cost=None,
        seconds=seconds_since(started),
        outside_pour=list(outline.left_out),
        pour_strips=outline.joined,
        pour_split=outline.split,
        illegal=[],
        moved_to_window=list(placed.moved),
        outside_window=list(placed.stuck),
        ground_turned="",
        ground_reserved=[],
        ground_necked=[],
        ground_repairs=[],
        key=PlacementKeyData.of(key),
    )
    return KeyedSeed(result, poured.encode("utf-8"))


@dataclass(frozen=True)
class _SeedJudge:
    """How a legal seed is judged: its electrolytics moved into their window, then routed and repaired, or keyed."""

    router: _SeedRouter
    again: _Replacer

    def judged(self, seed: PlacedSeed) -> Routing:
        """The seed's record and the board it leaves: routed (:func:`ground_room`), or (``place_only``) keyed."""
        request = self.again.request
        original = seed.board.read_text(encoding="utf-8")
        placed = cool_seed(original, request, self.again.fixed)
        if placed.moved:
            placed = self.again.around(seed.seed, placed, original)
        if not request.place_only:
            return ground_room(self.router, self.again, seed.seed, placed)
        router = self.router
        return placed_only_seed(seed.seed, placed, traced=router.traced, grounds=router.grounds, order=request.order)


def _refused(decision: Decision) -> Outcome:
    return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))


class _BestSeed(NamedTuple):
    """The best seed so far: its rank (:func:`seed_rank`), its number and the board it leaves."""

    rank: tuple[float, ...]
    seed: int
    board: bytes


class SeedJudging(Protocol):
    """What judges one legal seed: its record and the board it leaves (``None`` when it leaves none)."""

    def judged(self, seed: PlacedSeed) -> Routing:
        """The seed judged (:meth:`_SeedJudge.judged`)."""
        ...


def judged_seeds(seeds: Sequence[PlacedSeed], judge: SeedJudging) -> tuple[list[PlaceSeedData], _BestSeed | None]:
    """Every placed seed judged in order (one the placer left illegal recorded unrouted), and the best that left a
    board; ``None`` when none did.

    Each judged record carries KRT's floorplan grade of the seed (:attr:`PlacedSeed.floorplan_errors`), which
    :func:`seed_rank` counts.

    Args:
        seeds: the seeds KRT placed.
        judge: what judges each legal one.

    Returns:
        The records in seed order, and the best seed that left a board.
    """
    judged: list[PlaceSeedData] = []
    best: _BestSeed | None = None
    for seed in seeds:
        if (skipped := unrouted_seed(seed)) is not None:
            judged.append(skipped)
            continue
        result, routed = judge.judged(seed)
        result = result.model_copy(
            update={"krt_floorplan_errors": seed.floorplan_errors, "krt_floorplan_rules": list(seed.floorplan_rules)}
        )
        judged.append(result)
        if routed is not None and (best is None or seed_rank(result) < best.rank):
            best = _BestSeed(seed_rank(result), seed.seed, routed)
    return judged, best


def place_board_auto(
    board: str | Path, *, request: PlaceRequest, settings: KrtSettings, force: bool = False
) -> Outcome:
    """Place ``board`` with KRT's placer, route every seed, write the best (see the module text).

    The answer is ``yes`` when the best seed was written with nothing unconnected and no DRC error (with
    ``place_only``: nothing refused and no lint error in its placement key); ``no`` when the write was refused, no
    seed was placed legally, or the best seed still falls short (it is written all the same, so the caller can look
    at it).

    Raises:
        InputError: ``board`` or the netlist is missing, a fixed part is not on the board, the board has a routed
            block, a part to place shares its reference with another footprint, or a silkscreen rule in the board's
            project file cannot be read.
        KrtSourceError, ToolMissingError, KrtBuildError: KRT could not be built.
        ToolError: a placer or router step could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
        AgentRunError: the LLM repair's agent never worked (see :func:`repair_failure`); the chosen seed was
            written all the same. When the guard refused that write the answer is ``no`` instead, and ``data.llm``
            says what failed.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return _refused(decision)
    limits = board_silk_limits(pcb)
    read = BoardAsRead(pcb)
    text = read.text
    refuse_block_groups(text)
    if request.llm is not None:
        llm_ready(request.llm)
    geo, roles = _roles(text, request)
    fixed = _fixed(geo, roles, request.fixed)
    refuse_shared_references(geo, roles)
    groups = placement_groups(geo, roles, order=plan_blocks(geo, roles, fixed=fixed).order)
    grounds = traced_grounds(geo, roles)
    options = placer_options(request, fixed, board=geo, roles=roles)
    router = _SeedRouter(pcb, request, settings, grounds, frozenset(roles.grounds))
    installation = provision(settings).installation
    # the footprints left with a shared reference all stand, and the placer's lock takes a reference: the first of them
    standing = lock_footprints(with_pin_types(text, roles.supply_pins), shared_references(geo))
    document = groups_document(groups, pcb.name)
    judge = _SeedJudge(router, _Replacer(installation, pcb, document, request, fixed))
    with placed_seeds(installation, pcb, document, options, text=standing) as run:
        steps = [PlacerStepData(tool=s.tool, returncode=s.returncode, log=s.log) for s in run.steps]
        judged, best = judged_seeds(run.seeds, judge)
        not_placed = "" if run.seeds else tracks_in_the_way(text)
    data = PlaceData(
        board=str(pcb),
        groups={g.name: list(g.refs) for g in groups},
        fixed=list(fixed),
        traced_grounds=list(grounds),
        steps=steps,
        seeds=sorted(judged, key=seed_rank),
        chosen=None,
        labels=None,
        write=None,
        seconds=0.0,
        not_placed=not_placed,
    )
    if best is None:
        return Outcome(
            command=_COMMAND, answer=Answer.NO, data=data.model_copy(update={"seconds": seconds_since(started)})
        )
    board_text = best.board.decode("utf-8")
    clean = best.rank[:2] == (0, 0)
    llm: LlmRepairData | None = None
    if request.llm is not None:
        necked = next(seed.ground_necked for seed in judged if seed.seed == best.seed)
        given = GivenBoard(board_text, frozenset(roles.grounds), necked)
        llm, board_text, clean = llm_step(pcb, given, request=request.llm, clean=clean)
    labelled = label_run(board_text, limits=limits)
    done = write_board(read, labelled.text.encode("utf-8"), force=force)
    data = data.model_copy(update={"llm": llm, "write": done.data, "seconds": seconds_since(started)})
    if not done.written:
        # the LLM repair's failure stays in ``llm``: raised, it would say that the seed was written
        refused = data.model_copy(update={"not_written": done.not_written})
        return Outcome(command=_COMMAND, answer=Answer.NO, data=refused)
    if (failed := repair_failure(llm, seed=best.seed, pcb=pcb)) is not None:
        raise failed
    update = {"chosen": best.seed, "labels": labelled.labels, "texts_note": texts_note(text)}
    data = data.model_copy(update=update)
    answer = Answer.YES if clean else Answer.NO
    return Outcome(command=_COMMAND, answer=answer, data=data, skipped=done.skipped)


def llm_step(
    pcb: Path, given: GivenBoard, *, request: LlmRepairRequest, clean: bool
) -> tuple[LlmRepairData, str, bool]:
    """The LLM repair on the chosen board: what it did, the board to go on with, and whether that one is clean.

    The agent's board replaces the one given only when :func:`repair_with_llm` returns it (better, same pad
    nets); clean is then judged from its score, else ``clean`` (the chosen seed's) stands.
    """
    data, repaired = repair_with_llm(pcb, given, request=request)
    if repaired is None or data.after is None:
        return data, given.text, clean
    return data, repaired, (data.after.unconnected, data.after.drc_errors) == (0, 0)


def repair_failure(llm: LlmRepairData | None, *, seed: int, pcb: Path) -> AgentRunError | None:
    """The error to raise once ``pcb`` holds ``seed`` when the LLM repair's agent never worked; else ``None``.

    It is raised only after the write, so the placement (minutes per seed) is not lost to an agent that could not
    work; the error still says the repair asked for did not happen, rather than the answer reading as a repair
    that found nothing.
    """
    if llm is None or not llm.failed:
        return None
    return AgentRunError(f"{llm.failed}; the chosen seed {seed} was written to {pcb} without the LLM repair")
