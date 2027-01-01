"""Part moves as an LLM or a person proposes them, applied exactly to a board, and the moved parts that no longer fit.

A proposal names parts and what to do with each: turn it about its courtyard centre, shift it, or both (the turn
first). A block move does the same to a group of parts, a block of the board's roles by name or the parts it lists,
as one rigid piece turned about the centre of the box around all their courtyards. A part's decoupling caps move with
it unless the move says otherwise, as one rigid group: the user's rule that caps stay at their pins holds for every
move, not only the turns of the ground repair. The fit (courtyard on the
board unless the part is meant to overhang the edge, clear of every other part on its side) is judged once, after all
moves, because one move may clear the spot another needs. The text says what was moved and what does not fit;
deciding whether to keep it is the caller's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_groups import block_groups, may_hold_block_groups, shown_name
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.lint_support import part_fits, part_names
from kicad_skill.domain.pcb.moved_copper import carried_copper
from kicad_skill.domain.pcb.placer import PlacementSpec, Placer
from kicad_skill.domain.pcb.polygon import Point, polygons_overlap
from kicad_skill.domain.placement import (
    PlacementError,
    RigidMotion,
    joint_centre,
    move_footprint,
    require_finite,
    shift_group,
    turn_block,
    turn_group,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from kicad_skill.domain.pcb.board_groups import RoutedBlock
    from kicad_skill.domain.placement import FootprintMove, MovedFootprint

__all__ = [
    "AppliedMoves",
    "BlockMove",
    "MoveGroup",
    "PartMove",
    "apply_moves",
    "as_part_move",
    "labels_to_place",
    "move_group",
    "nearest_fit",
    "routed_blocks",
]


@dataclass(frozen=True)
class PartMove:
    """One part to move: ``rotate`` degrees about its courtyard centre (counter-clockwise on screen), then ``shift``.

    Raises:
        PlacementError: the move neither turns nor shifts the part, or a number of it is not finite.
    """

    reference: str
    shift: tuple[float, float] = (0.0, 0.0)
    rotate: float = 0.0
    caps_along: bool = True

    def __post_init__(self) -> None:
        require_finite(self.reference, *self.shift, self.rotate)
        if self.rotate % 360 == 0 and self.shift == (0, 0):
            raise PlacementError(f"the move of {self.reference} turns and shifts nothing; nothing to move")


@dataclass(frozen=True)
class BlockMove:
    """A group of parts to move as one rigid piece: ``rotate`` degrees about the centre of the box around all their
    courtyards (counter-clockwise on screen), then ``shift``.

    The group is the block named ``block`` (each part whose block in the board's roles is that name) or the parts
    listed in ``parts``, each part's decoupling caps along unless ``caps_along`` is false.

    Raises:
        PlacementError: the move names a block and lists parts, or neither; or it neither turns nor shifts, or a number
            of it is not finite.
    """

    block: str | None = None
    parts: tuple[str, ...] = ()
    shift: tuple[float, float] = (0.0, 0.0)
    rotate: float = 0.0
    caps_along: bool = True

    def __post_init__(self) -> None:
        if (self.block is None) == (not self.parts):
            raise PlacementError("a block move names a block or lists parts, one of the two")
        require_finite(self.label, *self.shift, self.rotate)
        if self.rotate % 360 == 0 and self.shift == (0, 0):
            raise PlacementError(f"the move of {self.label} turns and shifts nothing; nothing to move")

    @property
    def label(self) -> str:
        """How a message names the group: ``block mcu`` or ``parts U1, R3``."""
        return f"block {shown_name(self.block)}" if self.block is not None else f"parts {', '.join(self.parts)}"


@dataclass(frozen=True)
class AppliedMoves:
    """The board after the moves, every part moved (caps included, first move first), and those that do not fit."""

    text: str
    moved: tuple[str, ...]
    misfits: tuple[str, ...]


def apply_moves(
    text: str,
    moves: Sequence[PartMove | BlockMove],
    *,
    caps: Mapping[str, tuple[str, ...]],
    blocks: Mapping[str, str] | None = None,
    overhang: Collection[str] = (),
) -> AppliedMoves:
    """Apply ``moves`` in order, each part with its decoupling caps from ``caps`` unless the move leaves them.

    A block move by name takes the parts whose block in ``blocks`` (the roles' blocks, by reference) is that name. A
    moved part in ``overhang`` (the roles' parts meant to stick out past the edge) fits past the edge
    (:func:`~kicad_skill.domain.pcb.lint_support.part_fits`).

    Raises:
        PlacementError: a part is missing, ambiguous or locked, a block move names a block ``blocks`` lacks (or no
            ``blocks`` are given), or a move moves nothing; no move is applied then.
    """
    moved: dict[str, None] = {}
    routed = routed_blocks(text)
    for move in moves:
        taken = move_group(move, caps=caps, blocks=blocks)
        group = (*taken.own, *taken.caps)
        riding = _riding(group, routed)
        pivot = (0.0, 0.0)
        if move.rotate % 360:
            text, pivot = _turned(text, move, group)
        if move.shift != (0, 0):
            text = shift_group(text, group, move.shift)
        if riding:
            text = carried_copper(text, riding, RigidMotion(angle=move.rotate, pivot=pivot, shift=move.shift))
        moved.update(dict.fromkeys(group))
    geo = read_board(text)
    misfits = tuple(ref for ref in moved if not part_fits(geo, ref, overhang=overhang))
    return AppliedMoves(text=text, moved=tuple(moved), misfits=misfits)


@dataclass(frozen=True)
class MoveGroup:
    """The parts one move takes: its ``own``, which it names, and the ``caps`` that go along with them; each once."""

    own: tuple[str, ...]
    caps: tuple[str, ...]


def move_group(
    move: PartMove | BlockMove, *, caps: Mapping[str, tuple[str, ...]], blocks: Mapping[str, str] | None = None
) -> MoveGroup:
    """The parts ``move`` takes, their caps from ``caps`` unless the move leaves them; a named block's from ``blocks``.

    Raises:
        PlacementError: it names a block ``blocks`` lacks, or no ``blocks`` are given.
    """
    if isinstance(move, PartMove):
        members: tuple[str, ...] = (move.reference,)
    else:
        members = move.parts or _block_members(move.block or "", blocks)
    along = [cap for member in members for cap in caps.get(member, ())] if move.caps_along else []
    own = tuple(dict.fromkeys(members))
    return MoveGroup(own, tuple(cap for cap in dict.fromkeys(along) if cap not in own))


def _block_members(name: str, blocks: Mapping[str, str] | None) -> tuple[str, ...]:
    """The parts of block ``name``, in board order.

    Raises:
        PlacementError: no blocks are given, or none is ``name``; the message names the blocks there are.
    """
    known = sorted({block for block in (blocks or {}).values() if block})
    if not known:
        raise PlacementError(
            f"the board names no blocks, so no block {name!r} can move; pass the board's netlist or name the blocks "
            "under [blocks] in a roles file, or list the parts"
        )
    if name not in known:
        raise PlacementError(f"the board has no block {name!r}; its blocks are {', '.join(map(shown_name, known))}")
    return tuple(ref for ref, block in (blocks or {}).items() if block == name)


def _turned(text: str, move: PartMove | BlockMove, group: tuple[str, ...]) -> tuple[str, tuple[float, float]]:
    """``group`` turned by ``move``, a part about its own centre with its caps, a block about its joint centre; and
    the point it was turned about."""
    if isinstance(move, PartMove):
        turned = turn_group(text, move.reference, move.rotate, along=group[1:])
        return turned.text, turned.pivot
    pivot = joint_centre(text, group)
    return turn_block(text, group, move.rotate), pivot


def routed_blocks(text: str) -> tuple[RoutedBlock, ...]:
    """The block groups of the board ``text`` that hold a part and copper; a text without a block group is not parsed.

    Raises:
        BoardFileError: the text holds a block group and is not a whole board.
        BoardGeometryError: so, and a number in it is not one.
    """
    if not may_hold_block_groups(text):
        return ()
    return tuple(block for block in block_groups(text, {}).blocks if block.footprints and block.copper)


def _riding(group: Sequence[str], routed: Sequence[RoutedBlock]) -> tuple[str, ...]:
    """The copper that goes along with the parts ``group``: that of each routed block all of whose parts they hold.

    Raises:
        PlacementError: they hold some parts of a routed block and not the others, whose tracks would tear.
    """
    taken = set(group)
    touched = [block for block in routed if taken.intersection(block.footprints)]
    if torn := [block.block for block in touched if not taken.issuperset(block.footprints)]:
        raise PlacementError(
            f"a move takes some parts of the routed block {', '.join(map(shown_name, torn))} and not the others"
        )
    return tuple(ident for block in touched for ident in block.copper)


def nearest_fit(text: str, reference: str, target: tuple[float, float]) -> PartMove | None:
    """The move that puts ``reference``'s courtyard centre on the free spot nearest ``target``; ``None`` if none.

    A spot is free by the rule :func:`apply_moves` judges by: the courtyard on the board and clear of every other
    courtyard. The placer's packing gap and the room it keeps for reference labels are not asked for here: they would
    hide spots a repair can use, and the labels a move buries are placed again when it is written
    (:func:`labels_to_place`).

    The part alone is fitted: its caps go along when the move is applied, and :func:`apply_moves` judges the whole
    group again, so a spot that leaves a cap on another part comes back as a misfit, never as a silent overlap.

    Raises:
        PlacementError: ``reference`` is not on the board, or the board has no outline.
    """
    placer = Placer(text, spec=PlacementSpec(label_room=False))
    pose = placer.nearest_free(reference, Point(*target), gap=0.0)
    if pose is None:
        return None
    here, angle = placer.centre(reference), placer.rotation(reference)
    centre, rotation = pose
    turn = (rotation - angle) % 360
    return PartMove(reference, shift=(round(centre.x - here.x, 4), round(centre.y - here.y, 4)), rotate=turn)


def as_part_move(text: str, move: FootprintMove) -> tuple[PartMove, MovedFootprint]:
    """The entry of a move list that puts one part of the board ``text``, without its caps, where ``move`` puts it;
    and that move done, which says where.

    A list turns a part about its courtyard centre and then shifts it. The shift is what is left between there and the
    place asked for, so a turn about the origin and a place given in board coordinates end where they should, to 1 nm.

    Raises:
        PlacementError: the part is missing, ambiguous or locked, holds an item the edit cannot place, or stands where
            it is asked to go already.

    Example:
        >>> from kicad_skill.domain.placement import FootprintMove
        >>> board = '(kicad_pcb (footprint "R" (at 1 2) (property "Reference" "R1") (pad "1" smd (at 0 0))))'
        >>> as_part_move(board, FootprintMove("R1", to=(5, 1.5)))[0]
        PartMove(reference='R1', shift=(4.0, -0.5), rotate=0.0, caps_along=False)
    """
    asked = move_footprint(text, move.reference, to=move.to, rotate=move.rotate, about=move.about)
    turned = move_footprint(text, move.reference, rotate=move.rotate).after if move.rotate % 360 else asked.before
    shift = (round(asked.after.x - turned.x, 6), round(asked.after.y - turned.y, 6))
    return PartMove(move.reference, shift=shift, rotate=move.rotate, caps_along=False), asked


def labels_to_place(text: str, moved: Sequence[str]) -> tuple[str, ...]:
    """The parts whose reference labels are placed again after ``moved`` were moved on the board ``text``.

    Every moved part, in the order given, then each other part whose silkscreen label a moved courtyard now covers,
    on the same side, by reference. A label moves with its own part, so it is the labels of the parts left standing
    that a move buries; a fab-layer label is never printed and is left alone. Where several parts share a reference,
    the one whose label is covered goes by its own name (:func:`~kicad_skill.domain.pcb.lint_support.part_names`).
    """
    board = read_board(text)
    movers = [fp for fp in board.footprints if fp.reference in moved]
    covered = sorted(
        name
        for name, fp in zip(part_names(board), board.footprints, strict=True)
        if fp.reference not in moved
        and (label := fp.reference_text) is not None
        and not label.hidden
        and label.layer.endswith(".SilkS")
        and any(
            (mover.side is Side.BACK) == label.on_back and polygons_overlap(label.outline, courtyard)
            for mover in movers
            for courtyard in mover.courtyards
        )
    )
    return (*dict.fromkeys(moved), *covered)
