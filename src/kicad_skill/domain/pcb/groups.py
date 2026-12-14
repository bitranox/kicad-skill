"""Placement groups for KiCadRoutingTools' placer, from the schematic blocks and the board's ground nets.

KiCadRoutingTools' ``place_simple`` reads a groups file: each group a set of parts placed as one cluster, with
soft hints for the groups it should sit ``near`` and the ones it should stay ``apart`` from. This module
derives those groups from what the board and its roles already say, so no caller writes them by hand:

1. **One group per schematic block** (rule 2, the same blocks the schematic draws), its parts in natural
   order. Parts in no block (mounting holes, fiducials) belong to no group.
2. **near**: the block's neighbours in the block order (the signal path, as :func:`plan_blocks` derives it),
   so the clusters line up along the path the signal takes, except a neighbour the block is kept ``apart``
   from (4): KRT prices ``near`` per mm of gap and ``apart`` only within 3 mm, so a pair named in both is pulled
   together as hard as it is pushed apart. Measured on pwm-pump-controller's SMD board at 71.5 x 29 mm
   (2026-12-14, 12 seeds each, place-only): dropping the contradiction changed nothing measurable there (the analog
   front end touched the MCU on 9 of 12 seeds before and 8 after), since on a board that dense every block
   touches its neighbours; it is kept so the hints never contradict each other.
3. **anchor**: the block's IC with the most pads, else its edge connector with the most pads, else its part
   with the most pads. KRT forms a cluster around its anchor only in its opt-in anchored seeds (``--anchored``),
   which ``board place-auto`` does not ask for; its default seeds start scattered or clustered round a random
   point, so there the anchor decides nothing (measured on pwm-pump-controller's SMD board at 71.5 x 31 mm,
   2026-12-14: naming the input connector the power block's anchor left all 12 seeds as they were).
4. **apart** (rule 6, analog and digital kept apart): on a board with two or more ground nets each block
   takes the side of the ground most of its ground pads use, and blocks on different sides are kept apart.
   Two blocks take no side: the one holding the power entry chain, since it feeds both sides and has to
   reach both; and a block whose ground pads split evenly, since no side is the right one for it.

Measured on pwm-pump-controller's SMD and THT boards (2026-12-05): these groups, with ``apart`` between the
analog and the digital blocks, routed with 2 and 1 open connections where the same placer without ``apart``
left 7 and more, because one analog part among the digital ones leaves no outline that keeps the two ground
pours whole.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.lint_support import natural
from kicad_skill.domain.pcb.roles import is_ic

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["PlacementGroup", "placement_groups"]

#: The two most-used grounds a block's tie is judged between: equal counts there leave it on no side.
_PAIR = 2


@dataclass(frozen=True)
class PlacementGroup:
    """One cluster for KiCadRoutingTools' placer.

    Attributes:
        name: the schematic block's name.
        refs: the block's parts, in natural order.
        anchor: the part KRT forms the cluster around in its anchored seeds (module text, point 3).
        near: the blocks it should sit next to, in block order.
        apart: the blocks on the other ground it should stay away from, in natural order.
    """

    name: str
    refs: tuple[str, ...]
    anchor: str
    near: tuple[str, ...]
    apart: tuple[str, ...]


def _anchor(parts: Sequence[FootprintView], roles: Roles) -> str:
    def rank(fp: FootprintView) -> tuple[int, int, tuple[object, ...]]:
        kind = 0 if is_ic(fp.reference) else 1 if fp.reference in roles.edge_connectors else 2
        return (kind, -len(fp.pads), tuple(natural(fp.reference)))

    return min(parts, key=rank).reference


def _sides(board: BoardGeometry, roles: Roles, blocks: Sequence[str]) -> dict[str, str]:
    """Each block's ground side; a block with no single majority ground, or the power entry block, has none.

    A board with one ground puts every block on that one side, so nothing is kept apart without a check of its own.
    """
    counts: dict[str, Counter[str]] = {block: Counter() for block in blocks}
    for fp in board.footprints:
        block = roles.blocks.get(fp.reference, "")
        if block in counts:
            counts[block].update(pad.net for pad in fp.pads if pad.net in roles.grounds)
    entry = roles.blocks.get(roles.power_entry[0], "") if roles.power_entry else ""
    sides: dict[str, str] = {}
    for block, count in counts.items():
        ranked = count.most_common(2)
        if block == entry or not ranked or (len(ranked) == _PAIR and ranked[0][1] == ranked[1][1]):
            continue
        sides[block] = ranked[0][0]
    return sides


def placement_groups(board: BoardGeometry, roles: Roles, *, order: Sequence[str]) -> tuple[PlacementGroup, ...]:
    """The placement groups of ``board``, one per block in ``order`` (see the module text).

    Args:
        board: the board's geometry.
        roles: its roles; ``blocks``, ``grounds``, ``edge_connectors`` and ``power_entry`` are read.
        order: the blocks in signal order, such as :attr:`BlockPlan.order`.

    Returns:
        One group per block in ``order`` that has parts on the board.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
        >>> text = (
        ...     '(kicad_pcb (footprint "L:X" (at 10 10) (property "Reference" "R1")'
        ...     ' (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "A"))))'
        ... )
        >>> board = read_board(text)
        >>> roles = derive_roles(board, given=GivenRoles(blocks={"R1": "in"}))
        >>> placement_groups(board, roles, order=("in",))[0].refs
        ('R1',)
    """
    parts: dict[str, list[FootprintView]] = {block: [] for block in order}
    for fp in board.footprints:
        block = roles.blocks.get(fp.reference, "")
        if block in parts:
            parts[block].append(fp)
    present = [block for block in order if parts[block]]
    sides = _sides(board, roles, present)
    groups: list[PlacementGroup] = []
    for i, block in enumerate(present):
        side = sides.get(block)
        apart = tuple(
            sorted(
                (other for other, s in sides.items() if side is not None and s != side),
                key=natural,
            )
        )
        near = tuple(present[j] for j in (i - 1, i + 1) if 0 <= j < len(present) and present[j] not in apart)
        refs = tuple(sorted((fp.reference for fp in parts[block]), key=natural))
        groups.append(PlacementGroup(block, refs, _anchor(parts[block], roles), near, apart))
    return tuple(groups)
