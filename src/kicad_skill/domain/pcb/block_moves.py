"""Moves on a board with routed blocks: what goes along with the parts, what is routed again, and what gives way.

One rule decides for every routed block, however a move names the parts (a block, a list, a part with its caps):

* **carried**: each move that takes a part of it takes all of them, so its copper goes along as one rigid piece, still
  locked and in its group (:func:`~kicad_skill.domain.pcb.moves.apply_moves`);
* **routed again**: some move takes a part of it and not all. Its copper and its group go, and the caller routes it
  on its cut-out where the parts stand then.

A block group without copper is no routed block yet: its parts move as those in no block do, and the group stays.

The order matters, and :func:`move_on_board` keeps it. Everything that goes is found and deleted while the parts still
stand where that copper joins them; only then do the parts move, and only then is the fit judged, once:

1. the group and the copper of each block to route again;
2. of each net on a moved part or on a part of such a block, grounds left out: the copper in no block group, but for
   what the user locked and the thermal vias of a heat part that stays, which nobody would know of once they are gone.
   Only on a board with a routed block; elsewhere the router's undo takes it, and the caller lays those vias again;
3. of each ground: the track chains that start at a moved part's pads; and of each moved heat part whose cooling
   copper was laid: the zones, the keep-out and the thermal vias, wherever that copper lies
   (:mod:`~kicad_skill.domain.pcb.laid_cooling`), which the caller lays again where the part stands then;
4. the moves, a carried block's copper with its parts;
5. the unlocked ground vias in no block group that touch a carried block or a pad of a moved part, or lie too close
   to it, or to a hole of a moved part, whatever its net; but no thermal via of a heat part that stays.

A thermal via of a heat part that stays, and a locked ground via, hold their place instead: what moved onto one, or
nearer to it than the clearance of the two nets, does not fit there (:attr:`MovedBoard.copper_misfits`).

Moves applied in several calls take steps 1 to 4 call by call (:func:`parts_moved`, joined by
:meth:`MovedBoard.followed_by`) and step 5 once, on the board the last one leaves (:func:`settled`): a ground via at a
place a block or a part only passed is in nothing's way.

Copper the user locked stays where it is, and :attr:`MovedBoard.left` names its net.

Example:
    >>> rules = MoveRules(caps={}, blocks={}, overhang=(), grounds=(), via_gap=0.2)
    >>> move_on_board("(kicad_pcb)", [], rules).text
    '(kicad_pcb)'
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.attached_tracks import without_attached_tracks
from kicad_skill.domain.pcb.block_copper import (
    copper_outside_blocks,
    locked_ground_vias,
    loose_ground_vias,
    ungrouped_vias,
    without_blocks,
    without_loose,
    without_vias,
)
from kicad_skill.domain.pcb.board_groups import block_groups, may_hold_block_groups
from kicad_skill.domain.pcb.cooling import cooling_layout, with_cooling_laid
from kicad_skill.domain.pcb.copper_fit import StandingVia, copper_misfits, misfits_beside_vias, vias_in_the_way
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import HoleGaps
from kicad_skill.domain.pcb.kept_blocks import MovedBlocks
from kicad_skill.domain.pcb.laid_cooling import (
    heat_parts,
    standing_cooling,
    thermal_via_owners,
    without_laid_cooling,
)
from kicad_skill.domain.pcb.moves import apply_moves, move_group, routed_blocks
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.pad_holes import holes_of
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from kicad_skill.domain.pcb.block_copper import LooseVia
    from kicad_skill.domain.pcb.board_groups import RoutedBlock
    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.copper_fit import CopperMisfit
    from kicad_skill.domain.pcb.laid_cooling import BareBoard
    from kicad_skill.domain.pcb.moves import BlockMove, PartMove

__all__ = [
    "MoveRules",
    "MovedBoard",
    "TouchedBlocks",
    "move_on_board",
    "parts_moved",
    "settled",
    "touched_blocks",
    "unmoved_board",
    "vias_under",
]


@dataclass(frozen=True)
class MoveRules:
    """What the moves of one board are applied with.

    Attributes:
        caps: each part's decoupling caps, which go along with it.
        blocks: each part's block, for a move that names one.
        overhang: the parts meant to stick out past the board's edge.
        grounds: the ground nets, as KiCad shows their names.
        via_gap: how far a ground via keeps from a carried block and a moved pad, mm: the project's largest clearance.
        heat: the heat parts: those the roles name and those the board has cooling copper for.
        clearances: what the project asks between two nets; without them, what KiCad asks when a project sets nothing.
        hole_gaps: how near to a hole the project lets a via lie; without them, KiCad's usual gaps.
    """

    caps: Mapping[str, tuple[str, ...]]
    blocks: Mapping[str, str]
    overhang: Collection[str]
    grounds: Collection[str]
    via_gap: float
    heat: Collection[str] = ()
    clearances: NetClearances = field(default_factory=NetClearances)
    hole_gaps: HoleGaps = field(default_factory=HoleGaps)


@dataclass(frozen=True)
class TouchedBlocks:
    """The blocks a list of moves takes parts of, in file order.

    Attributes:
        carried: the routed blocks it carries whole.
        again: the routed blocks to route again.
        unrouted: the block groups without copper.
    """

    carried: tuple[RoutedBlock, ...]
    again: tuple[RoutedBlock, ...]
    unrouted: tuple[RoutedBlock, ...] = ()


@dataclass(frozen=True)
class MovedBoard:
    """The board after the moves, before anything is routed.

    Attributes:
        text: the board.
        moved: every part moved, caps included, first move first.
        misfits: the moved parts that do not fit.
        copper_misfits: what a moved pad or the copper of a carried block lies too near to: a thermal via of a heat
            part that stays, a locked ground via; and what the copper of a carried block lies on where it may not,
            another carried block included. Judged by :func:`settled`.
        carried: the blocks that went along whole.
        again: the parts of each block to route again, by block; it has no group and no copper on ``text``.
        vias: the ground vias that gave way; taken off by :func:`settled`.
        left: the nets of which copper the user locked stays at the old place, by name.
        cooled: the moved heat parts whose cooling copper was taken off; the caller lays it again.
        unrouted: the blocks whose group holds no copper and of which a part moved.
        ungrouped: of each block to route again whose group held more than parts and copper (texts, drawings, zones),
            how many such members; they stay on ``text``, in no group.
    """

    text: str
    moved: tuple[str, ...]
    misfits: tuple[str, ...]
    copper_misfits: tuple[CopperMisfit, ...]
    carried: tuple[str, ...]
    again: Mapping[str, tuple[str, ...]]
    vias: tuple[LooseVia, ...]
    left: tuple[str, ...]
    cooled: tuple[str, ...] = ()
    unrouted: tuple[str, ...] = ()
    ungrouped: Mapping[str, int] = field(default_factory=dict[str, int])

    @property
    def touched(self) -> MovedBlocks:
        """The blocks the moves touched, for the check that each is whole on a later board."""
        return MovedBlocks(
            carried=frozenset(self.carried), again=frozenset(self.again), unrouted=frozenset(self.unrouted)
        )

    @property
    def to_route(self) -> tuple[str, ...]:
        """The parts whose nets are routed again: the moved ones, then the others of each block routed again."""
        return tuple(dict.fromkeys((*self.moved, *(ref for parts in self.again.values() for ref in parts))))

    def followed_by(self, later: MovedBoard) -> MovedBoard:
        """This board and what ``later``, made from its text, did to it, as one, to be :func:`settled` once.

        Both come from :func:`parts_moved`. A block routed again once is so for good, though a later move takes all of
        it.
        """
        again = {**self.again, **later.again}
        carried = tuple(name for name in dict.fromkeys((*self.carried, *later.carried)) if name not in again)
        return MovedBoard(
            text=later.text,
            moved=tuple(dict.fromkeys((*self.moved, *later.moved))),
            misfits=later.misfits,
            copper_misfits=(),
            carried=carried,
            again=again,
            vias=(),
            left=tuple(sorted({*self.left, *later.left})),
            cooled=tuple(dict.fromkeys((*self.cooled, *later.cooled))),
            unrouted=tuple(name for name in dict.fromkeys((*self.unrouted, *later.unrouted))),
            ungrouped={**self.ungrouped, **later.ungrouped},
        )


def touched_blocks(text: str, groups: Sequence[Collection[str]]) -> TouchedBlocks:
    """Which blocks of the board ``text`` the moves that take the parts ``groups`` carry, tear, or find without copper.

    Raises:
        BoardFileError: the text holds a block group and is not a whole board.
        BoardGeometryError: so, and a number in it is not one.
    """
    carried: list[RoutedBlock] = []
    again: list[RoutedBlock] = []
    unrouted: list[RoutedBlock] = []
    for block in block_groups(text, {}).blocks if may_hold_block_groups(text) else ():
        parts = set(block.footprints)
        left_behind = [parts - set(group) for group in groups if parts & set(group)]
        if left_behind and not block.copper:
            unrouted.append(block)
        elif left_behind:
            (again if any(left_behind) else carried).append(block)
    return TouchedBlocks(tuple(carried), tuple(again), tuple(unrouted))


def move_on_board(text: str, moves: Sequence[PartMove | BlockMove], rules: MoveRules) -> MovedBoard:
    """``moves`` applied in order to the board ``text``, in the order of the module text, and settled.

    Raises:
        PlacementError, BoardFileError, BoardGeometryError: as :func:`parts_moved` raises them.
    """
    moved = parts_moved(text, moves, rules)
    return settled(moved, via_gap=rules.via_gap, clearances=rules.clearances, hole_gaps=rules.hole_gaps)


def settled(moved: MovedBoard, *, via_gap: float, clearances: NetClearances, hole_gaps: HoleGaps) -> MovedBoard:
    """``moved`` where its parts stay: the ground vias in its way gone, and its copper judged beside what stands.

    Args:
        moved: the board after every move.
        via_gap: how far a ground via keeps from a carried block and a moved pad, mm: the project's largest clearance.
        clearances: what the project asks between two nets, for the vias that do not give way.
        hole_gaps: how near to a hole of a moved part a ground via may lie.
    """
    if not moved.moved:
        return moved
    carried = [block for block in routed_blocks(moved.text) if block.block in moved.carried]
    heat = thermal_via_owners(moved.text, _cooling_that_stays(moved.text, moved.moved))
    thermal = [via for via in ungrouped_vias(moved.text) if via.index in heat]
    own = {ident for block in carried for ident in block.copper}
    locked = [via for via in locked_ground_vias(moved.text) if via.index not in heat and via.uuid not in own]
    standing = [StandingVia(via.view, heat.get(via.index, "")) for via in (*thermal, *locked)]
    beside = misfits_beside_vias(moved.text, carried, standing, parts=moved.moved, clearances=clearances)
    under = _Under(moved.text, carried, moved.moved, heat)
    vias = under.vias(via_gap, hole_gaps)
    text = without_vias(moved.text, vias) if vias else moved.text
    if carried:  # the thermal vias are left out: they are judged already, and named as the heat part's
        beside += copper_misfits(without_vias(moved.text, [*vias, *thermal]), carried)
    return replace(moved, text=text, vias=vias, copper_misfits=beside)


def vias_under(text: str, parts: Collection[str], *, via_gap: float, hole_gaps: HoleGaps) -> tuple[LooseVia, ...]:
    """The loose ground vias of the board ``text`` in the way of the pads of ``parts`` that moved, in no routed block.

    :func:`settled` takes the same ones away. Thermal vias of a heat part that stays are none of them.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in it is not one.
    """
    heat = thermal_via_owners(text, _cooling_that_stays(text, parts))
    return _Under(text, (), parts, heat).vias(via_gap, hole_gaps)


@dataclass(frozen=True)
class _Under:
    """What came to lie where it is on the board ``text``, and the thermal vias ``spared`` of what stays, by index.

    The parts of the carried ``blocks`` are among ``parts``.
    """

    text: str
    blocks: Sequence[RoutedBlock]
    parts: Collection[str]
    spared: Collection[int]

    def vias(self, gap: float, hole_gaps: HoleGaps) -> tuple[LooseVia, ...]:
        """The loose ground vias nearer than ``gap`` to foreign copper of it, or nearer to a hole than ``hole_gaps``."""
        near = vias_in_the_way(self.text, self.blocks, gap=gap, parts=self.parts, spared=self.spared)
        holes = holes_of(part for part in read_board(self.text).footprints if part.reference in self.parts)
        found = {via.index for via in near}
        return tuple(
            via
            for via in (loose_ground_vias(self.text) if holes else near)
            if via.index in found
            or (via.index not in self.spared and any(hole.crowds(via.view, hole_gaps) for hole in holes))
        )


def parts_moved(
    text: str, moves: Sequence[PartMove | BlockMove], rules: MoveRules, *, before: Collection[str] = ()
) -> MovedBoard:
    """``moves`` applied in order to the board ``text``, steps 1 to 4 of the module text; not :func:`settled` yet.

    ``before`` are the parts earlier calls moved: their own ground tracks are gone already, and what lies at their pads
    now is at a place they only pass.

    Raises:
        PlacementError: a part is missing, ambiguous or locked, or a move names a block the board lacks; nothing is
            applied then.
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in it is not one.
    """
    taken = [move_group(move, caps=rules.caps, blocks=rules.blocks) for move in moves]
    groups = [(*group.own, *group.caps) for group in taken]
    touched = touched_blocks(text, groups)
    moving = tuple(dict.fromkeys(ref for group in groups for ref in group))
    again = {block.block: block.footprints for block in touched.again}
    cooled = with_cooling_laid(text, cooling_layout(read_board(text), {*rules.heat} & {*moving}))
    bare, left = _without_old_routing(without_laid_cooling(text, cooled), moving, again, rules.grounds, passing=before)
    applied = apply_moves(bare, moves, caps=rules.caps, blocks=rules.blocks, overhang=rules.overhang)
    return MovedBoard(
        text=applied.text,
        moved=applied.moved,
        misfits=applied.misfits,
        copper_misfits=(),
        carried=tuple(block.block for block in touched.carried),
        cooled=tuple(cooling.reference for cooling in cooled),
        unrouted=tuple(block.block for block in touched.unrouted),
        again=again,
        vias=(),
        left=left,
        ungrouped={block.block: block.others for block in touched.again if block.others},
    )


def unmoved_board(text: str, moved: MovedBoard, grounds: Collection[str]) -> MovedBoard:
    """The board ``text`` with every part where it stands, and the same old routing gone that ``moved`` left behind.

    Routed again as ``moved`` is, it shows what the routing alone does to the board: the same parts and the same blocks
    in the same order, on the same nets. No copper is carried anywhere, so none is misplaced and no ground via gives
    way.

    Args:
        text: the board the moves were applied to.
        moved: the board after them; of several calls, all of them joined (:meth:`MovedBoard.followed_by`).
        grounds: the ground nets, as KiCad shows their names.
    """
    cooled = with_cooling_laid(text, cooling_layout(read_board(text), moved.cooled))
    bare, left = _without_old_routing(without_laid_cooling(text, cooled), moved.moved, moved.again, grounds)
    return replace(moved, text=bare, misfits=(), copper_misfits=(), carried=(), vias=(), left=left, unrouted=())


def _without_old_routing(
    cold: BareBoard,
    moving: Sequence[str],
    again: Mapping[str, tuple[str, ...]],
    grounds: Collection[str],
    *,
    passing: Collection[str] = (),
) -> tuple[str, tuple[str, ...]]:
    """Steps 1 to 3 of the module text on a board ``cold`` without the cooling copper of its moved heat parts.

    The ground tracks at a part ``passing`` stay.

    Returns:
        The board, and the nets of which locked copper stays.
    """
    bare = without_attached_tracks(cold.text, [ref for ref in moving if ref not in passing], grounds)
    text, left = bare.text, {*bare.locked, *cold.locked_nets}
    if may_hold_block_groups(text):
        stay = _cooling_that_stays(text, moving)
        text = without_blocks(text, again) if again else text
        concerned = {*moving, *(ref for parts in again.values() for ref in parts)}
        pads = [pad for part in read_board(text).footprints if part.reference in concerned for pad in part.pads]
        nets = {pad.net for pad in pads if pad.net} - set(grounds)
        left |= {unescape_string(item.net) for _, item in copper_outside_blocks(text, nets) if item.locked}
        text = without_loose(text, nets, spared=thermal_via_owners(text, stay))
    return text, tuple(sorted(left))


def _cooling_that_stays(text: str, moving: Collection[str]) -> tuple[Cooling, ...]:
    """The cooling copper on the board ``text`` of every heat part but those ``moving``."""
    board = read_board(text)
    # Laid out by the usual rules: a larger hole distance of the project's gives fewer places, and what counts is
    # which vias stand at one.
    return standing_cooling(text, cooling_layout(board, heat_parts(text, board) - {*moving}))
