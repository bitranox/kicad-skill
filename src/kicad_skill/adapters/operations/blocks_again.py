"""Route the blocks again of which a list of moves took some parts and left others.

:func:`~kicad_skill.domain.pcb.block_moves.move_on_board` took the group and the copper of such a block off the board
before its parts moved. Here each of them, by name, is routed on its cut-out of the board as it stands then and copied
back locked and grouped, as ``board route-blocks`` does it
(:func:`~kicad_skill.adapters.operations.block_route.route_block`). There is no trial route: the caller routes the nets
that leave the blocks next, on the board itself, and judges that.

A block is grown by the project's default margin: the one it was routed with first is not stored on the board. One
that gave no usable copper is not on the board made here, so that board must not be written
(:attr:`RoutedAgain.failed`); one with any other fault is on it (:attr:`RoutedAgain.faulty`), and the caller decides.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.operations.block_route import (
    NO_COPPER,
    BlockData,
    BlockFault,
    BlockPlan,
    FaultKind,
    block_margin,
    check_board,
    route_block,
)
from kicad_skill.adapters.operations.ground_repair import ground_pours
from kicad_skill.domain.pcb.board_groups import shown_name
from kicad_skill.domain.pcb.cooling import cooling_rules, without_cooling
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import cooling_after_moves, standing_cooling
from kicad_skill.domain.routing.order import net_groups

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from kicad_skill.adapters.operations.block_route import BlockTools
    from kicad_skill.domain.pcb.block_moves import MovedBoard
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.routing.order import OrderRequest

__all__ = ["RoutedAgain", "route_blocks_again"]


def _without_copper(block: BlockData) -> bool:
    return any(fault.kind in NO_COPPER for fault in block.faults)


def _told(blocks: Iterable[BlockData], says: str) -> str:
    """What speaks against each of ``blocks``, one after the other; ``""`` for none."""
    return "; ".join(
        f"block {shown_name(block.name)} {says}: {'; '.join(fault.message for fault in block.faults)}"
        for block in blocks
    )


@dataclass(frozen=True)
class RoutedAgain:
    """The board with the torn blocks routed again.

    Attributes:
        text: the board, its zones as they were; a block that gave no usable copper has no group on it.
        blocks: each block's report, by name.
        narrower: the nets drawn narrower in one of them than they stood before the move, since that did not pass.
    """

    text: str
    blocks: tuple[BlockData, ...] = ()
    narrower: frozenset[str] = frozenset()

    @property
    def failed(self) -> str:
        """The blocks that gave no usable copper and why, as one sentence; ``""`` for none."""
        return _told((block for block in self.blocks if _without_copper(block)), "could not be routed again")

    @property
    def faulty(self) -> str:
        """The blocks that are on the board with a fault and what it is, as one sentence; ``""`` for none."""
        faulty = (block for block in self.blocks if block.faults and not _without_copper(block))
        return _told(faulty, "was routed again with a fault")


def _plan(pcb: Path, moved: MovedBoard, roles: Roles, *, order: OrderRequest, tools: BlockTools) -> BlockPlan:
    board = read_board(moved.text)
    nets = net_groups(board, roles)
    rules = cooling_rules(project_text(pcb))
    coolings = cooling_after_moves(moved.text, board, roles.heat_sources, cooled=moved.cooled, rules=rules)
    return BlockPlan(
        pcb=pcb,
        board=board,
        parts=moved.again,
        nets=nets,
        margin=block_margin(pcb, None),
        tools=tools,
        pours=ground_pours(read_board(without_cooling(moved.text, coolings)), nets.ground),
        coolings=coolings,
        order=order,
        standing=standing_cooling(moved.text, [c for c in coolings if c.reference not in moved.moved]),
    )


def _nothing_to_route(data: BlockData) -> BlockData:
    """``data`` with the fault that says why the block, which had copper and a group, has neither now."""
    fault = BlockFault(kind=FaultKind.NOT_GROUPED, message="no net has two pads inside it")
    return data.model_copy(update={"faults": [fault]})


def route_blocks_again(
    pcb: Path, moved: MovedBoard, roles: Roles, *, order: OrderRequest, tools: BlockTools
) -> RoutedAgain:
    """Route each block ``moved.again`` names on the board ``moved`` left, one after the other (module text).

    Args:
        pcb: the board file; its project files are copied beside every staged board. It is not written.
        moved: the board after the moves, without the group and the copper of those blocks.
        roles: the roles of the board before the moves, which name its grounds, supplies and heat parts.
        order: the rules, the supply width and the pours' settings.
        tools: the router and KiCad.

    Raises:
        InputError: two ground nets have no zone.
        KicadCliError, ReportError: KiCad's check could not run or be read.
        OSError: a temporary folder cannot be made or written.
    """
    if not moved.again:
        return RoutedAgain(moved.text)
    plan = _plan(pcb, moved, roles, order=order, tools=tools)
    full = check_board(plan, moved.text)
    blocks: list[BlockData] = []
    narrower: frozenset[str] = frozenset()
    for name in sorted(moved.again):
        result = route_block(plan, name, full)
        full = result.board or full
        narrower |= result.narrower
        blocks.append(result.data if result.board or result.data.faults else _nothing_to_route(result.data))
    return RoutedAgain(full.text, tuple(blocks), narrower)
