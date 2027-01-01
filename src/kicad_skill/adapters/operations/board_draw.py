"""Write hand-drawn routes into a routed board and keep them only when the board gets better.

An LLM (or a person) that sees a better way than the router draws the tracks itself: each route is one net's
polylines, written with round bends and a via at each layer change (:mod:`kicad_skill.domain.pcb.drawn`). A route
may first take its net's tracks off (``replace``). KiCad then refills the zones and checks the result beside the
board's project, and it is compared with the board as it was on the key ``board apply-moves`` uses: unconnected
items, then DRC errors, then copper cost (no part moves, so the parts off their pour stay as they were). Only a
strictly better result is written, the refilled board through the write guard; ``keep: always`` writes any result,
to look at.

Routed blocks stay whole: a broken block group is refused, and so is ``replace`` on a net a block holds copper of.
Drawing beside such copper is allowed, and the new tracks are in no block group. A result on which a block lost
something is not written, ``keep: always`` or not.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError, existing_file, validated
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.operations.block_guard import blocks_not_whole, require_intact_groups
from kicad_skill.adapters.operations.board_moves import json_file
from kicad_skill.adapters.operations.board_score import MoveScore, board_score, not_better
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.held_nets import refuse_held
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.adapters.operations.routing import drc_summary, stage_to_compare
from kicad_skill.adapters.operations.routing_inputs import DrawInput, DrawRouteInput, Keep
from kicad_skill.domain.pcb.block_copper import held_nets
from kicad_skill.domain.pcb.drawn import DrawError, DrawnRoute, Leg, route_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.copper import without_copper
from kicad_skill.domain.routing.judge import copper_cost
from kicad_skill.domain.routing.raw_names import with_raw_nets
from kicad_skill.domain.routing.rules import RouteRules

__all__ = ["DrawData", "draw_board_routes", "routes_file"]

_COMMAND = "board draw-routes"


class DrawData(BaseModel, frozen=True):
    """What the drawn routes did.

    Attributes:
        board: the board judged.
        nets: the nets drawn, in the order given.
        replaced: the nets whose tracks were taken off first.
        items: the tracks, arcs and vias written.
        before: the board as it was.
        after: the board with the routes, refilled.
        not_written: why nothing was written; empty when the board was.
        kept: whether the result was written.
        write: the write, or the one the guard refused after the run; ``None`` when none was tried.
        seconds: wall time.
    """

    board: str
    nets: list[str]
    replaced: list[str]
    items: int
    before: MoveScore
    after: MoveScore
    not_written: str
    kept: bool
    write: WriteData | None
    seconds: float


def routes_file(path: str | Path, *, roles: str | None, keep: Keep) -> DrawInput:
    """The routes a JSON file lists (``[{"net": "S", "width": 0.3, "legs": [{"layer": "F.Cu", "points": ...}]}]``).

    Raises:
        InputError: the file is missing, too large, not JSON, or a route is malformed (one ``field: reason`` per
            problem).
    """
    source, listed = json_file(path, role="routes file")
    return validated(DrawInput, {"routes": listed, "roles": roles, "keep": keep}, source=source)


def draw_board_routes(board: str | Path, args: DrawInput, *, force: bool = False) -> Outcome:
    """Write ``args.routes`` into ``board`` and keep the result if it is better.

    The answer is ``yes`` when the result was written, ``no`` when it was not better or a routed block would not stay
    whole (nothing written), or the write was refused.

    Raises:
        InputError: ``board`` or the roles file is missing, a block group of the board is broken, a route names a net
            no pad of the board is on or replaces one a routed block holds, or a route cannot be drawn (legs that do
            not chain, a corner too tight for an arc).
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
    skipped = require_intact_groups(text, order.block_reading(geo))
    known = {pad.net for fp in geo.footprints for pad in fp.pads if pad.net}
    unknown = sorted({route.net for route in args.routes} - known)
    if unknown:
        raise InputError(f"no pad of the board is on net {', '.join(unknown)}")
    grounds = frozenset(derive_roles(geo, given=order.given).grounds)
    items = with_raw_nets(_items(args.routes), text)
    replaced = list(dict.fromkeys(route.net for route in args.routes if route.replace))
    held = [net for net in held_nets(text).values() if net.shown in replaced]
    refuse_held(held, asked="and replace would take its copper away; leave replace out to draw beside it")
    drawn = insert_items(without_copper(text, nets=replaced).text if replaced else text, items)
    # Drawn tracks move no part, so the parts off their pour stay as they are: neither side counts them.
    before = board_score(pcb, text.encode("utf-8"), grounds, necked=[], roles=None)
    with tempfile.TemporaryDirectory(prefix="kicad_skill_draw_") as tmp:
        staged = stage_to_compare(pcb, Path(tmp), drawn)
        summary = drc_summary(refill_and_check(staged))
        refilled = staged.read_bytes()
    cost = copper_cost(read_board(refilled.decode("utf-8")), grounds).cost
    after = MoveScore(unconnected=summary.unconnected, drc_errors=summary.errors, ground_necked=[], cost=round(cost, 1))
    data = DrawData(
        board=str(pcb),
        nets=list(dict.fromkeys(route.net for route in args.routes)),
        replaced=replaced,
        items=len(items),
        before=before,
        after=after,
        not_written=blocks_not_whole(text, refilled.decode("utf-8"))
        or ("" if args.keep is Keep.ALWAYS else not_better(before, after)),
        kept=False,
        write=None,
        seconds=0.0,
    )
    if data.not_written:
        data = data.model_copy(update={"seconds": seconds_since(started)})
        return Outcome(command=_COMMAND, answer=Answer.NO, data=data, skipped=skipped)
    done = write_board(read, refilled, force=force)
    update = {
        "kept": done.written,
        "not_written": done.not_written,
        "write": done.data,
        "seconds": seconds_since(started),
    }
    return Outcome(
        command=_COMMAND,
        answer=Answer.YES if done.written else Answer.NO,
        data=data.model_copy(update=update),
        skipped=(*skipped, *done.skipped),
    )


def _items(routes: tuple[DrawRouteInput, ...]) -> list[str]:
    """Every route's item lines, in order.

    Raises:
        InputError: a route cannot be drawn; the message names its net.
    """
    items: list[str] = []
    for route in routes:
        legs = tuple(Leg(leg.layer, tuple(leg.points)) for leg in route.legs)
        drawn = DrawnRoute(net=route.net, width=route.width, legs=legs, radius=route.radius)
        try:
            items.extend(route_items(drawn))
        except DrawError as error:
            raise InputError(f"net {route.net}: {error}") from error
    return items
