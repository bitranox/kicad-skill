"""The copper ``route all`` puts on a board of its own accord, and its repair of the grounds the pours leave open.

**Its own copper** is the cooling areas of the heat parts (:func:`with_cooling_areas`: keep-out, thermal vias, solid
tab pad) and the pour of the one ground net without a zone (:class:`GroundPours`). ``route all`` adds the pour only
after its supply and signal passes.

**The repair** (:func:`repair_grounds`) needs the pours on the copy, filled or not, and works in this order:

1. **Stitch vias**: a filled piece of a ground net that nothing joins to the rest, lying over copper of its net on
   the other layer, gets a via there (:mod:`~kicad_skill.domain.pcb.stitch`), and the zones are filled again.
2. **Ground pass** for each ground net KiCad's DRC still lists unconnected items of after that: that net alone,
   every other ground's zone fenced off, the fence taken away afterwards. The router reaches only what the pour left
   unconnected: copper already joined by the fill counts as joined. A net still open gets a second pass that may
   narrow the track, where the order allows it.
3. **Starved reliefs**: a pad KiCad's DRC finds fed by fewer relief spokes than the zone asks for
   (``starved_thermal``: tracks took the room of the others) joins its zones solidly instead, and the zones are
   filled once more. A solid joint never starves.

The refill is a callable, as the router of a :class:`~kicad_skill.adapters.operations.staged_run.StagedRun` is: the
repair starts no program of its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.operations.routing_results import PassData
from kicad_skill.domain.pcb.block_judge import starved_pads
from kicad_skill.domain.pcb.cooling import (
    cooling_layout,
    cooling_rules,
    cooling_zones,
    keepout_items,
    solid_pad,
    via_items,
    without_standing_vias,
)
from kicad_skill.domain.pcb.cooling_room import with_room
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import without_outdated_cooling
from kicad_skill.domain.pcb.stitch import StitchRules, stitch_items, stitch_points
from kicad_skill.domain.pcb.zones import (
    COPPER_LAYERS,
    PourRules,
    insert_items,
    keepout_item,
    pour_shapes,
    remove_named,
    without_fills,
    zone_item,
)
from kicad_skill.domain.routing.kept_widths import StoodWidths
from kicad_skill.domain.routing.order import NetGroups, ground_run, item_nets, raised_nets
from kicad_skill.domain.routing.raw_names import with_raw_nets

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
    from pathlib import Path

    from kicad_skill.adapters.operations.staged_run import StagedRun
    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.net_clearances import NetClearances
    from kicad_skill.domain.pcb.polygon import Polygon
    from kicad_skill.domain.routing.order import OrderRequest
    from kicad_skill.domain.routing.rules import RouteRules

__all__ = [
    "GroundFaults",
    "GroundPours",
    "GroundRepair",
    "board_coolings",
    "ground_pours",
    "repair_grounds",
    "with_cooling_areas",
    "with_pours",
]

_FENCE = "fence"


@dataclass(frozen=True)
class GroundPours:
    """Where each ground net of a board pours.

    Attributes:
        grounds: the board's ground nets.
        zoned: the outlines of the board's own zones, for each ground net that has any.
        rest: the one ground net without a zone, which pours over the rest of the board; ``None`` when all have one.
        outline: the board's outline.
    """

    grounds: tuple[str, ...]
    zoned: Mapping[str, tuple[Polygon, ...]]
    rest: str | None
    outline: Polygon | None

    def items(self, rules: PourRules) -> list[str]:
        """The rest pour's zones, one per copper layer; none when every ground has its own zone.

        Their net is named as KiCad shows it: :func:`~kicad_skill.domain.routing.raw_names.with_raw_nets` gives it
        the board file's name.
        """
        if self.rest is None or self.outline is None:
            return []
        given: dict[str, Polygon | None] = {
            f"{net} {i}": outline for net, outlines in self.zoned.items() for i, outline in enumerate(outlines)
        }
        shapes = pour_shapes({**given, self.rest: None}, self.outline, split_gap=rules.split_gap)
        return [
            zone_item(self.rest, layer, shapes[self.rest], name=f"pour {self.rest}", rules=rules)
            for layer in COPPER_LAYERS
        ]


@dataclass(frozen=True)
class GroundFaults:
    """What KiCad's DRC still finds once the repair is done.

    Attributes:
        report: the DRC of the copy as the repair leaves it, its zones filled.
        open: per ground net, the unconnected items that name it; nets with none left out.
        starved: the pads (reference, number) of any net with too few relief spokes.
    """

    report: DrcReport
    open: dict[str, int]
    starved: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class GroundRepair:
    """What the ground repair did, and what it left.

    Attributes:
        ok: whether every router run succeeded.
        passes: the ground passes, in order; after a failure the last one is the one that failed.
        open_after: per ground net, the unconnected items KiCad listed once the pours were filled, before any repair.
        stitched: per ground net, the stitch vias it got; nets with none left out.
        necked: the nets routed once more with a neck allowed.
        solid: the pads (reference, number) joined to their zones solidly.
        left: the faults still there; ``None`` when no repair ran.
    """

    ok: bool = True
    passes: tuple[PassData, ...] = ()
    open_after: dict[str, int] = field(default_factory=dict[str, int])
    stitched: dict[str, int] = field(default_factory=dict[str, int])
    necked: tuple[str, ...] = ()
    solid: tuple[tuple[str, str], ...] = ()
    left: GroundFaults | None = None


def ground_pours(board: BoardGeometry, grounds: Sequence[str]) -> GroundPours:
    """Where each net of ``grounds`` pours on ``board``: in its own zones, or over the rest of the board.

    Raises:
        InputError: two ground nets or more have no zone, or one has none and the board has no outline.
    """
    zoned: dict[str, tuple[Polygon, ...]] = {}
    for zone in board.zones:
        if zone.net in grounds and not zone.is_keepout and zone.polygons:
            zoned[zone.net] = (*zoned.get(zone.net, ()), zone.polygons[0])
    bare = [net for net in grounds if net not in zoned]
    if len(bare) > 1:
        raise InputError(
            f"ground nets {', '.join(bare)} have no zone; draw the zones of all of them but one "
            "(that one pours over the rest of the board)"
        )
    if bare and board.outline is None:
        raise InputError("the board has no outline to pour the ground over")
    return GroundPours(tuple(grounds), zoned, bare[0] if bare else None, board.outline)


def board_coolings(pcb: Path, board: BoardGeometry, heat: Iterable[str]) -> tuple[Cooling, ...]:
    """The cooling copper of the parts ``heat`` of ``board``, by the hole rule of the project beside ``pcb``."""
    return cooling_layout(board, heat, cooling_rules(project_text(pcb)))


def with_cooling_areas(text: str, coolings: Sequence[Cooling], clearances: NetClearances) -> str:
    """The board text with each heat part's tab pad joined solidly, its thermal vias, and no track over its box.

    A thermal via that has no room beside copper of another net is left out
    (:mod:`~kicad_skill.domain.pcb.cooling_room`). The keep-out is whole, for the runs that follow; it comes off the
    layers a track lies in the box on when they are done
    (:func:`~kicad_skill.domain.pcb.cooling_room.with_open_keepouts`).

    The cooling zones and keep-out an earlier ``route all`` laid for these parts go first, since the zones laid after
    the passes would intersect them; the thermal vias of that run stay and are not drilled a second time, but for those
    of a part that stands elsewhere now, which go too (:func:`without_outdated_cooling`). No thermal via is drilled
    beside any other standing via either where the board's hole distance leaves it no room.
    """
    text = without_outdated_cooling(text, coolings).text
    coolings = without_standing_vias(coolings, read_board(text).vias)
    for cooling in coolings:
        text = solid_pad(text, cooling.reference, cooling.tab_pad)
    vias = via_items(with_room(read_board(text), coolings, clearances))
    return insert_items(text, [*keepout_items(coolings), *with_raw_nets(vias, text)])


def with_pours(text: str, pours: GroundPours, coolings: Sequence[Cooling], rules: PourRules) -> str:
    """The board ``text`` with the pour it lacks and the cooling zones of ``coolings``, for KiCad to fill all its zones.

    With ``coolings`` the fills it has go: they were made before the thermal vias stood (:func:`without_fills`).
    """
    zones = [*pours.items(rules), *cooling_zones(coolings, rules)]
    if not zones:
        return text
    return insert_items(without_fills(text) if coolings else text, with_raw_nets(zones, text))


def repair_grounds(
    run: StagedRun, pours: GroundPours, order: OrderRequest, *, refill: Callable[[Path], DrcReport]
) -> GroundRepair:
    """Join every ground pad the filled pours leave open: stitch vias, ground passes, the neck if asked, solid pads.

    A ground open at the width its tracks had before a move is routed again at the order's own, and
    :attr:`StagedRun.narrower` names it. A router run that fails ends the passes; the copy is still checked, so
    :attr:`GroundRepair.left` is what stands.

    Args:
        run: the staged copy, the pours already on it; they are filled here.
        pours: the board's grounds and their zones, the fences of the other grounds' passes.
        order: the rules, the supply width and whether a track may narrow.
        refill: refills a staged board's zones, saves it, and returns its DRC.

    Raises:
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: ``refill`` could not run KiCad's check or read its report.
    """
    open_after = _open_grounds(refill(run.copy), pours.grounds)
    stitched = _stitch(run, sorted(open_after), order.rules)
    still_open = _open_grounds(refill(run.copy), pours.grounds) if stitched else open_after
    passes, ok = _ground_passes(run, sorted(still_open), pours, order)
    raised = raised_nets(NetGroups(supply=(), signal=(), ground=tuple(sorted(still_open))), order)
    if ok and raised:
        # a pad only the width of the tracks before a move kept open: the order's own width may reach it
        tight = sorted(raised & _open_grounds(refill(run.copy), pours.grounds).keys())
        bare = run.text
        more, ok = _ground_passes(run, tight, pours, replace(order, stood=StoodWidths()))
        run.note_narrower(bare, tight, order.stood)
        passes += more
    necked: list[str] = []
    if ok and order.ground_neck and still_open:
        necked = sorted(_open_grounds(refill(run.copy), pours.grounds))
        narrowed, ok = _ground_passes(run, necked, pours, order, neck=True)
        passes += narrowed
    left = _faults(run, refill(run.copy), pours.grounds)
    solid = left.starved
    if solid:
        edited = run.text
        for reference, number in solid:
            edited = solid_pad(edited, reference, number)
        run.edit(edited)
        left = _faults(run, refill(run.copy), pours.grounds)
    return GroundRepair(ok, tuple(passes), open_after, stitched, tuple(necked), solid, left)


def _ground_passes(
    run: StagedRun, nets: Sequence[str], pours: GroundPours, order: OrderRequest, *, neck: bool = False
) -> tuple[list[PassData], bool]:
    """Each net of ``nets`` routed alone, every other ground's zone fenced off, up to the first run that fails.

    ``neck`` lets the track narrow where the supply width cannot pass (:func:`ground_run`).
    """
    passes: list[PassData] = []
    for net in nets:
        fences = [
            keepout_item(outline, COPPER_LAYERS, name=f"{_FENCE} {other} {i}")
            for other, outlines in pours.zoned.items()
            if other != net
            for i, outline in enumerate(outlines)
        ]
        run.edit(insert_items(run.text, fences) if fences else run.text)
        passes.append(PassData(name=f"ground {net} neck" if neck else f"ground {net}", nets=[net]))
        ok = run.route(ground_run(net, order, neck=neck))
        run.edit(remove_named(run.text, [_FENCE]))
        if not ok:
            return passes, False
    return passes, True


def _stitch(run: StagedRun, open_nets: Sequence[str], rules: RouteRules) -> dict[str, int]:
    """Stitch vias for each open ground net into the copy; how many each net got, nets with none left out."""
    size = StitchRules()
    via = StitchRules(via_size=rules.via_size or size.via_size, via_drill=rules.via_drill or size.via_drill)
    counts: dict[str, int] = {}
    for net in open_nets:
        points = stitch_points(run.text, net, via)
        if points:
            run.edit(insert_items(run.text, with_raw_nets(stitch_items(points, net, via), run.text)))
            counts[net] = len(points)
    return counts


def _faults(run: StagedRun, report: DrcReport, grounds: Collection[str]) -> GroundFaults:
    """What ``report``, the DRC of the copy as it stands, holds against its grounds and its pads' reliefs."""
    return GroundFaults(report, _open_grounds(report, grounds), starved_pads(report, read_board(run.text)))


def _open_grounds(report: DrcReport, grounds: Collection[str]) -> dict[str, int]:
    """Per ground net, how many unconnected items KiCad's DRC lists that name it; nets with none left out."""
    counts: dict[str, int] = {}
    for item in report.unconnected_items:
        for net in item_nets(i.description for i in item.items) & set(grounds):
            counts[net] = counts.get(net, 0) + 1
    return counts
