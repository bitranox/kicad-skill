"""``route all`` in order: supply, signals, ground through its pour, then only the ground pads it missed (plan 5d).

Everything happens on a staged copy of the board; only the finished result reaches the board, through
the write guard, exactly as :func:`~kicad_skill.adapters.operations.routing.route_board` writes it.

1. **Cooling copper** for each heat part, laid out where it stands now
   (:mod:`~kicad_skill.domain.pcb.cooling`): its tab pad set to a solid zone connection, its thermal
   vias, and a keep-out over its box that keeps every track out. The zones and the keep-out an earlier
   run laid for the part are taken away first, and its thermal vias too when the part was moved since
   (:mod:`~kicad_skill.domain.pcb.laid_cooling`).
2. **Supply pass**, then **signal pass** (:func:`~kicad_skill.domain.routing.order.order_runs`). The thermal vias a
   run took away are laid again right after it (:mod:`~kicad_skill.domain.pcb.thermal_vias`).
3. **Pours**: the board's ground zones are kept; the one ground net without a zone gets the rest of
   the board on both copper layers (the board minus every other ground's zone, a split gap away).
   Each heat part gets its solid cooling zones, and the fills the board had go
   (:func:`~kicad_skill.adapters.operations.ground_repair.with_pours`). KiCad fills them
   (``--refill-zones --save-board``).
4. **Ground repair** of what the filled pours leave open: stitch vias, a pass per open ground net, solid pads where
   relief spokes starve (:func:`~kicad_skill.adapters.operations.ground_repair.repair_grounds`).
5. The DRC that decides the write.

A routed block stays as it is: a board with a broken block group is refused before the router is built, all of a
block's copper is locked on the copy, and a result that lost any of it is not written.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import project_text, read_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import RoutedBoard, run_on_copy, stage_copy
from kicad_skill.adapters.operations.block_guard import require_intact_groups
from kicad_skill.adapters.operations.ground_repair import (
    GroundRepair,
    board_coolings,
    ground_pours,
    repair_grounds,
    with_cooling_areas,
    with_pours,
)
from kicad_skill.adapters.operations.held_nets import left_nets, locked_nets
from kicad_skill.adapters.operations.kept_cooling import cooling_shortfalls
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, write_data
from kicad_skill.adapters.operations.routing import RouteRun, finish_route, stage_to_compare
from kicad_skill.adapters.operations.routing_results import CoolingData, OrderData, PassData
from kicad_skill.adapters.operations.staged_run import StagedRun, route_as_wide, route_passes
from kicad_skill.domain.pcb.attached_tracks import without_attached_tracks
from kicad_skill.domain.pcb.block_copper import held_nets, with_locked_blocks
from kicad_skill.domain.pcb.block_judge import open_nets
from kicad_skill.domain.pcb.cooling import (
    cooling_rules,
    laid_places,
    thermal_resistance,
)
from kicad_skill.domain.pcb.cooling_room import with_open_keepouts
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import cooling_after_moves, without_outdated_cooling
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.roles import derive_roles, given_roles_from_toml
from kicad_skill.domain.pcb.thermal_vias import (
    loose_vias_of,
    standing_vias,
    with_thermal_vias,
    with_vias_of,
)
from kicad_skill.domain.pcb.zones import filled_areas, joined_fill_areas, remove_named
from kicad_skill.domain.routing.copper import net_copper
from kicad_skill.domain.routing.order import SUPPLY_WIDTH, NetGroups, OrderRequest, net_groups
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind, krt_name
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.ground_repair import GroundPours
    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.net_clearances import NetClearances
    from kicad_skill.domain.routing.rules import RouteRules

__all__ = ["PartReroute", "cooling_data", "order_request", "reroute_part", "route_board_ordered"]


def _ground_tracks(text: str, grounds: Sequence[str]) -> int:
    copper = net_copper(text)
    return sum(copper[net].tracks for net in grounds if net in copper)


def _order_data(repair: GroundRepair, passes: list[PassData], final: str, pours: GroundPours) -> OrderData:
    """The order report of the board ``final``, its cooling left empty for the caller to fill."""
    return OrderData(
        passes=[*passes, *repair.passes],
        pours=[pours.rest] if pours.rest is not None else [],
        solid_pads=[f"{reference}.{number}" for reference, number in repair.solid],
        ground_open_after_fill=repair.open_after,
        stitch_vias=repair.stitched,
        ground_necked=list(repair.necked),
        ground_tracks=_ground_tracks(final, pours.grounds),
        cooling=[],
    )


def cooling_data(text: str, coolings: Sequence[Cooling]) -> list[CoolingData]:
    """Each heat part's cooling copper on the filled board: its own zones, and all the copper joined to its tab.

    The estimate reads the joined copper: a pour of the tab's net that abuts the cooling zones is part of the
    heatsink, and leaving it out reports a part as worse cooled than it is.

    Args:
        text: the routed board, its zones filled.
        coolings: the heat parts' cooling layouts.

    Returns:
        One record per heat part, in the order given.
    """
    out: list[CoolingData] = []
    vias = read_board(text).vias
    for cooling in coolings:
        area = round(sum(filled_areas(text, f"cooling {cooling.reference}").values()), 1)
        joined = round(sum(joined_fill_areas(text, cooling.net, cooling.tab_centre).values()), 1)
        rth = thermal_resistance(cooling.footprint, joined)
        box = cooling.box
        out.append(
            CoolingData(
                reference=cooling.reference,
                net=cooling.net,
                tab_pad=cooling.tab_pad,
                box=[round(v, 3) for v in (box.x0, box.y0, box.x1, box.y1)],
                vias=standing_vias(cooling, vias),
                area_mm2=area,
                joined_mm2=joined,
                rth_c_per_w=None if rth is None else round(rth, 1),
            )
        )
    return out


def order_request(
    rules: RouteRules,
    *,
    supply_width: float = SUPPLY_WIDTH,
    roles_file: str | None = None,
    netlist_file: str | None = None,
) -> OrderRequest:
    """The ordered route's request, with the roles read from ``roles_file`` (a ``roles.toml``) and the netlist from
    ``netlist_file`` (a ``.net``) when they are given.

    Raises:
        InputError: ``roles_file`` is not an existing ``.toml`` file, or ``netlist_file`` not an existing ``.net``.
        RolesFileError: the roles file does not read as roles.
    """
    given = None
    if roles_file is not None:
        given = given_roles_from_toml(read_text(existing_file(roles_file, suffixes=(".toml",), role="roles file")))
    netlist = None
    if netlist_file is not None:
        netlist = parse_netlist(read_text(existing_file(netlist_file, suffixes=(".net",), role="netlist")))
    return OrderRequest(rules=rules, supply_width=supply_width, given=given, netlist=netlist)


def route_board_ordered(
    board: str | Path,
    *,
    order: OrderRequest,
    settings: KrtSettings,
    force: bool = False,
    keep_partial: bool = False,
) -> Outcome:
    """Route every net of ``board`` in the order of the module text and write the result through the guard.

    Args:
        board: the ``.kicad_pcb``.
        order: the rules, the supply width, the pours' settings and the roles only the caller knows.
        settings: the router build to use.
        force: overwrite a board with uncommitted changes (a ``.bak`` keeps them).
        keep_partial: write a result that left nets unconnected or DRC errors.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``, a block group of it is broken, or two ground nets
            have no zone.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    rules = order.rules
    request = RouteRequest(action=RouteAction.ROUTE, scope=RouteScope(kind=ScopeKind.ALL), rules=rules)
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command="route", answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    read = BoardAsRead(pcb)
    text = read.text
    geo = read_board(text)
    unchecked = require_intact_groups(text, order.block_reading(geo))
    # Without the netlist: routing reads the ground nets, the power entry and the heat parts, never the blocks, and a
    # ground net only the netlist names has no pad on the board, so it must not join the ground pass.
    roles = derive_roles(geo, given=order.given)
    nets = net_groups(geo, roles)
    coolings = board_coolings(pcb, geo, roles.heat_sources)
    # cooling copper is laid anew, so a ground that has only an earlier run's still needs its pour
    bare = without_outdated_cooling(text, coolings)
    pours = ground_pours(read_board(bare.text), nets.ground)
    clearances = net_clearances(project_text(pcb))
    built = provision(settings)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="kicad_skill_order_") as tmp:
        run = StagedRun(partial(run_on_copy, built.installation), stage_copy(pcb, Path(tmp)))
        run.edit(with_cooling_areas(with_locked_blocks(text), coolings, clearances))
        run.after_run = partial(with_thermal_vias, coolings=coolings, clearances=clearances)
        passes, ok = route_passes(run, nets, rules, supply_width=order.supply_width)
        run.after_run = None
        repair = GroundRepair()
        if ok:
            run.edit(with_pours(run.text, pours, coolings, order.pour))
            repair = _repaired(run, pours, order, coolings)
            ok = repair.ok
        content = run.copy.read_bytes() if ok else None
        final = run.text
    routed = RoutedBoard(runs=tuple(run.runs), board=content, seconds=round(time.monotonic() - started, 2))
    report = _order_data(repair, passes, final, pours)
    report = report.model_copy(update={"cooling": cooling_data(final, coolings)})
    routing = RouteRun(
        request=request,
        built=built,
        routed=routed,
        before=net_copper(text),
        text=text,
        skipped=(
            *unchecked,
            *left_nets(bare.locked_nets),
            *(cooling_shortfalls(final, coolings, clearances) if ok else ()),
        ),
    )
    return finish_route(read, routing, force=force, keep_partial=keep_partial, order=report)


@dataclass(frozen=True)
class PartReroute:
    """Which part's connections to route again, under which order, and how the result may be written.

    Attributes:
        reference: the part.
        order: the rules, the supply width, the pours' settings, the roles only the caller knows, the neck.
        force: overwrite a board with uncommitted changes (a ``.bak`` keeps them).
        keep_partial: write a result that left nets unconnected or DRC errors.
        along: the parts that moved with it.
        cooled: the moved heat parts whose cooling copper was taken off before the move; it is laid again round them.
    """

    reference: str
    order: OrderRequest
    force: bool = False
    keep_partial: bool = False
    along: tuple[str, ...] = ()
    cooled: tuple[str, ...] = ()

    @property
    def parts(self) -> tuple[str, ...]:
        """The part and the parts that moved with it."""
        return (self.reference, *self.along)


def _repaired(run: StagedRun, pours: GroundPours, order: OrderRequest, coolings: Sequence[Cooling]) -> GroundRepair:
    """The grounds of the poured copy repaired, then the keep-outs of ``coolings`` open where a track lies in them.

    They come off last, so every run is kept out of the cooling copper.
    """
    repair = repair_grounds(run, pours, order, refill=refill_and_check)
    opened = with_open_keepouts(run.text, coolings)
    if opened != run.text:
        run.edit(opened)
    return repair


def _still_open(run: StagedRun, pcb: Path, finished: Callable[[str], str], nets: Collection[str]) -> tuple[str, ...]:
    """Which of ``nets`` are unconnected on the copy of ``run``, ``finished`` with the zones that come after the passes.

    Those can join a net the tracks alone leave open: the cooling zones of a heat part join its tab's.
    """
    with tempfile.TemporaryDirectory(prefix="kicad_skill_open_") as tmp:
        return open_nets(refill_and_check(stage_to_compare(pcb, Path(tmp), finished(run.text))), nets)


def _keeper(
    text: str, coolings: Sequence[Cooling], clearances: NetClearances, waiting: Collection[str]
) -> Callable[[str], str]:
    """What puts back the vias a run took: the thermal ones of ``coolings``, and the ground vias of the board ``text``
    on the nets ``waiting``, whose pour is off the board until the runs are done."""
    loose = loose_vias_of(text, waiting)
    return lambda routed: with_vias_of(with_thermal_vias(routed, coolings, clearances), loose)


def reroute_part(board: str | Path, part: PartReroute, *, settings: KrtSettings) -> Outcome:
    """Route the connections of a part again on a board ``route all`` routed, after the part was turned or moved.

    The parts that moved with it (``part.along``, its decoupling caps on a turn) are routed again with it. A routed
    block that a move took only some parts of has its new copper on the board by then: the caller routes it first
    (:func:`~kicad_skill.adapters.operations.routed_moves.route_anew`).

    Its routing is deleted first: its supply and signal nets are undone whole and routed again (the supply ones
    at their width, before the signals), and of its ground nets only the track chains that start at its pads
    go (:func:`without_attached_tracks`: ground vias stay, stitch and cooling vias among them). A net that a
    routed block holds copper of is not undone, only routed: the block's copper is locked and stays, and the
    router undoes no part of a net with a locked track (its copper outside the blocks is the caller's to delete,
    :func:`~kicad_skill.domain.pcb.block_moves.move_on_board` does). A net the user locked a track or via of
    keeps its copper for the same reason, and ``skipped`` names it. The rest pour
    is drawn again around the ground outlines the board holds now (the caller traces those for the part's new
    position, zones named ``place <net>``), and the grounds are repaired as in ``route all``: refill, stitch
    vias, ground passes, the neck if ``order`` asks for it, solid pads where spokes starve. The thermal vias of every
    heat part and the ground vias of the rest pour, which is off the board during the runs, are laid again after each
    run that took them.

    The board does not tell where a part stood before. The chains are looked for at its pads as they lie now, so on a
    board whose part has moved already the ground tracks at its old place stay, and so does the cooling copper of a
    heat part ``part.cooled`` does not name. :func:`~kicad_skill.domain.pcb.block_moves.move_on_board` takes both off
    before it moves a part.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``, it lacks one of the parts, or two ground
            nets have no zone.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    order = part.order
    request = RouteRequest(
        action=RouteAction.REROUTE, scope=RouteScope(kind=ScopeKind.COMPONENTS, names=part.parts), rules=order.rules
    )
    decision = check_write(pcb, force=part.force)
    if not decision.allowed:
        return Outcome(command="route", answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    read = BoardAsRead(pcb)
    text = read.text
    geo = read_board(text)
    # Without the netlist, as route_board_ordered derives them: the ground pass takes only nets the board has pads on.
    roles = derive_roles(geo, given=order.given)
    nets = net_groups(geo, roles)
    footprints = {fp.reference: fp for fp in geo.footprints if fp.reference in part.parts}
    missing = [reference for reference in part.parts if reference not in footprints]
    if missing:
        raise InputError(f"the board has no part {', '.join(missing)}")
    own = {pad.net for fp in footprints.values() for pad in fp.pads if pad.net}
    redo = NetGroups(
        supply=tuple(n for n in nets.supply if n in own), signal=tuple(n for n in nets.signal if n in own), ground=()
    )
    held = {net.shown for net in held_nets(text).values()}
    undone = [net for net in (*redo.supply, *redo.signal) if net not in held]
    shaped = remove_named(without_attached_tracks(text, part.parts, nets.ground).text, ["pour"])
    pours = ground_pours(read_board(remove_named(shaped, ["cooling"])), nets.ground)
    project = project_text(pcb)
    heat = cooling_after_moves(text, geo, roles.heat_sources, cooled=part.cooled, rules=cooling_rules(project))
    coolings = [cooling for cooling in heat if cooling.reference in {*laid_places(text), *part.cooled}]
    waiting = [pours.rest] if pours.rest is not None else []
    clearances = net_clearances(project)
    built = provision(settings)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="kicad_skill_reroute_") as tmp:
        run = StagedRun(partial(run_on_copy, built.installation), stage_copy(pcb, Path(tmp)))
        laid = [cooling for cooling in coolings if cooling.reference in part.cooled]
        run.edit(with_cooling_areas(with_locked_blocks(shaped), laid, clearances))
        run.after_run = _keeper(shaped, coolings, clearances, waiting)
        ok = not undone or run.route(("--nets", *(krt_name(n) for n in undone), "--undo"))
        passes: list[PassData] = []
        if ok:
            finished = partial(with_pours, pours=pours, coolings=laid, rules=order.pour)
            passes, ok = route_as_wide(run, redo, order, open_nets=partial(_still_open, run, pcb, finished))
        run.after_run = None
        repair = GroundRepair()
        if ok:
            run.edit(with_pours(run.text, pours, laid, order.pour))
            repair = _repaired(run, pours, order, laid)
            ok = repair.ok
        content = run.copy.read_bytes() if ok else None
        final = run.text
    routed = RoutedBoard(runs=tuple(run.runs), board=content, seconds=round(time.monotonic() - started, 2))
    report = _order_data(repair, passes, final, pours).model_copy(
        update={"cooling": cooling_data(final, heat), "narrower": sorted(run.narrower)}
    )
    short = cooling_shortfalls(final, coolings, clearances)
    routing = RouteRun(
        request=request,
        built=built,
        routed=routed,
        before=net_copper(text),
        skipped=(*locked_nets(text, undone), *(short if ok else ())),
    )
    return finish_route(read, routing, force=part.force, keep_partial=part.keep_partial, order=report)
