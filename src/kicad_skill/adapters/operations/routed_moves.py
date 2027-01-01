"""A board after its moves, routed again on copies: what ``board apply-moves`` and ``board apply-review`` judge.

First each routed block of which only some parts moved, on its cut-out, then the nets of every moved part, then what
the routed blocks lost on the way (:func:`route_anew`). Nothing here writes the board file.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.operations.block_guard import blocks_not_whole
from kicad_skill.adapters.operations.block_route import router_tools
from kicad_skill.adapters.operations.blocks_again import RoutedAgain, route_blocks_again
from kicad_skill.adapters.operations.board_score import MoveScore, board_score
from kicad_skill.adapters.operations.board_write import without_group_entries
from kicad_skill.adapters.operations.held_nets import left_nets
from kicad_skill.adapters.operations.kept_cooling import cooled_anew
from kicad_skill.adapters.operations.place_auto import with_ground_outlines
from kicad_skill.adapters.operations.results import Skipped
from kicad_skill.adapters.operations.route_order import PartReroute, reroute_part
from kicad_skill.adapters.operations.routing import filled_anew, run_failure, stage_to_compare
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.board_groups import BLOCK_PREFIX, shown_name
from kicad_skill.domain.pcb.cooling import cooling_rules
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import routed_blocks
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.screw_rings import RING_PREFIX, out_of_their_rings
from kicad_skill.domain.pcb.zones import remove_named
from kicad_skill.domain.routing.judge import traced_grounds
from kicad_skill.domain.routing.kept_widths import narrowed, stood_widths

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.pcb.block_moves import MovedBoard
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.routing.kept_widths import NarrowedNet
    from kicad_skill.domain.routing.order import OrderRequest

__all__ = [
    "MovesRun",
    "RoutedAnew",
    "RoutedMoves",
    "left_behind",
    "left_rings",
    "narrower_nets",
    "route_anew",
    "route_moved",
]


@dataclass(frozen=True)
class MovesRun:
    """The board a list of moves starts from, and what it is routed again with.

    Attributes:
        pcb: the board file; its project files are staged beside each copy. Nothing here writes it.
        text: the board as it was.
        roles: its roles.
        order: the routing order, its rules and the caller's roles.
        settings: the router build.
    """

    pcb: Path
    text: str
    roles: Roles
    order: OrderRequest = field(kw_only=True)
    settings: KrtSettings = field(kw_only=True)


class RoutedMoves(NamedTuple):
    """A board whose moved parts were routed again.

    Attributes:
        score: its score as the board file would hold it.
        text: the board.
        skipped: what was left as it was, for the outcome of the command: each net of the moved parts of which old
            copper stays because it is locked, once; and each block whose group holds or held texts, drawings or zones.
        failed: the router run that failed and what it said last, or why the routed copy was not taken; the score is
            then that of a board whose moved parts' nets were not routed again. ``""`` when it was.
        narrower: the nets of the moved parts the router drew narrower than they stood, since that did not pass.
    """

    score: MoveScore
    text: str
    skipped: tuple[Skipped, ...]
    failed: str = ""
    narrower: frozenset[str] = frozenset()


class RoutedAnew(NamedTuple):
    """A board after its moves, routed again.

    Attributes:
        again: the board with its torn blocks routed again, before the nets that leave them were.
        routed: that board with the nets of the moved parts routed again; ``None`` when a block could not be
            (:attr:`RoutedAgain.failed`), and nothing else was routed.
        lost: what a routed block lost on it; ``""`` for nothing.
    """

    again: RoutedAgain
    routed: RoutedMoves | None
    lost: str


def route_anew(run: MovesRun, moved: MovedBoard) -> RoutedAnew:
    """Route the board ``moved`` again: each torn block on its cut-out, then the nets of every moved part.

    No net comes out narrower than its tracks were on the board of ``run``, whoever asked for that width then; where
    that width does not pass, ``skipped`` of the routed board names the net with both.

    Raises:
        InputError: a block has to be routed again and two ground nets have no zone.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    before = read_board(run.text)
    stood = stood_widths(before, net_clearances(project_text(run.pcb)))
    run = replace(run, order=replace(run.order, stood=stood))
    again = _blocks_routed_again(run, moved)
    if again.failed:
        return RoutedAnew(again, None, "")
    whole = replace(moved, text=again.text)
    routed = route_moved(run.pcb, whole, run.roles, order=run.order, settings=run.settings)
    drawn = again.narrower | routed.narrower
    thin = narrower_nets(before, read_board(routed.text), drawn=drawn)
    routed = routed._replace(skipped=(*routed.skipped, *thin))
    return RoutedAnew(again, routed, _lost_of_blocks(run.text, whole, routed.text))


def narrower_nets(before: BoardGeometry, after: BoardGeometry, *, drawn: Collection[str] = ()) -> tuple[Skipped, ...]:
    """An entry for each net whose tracks could not keep the width they had on ``before``, with both widths.

    ``drawn`` are the nets a run is known to have drawn narrower on purpose.
    """
    return tuple(map(_narrowed, narrowed(before, after, drawn=drawn)))


def _narrowed(net: NarrowedNet) -> Skipped:
    widths = " to ".join(f"{width:g}" for width in dict.fromkeys((net.widths[0], net.widths[-1])))
    return Skipped(
        what=f"width of net {net.net}",
        reason=f"{net.length:g} mm of it is {widths} mm wide now; its tracks were {net.stood:g} mm wide before",
    )


def _blocks_routed_again(run: MovesRun, moved: MovedBoard) -> RoutedAgain:
    """The board after the moves with its torn blocks routed again; without one the router is not built for it."""
    if not moved.again:
        return RoutedAgain(moved.text)
    return route_blocks_again(run.pcb, moved, run.roles, order=run.order, tools=router_tools(run.settings))


def _lost_of_blocks(text: str, routed: MovedBoard, result: str) -> str:
    """What a routed block of the board ``text`` lost on ``result``: in the moves, or on the way through the router.

    ``routed`` holds the board the nets that leave the blocks were routed on, its torn blocks routed again: only
    against that one is a track of such a block missed that the router dropped or gave to another net.
    """
    return blocks_not_whole(text, result, moved=routed.touched) or blocks_not_whole(routed.text, result)


def route_moved(
    pcb: Path, moved: MovedBoard, roles: Roles, *, order: OrderRequest, settings: KrtSettings
) -> RoutedMoves:
    """Route the parts ``moved`` names again on a copy of its board, and judge the result.

    What is left of their routing is deleted, the cooling copper of a moved heat part laid where the part stands now,
    the ground outlines are traced anew for the new positions, and the pours are redrawn and repaired
    (:func:`reroute_part`); when a run fails, the cooling copper alone is laid. The board is scored as ``pcb`` would
    hold it (:func:`board_score`).
    Nothing here checks that the moved parts fit: the caller decides whether a board with a misfit is routed.

    Args:
        pcb: the board file; its project files are staged beside the copy.
        moved: the board after the moves, which moved at least one part, its torn blocks routed again.
        roles: the roles of the board before the moves, which name its ground nets.
        order: the routing order, its rules and the caller's roles.
        settings: the router build.

    Raises:
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    grounds = frozenset(roles.grounds)
    # Traced from the moved board with its old outlines taken off: a ground whose `place` outline is still there
    # counts as zoned and would not be traced again, leaving it with no zone once that outline is removed.
    stripped = remove_named(moved.text, ["place"])
    poured, _ = with_ground_outlines(stripped, traced_grounds(read_board(stripped), roles), grounds)
    first, *rest = moved.to_route
    again = PartReroute(first, order, force=True, keep_partial=True, along=tuple(rest), cooled=moved.cooled)
    with tempfile.TemporaryDirectory(prefix="kicad_skill_moves_") as tmp:
        staged = stage_to_compare(pcb, Path(tmp), poured)
        outcome = reroute_part(staged, again, settings=settings)
        routed = staged.read_bytes()
    data = outcome.data if isinstance(outcome.data, RouteData) else None
    failed = run_failure(data).removeprefix("not written: ") if data is not None else "its copy could not be written"
    short: tuple[Skipped, ...] = ()
    if failed and moved.cooled:
        routed, short = _with_cooling(pcb, routed, moved.cooled)
    report = data.order if data is not None else None
    necked = list(report.ground_necked) if report is not None else []
    # a run that failed gave the board back without what it drew
    narrower = frozenset(report.narrower) if report is not None and not failed else frozenset[str]()
    after = board_score(pcb, routed, grounds, necked=necked, roles=roles)
    told = (*left_behind(moved), *without_group_entries(outcome.skipped), *short)
    return RoutedMoves(after, routed.decode("utf-8"), _once(told), failed, narrower)


def _with_cooling(pcb: Path, content: bytes, parts: tuple[str, ...]) -> tuple[bytes, tuple[Skipped, ...]]:
    """``content`` with the cooling copper of the moved heat ``parts``, filled, and what of it has no room.

    The move took that copper off its old place, and the run that failed did not give the board back with the new one.
    ``route component REF --reroute`` knows a heat part by it, so without it no later command would lay it either.
    """
    project = project_text(pcb)
    cooling = cooled_anew(content.decode("utf-8"), parts, net_clearances(project), cooling_rules(project))
    filled = filled_anew(pcb, cooling.finished(cooling.text).encode("utf-8"))
    return filled, cooling.shortfalls(filled.decode("utf-8"))


def left_behind(moved: MovedBoard) -> tuple[Skipped, ...]:
    """What the moves left where it was: copper the user locked, a screw hole's ring, a block's other members."""
    return (*left_nets(moved.left), *_left_members(moved), *_left_rings(moved))


def _left_rings(moved: MovedBoard) -> tuple[Skipped, ...]:
    """An entry for each moved part whose ring of ground vias and bare copper stays at the old place."""
    return left_rings(moved.text, moved.moved)


def left_rings(text: str, moved: Iterable[str]) -> tuple[Skipped, ...]:
    """An entry for each of the parts ``moved`` that has a ring on the board ``text`` and does not stand in it.

    No move takes a ring along; a screw hole turned about itself, or put back, stands in its ring again.
    """
    return tuple(
        Skipped(
            what=f"group {shown_name(RING_PREFIX + ref)}",
            reason=f"left behind at the old place of {shown_name(ref)}, which has no ring where it stands now; "
            "board ground-vias lays it there",
        )
        for ref in out_of_their_rings(text, read_board(text), moved)
    )


def _left_members(moved: MovedBoard) -> tuple[Skipped, ...]:
    """An entry for each block whose group holds more than parts and copper, which no move takes along.

    The group of a carried block still names them; that of a block routed again was made anew without them.
    """
    carried = {block.block: block.others for block in routed_blocks(moved.text) if block.block in moved.carried}
    told = [(name, count, "left behind at the old place") for name, count in carried.items() if count]
    told += [(name, count, "left behind, in no group now") for name, count in moved.ungrouped.items()]
    kinds = "no part, track or via (a text, a drawing, a zone)"
    return tuple(
        Skipped(
            what=f"group {shown_name(BLOCK_PREFIX + name)}",
            reason=f"{where}: {count} of its members, {kinds}",
        )
        for name, count, where in told
    )


def _once(entries: Iterable[Skipped]) -> tuple[Skipped, ...]:
    """The first of ``entries`` about each thing."""
    first: dict[str, Skipped] = {}
    for entry in entries:
        first.setdefault(entry.what, entry)
    return tuple(first.values())
