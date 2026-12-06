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
4. Seeds rank by :func:`seed_key`: unconnected items, then DRC errors (KiCad's DRC after a refill), then track
   length plus 10 mm per signal via. Only the best routed board is kept in memory.
5. The best board's reference labels are placed by KRT's ``beautify_labels`` (:func:`place_labels`), which
   moves Reference text only, so the seed's judgement still holds. The board is then written through the
   guard, refused like any write (a file open in KiCad, uncommitted changes without ``force``); when the
   label step does not finish, the board is written with the labels as the placer left them, and
   :class:`LabelData` says so.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.labels import place_labels
from kicad_skill.adapters.krt.placer import NearPin, PlacedSeed, PlacerOptions, groups_document, placed_seeds
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import PROJECT_SUFFIXES
from kicad_skill.adapters.operations.inputs import InputError, existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, write_data
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.floorplan import NET_TIE_HOLD, net_tie_anchor, plan_blocks
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_split import GroundOutline, Joining, ground_outline
from kicad_skill.domain.pcb.groups import placement_groups
from kicad_skill.domain.pcb.lint_support import BULK_DECOUPLING_WARNING, natural, polarised_kind
from kicad_skill.domain.pcb.pintypes import with_pin_types
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.thermal_window import CoolResult, keep_electrolytics_cool
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, ZoneShape, insert_items, zone_item
from kicad_skill.domain.routing.judge import copper_cost, seed_key, traced_grounds
from kicad_skill.domain.routing.rules import RouteRules
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.provision import KrtInstallation
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.routing.order import OrderRequest
    from kicad_skill.domain.write_guard import Decision

__all__ = [
    "LabelData",
    "PlaceData",
    "PlaceRequest",
    "PlaceSeedData",
    "PlacerStepData",
    "cool_seed",
    "locked_around",
    "net_tie_ties",
    "place_board_auto",
    "place_request",
    "placer_options",
    "unrouted_seed",
    "with_ground_outlines",
]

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


class LabelData(BaseModel, frozen=True):
    """The reference labels placed on the written board.

    Attributes:
        returncode: ``beautify_labels``' exit code: 0 every label placed, 4 some left where they were.
        placed: labels placed.
        total: labels looked at (a hidden one is counted and left alone).
        unchanged: references whose label could not be placed legally and stayed where it was.
        log: the tool's last output lines when it did not finish, else empty.
    """

    returncode: int
    placed: int
    total: int
    unchanged: list[str]
    log: str


class PlaceSeedData(BaseModel, frozen=True):
    """One seed, routed and judged.

    Attributes:
        seed: the seed number.
        unconnected: unconnected items after a refill; ``None`` when routing failed or the seed was not routed.
        drc_errors: DRC errors; ``None`` when routing failed or the seed was not routed.
        track_mm: total track length, mm.
        signal_vias: vias neither on a ground nor on a net with a zone of its own.
        cost: track length plus 10 mm per signal via.
        outside_pour: parts of a traced ground outside its pour, their ground pads reached by routed tracks:
            left out so the other ground's pour stays one piece, or in a piece no strip of ground copper could
            join to the rest (rule 6).
        pour_strips: strips of ground copper that join a traced ground's pieces into one.
        pour_split: a traced pour still cuts another ground's pour in two (no single part left out joins it).
        seconds: wall time of its routing.
        illegal: the parts the placer left illegal in the seed; such a seed is not routed.
        moved_to_window: electrolytics moved before routing into their window: far enough from every heat
            source (rule 18) and, for a bulk one, near enough to its pin (rule 13); KRT then placed the rest
            of the seed again around them.
        outside_window: electrolytics outside that window: no spot inside it, or KRT could not place the rest
            around them; they stayed where KRT first put them.
    """

    seed: int
    unconnected: int | None
    drc_errors: int | None
    track_mm: float
    signal_vias: int
    cost: float
    seconds: float
    outside_pour: list[str]
    pour_strips: int
    pour_split: bool
    illegal: list[str]
    moved_to_window: list[str]
    outside_window: list[str]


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
        labels: the label step on the written board; ``None`` when nothing was written.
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
    labels: LabelData | None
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


def placer_options(
    request: PlaceRequest, fixed: tuple[str, ...], *, board: BoardGeometry, roles: Roles
) -> PlacerOptions:
    """How the placer runs: the fixed parts, the request's seeds and jobs, the bulk caps and the net ties.

    The bulk caps are exempt from the decap limit, so each supply pin needs a non-bulk cap within it (rule
    11), and each is held within rule 13's distance of the pin it serves. Each movable net tie is held at the
    IC pin rule 8 names (:func:`net_tie_ties`).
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
        near=near + net_tie_ties(board, roles, fixed=fixed),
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
        ic, number = anchor
        net = next(pad.net for pad in board.footprint(ic).pads if pad.number == number)
        pad = next(pad.number for pad in fp.pads if pad.net == net)
        ties.append(NearPin(fp.reference, pad, ic, number, NET_TIE_HOLD))
    return tuple(sorted(ties, key=lambda tie: tie.ref))


def with_ground_outlines(text: str, traced: tuple[str, ...], grounds: frozenset[str]) -> tuple[str, GroundOutline]:
    """The board text with a traced pour outline for each ground in ``traced``, its pieces joined by strips where
    the other grounds stay whole, and a summary: ``left_out`` names every part outside its pour (left out, or in a
    piece no strip joined), ``joined`` the strips, ``split`` a pour that still cuts another in two."""
    geo = read_board(text)
    outlines = [(net, ground_outline(geo, net, others=grounds - {net}, join=Joining())) for net in traced]
    items = [
        zone_item(net, layer, ZoneShape(piece), name=f"place {net}")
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

    def route(self, seed: int, placed: CoolResult) -> tuple[PlaceSeedData, bytes | None]:
        """Route one seed's board on a copy and judge it; the routed bytes when the router wrote a result."""
        started = time.monotonic()
        order = self.request.order
        with tempfile.TemporaryDirectory(prefix="kicad_skill_seed_") as tmp:
            poured, outline = with_ground_outlines(placed.text, self.traced, self.grounds)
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
            pour_strips=outline.joined,
            pour_split=outline.split,
            cost=round(cost.cost, 1),
            seconds=round(time.monotonic() - started, 1),
            illegal=[],
            moved_to_window=list(placed.moved),
            outside_window=list(placed.stuck),
        )
        written = isinstance(data, RouteData) and data.write is not None
        return result, routed if drc is not None and written else None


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
        track_mm=0.0,
        signal_vias=0,
        cost=0.0,
        seconds=0.0,
        outside_pour=[],
        pour_strips=0,
        pour_split=False,
        illegal=list(seed.illegal),
        moved_to_window=[],
        outside_window=[],
    )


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
    options = placer_options(request, fixed, board=geo, roles=roles)
    router = _SeedRouter(pcb, request, settings, grounds, frozenset(roles.grounds))
    judged: list[PlaceSeedData] = []
    best: tuple[tuple[int, int, float], int, bytes] | None = None
    installation = provision(settings).installation
    typed = with_pin_types(text, roles.supply_pins)
    document = groups_document(groups, pcb.name)
    again = _Replacer(installation, pcb, document, request, fixed)
    with placed_seeds(installation, pcb, document, options, text=typed) as run:
        steps = [PlacerStepData(tool=s.tool, returncode=s.returncode, log=s.log) for s in run.steps]
        for seed in run.seeds:
            if (skipped := unrouted_seed(seed)) is not None:
                judged.append(skipped)
                continue
            original = seed.board.read_text(encoding="utf-8")
            placed = cool_seed(original, request, fixed)
            if placed.moved:
                placed = again.around(seed.seed, placed, original)
            result, routed = router.route(seed.seed, placed)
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
        labels=None,
        write=None,
        seconds=0.0,
    )
    if best is None:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update={"seconds": _since(started)}))
    labelled = place_labels(installation, best[2].decode("utf-8"))
    labels = LabelData(
        returncode=labelled.returncode,
        placed=labelled.placed,
        total=labelled.total,
        unchanged=list(labelled.unchanged),
        log="" if labelled.text is not None else labelled.log,
    )
    board_bytes = labelled.text.encode("utf-8") if labelled.text is not None else best[2]
    try:
        done = guarded_write(pcb, board_bytes, force=force)
    except WriteRefusedError as refused:
        return _refused(refused.decision)
    clean = best[0][:2] == (0, 0)
    data = data.model_copy(
        update={
            "chosen": best[1],
            "labels": labels,
            "write": write_data(done.decision, done.summary),
            "seconds": _since(started),
        }
    )
    return Outcome(command=_COMMAND, answer=Answer.YES if clean else Answer.NO, data=data)


def _since(started: float) -> float:
    return round(time.monotonic() - started, 1)
