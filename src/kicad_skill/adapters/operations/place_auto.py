"""Place a board with KiCadRoutingTools' placer, route every seed, and keep the one that routes best.

1. The roles come from the board, the netlist (its sheet paths name each part's schematic block) and the
   caller's ``roles.toml``. The fixed parts are the caller's plus every part in no block (mounting holes,
   fiducials): the placer refuses a movable part that belongs to no group.
2. The groups are the schematic blocks in signal order (:func:`placement_groups`), handed to KRT's
   ``place_simple``, which places each of its seeds (:func:`placed_seeds`).
3. Each seed is routed for real by the ordered ``route all`` on a copy, after every ground but the one that
   pours the rest gets a pour outline traced from its parts (:func:`traced_grounds`, :func:`ground_outline`).
4. Seeds rank by :func:`seed_key`: unconnected items, then DRC errors (KiCad's DRC after a refill), then track
   length plus 10 mm per signal via. Only the best routed board is kept in memory; it is written to the
   board through the guard, refused like any write (a file open in KiCad, uncommitted changes without
   ``force``).

Measured on pwm-pump-controller (2026-12-05, 12 seeds each): the best SMD seed routed with 2 unconnected
items, 13 signal vias and 419 mm of track, the current hand-tuned flow with 4, 31 and 732 mm.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.placer import PlacerOptions, groups_document, placed_seeds
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import PROJECT_SUFFIXES
from kicad_skill.adapters.operations.inputs import InputError, existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, write_data
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.floorplan import plan_blocks
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_split import GroundOutline, ground_outline
from kicad_skill.domain.pcb.groups import placement_groups
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, ZoneShape, insert_items, zone_item
from kicad_skill.domain.routing.judge import copper_cost, seed_key, traced_grounds
from kicad_skill.domain.routing.rules import RouteRules
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.routing.order import OrderRequest
    from kicad_skill.domain.write_guard import Decision

__all__ = ["PlaceData", "PlaceRequest", "PlaceSeedData", "PlacerStepData", "place_board_auto", "place_request"]

_COMMAND = "board place-auto"


@dataclass(frozen=True)
class PlaceRequest:
    """What a placement run is given.

    Attributes:
        order: the ordered route's rules and the caller's roles (``roles.toml``), used to route every seed.
        netlist: the board's ``.net`` (its sheet paths give the blocks); ``None`` when the board carries them.
        fixed: references that stay where they are.
        seeds: ``place_simple``'s ``--seeds`` list (``"0-3"``); ``None`` for its default twelve.
        jobs: seeds placed in parallel.
    """

    order: OrderRequest
    netlist: str | None = None
    fixed: tuple[str, ...] = ()
    seeds: str | None = None
    jobs: int = 4


def place_request(args: PlaceAutoInput) -> PlaceRequest:
    """The run's request from the CLI's or the MCP tool's arguments, the roles file read when one is named.

    Raises:
        InputError: the roles file is not an existing ``.toml`` file.
    """
    order = order_request(RouteRules(), roles_file=args.roles)
    return PlaceRequest(order=order, netlist=args.netlist, fixed=args.fixed, seeds=args.seeds, jobs=args.jobs)


class PlacerStepData(BaseModel, frozen=True):
    """One tool run of the placer chain: the tool, its exit code and its last output lines."""

    tool: str
    returncode: int
    log: str


class PlaceSeedData(BaseModel, frozen=True):
    """One seed, routed and judged.

    Attributes:
        seed: the seed number.
        unconnected: unconnected items after a refill; ``None`` when routing failed.
        drc_errors: DRC errors; ``None`` when routing failed.
        track_mm: total track length, mm.
        signal_vias: vias neither on a ground nor on a net with a zone of its own.
        cost: track length plus 10 mm per signal via.
        outside_pour: parts of a traced ground left outside its pour so the other ground's pour stays one
            piece; their ground pads are reached by routed tracks.
        pour_split: a traced pour still cuts another ground's pour in two (no single part left out joins it).
        seconds: wall time of its routing.
    """

    seed: int
    unconnected: int | None
    drc_errors: int | None
    track_mm: float
    signal_vias: int
    cost: float
    seconds: float
    outside_pour: list[str]
    pour_split: bool


class PlaceData(BaseModel, frozen=True):
    """A placement run: the groups, the fixed parts, every seed's result and the one written.

    Attributes:
        board: the ``.kicad_pcb``.
        groups: each group's name and parts.
        fixed: the parts that stayed where they were.
        traced_grounds: the grounds whose pour outline was traced from their parts.
        steps: the placer chain's tool runs.
        seeds: every placed seed, routed and judged, best first.
        chosen: the seed written; ``None`` when none was placed.
        write: the board write; ``None`` when nothing was written.
        seconds: wall time of the whole run.
    """

    board: str
    groups: dict[str, list[str]]
    fixed: list[str]
    traced_grounds: list[str]
    steps: list[PlacerStepData]
    seeds: list[PlaceSeedData]
    chosen: int | None
    write: WriteData | None
    seconds: float


def _roles(text: str, request: PlaceRequest) -> tuple[BoardGeometry, Roles]:
    geo = read_board(text)
    netlist = None
    if request.netlist is not None:
        netlist = parse_netlist(read_text(existing_file(request.netlist, suffixes=(".net",), role="netlist")))
    return geo, derive_roles(geo, netlist=netlist, given=request.order.given)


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


def _with_ground_outlines(text: str, traced: tuple[str, ...], grounds: frozenset[str]) -> tuple[str, GroundOutline]:
    """The board text with a traced pour outline for each ground in ``traced``, and what tracing left out."""
    geo = read_board(text)
    outlines = [(net, ground_outline(geo, net, others=grounds - {net})) for net in traced]
    items = [
        zone_item(net, layer, ZoneShape(piece), name=f"place {net}")
        for net, outline in outlines
        for piece in outline.pieces
        for layer in COPPER_LAYERS
    ]
    summary = GroundOutline(
        (),
        left_out=tuple(ref for _, outline in outlines for ref in outline.left_out),
        split=any(outline.split for _, outline in outlines),
    )
    return (insert_items(text, items) if items else text), summary


def _stage_seed(pcb: Path, folder: Path, text: str) -> Path:
    """The seed's board under the board's own name, beside copies of its project files."""
    for suffix in PROJECT_SUFFIXES:
        source = pcb.with_suffix(suffix)
        if suffix != pcb.suffix and source.is_file():
            shutil.copyfile(source, folder / source.name)
    staged = folder / pcb.name
    staged.write_text(text, encoding="utf-8")
    return staged


@dataclass(frozen=True)
class _SeedRouter:
    """What every seed is routed with: the board, the request, the router, the traced grounds and every ground."""

    pcb: Path
    request: PlaceRequest
    settings: KrtSettings
    traced: tuple[str, ...]
    grounds: frozenset[str]

    def route(self, seed: int, text: str) -> tuple[PlaceSeedData, bytes | None]:
        """Route one seed's board on a copy and judge it; the routed bytes when the router wrote a result."""
        started = time.monotonic()
        order = self.request.order
        with tempfile.TemporaryDirectory(prefix="kicad_skill_seed_") as tmp:
            poured, outline = _with_ground_outlines(text, self.traced, self.grounds)
            staged = _stage_seed(self.pcb, Path(tmp), poured)
            outcome = route_board_ordered(staged, order=order, settings=self.settings, force=True, keep_partial=True)
            routed = staged.read_bytes()
        data = outcome.data
        drc = data.drc if isinstance(data, RouteData) else None
        geo = read_board(routed.decode("utf-8"))
        cost = copper_cost(geo, derive_roles(geo, given=order.given).grounds)
        result = PlaceSeedData(
            seed=seed,
            unconnected=drc.unconnected if drc is not None else None,
            drc_errors=drc.errors if drc is not None else None,
            track_mm=round(cost.track_mm, 1),
            signal_vias=cost.signal_vias,
            outside_pour=list(outline.left_out),
            pour_split=outline.split,
            cost=round(cost.cost, 1),
            seconds=round(time.monotonic() - started, 1),
        )
        written = isinstance(data, RouteData) and data.write is not None
        return result, routed if drc is not None and written else None


def _rank(seed: PlaceSeedData) -> tuple[int, int, float]:
    if seed.unconnected is None or seed.drc_errors is None:
        return (2**31, 2**31, seed.cost)
    return seed_key(seed.unconnected, seed.drc_errors, seed.cost)


def _refused(decision: Decision) -> Outcome:
    return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))


def place_board_auto(
    board: str | Path, *, request: PlaceRequest, settings: KrtSettings, force: bool = False
) -> Outcome:
    """Place ``board`` with KRT's placer, route every seed, write the best (see the module text).

    The answer is ``yes`` when the best seed was written with nothing unconnected and no DRC error; ``no``
    when the write was refused, no seed was placed, or the best seed still leaves items open or errors
    (it is written all the same, so the caller can look at it).

    Raises:
        InputError: ``board`` or the netlist is missing, or a fixed part is not on the board.
        KrtSourceError, ToolMissingError, KrtBuildError: KRT could not be built.
        ToolError: a placer or router step could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return _refused(decision)
    text = read_text(pcb)
    geo, roles = _roles(text, request)
    fixed = _fixed(geo, roles, request.fixed)
    groups = placement_groups(geo, roles, order=plan_blocks(geo, roles, fixed=fixed).order)
    grounds = traced_grounds(geo, roles)
    options = PlacerOptions(fixed=fixed, jobs=request.jobs, seeds=request.seeds)
    router = _SeedRouter(pcb, request, settings, grounds, frozenset(roles.grounds))
    judged: list[PlaceSeedData] = []
    best: tuple[tuple[int, int, float], int, bytes] | None = None
    with placed_seeds(provision(settings).installation, pcb, groups_document(groups, pcb.name), options) as run:
        steps = [PlacerStepData(tool=s.tool, returncode=s.returncode, log=s.log) for s in run.steps]
        for seed in run.seeds:
            result, routed = router.route(seed.seed, seed.board.read_text(encoding="utf-8"))
            judged.append(result)
            if routed is not None and (best is None or _rank(result) < best[0]):
                best = (_rank(result), seed.seed, routed)
    data = PlaceData(
        board=str(pcb),
        groups={g.name: list(g.refs) for g in groups},
        fixed=list(fixed),
        traced_grounds=list(grounds),
        steps=steps,
        seeds=sorted(judged, key=_rank),
        chosen=None,
        write=None,
        seconds=0.0,
    )
    if best is None:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update={"seconds": _since(started)}))
    try:
        done = guarded_write(pcb, best[2], force=force)
    except WriteRefusedError as refused:
        return _refused(refused.decision)
    clean = best[0][:2] == (0, 0)
    data = data.model_copy(
        update={"chosen": best[1], "write": write_data(done.decision, done.summary), "seconds": _since(started)}
    )
    return Outcome(command=_COMMAND, answer=Answer.YES if clean else Answer.NO, data=data)


def _since(started: float) -> float:
    return round(time.monotonic() - started, 1)
