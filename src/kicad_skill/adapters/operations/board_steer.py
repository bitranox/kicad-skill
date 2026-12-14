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
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError, existing_file, validated
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import run_on_copy, stage_copy
from kicad_skill.adapters.operations.board_moves import json_file
from kicad_skill.adapters.operations.board_score import MoveScore, board_score
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.adapters.operations.routing import drc_summary, stage_board
from kicad_skill.adapters.operations.routing_inputs import Keep, SteerInput
from kicad_skill.adapters.operations.routing_results import DrcSummary, KrtRunData
from kicad_skill.domain.pcb.geometry import read_board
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
    from kicad_skill.domain.pcb.geometry import BoardGeometry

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
        kept: whether the result was written.
        write: the write, when one happened.
        seconds: wall time.
    """

    board: str
    runs: list[KrtRunData]
    keepout_layer: str | None
    margin: float | None
    entered: list[KeepOutEntry]
    before: MoveScore
    after: MoveScore | None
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
    (nothing written) or the write was refused.

    Raises:
        InputError: ``board`` or the roles file is missing, a net no pad of the board is on, a ground net to
            reroute, a keep-away net its rule cannot name, or keep-outs on a board with no free User layer.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: the refill or the DRC could not run or be read.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    text = read_text(pcb)
    geo = read_board(text)
    grounds = _grounds(geo, args)
    passes = tuple(SteerPass(p.nets, layers=p.layers, width=p.width, reroute=p.reroute) for p in args.passes)
    keepouts = tuple(KeepOut(k.x0, k.y0, k.x1, k.y1) for k in args.keepouts)
    layer = _keepout_layer(text, keepouts)
    margin = keepout_margin(_project(pcb), passes, RouteRules()) if layer is not None else None
    copper = {track.net for track in geo.tracks} | {via.net for via in geo.vias}
    try:
        runs = steer_runs(passes, rules=RouteRules(), copper=copper, keepout_layer=layer, keep_away=_keep_away(args))
    except SteerError as error:
        raise InputError(str(error)) from error
    staged = insert_items(text, keepout_items(keepouts, layer, margin or 0.0)) if layer is not None else text
    # Steering moves no part, so the parts off their pour stay as they are: neither side counts them.
    before = board_score(pcb, text.encode("utf-8"), grounds, necked=[], roles=None)
    done, refilled, summary = _route(pcb, staged, runs, settings=settings, layer=layer)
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
        kept=False,
        write=None,
        seconds=0.0,
    )
    better = after is not None and not entered and after.key() < before.key()
    if refilled is None or (args.keep is not Keep.ALWAYS and not better):
        return Outcome(
            command=_COMMAND, answer=Answer.NO, data=data.model_copy(update={"seconds": seconds_since(started)})
        )
    try:
        written = guarded_write(pcb, refilled, force=force)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    update = {"kept": True, "write": write_data(written.decision, written.summary), "seconds": seconds_since(started)}
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data.model_copy(update=update))


def _grounds(geo: BoardGeometry, args: SteerInput) -> frozenset[str]:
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
    grounds = frozenset(derive_roles(geo, given=order_request(RouteRules(), roles_file=args.roles).given).grounds)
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
    staged: str,
    runs: tuple[tuple[str, ...], ...],
    *,
    settings: KrtSettings,
    layer: str | None,
) -> tuple[list[KrtRun], bytes | None, DrcSummary | None]:
    """The router runs on a copy of ``pcb`` holding ``staged``, stopping at the first that fails; then the refill.

    Returns the runs made, the refilled board without the keep-out drawings and its DRC counts, both ``None`` when
    a run failed.
    """
    built = provision(settings)
    done: list[KrtRun] = []
    with tempfile.TemporaryDirectory(prefix="kicad_skill_steer_") as tmp:
        copy = stage_copy(pcb, Path(tmp))
        copy.write_text(staged, encoding="utf-8")
        for args in runs:
            done.append(run_on_copy(built.installation, copy, args))
            if done[-1].returncode != 0:
                return done, None, None
        routed = read_text(copy)
        clean = without_layer_graphics(routed, layer) if layer is not None else routed
        checked = stage_board(pcb, Path(tmp), clean)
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
