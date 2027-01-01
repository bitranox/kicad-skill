"""What ``board align-parts`` asks of a board before it searches, and the board as the search takes it.

A run takes half an hour, so whatever would end every placement alike is found here, the cheapest question first: routed
blocks and broken groups, copper that is locked or in a group of the user's, roles and references the board does not
have, more parts than the engine takes and, when the placement is to be routed, what the redraw cannot draw. Nothing
here starts a program.

**The board's files.** KiCad judges a board by the project and the rules beside it. Both are read once, with the board
(:class:`ProjectFiles`), and the run works beside a copy of them. A result checked by rules that changed meanwhile is
not written.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.operations.align_search import SearchStart
from kicad_skill.adapters.operations.ground_repair import board_coolings
from kicad_skill.adapters.operations.place_guard import refuse_block_groups
from kicad_skill.adapters.operations.pour_check import ground_pour_nets
from kicad_skill.adapters.operations.results import Skipped
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.domain.pcb.block_copper import locked_ground_vias, ungrouped_vias, without_vias
from kicad_skill.domain.pcb.board_groups import GroupedItems
from kicad_skill.domain.pcb.copper_fit import StandingVia, vias_in_the_way
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import on_layer, track_gaps
from kicad_skill.domain.pcb.laid_cooling import heat_parts, standing_cooling, thermal_via_owners
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.part_kinds import standing
from kicad_skill.domain.pcb.redraw_problem import RedrawRules, redraw_problem
from kicad_skill.domain.pcb.row_judge import RowTerms
from kicad_skill.domain.pcb.row_problem import RowRequest, row_problem
from kicad_skill.domain.pcb.unrouted import TakenNet, UnroutedBoard, with_vias, without_routing
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, unfilled_holes
from kicad_skill.domain.sexpr import unescape_string
from kicad_skill.domain.write_guard import PROJECT_SUFFIXES

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence
    from pathlib import Path

    from kicad_skill.adapters.operations.align_search import Candidate
    from kicad_skill.adapters.operations.routing_inputs import AlignPartsInput
    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.part_kinds import StandReason
    from kicad_skill.domain.pcb.row_problem import RowProblem
    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.routing.order import OrderRequest

__all__ = ["AlignBoard", "ProjectFiles", "aligned_board"]

_DOES = "align-parts moves the parts and routes the board anew, and a block's tracks cannot follow"


@dataclass(frozen=True)
class ProjectFiles:
    """What the project and the rules beside a board held when they were read; ``None`` for a file that is not there."""

    board: Path
    contents: Mapping[str, bytes | None]

    @classmethod
    def read(cls, board: Path) -> ProjectFiles:
        """The files beside ``board`` as they are now.

        Raises:
            OSError: one is there and cannot be read.
        """
        beside = sorted(suffix for suffix in PROJECT_SUFFIXES if suffix in {".kicad_pro", ".kicad_dru"})
        return cls(board, {suffix: _content(board.with_suffix(suffix)) for suffix in beside})

    def copied_to(self, folder: Path, board: bytes) -> Path:
        """Write them and ``board``, the board as it was read, into ``folder`` under their own names; gives the board.

        Raises:
            OSError: the disk takes no copy of them.
        """
        copy = folder / self.board.name
        copy.write_bytes(board)
        for suffix, content in self.contents.items():
            if content is not None:
                copy.with_suffix(suffix).write_bytes(content)
        return copy

    def changed(self) -> tuple[str, ...]:
        """The names of those that are not as they were read: written over, made or deleted since."""
        now = ProjectFiles.read(self.board).contents
        return tuple(self.board.with_suffix(suffix).name for suffix, was in self.contents.items() if now[suffix] != was)


def _content(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class AlignBoard:
    """A board that can be put in line, as the search and the finishing take it.

    Attributes:
        copy: the copy of the board as read, its project and rules beside it.
        geometry: the board as read, its old routing on it.
        standing: the parts that stay, each with its reason.
        coolings: the cooling copper of its hot parts where they stand.
        limits: the project's limits for the silkscreen.
        problem: the board without its routing as the engine takes it.
        start: the same board, and what every placement is measured by.
        taken: what was taken off it before the search; a placement can take more (:meth:`placed`).
        one_sided: the grounds poured on one outer layer only: nobody lays their vias again, so theirs stayed.
        skipped: what is not known of it, and what about it the user may not have seen.
    """

    copy: Path
    geometry: BoardGeometry
    standing: Mapping[str, StandReason]
    coolings: tuple[Cooling, ...]
    limits: SilkLimits
    problem: RowProblem
    start: SearchStart
    taken: tuple[TakenNet, ...]
    one_sided: tuple[str, ...]
    skipped: tuple[Skipped, ...]

    @property
    def hot(self) -> frozenset[str]:
        """The hot parts, by the roles and by the cooling copper on the board."""
        return frozenset(self.start.terms.hot)

    @property
    def routed(self) -> bool:
        """Whether tracks were on the board."""
        return bool(self.geometry.tracks)

    def placed(self, candidate: Candidate) -> UnroutedBoard:
        """The board of ``candidate`` without the free ground vias its parts came to lie on, and all it has no more."""
        text = candidate.text
        if not self.one_sided:
            return UnroutedBoard(text, self.taken)
        heat = thermal_via_owners(text, standing_cooling(text, self.coolings))
        gap = track_gaps(project_text(self.copy)).copper
        moved = {move.reference for move in candidate.moves}
        vias = vias_in_the_way(text, (), gap=gap, parts=moved, spared=heat)
        if not vias:
            return UnroutedBoard(text, self.taken)
        return UnroutedBoard(without_vias(text, vias), with_vias(self.taken, (via.view.net for via in vias)))


def aligned_board(text: str, copy: Path, request: AlignPartsInput, order: OrderRequest) -> AlignBoard:
    """The board ``text`` ready to be put in line, everything asked that would end every placement of it alike.

    Args:
        text: the board as read.
        copy: the copy of it with its project and rules beside it (:meth:`ProjectFiles.copied_to`).
        request: what the caller asked for.
        order: the roles and the netlist it named, read.

    Raises:
        InputError: the board has routed blocks, a broken block group, locked tracks or vias, or tracks in a group of
            the user's; or a silkscreen rule in the project cannot be read.
        ValueError: the roles or ``request.fixed`` name a part the board does not have.
        RowProblemError: the board or a named row cannot be put to the engine.
        RedrawError: the board is to be routed and its tracks could not be drawn.
        BoardFileError, BoardGeometryError: the text is not a whole board.
    """
    refuse_block_groups(text, does=_DOES)
    board = read_board(text)
    roles = order.roles(board)
    hot = heat_parts(text, board, roles.heat_sources)
    coolings = board_coolings(copy, board, hot)
    _refuse_held_copper(text, coolings)
    one_sided = _one_sided_grounds(board)
    bare = without_routing(text, coolings, keep_vias_of=one_sided)
    project = project_text(copy)
    clearances = net_clearances(project)
    vias = _standing_vias(bare.text, coolings)
    asked = RowRequest(
        hot, vias, clearances, rows=request.rows, fixed=frozenset(request.fixed), plug_room=request.plug_room
    )
    problem = row_problem(read_board(bare.text), roles, asked)
    stands = standing(board, roles, hot, asked.fixed)
    if not request.place_only:
        redraw_problem(bare.text, project, RedrawRules())
    return AlignBoard(
        copy=copy,
        geometry=board,
        standing=stands,
        coolings=coolings,
        limits=board_silk_limits(copy),
        problem=problem,
        start=SearchStart(bare.text, RowTerms(roles, frozenset(stands), hot, request.plug_room), vias, clearances),
        taken=bare.taken,
        one_sided=one_sided,
        skipped=(*_not_known(request, hot), *_open_holes(board)),
    )


def _refuse_held_copper(text: str, coolings: Sequence[Cooling]) -> None:
    """Refuse the board when copper that would go is locked, or a track of a group of the user's.

    A lock says that the copper stays, and here it cannot. Ground vias and the thermal vias of a hot part do stay.
    """
    stays = {*thermal_via_owners(text, standing_cooling(text, coolings)), *(v.index for v in locked_ground_vias(text))}
    grouped = GroupedItems.of(text).others
    locked: set[str] = set()
    held: set[str] = set()
    for index, item in enumerate(copper_items(text)):
        if item.locked and index not in stays:
            locked.add(item.net)
        elif item.uuid in grouped and item.kind is not CopperKind.VIA:
            held.add(item.net)
    ways = [
        *([f"unlock the tracks and vias of {_nets(locked)} in KiCad"] if locked else []),
        *([f"take the tracks of {_nets(held)} out of their KiCad group"] if held else []),
    ]
    if ways:
        raise InputError(
            f"align-parts takes every track off the board and routes it anew, so nothing locked or grouped can stay: "
            f"{'; '.join(ways)}"
        )


def _nets(names: Iterable[str]) -> str:
    return ", ".join(sorted(unescape_string(name) or "no net" for name in names))


def _one_sided_grounds(board: BoardGeometry) -> tuple[str, ...]:
    """The grounds poured on one outer layer only. The vias' step lays none for them."""
    poured: dict[str, set[str]] = defaultdict(set)
    for zone in board.zones:
        if zone.is_pour:
            poured[zone.net].update(layer for layer in COPPER_LAYERS if on_layer(zone.layers, layer))
    return tuple(net for net in ground_pour_nets(board) if len(poured[net]) < len(COPPER_LAYERS))


def _standing_vias(text: str, coolings: Sequence[Cooling]) -> tuple[StandingVia, ...]:
    """The vias no part may come to lie on: the thermal ones of the hot parts and the ground vias the user locked."""
    heat = thermal_via_owners(text, standing_cooling(text, coolings))
    thermal = [via for via in ungrouped_vias(text) if via.index in heat]
    locked = [via for via in locked_ground_vias(text) if via.index not in heat]
    return tuple(StandingVia(via.view, heat.get(via.index, "")) for via in (*thermal, *locked))


def _not_known(request: AlignPartsInput, hot: Collection[str]) -> tuple[Skipped, ...]:
    if request.roles is not None:
        return ()
    named = "no roles file names them (--roles, MCP request.roles)"
    told = [Skipped(what="precision parts and the power entry order", reason=named)]
    if not hot:
        told.append(Skipped(what="hot parts", reason=f"{named}, and no cooling copper on the board tells them"))
    return tuple(told)


def _open_holes(board: BoardGeometry) -> tuple[Skipped, ...]:
    return tuple(
        Skipped(
            what=f"a hole in the pour of {hole.net or 'no net'} on {hole.layer}",
            reason=f"no copper fills it from ({hole.box.x0:g}, {hole.box.y0:g}) to ({hole.box.x1:g}, {hole.box.y1:g}), "
            f"{hole.area:.0f} mm2: draw the pour's outline without it unless it is meant",
        )
        for hole in unfilled_holes(board)
    )
