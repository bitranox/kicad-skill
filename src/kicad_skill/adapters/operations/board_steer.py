"""Steer the router on a routed board and keep the result only when the board gets better.

When KiCadRoutingTools found no good way, an LLM (or a person) may know one: route these nets first, keep that one
on the back, give this one more width, stay out of this area, keep these nets apart from those
(:mod:`kicad_skill.domain.routing.steer`). The passes run in order on a staged copy, each by default after undoing
its nets' copper; the keep-outs are drawn on a free User layer for the router and taken off again. KiCad then refills
the zones and checks the result beside the board's project, and it is compared with the board as it was on the key
``board apply-moves`` uses: unconnected items, then DRC errors, then copper cost (no part moves, so the parts off
their pour stay as they were). A result whose steered copper
reaches into a keep-out is never better. Only a strictly better result is written, the refilled board through the
write guard; ``keep: always`` writes any result the router finished, to look at.

Routed blocks stay whole: a broken block group is refused before the router is built, and so is a pass that would
reroute a net a block holds copper of; without ``reroute`` the pass runs. All of a block's copper is locked on the
staged copy, and a result on which a block lost something is not written, ``keep: always`` or not.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError, existing_file, validated
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import project_text, read_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import run_on_copy, stage_copy
from kicad_skill.adapters.operations.block_guard import blocks_not_whole, require_intact_groups
from kicad_skill.adapters.operations.board_moves import json_file
from kicad_skill.adapters.operations.board_score import MoveScore, board_score, not_better
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.held_nets import locked_nets, refuse_held
from kicad_skill.adapters.operations.kept_cooling import ReroutedCooling, rerouted_cooling
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.adapters.operations.routing import drc_summary, stage_to_compare
from kicad_skill.adapters.operations.routing_inputs import Keep, SteerInput
from kicad_skill.adapters.operations.routing_results import DrcSummary, KrtRunData
from kicad_skill.domain.pcb.block_copper import held_nets, with_locked_blocks
from kicad_skill.domain.pcb.cooling import cooling_rules
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.judge import copper_cost
from kicad_skill.domain.routing.rules import RouteRules
from kicad_skill.domain.routing.steer import (
    KeepAway,
    KeepOut,
    SteerError,
    SteerPass,
    entered_nets,
    free_user_layer,
    keepout_items,
    keepout_margin,
    steer_runs,
    without_layer_graphics,
)

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.router import KrtRun
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import Skipped
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import GivenRoles

__all__ = ["KeepOutEntry", "SteerData", "steer_board_routes", "steer_file"]

_COMMAND = "board steer-routes"


class KeepOutEntry(BaseModel, frozen=True):
    """A keep-out the steered copper reached into: its position in the request and the nets that did."""

    keepout: int
    nets: list[str]


class SteerData(BaseModel, frozen=True):
    """What the steered routing did.

    Attributes:
        board: the board judged.
        runs: every router run, in order; the last one failed when ``after`` is ``None``.
        keepout_layer: the User layer the keep-outs were drawn on for the router, ``None`` without keep-outs.
        margin: how far each keep-out was grown before the router saw it, mm.
        entered: the keep-outs steered copper reached into anyway.
        before: the board as it was.
        after: the routed board, refilled; ``None`` when a router run failed.
        not_written: why nothing was written; empty when the board was.
        kept: whether the result was written.
        write: the write, or the one the guard refused after the run; ``None`` when none was tried.
        seconds: wall time.
    """

    board: str
    runs: list[KrtRunData]
    keepout_layer: str | None
    margin: float | None
    entered: list[KeepOutEntry]
    before: MoveScore
    after: MoveScore | None
    not_written: str
    kept: bool
    write: WriteData | None
    seconds: float


def steer_file(path: str | Path, *, roles: str | None, keep: Keep) -> SteerInput:
    """The steering a JSON file holds (``{"passes": [{"nets": ["S"], "layers": ["B.Cu"]}], "keepouts": [...]}``).

    Raises:
        InputError: the file is missing, too large, not JSON, holds no JSON object, or is malformed (one
            ``field: reason`` per problem).
    """
    source, held = json_file(path, role="steer file")
    if not isinstance(held, dict):
        raise InputError(f"{source} holds no JSON object with passes")
    given = cast("dict[str, object]", held)
    return validated(SteerInput, {**given, "roles": roles, "keep": keep}, source=source)


def steer_board_routes(board: str | Path, args: SteerInput, *, settings: KrtSettings, force: bool = False) -> Outcome:
    """Run the steered passes on a copy of ``board`` and keep the result if it is better.

    The answer is ``yes`` when the result was written, ``no`` when a router run failed, the result was not better
    or a routed block would not stay whole (nothing written), or the write was refused.

    Raises:
        InputError: ``board`` or the roles file is missing, a block group of the board is broken, a net no pad of the
            board is on, a ground net or one a routed block holds to reroute, a keep-away net its rule cannot name, or
            keep-outs on a board with no free User layer.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: the refill or the DRC could not run or be read.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    read = BoardAsRead(pcb)
    text = read.text
    geo = read_board(text)
    order = order_request(RouteRules(), roles_file=args.roles)
    unchecked = require_intact_groups(text, order.block_reading(geo))
    grounds = _grounds(geo, args, order.given)
    skipped = (*unchecked, *_kept_copper(text, args))
    passes = tuple(SteerPass(p.nets, layers=p.layers, width=p.width, reroute=p.reroute) for p in args.passes)
    keepouts = tuple(KeepOut(k.x0, k.y0, k.x1, k.y1) for k in args.keepouts)
    layer = _keepout_layer(text, keepouts)
    margin = keepout_margin(_project(pcb), passes, RouteRules()) if layer is not None else None
    copper = {track.net for track in geo.tracks} | {via.net for via in geo.vias}
    try:
        runs = steer_runs(passes, rules=RouteRules(), copper=copper, keepout_layer=layer, keep_away=_keep_away(args))
    except SteerError as error:
        raise InputError(str(error)) from error
    staged = with_locked_blocks(text)
    if layer is not None:
        staged = insert_items(staged, keepout_items(keepouts, layer, margin or 0.0))
    # Steering moves no part, so the parts off their pour stay as they are: neither side counts them.
    before = board_score(pcb, text.encode("utf-8"), grounds, necked=[], roles=None)
    project = project_text(pcb)
    cooling = rerouted_cooling(staged, (), net_clearances(project), cooling_rules(project))
    done, refilled, summary = _route(pcb, cooling, runs, settings=settings, layer=layer)
    short = cooling.shortfalls(refilled.decode("utf-8")) if refilled is not None else ()
    after = _score(refilled, summary, grounds)
    steered = {net for one in passes for net in one.nets}
    entered = _entered(refilled, keepouts, steered)
    data = SteerData(
        board=str(pcb),
        runs=[KrtRunData(args=list(run.args), returncode=run.returncode, log=run.log) for run in done],
        keepout_layer=layer,
        margin=margin,
        entered=entered,
        before=before,
        after=after,
        not_written="",
        kept=False,
        write=None,
        seconds=0.0,
    )
    why = _not_written(text, refilled, data, args.keep)
    if refilled is None or why:
        data = data.model_copy(update={"not_written": why, "seconds": seconds_since(started)})
        return Outcome(command=_COMMAND, answer=Answer.NO, data=data, skipped=(*skipped, *short))
    written = write_board(read, refilled, force=force)
    update = {
        "kept": written.written,
        "not_written": written.not_written,
        "write": written.data,
        "seconds": seconds_since(started),
    }
    return Outcome(
        command=_COMMAND,
        answer=Answer.YES if written.written else Answer.NO,
        data=data.model_copy(update=update),
        skipped=(*skipped, *short, *written.skipped),
    )


def _kept_copper(text: str, args: SteerInput) -> tuple[Skipped, ...]:
    """An entry for each net a pass would reroute whose copper stays, because some of it is locked outside the blocks.

    Raises:
        InputError: a routed block holds a net a pass would reroute.
    """
    redone = {net for one in args.passes if one.reroute for net in one.nets}
    held = [net for net in held_nets(text).values() if net.shown in redone]
    refuse_held(held, asked="and a reroute cannot undo it; give its pass reroute false to add tracks to what it has")
    return locked_nets(text, redone)


def _not_written(before: str, refilled: bytes | None, data: SteerData, keep: Keep) -> str:
    """Why the result is not written, ``""`` when it is; what a block lost counts whatever ``keep`` says."""
    if refilled is None:
        return f"route.py run {len(data.runs)} exited {data.runs[-1].returncode}; nothing was written"
    if lost := blocks_not_whole(before, refilled.decode("utf-8")):
        return lost
    if keep is Keep.ALWAYS:
        return ""
    if data.entered:
        return "; ".join(f"copper of net {', '.join(e.nets)} reached into keep-out {e.keepout}" for e in data.entered)
    return "" if data.after is None else not_better(data.before, data.after)


def _grounds(geo: BoardGeometry, args: SteerInput, given: GivenRoles | None) -> frozenset[str]:
    """The board's ground nets, after checking every net the request names.

    Raises:
        InputError: a net no pad of the board is on, or a ground net a pass would reroute.
    """
    known = {pad.net for fp in geo.footprints for pad in fp.pads if pad.net}
    named = {net for one in args.passes for net in one.nets}
    named |= {net for rule in args.keep_away for net in (*rule.first, *rule.second)}
    unknown = sorted(named - known)
    if unknown:
        raise InputError(f"no pad of the board is on net {', '.join(unknown)}")
    grounds = frozenset(derive_roles(geo, given=given).grounds)
    undone = sorted({net for one in args.passes if one.reroute for net in one.nets} & grounds)
    if undone:
        raise InputError(
            f"ground net {', '.join(undone)} would be undone whole, its pour connections, stitch and cooling vias "
            "with it: give its pass reroute false to add tracks to what it has"
        )
    return grounds


def _keepout_layer(text: str, keepouts: tuple[KeepOut, ...]) -> str | None:
    """The User layer the keep-outs go on, ``None`` without keep-outs.

    Raises:
        InputError: there are keep-outs and every User layer the board declares holds something.
    """
    if not keepouts:
        return None
    layer = free_user_layer(text)
    if layer is None:
        raise InputError("the keep-outs need a User layer the board leaves empty, and it has none")
    return layer


def _project(pcb: Path) -> str | None:
    project = pcb.with_suffix(".kicad_pro")
    return read_text(project) if project.is_file() else None


def _keep_away(args: SteerInput) -> tuple[KeepAway, ...]:
    return tuple(KeepAway(first=rule.first, second=rule.second, gap=rule.gap) for rule in args.keep_away)


def _route(
    pcb: Path,
    cooling: ReroutedCooling,
    runs: tuple[tuple[str, ...], ...],
    *,
    settings: KrtSettings,
    layer: str | None,
) -> tuple[list[KrtRun], bytes | None, DrcSummary | None]:
    """The router runs on a copy of ``pcb`` with ``cooling``, stopping at the first that fails; then the refill.

    Returns the runs made, the refilled board without the keep-out drawings and its DRC counts, both ``None`` when
    a run failed.
    """
    built = provision(settings)
    done: list[KrtRun] = []
    with tempfile.TemporaryDirectory(prefix="kicad_skill_steer_") as tmp:
        copy = stage_copy(pcb, Path(tmp))
        copy.write_text(cooling.text, encoding="utf-8")
        for args in runs:
            done.append(run_on_copy(built.installation, copy, args))
            if done[-1].returncode != 0:
                return done, None, None
            # a pass that undoes the net of a heat part's tab takes the thermal vias with it
            text = read_text(copy)
            if (kept := cooling.after_run(text)) != text:
                copy.write_text(kept, encoding="utf-8")
        routed = read_text(copy)
        clean = without_layer_graphics(routed, layer) if layer is not None else routed
        checked = stage_to_compare(pcb, Path(tmp), clean)
        summary = drc_summary(refill_and_check(checked))
        refilled = checked.read_bytes()
    return done, refilled, summary


def _score(refilled: bytes | None, summary: DrcSummary | None, grounds: frozenset[str]) -> MoveScore | None:
    """The refilled board's score on the ``board apply-moves`` key, ``None`` when there is no board."""
    if refilled is None or summary is None:
        return None
    cost = copper_cost(read_board(refilled.decode("utf-8")), grounds).cost
    return MoveScore(unconnected=summary.unconnected, drc_errors=summary.errors, ground_necked=[], cost=round(cost, 1))


def _entered(refilled: bytes | None, keepouts: tuple[KeepOut, ...], steered: set[str]) -> list[KeepOutEntry]:
    if refilled is None or not keepouts:
        return []
    geo = read_board(refilled.decode("utf-8"))
    found = ((index, entered_nets(geo, area, steered)) for index, area in enumerate(keepouts))
    return [KeepOutEntry(keepout=index, nets=nets) for index, nets in found if nets]
