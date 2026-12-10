"""``route all`` in order: supply, signals, ground through its pour, then only the ground pads it missed (plan 5d).

Everything happens on a staged copy of the board; only the finished result reaches the board, through
the write guard, exactly as :func:`~kicad_skill.adapters.operations.routing.route_board` writes it.

1. **Cooling copper** for each heat part, laid out where it stands now
   (:mod:`~kicad_skill.domain.pcb.cooling`): its tab pad set to a solid zone connection, its thermal
   vias, and a keep-out over its box that keeps every track out.
2. **Supply pass**, then **signal pass** (:func:`~kicad_skill.domain.routing.order.order_runs`).
3. **Pours**: the board's ground zones are kept; the one ground net without a zone gets the rest of
   the board on both copper layers (the board minus every other ground's zone, a split gap away).
   Each heat part gets its solid cooling zones. KiCad fills them (``--refill-zones --save-board``).
4. **Stitch vias**: a filled piece of a ground net that nothing joins to the rest, lying over copper of its net on
   the other layer, gets a via there (:mod:`~kicad_skill.domain.pcb.stitch`), and the zones are filled again.
5. **Ground pass** for each ground net KiCad's DRC still lists unconnected items of after that:
   that net alone, every other ground's zone fenced off, the fence taken away afterwards. The router
   reaches only what the pour left unconnected: copper already joined by the fill counts as joined.
6. **Starved reliefs**: a pad KiCad's DRC finds fed by fewer relief spokes than the zone asks for
   (``starved_thermal``: tracks took the room of the others) joins its zones solidly instead, and the
   zones are filled once more. A solid joint never starves.
7. The DRC that decides the write.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import RoutedBoard, run_on_copy, stage_copy
from kicad_skill.adapters.operations.inputs import InputError, existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, write_data
from kicad_skill.adapters.operations.routing import RouteRun, finish_route
from kicad_skill.adapters.operations.routing_results import CoolingData, OrderData, PassData
from kicad_skill.domain.pcb.attached_tracks import without_attached_tracks
from kicad_skill.domain.pcb.cooling import (
    cooling_layout,
    cooling_zones,
    keepout_items,
    solid_pad,
    thermal_resistance,
    via_items,
)
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import derive_roles, given_roles_from_toml
from kicad_skill.domain.pcb.stitch import StitchRules, stitch_items, stitch_points
from kicad_skill.domain.pcb.zones import (
    COPPER_LAYERS,
    PourRules,
    ZoneError,
    filled_areas,
    insert_items,
    joined_fill_areas,
    keepout_item,
    pour_shapes,
    remove_named,
    zone_item,
)
from kicad_skill.domain.routing.copper import net_copper
from kicad_skill.domain.routing.order import (
    SUPPLY_WIDTH,
    NetGroups,
    OrderRequest,
    ground_run,
    item_nets,
    net_groups,
    order_runs,
)
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind, krt_name
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kicad_skill.adapters.krt.provision import KrtInstallation
    from kicad_skill.adapters.krt.router import KrtRun
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.polygon import Polygon
    from kicad_skill.domain.routing.rules import RouteRules

__all__ = ["PartReroute", "cooling_data", "order_request", "reroute_part", "route_board_ordered"]

_FENCE = "fence"
_AT = 0.005  # mm: a DRC item's position names the pad whose centre lies this close


def _zoned(board: BoardGeometry, grounds: Sequence[str]) -> dict[str, tuple[Polygon, ...]]:
    """Each ground net's own board zones (their outlines), for the grounds that have any."""
    out: dict[str, tuple[Polygon, ...]] = {}
    for zone in board.zones:
        if zone.net in grounds and not zone.is_keepout and zone.polygons:
            out[zone.net] = (*out.get(zone.net, ()), zone.polygons[0])
    return out


def _rest_pour(board: BoardGeometry, grounds: Sequence[str], zoned: Mapping[str, tuple[Polygon, ...]]) -> str | None:
    """The one ground net without a zone, which pours over the rest of the board; ``None`` when all have one.

    Raises:
        InputError: two ground nets or more have no zone, or the board has no outline.
    """
    bare = [net for net in grounds if net not in zoned]
    if not bare:
        return None
    if len(bare) > 1:
        raise InputError(
            f"ground nets {', '.join(bare)} have no zone; draw the zones of all of them but one "
            "(that one pours over the rest of the board)"
        )
    if board.outline is None:
        raise InputError("the board has no outline to pour the ground over")
    return bare[0]


def _pour_items(
    board: BoardGeometry, rest: str | None, zoned: Mapping[str, tuple[Polygon, ...]], rules: PourRules
) -> list[str]:
    """The rest pour's zones, one per copper layer; none when every ground has its own zone."""
    if rest is None or board.outline is None:
        return []
    given: dict[str, Polygon | None] = {
        f"{net} {i}": outline for net, outlines in zoned.items() for i, outline in enumerate(outlines)
    }
    shapes = pour_shapes({**given, rest: None}, board.outline, split_gap=rules.split_gap)
    return [zone_item(rest, layer, shapes[rest], name=f"pour {rest}", rules=rules) for layer in COPPER_LAYERS]


def _prepare(text: str, coolings: Sequence[Cooling]) -> str:
    for cooling in coolings:
        text = solid_pad(text, cooling.reference, cooling.tab_pad)
    return insert_items(text, [*keepout_items(coolings), *via_items(coolings)])


def _ground_tracks(text: str, grounds: Sequence[str]) -> int:
    copper = net_copper(text)
    return sum(copper[net].tracks for net in grounds if net in copper)


class _Run:
    """The staged copy and the runs made on it, stopping at the first that fails."""

    def __init__(self, installation: KrtInstallation, copy: Path) -> None:
        self.installation = installation
        self.copy = copy
        self.runs: list[KrtRun] = []

    def route(self, args: Sequence[str]) -> bool:
        self.runs.append(run_on_copy(self.installation, self.copy, args))
        return self.runs[-1].returncode == 0

    def edit(self, change: str) -> None:
        self.copy.write_text(change, encoding="utf-8")

    @property
    def text(self) -> str:
        return read_text(self.copy)


@dataclass(frozen=True)
class _GroundPasses:
    """The ground passes of one board: each open ground net routed alone, every other ground's pour fenced off.

    Attributes:
        zoned: each ground net's own zone outlines, the fences of the other grounds' passes.
        order: the request (rules, supply width).
        neck: let the track narrow where the supply width cannot pass (:func:`ground_run`).
    """

    zoned: Mapping[str, tuple[Polygon, ...]]
    order: OrderRequest
    neck: bool = False

    def route(self, run: _Run, open_nets: Sequence[str], passes: list[PassData]) -> bool:
        """Route each net of ``open_nets`` in a pass of its own, named in ``passes``; ``False`` at the first failure."""
        for net in open_nets:
            fences = [
                keepout_item(outline, COPPER_LAYERS, name=f"{_FENCE} {other} {i}")
                for other, outlines in self.zoned.items()
                if other != net
                for i, outline in enumerate(outlines)
            ]
            run.edit(insert_items(run.text, fences) if fences else run.text)
            passes.append(PassData(name=f"ground {net} neck" if self.neck else f"ground {net}", nets=[net]))
            order = self.order
            ok = run.route(ground_run(net, order.rules, supply_width=order.supply_width, neck=self.neck))
            run.edit(remove_named(run.text, [_FENCE]))
            if not ok:
                return False
        return True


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
                vias=len(cooling.vias),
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
        InputError: ``board`` is not an existing ``.kicad_pcb``, or two ground nets have no zone.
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
    text = read_text(pcb)
    geo = read_board(text)
    # Without the netlist: routing reads the ground nets, the power entry and the heat parts, never the blocks, and a
    # ground net only the netlist names has no pad on the board, so it must not join the ground pass.
    roles = derive_roles(geo, given=order.given)
    nets = net_groups(geo, roles)
    zoned = _zoned(geo, nets.ground)
    try:
        rest = _rest_pour(geo, nets.ground, zoned)
    except ZoneError as error:
        raise InputError(str(error)) from error
    coolings = cooling_layout(geo, roles.heat_sources)
    built = provision(settings)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="kicad_skill_order_") as tmp:
        run = _Run(built.installation, stage_copy(pcb, Path(tmp)))
        run.edit(_prepare(text, coolings))
        passes, ok = _passes(run, nets, rules, order.supply_width)
        repaired = _Repaired()
        if ok:
            pours = _pour_items(geo, rest, zoned, order.pour)
            run.edit(insert_items(run.text, [*pours, *cooling_zones(coolings, order.pour)]))
            repaired = _repair_grounds(run, nets.ground, _GroundPasses(zoned, order), passes)
            ok = repaired.ok
        content = run.copy.read_bytes() if ok else None
        final = run.text
    routed = RoutedBoard(runs=tuple(run.runs), board=content, seconds=round(time.monotonic() - started, 2))
    report = repaired.data(passes, final, pours=[rest] if rest is not None else [], grounds=nets.ground)
    report = report.model_copy(update={"cooling": cooling_data(final, coolings)})
    routing = RouteRun(request=request, built=built, routed=routed, before=net_copper(text))
    return finish_route(pcb, routing, force=force, keep_partial=keep_partial, order=report)


@dataclass(frozen=True)
class _Repaired:
    """What the ground repair did: whether every run succeeded, and what it found and added on the way."""

    ok: bool = True
    open_after: dict[str, int] = field(default_factory=dict[str, int])
    stitched: dict[str, int] = field(default_factory=dict[str, int])
    necked: tuple[str, ...] = ()
    solid: tuple[tuple[str, str], ...] = ()

    def data(self, passes: list[PassData], final: str, *, pours: list[str], grounds: Sequence[str]) -> OrderData:
        """The order report, its cooling left empty for the caller to fill."""
        return OrderData(
            passes=passes,
            pours=pours,
            solid_pads=[f"{reference}.{number}" for reference, number in self.solid],
            ground_open_after_fill=self.open_after,
            stitch_vias=self.stitched,
            ground_necked=list(self.necked),
            ground_tracks=_ground_tracks(final, grounds),
            cooling=[],
        )


def _repair_grounds(
    run: _Run, grounds: Sequence[str], ground_passes: _GroundPasses, passes: list[PassData]
) -> _Repaired:
    """Join every ground pad the filled pours leave open: stitch vias, ground passes, the neck if asked, solid pads.

    The pours must already be on the copy; they are filled here.
    """
    order = ground_passes.order
    open_after = _open_grounds(refill_and_check(run.copy), grounds)
    stitched = _stitch(run, sorted(open_after), order.rules)
    still_open = _open_grounds(refill_and_check(run.copy), grounds) if stitched else open_after
    ok = ground_passes.route(run, sorted(still_open), passes)
    necked: list[str] = []
    if ok and order.ground_neck and still_open:
        necked = sorted(_open_grounds(refill_and_check(run.copy), grounds))
        ok = replace(ground_passes, neck=True).route(run, necked, passes)
    solid = _starved_pads(refill_and_check(run.copy), read_board(run.text))
    if solid:
        edited = run.text
        for reference, number in solid:
            edited = solid_pad(edited, reference, number)
        run.edit(edited)
        refill_and_check(run.copy)
    return _Repaired(ok, open_after, stitched, tuple(necked), tuple(solid))


@dataclass(frozen=True)
class PartReroute:
    """Which part's connections to route again, under which order, and how the result may be written.

    Attributes:
        reference: the part.
        order: the rules, the supply width, the pours' settings, the roles only the caller knows, the neck.
        force: overwrite a board with uncommitted changes (a ``.bak`` keeps them).
        keep_partial: write a result that left nets unconnected or DRC errors.
    """

    reference: str
    order: OrderRequest
    force: bool = False
    keep_partial: bool = False
    along: tuple[str, ...] = ()

    @property
    def parts(self) -> tuple[str, ...]:
        """The part and the parts that moved with it."""
        return (self.reference, *self.along)


def reroute_part(board: str | Path, part: PartReroute, *, settings: KrtSettings) -> Outcome:
    """Route the connections of a part again on a board ``route all`` routed, after the part was turned or moved.

    The parts that moved with it (``part.along``, its decoupling caps on a turn) are routed again with it.

    Its routing is deleted first: its supply and signal nets are undone whole and routed again (the supply ones
    at their width, before the signals), and of its ground nets only the track chains that start at its pads
    go (:func:`without_attached_tracks`: ground vias stay, stitch and cooling vias among them). The rest pour
    is drawn again around the ground outlines the board holds now (the caller traces those for the part's new
    position, zones named ``place <net>``), and the grounds are repaired as in ``route all``: refill, stitch
    vias, ground passes, the neck if ``order`` asks for it, solid pads where spokes starve.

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
    text = read_text(pcb)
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
    shaped = text
    for reference in part.parts:
        shaped = without_attached_tracks(shaped, reference, nets.ground)
    shaped = remove_named(shaped, ["pour"])
    zoned = _zoned(read_board(remove_named(shaped, ["cooling"])), nets.ground)
    try:
        rest = _rest_pour(geo, nets.ground, zoned)
    except ZoneError as error:
        raise InputError(str(error)) from error
    built = provision(settings)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="kicad_skill_reroute_") as tmp:
        run = _Run(built.installation, stage_copy(pcb, Path(tmp)))
        run.edit(shaped)
        undone = (*redo.supply, *redo.signal)
        ok = not undone or run.route(("--nets", *(krt_name(n) for n in undone), "--undo"))
        passes: list[PassData] = []
        if ok:
            passes, ok = _passes(run, redo, order.rules, order.supply_width)
        repaired = _Repaired()
        if ok:
            run.edit(insert_items(run.text, _pour_items(read_board(run.text), rest, zoned, order.pour)))
            repaired = _repair_grounds(run, nets.ground, _GroundPasses(zoned, order), passes)
            ok = repaired.ok
        content = run.copy.read_bytes() if ok else None
        final = run.text
    routed = RoutedBoard(runs=tuple(run.runs), board=content, seconds=round(time.monotonic() - started, 2))
    report = repaired.data(passes, final, pours=[rest] if rest is not None else [], grounds=nets.ground)
    report = report.model_copy(update={"cooling": cooling_data(final, cooling_layout(geo, roles.heat_sources))})
    routing = RouteRun(request=request, built=built, routed=routed, before=net_copper(text))
    return finish_route(pcb, routing, force=part.force, keep_partial=part.keep_partial, order=report)


def _stitch(run: _Run, open_nets: Sequence[str], rules: RouteRules) -> dict[str, int]:
    """Stitch vias for each open ground net into the copy; how many each net got, nets with none left out."""
    size = StitchRules()
    via = StitchRules(via_size=rules.via_size or size.via_size, via_drill=rules.via_drill or size.via_drill)
    counts: dict[str, int] = {}
    for net in open_nets:
        points = stitch_points(run.text, net, via)
        if points:
            run.edit(insert_items(run.text, stitch_items(points, net, via)))
            counts[net] = len(points)
    return counts


def _passes(run: _Run, nets: NetGroups, rules: RouteRules, supply_width: float) -> tuple[list[PassData], bool]:
    """The supply and signal passes on the copy, and whether every run of them succeeded."""
    names: list[PassData] = []
    if nets.supply:
        names.append(PassData(name="supply", nets=list(nets.supply)))
    if nets.signal:
        names.append(PassData(name="signal", nets=list(nets.signal)))
    passes: list[PassData] = []
    for data, args in zip(names, order_runs(nets, rules, supply_width=supply_width), strict=True):
        passes.append(data)
        if not run.route(args):
            return passes, False
    return passes, True


def _starved_pads(report: DrcReport, board: BoardGeometry) -> list[tuple[str, str]]:
    """The pads (reference, number) KiCad's DRC names in a ``starved_thermal`` finding, found by their position."""
    found: list[tuple[str, str]] = []
    for violation in report.violations:
        if violation.type != "starved_thermal":
            continue
        for item in violation.items:
            if item.pos is None:
                continue
            pad = next(
                (
                    (fp.reference, p.number)
                    for fp in board.footprints
                    for p in fp.pads
                    if abs(p.centre.x - item.pos.x) < _AT and abs(p.centre.y - item.pos.y) < _AT
                ),
                None,
            )
            if pad is not None and pad not in found:
                found.append(pad)
    return found


def _open_grounds(report: DrcReport, grounds: Sequence[str]) -> dict[str, int]:
    """Per ground net, how many unconnected items KiCad's DRC lists that name it; nets with none left out."""
    counts: dict[str, int] = {}
    for item in report.unconnected_items:
        for net in item_nets(i.description for i in item.items) & set(grounds):
            counts[net] = counts.get(net, 0) + 1
    return counts
