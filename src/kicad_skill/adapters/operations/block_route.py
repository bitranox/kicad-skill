"""One schematic block routed alone on its cut-out, and judged there and on the full board.

:func:`route_block` cuts the block out of the full board as it stands (the copper of the blocks routed before it goes
along as obstacles), runs the supply and signal passes on that small board, and copies what the router added back,
locked and grouped. It then says everything that speaks against the block (:class:`BlockFault`); the caller decides
what a fault means.

The boards routed on are prepared as ``route all`` prepares its own, and in its order
(:mod:`~kicad_skill.adapters.operations.route_order`): the heat parts' cooling areas (keep-out, thermal vias, solid tab
pad) lie on the board before a block is cut out of it, so no block runs a track where ``route all`` will allow none.
The solid cooling zones come after the passes there too, before the cut-out is checked: they join the tab's net, and
the thermal vias, obstacles on no net while the block is routed, join their layers.
:func:`trial_route` goes on from there on a throwaway copy of the full board: it routes the nets that leave the blocks,
then adds the pour of the ground that has none and the solid cooling zones, and repairs the grounds with ``route
all``'s own repair. Nothing of this is on the board a block is copied back to (:attr:`FullBoard.text`).

**Ground faults** (:func:`~kicad_skill.domain.pcb.block_judge.ground_faults`) are therefore not judged block by block:
a ground pad a block walls in is often one the repair joins again. The trial says which are left once it is done; every
other error is the block's as soon as the full board gains it.

**Other poured nets** are treated alike: a block's track may cut the pour of a supply the block does not route, and a
later pass may join it again. :attr:`FullBoard.joints` and :attr:`Trial.joints` say which pads such a pour joins before
the block, after it and after the trial; the caller compares them.

**Old ground vias** give way. A block is cut out of the board without its loose ground vias
(:func:`~kicad_skill.domain.pcb.block_copper.loose_ground_vias`), so none bars its way; ground tracks, arcs and locked
vias stay obstacles. On the full board the vias that touch the block's copper go first, then those KiCad's DRC names
beside it (:func:`board_with_blocks`), and all others stay. After a move the thermal vias of a heat part that stayed
stay too (:attr:`BlockPlan.standing`): no later step lays them again. The DRC reports every error of a track, so one
check names them all, however many there are. Ground copper that is left but that KiCad puts on another net is a fault.

Every DRC here is of a staged copy whose zones KiCad has just refilled, beside the board's own ``.kicad_pro`` and
``.kicad_dru``: on an old fill each new track through poured ground is reported as a clearance error, and the ground
pads are judged against copper that is no longer there. Where the project ignores open links, its staged copy
makes them an error: every verdict on a connection rests on them. The user's project file stays as it is.

The router and KiCad's check are reached through :class:`BlockTools`. A router run that fails or runs past its timeout
is the block's fault, so the other blocks still get their turn. A kicad-cli that is missing or fails is not: nothing
can be judged without it, so it propagates.
"""

from __future__ import annotations

import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import cached_property, partial
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_cli.runner import ToolError
from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import run_on_copy
from kicad_skill.adapters.operations.clear_loose import ClearedNet
from kicad_skill.adapters.operations.ground_repair import repair_grounds, with_cooling_areas, with_pours
from kicad_skill.adapters.operations.results import seconds_since
from kicad_skill.adapters.operations.routing import drc_summary, stage_to_compare
from kicad_skill.adapters.operations.routing_results import DrcSummary
from kicad_skill.adapters.operations.staged_run import StagedRun, route_as_wide
from kicad_skill.domain.check.report import DrcReport
from kicad_skill.domain.pcb.block_area import BlockAreaError, area_margin, block_area
from kicad_skill.domain.pcb.block_copper import (
    BlockCopperError,
    loose_ground_vias,
    new_copper,
    touching_vias,
    with_routed_block,
    without_vias,
)
from kicad_skill.domain.pcb.block_judge import (
    NetJoints,
    errors_naming,
    gained_errors,
    ground_faults,
    named_vias,
    net_joints,
    open_nets,
    renetted_grounds,
    unfilled_grounds,
    without_ground_faults,
)
from kicad_skill.domain.pcb.cooling import cooling_zones, via_items
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.cut_out import CutOutError, cut_out
from kicad_skill.domain.pcb.cut_out_cooling import netless_vias_off, vias_within
from kicad_skill.domain.pcb.keep_clear import track_gaps
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.thermal_vias import with_thermal_vias
from kicad_skill.domain.pcb.zones import insert_items, without_fills
from kicad_skill.domain.routing.order import NetGroups, OrderRequest
from kicad_skill.domain.routing.raw_names import with_raw_nets
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.ground_repair import GroundPours
    from kicad_skill.adapters.operations.staged_run import RouterCall
    from kicad_skill.domain.pcb.block_copper import LooseVia
    from kicad_skill.domain.pcb.block_judge import GroundCopper, GroundFault
    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.cut_out import CutOut
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.net_clearances import NetClearances
    from kicad_skill.domain.pcb.polygon import Polygon

__all__ = [
    "NO_COPPER",
    "RENETTED",
    "BlockData",
    "BlockFault",
    "BlockPlan",
    "BlockResult",
    "BlockTools",
    "FaultKind",
    "FullBoard",
    "Trial",
    "block_margin",
    "board_with_blocks",
    "check_board",
    "deleted_ground",
    "error_counts",
    "ground_faults_for_route_all",
    "new_renetted",
    "route_block",
    "router_tools",
    "trial_route",
]


#: What is said of ground copper that KiCad no longer has on its ground.
RENETTED = "KiCad puts ground copper on the net of the copper it touches"


class FaultKind(str, Enum):
    """What speaks against a block."""

    NOT_CUT_OUT = "not_cut_out"
    ROUTER_FAILED = "router_failed"
    NOT_GROUPED = "not_grouped"
    OPEN_NET = "open_net"
    CUT_OUT_ERROR = "cut_out_error"
    BOARD_ERROR = "board_error"
    GROUND_PAD = "ground_pad"
    LEAVING_NET = "leaving_net"
    OPENED_NET = "opened_net"


#: The faults of a block that gave no copper a write could take.
NO_COPPER: Final = frozenset({FaultKind.NOT_CUT_OUT, FaultKind.ROUTER_FAILED, FaultKind.NOT_GROUPED})


class BlockFault(BaseModel, frozen=True):
    """One thing that speaks against a block, as a kind and a sentence."""

    kind: FaultKind
    message: str


class BlockData(BaseModel, frozen=True):
    """One block's routing.

    Attributes:
        name: the block.
        area_mm2: the area it was routed in; ``None`` when it could not be cut out.
        pieces: how many separate pieces that area has.
        nets: the nets routed: two pads or more in the block, grounds left out. None: nothing to route, no group.
        tracks: the tracks and arcs the router added.
        vias: the vias it added.
        drc: the cut-out's DRC; its errors include those the cut edge causes. ``None`` when no route finished.
        faults: everything that speaks against the block; empty when it passed.
        written: whether its copper and its group are on the written board.
        seconds: wall time.
    """

    name: str
    area_mm2: float | None = None
    pieces: int = 0
    nets: list[str] = []
    tracks: int = 0
    vias: int = 0
    drc: DrcSummary | None = None
    faults: list[BlockFault] = []
    written: bool = False
    seconds: float = 0.0


def _refill_and_name_all(staged: Path) -> DrcReport:
    return refill_and_check(staged, all_track_errors=True)


@dataclass(frozen=True)
class BlockTools:
    """The programs a block run needs, and where its temporary boards go.

    Attributes:
        router: one router run on a staged board.
        refill: refills a staged board's zones, saves it, and returns its DRC.
        temp_root: the folder the temporary folders are made in; ``None`` for the system's.
    """

    router: RouterCall
    refill: Callable[[Path], DrcReport] = _refill_and_name_all
    temp_root: Path | None = None

    def folder(self) -> tempfile.TemporaryDirectory[str]:
        """A fresh temporary folder, removed when its ``with`` block ends."""
        return tempfile.TemporaryDirectory(prefix="kicad_skill_blocks_", dir=self.temp_root)


def router_tools(settings: KrtSettings) -> BlockTools:
    """The router build ``settings`` name, built when it is missing, and kicad-cli.

    Raises:
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
    """
    return BlockTools(router=partial(run_on_copy, provision(settings).installation))


def block_margin(pcb: Path, given: float | None) -> float:
    """How far a block's courtyards are grown on the board ``pcb``, mm: ``given``, or what its project asks for.

    Raises:
        InputError: ``given`` is not a finite number, or is below the floor the project sets.
    """
    try:
        return area_margin(project_text(pcb), given)
    except BlockAreaError as error:
        raise InputError(str(error)) from error


def deleted_ground(before: str, after: str) -> list[ClearedNet]:
    """How many loose ground vias the board ``after`` lacks of those of the board ``before``, by net."""
    had, has = (Counter(via.view.net for via in loose_ground_vias(text)) for text in (before, after))
    return [ClearedNet(net=net, tracks=0, vias=count) for net, count in sorted((had - has).items())]


@dataclass(frozen=True)
class BlockPlan:
    """What stays the same for every block of a run.

    Attributes:
        pcb: the board file; its project and rules files are copied beside every staged board.
        board: the board read, for the parts (no part moves).
        parts: each block's parts by block name.
        nets: the full board's nets by pass; a cut-out's are chosen from them, so widths are the full board's.
        margin: how far a block's courtyards are grown, mm.
        tools: the router and KiCad.
        pours: where each ground pours, and the one that has no zone yet.
        coolings: the heat parts' cooling copper, as ``route all`` lays it out.
        order: the rules, the supply width and the pours' settings: ``route all``'s defaults.
        standing: the cooling copper whose thermal vias no block's copper takes away, as it lies: that of the heat parts
            a move left in place. ``route-blocks`` names none.
    """

    pcb: Path
    board: BoardGeometry
    parts: Mapping[str, tuple[str, ...]]
    nets: NetGroups
    margin: float
    tools: BlockTools
    pours: GroundPours
    coolings: tuple[Cooling, ...]
    order: OrderRequest = field(default_factory=OrderRequest)
    standing: tuple[Cooling, ...] = ()

    @cached_property
    def poured_nets(self) -> tuple[str, ...]:
        """The nets but the grounds that have a pour: new copper can part one, and no track of the board."""
        nets = {zone.net for zone in self.board.zones if zone.net}
        return tuple(sorted(nets - set(self.nets.ground)))

    @cached_property
    def clearances(self) -> NetClearances:
        """How far apart the board's project wants copper of two nets."""
        return net_clearances(project_text(self.pcb))

    def prepared(self, text: str) -> str:
        """The board ``text`` as ``route all`` has it before its first pass: with the cooling areas."""
        return with_cooling_areas(text, self.coolings, self.clearances) if self.coolings else text

    def poured(self, text: str) -> str:
        """``text`` as ``route all`` has it after its passes: with the missing pour and the cooling zones, unfilled."""
        return with_pours(text, self.pours, self.coolings, self.order.pour)

    def passes(self, chosen: Collection[str]) -> NetGroups:
        """The supply and signal nets among ``chosen``; no ground."""
        return NetGroups(
            supply=tuple(net for net in self.nets.supply if net in chosen),
            signal=tuple(net for net in self.nets.signal if net in chosen),
            ground=(),
        )


@dataclass(frozen=True)
class FullBoard:
    """The full board at one point of a run.

    Attributes:
        text: the board, its zones as they were in the file.
        refilled: the same board as KiCad saved it with its zones refilled.
        report: KiCad's DRC of the refilled board.
        others: that report without the ground faults, which are judged after the trial repair.
        grounds: the ground faults on it.
        joints: which pads of each other poured net it joins.
        renetted: the ground copper KiCad put on another net when it loaded the board.
    """

    text: str
    refilled: bytes
    report: DrcReport
    others: DrcReport
    grounds: frozenset[GroundFault]
    joints: NetJoints
    renetted: frozenset[GroundCopper]


@dataclass(frozen=True)
class BlockResult:
    """A block's report, and the full board with its copper and group; no board when it has none to give.

    Attributes:
        data: the report.
        board: the full board.
        tab_nets: the nets of the block that a heat part's cooling copper joins, connected on the cut-out that had it.
        copper: the tracks, arcs and vias of the block, as the router wrote them.
        narrower: the nets drawn narrower in it than they stood before a move (:attr:`StagedRun.narrower`).
    """

    data: BlockData
    board: FullBoard | None = None
    tab_nets: tuple[str, ...] = ()
    copper: tuple[str, ...] = ()
    narrower: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Trial:
    """What the trial route and its ground repair left, or why nothing could be judged.

    Attributes:
        open: those of the nets it routed still unconnected once the repair is done.
        failure: why a pass did not finish; nothing else but ``in_repair`` is set then.
        in_repair: whether it was a pass of the ground repair that did not finish.
        left: the ground faults still there after the repair, those the board had before any block among them.
        repair_errors: how many DRC errors of each type the repair itself added.
        unfilled: the open grounds with no copper in their zones, whose pads nothing can be said of.
        joints: which pads of each other poured net it joins; none open when a pass did not finish.
    """

    open: tuple[str, ...] = ()
    failure: str = ""
    in_repair: bool = False
    left: frozenset[GroundFault] = frozenset()
    repair_errors: Mapping[str, int] = field(default_factory=dict[str, int])
    unfilled: tuple[str, ...] = ()
    joints: NetJoints = field(default_factory=NetJoints)


@dataclass(frozen=True)
class _CutRun:
    """A block's passes on its cut-out: the copper they added, the nets drawn narrower than they stood and the DRC of
    it, or why they gave none."""

    cut: CutOut
    area: tuple[Polygon, ...]
    copper: tuple[str, ...] = ()
    narrower: frozenset[str] = frozenset()
    report: DrcReport = field(default_factory=DrcReport)
    failure: str = ""


def check_board(plan: BlockPlan, text: str) -> FullBoard:
    """The full board ``text`` refilled and checked by KiCad on a staged copy.

    Raises:
        KicadCliError, ReportError: KiCad's check could not run or be read.
        OSError: the temporary folder cannot be made or written.
    """
    with plan.tools.folder() as tmp:
        staged = stage_to_compare(plan.pcb, Path(tmp), text)
        report = plan.tools.refill(staged)
        refilled = staged.read_bytes()
    saved, grounds = refilled.decode("utf-8"), plan.nets.ground
    return FullBoard(
        text=text,
        refilled=refilled,
        report=report,
        others=without_ground_faults(report, plan.board, grounds),
        grounds=ground_faults(report, saved, grounds),
        joints=net_joints(report, saved, plan.poured_nets),
        renetted=renetted_grounds(text, saved),
    )


def board_with_blocks(plan: BlockPlan, text: str, copper: Mapping[str, Sequence[str]]) -> FullBoard:
    """The full board ``text`` with the copper of each block in ``copper``, without the ground vias in its way.

    A thermal via of ``plan.standing`` in its way stays, and the board's check tells what is wrong there.

    Raises:
        BlockCopperError: a block's copper cannot be grouped.
        KicadCliError, ReportError: KiCad's check could not run or be read.
        OSError: the temporary folder cannot be made or written.
    """
    for block, written in copper.items():
        text = with_routed_block(text, block=block, references=plan.parts[block], copper=written)
    added = [item for written in copper.values() for item in written]
    text = without_vias(text, _giving_way(plan, touching_vias(text, added)))
    names = {item_id(spans(written)) for written in added}
    while True:  # each turn takes vias away; a report KiCad cut short at its error limit needs one more
        full = check_board(plan, text)
        near = _giving_way(plan, named_vias(text, names, full.report))
        if not near:
            return full
        text = without_vias(text, near)


def _giving_way(plan: BlockPlan, vias: Sequence[LooseVia]) -> tuple[LooseVia, ...]:
    held = {(cooling.net, at) for cooling in plan.standing for at in cooling.vias}
    return tuple(via for via in vias if (via.view.net, via.view.position) not in held)


def ground_faults_for_route_all(plan: BlockPlan, full: FullBoard) -> frozenset[GroundFault]:
    """The ground faults of ``full``, and those that show once it has the pour and the cooling copper it lacks.

    A ground without a zone has no copper a pad could be cut off from until ``route all`` draws its pour.

    Raises:
        KicadCliError, ReportError: KiCad's check could not run or be read.
        OSError: the temporary folder cannot be made or written.
    """
    text = plan.poured(plan.prepared(full.text))
    return full.grounds if text == full.text else full.grounds | check_board(plan, text).grounds


def _passes_over(
    plan: BlockPlan,
    staged: Path,
    nets: Collection[str],
    *,
    area: Sequence[Polygon] = (),
    after_run: Callable[[str], str] | None = None,
) -> StagedRun:
    """The passes over ``nets`` on the board ``staged``, a cut-out of ``area`` or the full board; the run says whether
    one failed."""
    run = StagedRun(plan.tools.router, staged)
    run.after_run = after_run
    route_as_wide(run, plan.passes(nets), plan.order, open_nets=partial(_still_open, plan, run, area))
    run.after_run = None
    return run


def _still_open(plan: BlockPlan, run: StagedRun, area: Sequence[Polygon], nets: Collection[str]) -> tuple[str, ...]:
    """Which of ``nets`` are unconnected on the copy of ``run``, the cooling copper that joins a tab's net on it."""
    with plan.tools.folder() as tmp:
        staged = stage_to_compare(plan.pcb, Path(tmp), _with_tab_copper(plan, run.text, nets, area))
        return open_nets(plan.tools.refill(staged), nets)


def _with_tab_copper(plan: BlockPlan, text: str, nets: Collection[str], area: Sequence[Polygon]) -> str:
    """``text`` with the cooling zones of the heat parts whose tab is on one of ``nets``.

    A heat part's tab net is joined by its cooling copper, which the keep-out left the router no way to replace. The
    thermal vias a cut-out carries on no net go back on the tab's. One at the edge of the cut-out's ``area`` is left
    out: the zone's fill ends before it here, and goes on on the full board, which carries none of them so.
    """
    joined = [cooling for cooling in plan.coolings if cooling.net in nets]
    if not joined:
        return text
    bare, stood = netless_vias_off(text, joined)
    vias = vias_within(stood, area, track_gaps(project_text(plan.pcb)).edge)
    copper = with_raw_nets([*via_items(vias), *cooling_zones(joined, plan.order.pour)], bare)
    return insert_items(without_fills(bare), copper)


def _on_cut_out(plan: BlockPlan, made: _CutRun) -> _CutRun:
    """``made`` with what the passes on its cut-out gave."""
    with plan.tools.folder() as tmp:
        staged = stage_to_compare(plan.pcb, Path(tmp), made.cut.text)
        try:
            run = _passes_over(plan, staged, made.cut.nets, area=made.area)
            # read before the refill, which has KiCad save the board and write every item its own way
            copper = () if run.failure else new_copper(made.cut.text, run.text)
        except (ToolError, BlockCopperError) as error:
            return replace(made, failure=str(error))
        if run.failure:
            return replace(made, failure=run.failure)
        run.edit(_with_tab_copper(plan, run.text, made.cut.nets, made.area))
        return replace(made, copper=copper, narrower=frozenset(run.narrower), report=plan.tools.refill(staged))


def new_renetted(before: FullBoard, after: FullBoard) -> str:
    """The ground copper KiCad put on another net on ``after`` and not on ``before``: ``GND at (1, 2)``."""
    taken = after.renetted - before.renetted
    return ", ".join(sorted(f"{one.net} at ({one.at.x:g}, {one.at.y:g})" for one in taken))


def error_counts(errors: Mapping[str, int]) -> str:
    """DRC error counts as a fault states them: ``clearance 2, shorting_items 1``."""
    return ", ".join(f"{kind} {count}" for kind, count in errors.items())


def _faults(found: Iterable[tuple[FaultKind, str, str]]) -> list[BlockFault]:
    """One fault per (kind, sentence, what it names) that names something."""
    return [BlockFault(kind=kind, message=f"{says}: {names}") for kind, says, names in found if names]


def _cut_out_faults(done: _CutRun) -> list[BlockFault]:
    apart = f" (its area falls in {len(done.area)} pieces)" if len(done.area) > 1 else ""
    left = ", ".join(open_nets(done.report, done.cut.nets))
    own = errors_naming(done.report, {item_id(spans(written)) for written in done.copper})
    return _faults(
        (
            (FaultKind.OPEN_NET, f"not connected inside the block{apart}", left),
            (FaultKind.CUT_OUT_ERROR, "DRC errors on its own copper", error_counts(own)),
        )
    )


def _board_faults(before: FullBoard, after: FullBoard) -> list[BlockFault]:
    gained = gained_errors(before.others, after.others)
    return _faults(
        (
            (FaultKind.BOARD_ERROR, "the full board gains DRC errors", error_counts(gained)),
            (FaultKind.BOARD_ERROR, RENETTED, new_renetted(before, after)),
        )
    )


def _unrouted(data: BlockData, kind: FaultKind, message: str) -> BlockResult:
    return BlockResult(data.model_copy(update={"faults": [BlockFault(kind=kind, message=message)]}))


def _copied_back(plan: BlockPlan, data: BlockData, full: FullBoard, done: _CutRun) -> BlockResult:
    """The block's copper on the full board, locked and grouped, and everything that speaks against it."""
    vias = sum(spans(written).head == "via" for written in done.copper)
    counts = {"tracks": len(done.copper) - vias, "vias": vias, "drc": drc_summary(done.report)}
    routed = data.model_copy(update=counts)
    try:
        after = board_with_blocks(plan, full.text, {data.name: done.copper})
    except BlockCopperError as error:
        return _unrouted(routed, FaultKind.NOT_GROUPED, str(error))
    faults = [*_cut_out_faults(done), *_board_faults(full, after)]
    tabs = {cooling.net for cooling in plan.coolings} & set(done.cut.nets) - set(open_nets(done.report, done.cut.nets))
    judged = routed.model_copy(update={"faults": faults})
    return BlockResult(judged, after, tab_nets=tuple(sorted(tabs)), copper=done.copper, narrower=done.narrower)


def _routed(plan: BlockPlan, name: str, full: FullBoard) -> BlockResult:
    data = BlockData(name=name)
    parts = plan.parts[name]
    try:
        area = block_area(plan.board, parts, margin=plan.margin)
        # the loose vias go first: the thermal vias the preparation draws on a ground are obstacles
        bare = without_vias(full.text, loose_ground_vias(full.text))
        cut = cut_out(plan.prepared(bare), members=parts, area=area, grounds=plan.nets.ground)
    except (BlockAreaError, CutOutError) as error:
        return _unrouted(data, FaultKind.NOT_CUT_OUT, str(error))
    size = round(sum(piece.area for piece in area), 1)
    data = data.model_copy(update={"area_mm2": size, "pieces": len(area), "nets": list(cut.nets)})
    if not cut.nets:
        return BlockResult(data)
    done = _on_cut_out(plan, _CutRun(cut=cut, area=area))
    if done.failure:
        return _unrouted(data, FaultKind.ROUTER_FAILED, done.failure)
    return _copied_back(plan, data, full, done)


def route_block(plan: BlockPlan, name: str, full: FullBoard) -> BlockResult:
    """Route the block ``name`` on its cut-out of ``full`` and judge it there and copied back.

    A block that could not be cut out, routed or grouped comes back without a board; one with faults of any other
    kind comes back with it. One with no net to route comes back with neither a board nor a fault.

    Raises:
        KicadCliError, ReportError: KiCad's check could not run or be read.
        OSError: the temporary folder cannot be made or written.
    """
    started = time.monotonic()
    result = _routed(plan, name, full)
    return replace(result, data=result.data.model_copy(update={"seconds": seconds_since(started)}))


def trial_route(plan: BlockPlan, text: str, nets: Collection[str]) -> Trial:
    """Finish the full board ``text`` as ``route all`` would, on a throwaway copy; nothing of it is kept.

    The nets ``nets``, those leaving the blocks and those with a pour, are routed, then the grounds are poured and
    repaired (see the module text). Without such a net the repair runs all the same: the blocks' own copper is enough
    to cut a ground pad off.

    Raises:
        KicadCliError, ReportError: KiCad's check could not run or be read.
        OSError: the temporary folder cannot be made or written.
    """
    with plan.tools.folder() as tmp:
        staged = stage_to_compare(plan.pcb, Path(tmp), plan.prepared(text))
        try:
            run = _passes_over(
                plan,
                staged,
                nets,
                after_run=partial(with_thermal_vias, coolings=plan.coolings, clearances=plan.clearances),
            )
        except ToolError as error:
            return Trial(failure=str(error))
        if run.failure:
            return Trial(failure=run.failure)
        return _repaired(plan, run, nets)


def _repaired(plan: BlockPlan, run: StagedRun, nets: Collection[str]) -> Trial:
    """The trial's copy poured and its grounds repaired: what is left of its leaving nets and its ground pads."""
    checks: list[DrcReport] = []

    def refill(copy: Path) -> DrcReport:
        checks.append(plan.tools.refill(copy))
        return checks[-1]

    run.edit(plan.poured(run.text))
    try:
        repair = repair_grounds(run, plan.pours, plan.order, refill=refill)
    except ToolError as error:
        return Trial(failure=str(error), in_repair=True)
    if not repair.ok:
        return Trial(failure=run.failure, in_repair=True)
    # the repair's first check is of the board as the passes left it, its last of what it made of that
    first, last = (without_ground_faults(check, plan.board, plan.nets.ground) for check in (checks[0], checks[-1]))
    return Trial(
        open=open_nets(checks[-1], sorted(nets)),
        left=ground_faults(checks[-1], run.text, plan.nets.ground),
        repair_errors=gained_errors(first, last),
        unfilled=unfilled_grounds(checks[-1], run.text, plan.nets.ground),
        joints=net_joints(checks[-1], run.text, plan.poured_nets),
    )
