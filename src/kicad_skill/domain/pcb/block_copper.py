"""A routed block's copper on the full board: copied back from its cut-out, locked, grouped; and taken away again.

``route-blocks`` routes a block on its cut-out (:mod:`~kicad_skill.domain.pcb.cut_out`) and copies what the router
added back to the full board (:func:`new_copper`, :func:`with_routed_block`): the tracks, arcs and vias as the router
wrote them, then locked (``(locked yes)``, so no later router pass moves or removes them), and one KiCad group
``block:<name>`` holding the block's footprints and that copper. ``route-blocks --remove`` takes a block's group and
its copper away in the same text (:func:`without_blocks`): a group left listing deleted copper names nothing, which
:func:`~kicad_skill.domain.pcb.board_groups.block_groups` reports as broken.

Before it routes, ``route-blocks`` refuses a board with routed copper outside the block groups
(:func:`stray_copper`): a block's copper must not cross tracks it never saw. Ground copper is allowed: grounds are
poured, never part of a block's copper. ``route-blocks --clear-loose`` deletes exactly that copper
(:func:`without_stray`).

Old ground vias give way to a block. Those that are unlocked and in no block group (:func:`loose_ground_vias`) are no
obstacle while it is routed; afterwards the ones in the way of its copper go (:func:`touching_vias`, and those
:func:`~kicad_skill.domain.pcb.block_judge.named_vias` reads from KiCad's DRC) and every other one stays
(:func:`without_vias`).

A block's group lists its footprints by UUID. KiCad keeps an item two groups list only in the group written later,
without a message (measured on KiCad 10.0.8), so a footprint the user already grouped is refused here rather than
silently taken out of the user's group. The group's UUID is derived from its name and members, so the same block and
copper write the same text.

Example:
    >>> board = '''(kicad_pcb
    ... \t(footprint "X" (layer "F.Cu") (uuid "f1") (at 0 0) (property "Reference" "R1" (at 0 0) (layer "F.Fab")))
    ... )
    ... '''
    >>> track = '(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "A") (uuid "s1"))'
    >>> routed = with_routed_block(board, block="mcu", references=["R1"], copper=[track])
    >>> from kicad_skill.domain.pcb.board_groups import board_groups
    >>> [(g.name, g.members) for g in board_groups(routed)], "(locked yes)" in routed
    ([('block:mcu', ('f1', 's1'))], True)
    >>> without_blocks(routed, ["mcu"]) == board
    True
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.board import copper_order
from kicad_skill.domain.pcb.board_groups import (
    BLOCK_PREFIX,
    BoardGroup,
    board_groups,
    cut_members,
    may_hold_block_groups,
    remove_options,
    render_group,
    shown_name,
)
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items, delete_copper, item_id, lock_copper
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import point_segment_distance
from kicad_skill.domain.pcb.roles import is_ground_net
from kicad_skill.domain.pcb.zones import insert_items, item_cut
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import SexprError, spans, unescape_string
from kicad_skill.domain.text_splice import splice

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from kicad_skill.domain.pcb.copper_lock import CopperItem
    from kicad_skill.domain.pcb.geometry import TrackView, ViaView

__all__ = [
    "BlockCopperError",
    "HeldNet",
    "LooseVia",
    "block_group_members",
    "copper_grounds",
    "copper_of_others",
    "copper_outside_blocks",
    "held_nets",
    "holding_groups",
    "locked_ground_vias",
    "loose_ground_vias",
    "new_copper",
    "stray_copper",
    "touches_track",
    "touching_vias",
    "ungrouped_vias",
    "with_locked_blocks",
    "with_routed_block",
    "without_blocks",
    "without_items",
    "without_loose",
    "without_stray",
    "without_vias",
]

_COPPER = frozenset({"segment", "arc", "via"})
_TOUCH = 1e-6  # mm, KiCad's own grid: copper this close touches
_GROUPS = uuid.UUID("9c4d7e21-3b6a-4f08-8e5d-1a2b3c4d5e6f")


class BlockCopperError(ValueError):
    """A block's copper cannot be written or taken away as asked; the message says why."""


def copper_grounds(text: str) -> frozenset[str]:
    """The ground nets the tracks, arcs and vias of the board ``text`` are on, as KiCad shows their names.

    Read from the copper itself, so a ground no pad is on counts too and no other file is needed to know it.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    nets = {unescape_string(item.net) for item in copper_items(text)}
    return frozenset(net for net in nets if is_ground_net(net))


def block_group_members(text: str) -> set[str]:
    """What the block groups of the board ``text`` hold, by UUID."""
    return {member for group in board_groups(text) if group.name.startswith(BLOCK_PREFIX) for member in group.members}


@dataclass(frozen=True)
class HeldNet:
    """A net some block group holds copper of.

    Attributes:
        shown: its name as KiCad shows it (``/a/b``, which the file may write ``/a{slash}b``).
        blocks: the blocks that hold copper of it, in the board's group order.
    """

    shown: str
    blocks: tuple[str, ...]


def held_nets(text: str) -> Mapping[str, HeldNet]:
    """Each net the block groups of the board ``text`` hold copper of, by its name as the file writes it.

    Grounds are among them; copper on no net is not. A text without a block group is not parsed.

    Raises:
        BoardFileError: the text holds a block group and is not a whole board.
    """
    if not may_hold_block_groups(text):
        return {}
    nets = {item.uuid: item.net for item in copper_items(text) if item.uuid and item.net}
    holders: dict[str, dict[str, None]] = {}
    for group in board_groups(text):
        if group.name.startswith(BLOCK_PREFIX):
            for net in (nets[member] for member in group.members if member in nets):
                holders.setdefault(net, {})[group.name[len(BLOCK_PREFIX) :]] = None
    return {net: HeldNet(unescape_string(net), tuple(blocks)) for net, blocks in holders.items()}


def with_locked_blocks(text: str) -> str:
    """The board ``text`` with every track, arc and via its block groups hold locked.

    The router moves and deletes what is not locked, a block's copper too. A text with nothing to lock comes back as
    it is, and one without a block group is not parsed.

    Raises:
        BoardFileError: the text holds a block group and is not a whole board.
    """
    if not may_hold_block_groups(text):
        return text
    held = block_group_members(text)
    unlocked = [item.uuid for item in copper_items(text) if item.uuid in held and item.uuid and not item.locked]
    return lock_copper(text, unlocked) if unlocked else text


def stray_copper(text: str, grounds: Collection[str]) -> tuple[CopperItem, ...]:
    """The tracks, arcs and vias of the board ``text`` that no block group holds, ground copper left out.

    ``grounds`` are net names as KiCad shows them (``/a/GND``, which the file may write ``/a{slash}GND``).

    Raises:
        BoardFileError: the text is not a whole board.
    """
    grouped = block_group_members(text)
    return tuple(
        item for item in copper_items(text) if unescape_string(item.net) not in grounds and item.uuid not in grouped
    )


@dataclass(frozen=True)
class LooseVia:
    """A via; an unlocked one on a ground gives way to a block when no block group holds it.

    Attributes:
        index: its place among the tracks, arcs and vias of its board; the one name a via without a UUID has.
        uuid: its UUID; ``""`` when it has none.
        view: where it is, its size, its layers and its net.
        locked: whether the user locked it.
    """

    index: int
    uuid: str
    view: ViaView
    locked: bool = False


def _vias(text: str) -> tuple[LooseVia, ...]:
    views = iter(read_board(text).vias)
    return tuple(
        LooseVia(index, item.uuid, next(views), item.locked)
        for index, item in enumerate(copper_items(text))
        if item.kind is CopperKind.VIA
    )


def ungrouped_vias(text: str) -> tuple[LooseVia, ...]:
    """The vias of the board ``text`` that no block group holds, on any net, locked ones too, in file order.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    grouped = block_group_members(text)
    return tuple(via for via in _vias(text) if via.uuid not in grouped)


def locked_ground_vias(text: str) -> tuple[LooseVia, ...]:
    """The locked ground vias of the board ``text``, those a block group holds too, in file order.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return tuple(via for via in _vias(text) if via.locked and is_ground_net(via.view.net))


def loose_ground_vias(text: str) -> tuple[LooseVia, ...]:
    """The unlocked ground vias of the board ``text`` that no block group holds, in file order.

    A via in a group of the user's is one of them: only a lock says that it has to stay.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return tuple(via for via in ungrouped_vias(text) if not via.locked and is_ground_net(via.view.net))


def _span(via: ViaView) -> tuple[int, int]:
    """The outermost layers of a via, as places in the stack; one that names none goes through the board."""
    places = [copper_order(layer) for layer in via.layers or ("F.Cu", "B.Cu")]
    return min(places), max(places)


def touches_track(via: ViaView, track: TrackView) -> bool:
    """The copper of ``via`` touches that of ``track`` on a layer both are on."""
    first, last = _span(via)
    reach = (via.size + track.width) / 2 + _TOUCH
    return first <= copper_order(track.layer) <= last and any(
        point_segment_distance(via.position, a, b) <= reach for a, b in pairwise(track.points)
    )


def _touches_via(via: ViaView, other: ViaView) -> bool:
    (first, last), (start, end) = _span(via), _span(other)
    apart = point_segment_distance(via.position, other.position, other.position)
    return first <= end and start <= last and apart <= (via.size + other.size) / 2 + _TOUCH


def touching_vias(text: str, copper: Sequence[str]) -> tuple[LooseVia, ...]:
    """The loose ground vias of the board ``text`` that touch ``copper``, tracks, arcs and vias as a board writes them.

    KiCad's DRC cannot name these: when it loads the board it gives such a via the net of the track it touches, and
    then finds nothing wrong. Vias that only lie too close are KiCad's to name, since the board's rules say how close.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    new = read_board("\n".join(("(kicad_pcb", *copper, ")")))
    return tuple(
        via
        for via in loose_ground_vias(text)
        if any(touches_track(via.view, track) for track in new.tracks)
        or any(_touches_via(via.view, other) for other in new.vias)
    )


def new_copper(before: str, after: str) -> tuple[str, ...]:
    """The tracks, arcs and vias of the board ``after`` whose id the board ``before`` lacks, as ``after`` writes them.

    What a router run added to a cut-out: ``before`` is the cut-out it was given, ``after`` the one it wrote. Items of
    ``before`` may have no id (the thermal vias of a cooling area have none), so those are counted: one more of them
    in ``after`` is the router's.

    Raises:
        BoardFileError: either text is not a whole board.
        BlockCopperError: an item ``after`` adds has no id.
    """
    known = Counter(item.uuid for item in copper_items(before))
    added: list[str] = []
    nameless = 0
    for item in board_span(after).items:
        if not item.is_list or item.head not in _COPPER:
            continue
        if not (ident := item_id(item)):
            nameless += 1
            if nameless > known[""]:
                raise BlockCopperError("the router wrote a track or via with no UUID; it cannot be grouped")
        elif ident not in known:
            added.append(after[item.start : item.end])
    return tuple(added)


def _copper_id(written: str) -> str:
    """The id of one track, arc or via written as ``written``."""
    try:
        item = spans(written)
    except SexprError:
        item = None
    if item is None or item.head not in _COPPER or not item_id(item):
        raise BlockCopperError(f"not one track, arc or via with a UUID: {written[:60]!r}")
    return item_id(item)


def holding_groups(text: str, references: Collection[str]) -> tuple[tuple[str, BoardGroup], ...]:
    """The parts among ``references`` some group of the board ``text`` holds, each with that group; in board order.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    groups = board_groups(text)
    parts = ((fp.reference, fp.uuid) for fp in read_board(text).footprints if fp.reference in references and fp.uuid)
    held = ((ref, next((group for group in groups if ident in group.members), None)) for ref, ident in parts)
    return tuple((ref, group) for ref, group in held if group is not None)


def _footprint_ids(text: str, references: Sequence[str], groups: Sequence[BoardGroup]) -> list[str]:
    ids = {fp.reference: fp.uuid for fp in read_board(text).footprints}
    missing = [reference for reference in references if reference not in ids]
    if missing:
        raise BlockCopperError(f"the board has no part {', '.join(missing)}")
    nameless = [reference for reference in references if not ids[reference]]
    if nameless:
        raise BlockCopperError(f"a part of the block has no UUID to be grouped by: {', '.join(nameless)}")
    for reference in references:
        holder = next((group for group in groups if ids[reference] in group.members), None)
        if holder is not None:
            raise BlockCopperError(
                f"{reference} is in group {shown_name(holder.name)} ({holder.uuid}); a second group would take it "
                "out of that one"
            )
    return [ids[reference] for reference in references]


def _refuse_twice(kind: str, names: Iterable[str]) -> None:
    twice = [name for name, count in Counter(names).items() if count > 1]
    if twice:
        raise BlockCopperError(f"a {kind} of the block is given twice: {', '.join(twice)}")


def with_routed_block(text: str, *, block: str, references: Sequence[str], copper: Sequence[str]) -> str:
    """The board ``text`` with ``copper`` added and locked, and the group ``block:<block>`` holding it and the parts.

    Args:
        text: the full board.
        block: the block's name.
        references: the block's parts, in the order the group lists them.
        copper: the block's tracks, arcs and vias, each written as one board item (:func:`new_copper`).

    Raises:
        BoardFileError: the text is not a whole board.
        BlockCopperError: the block has no name, no parts or already a group; a part is given twice, is not on the
            board, has no UUID or is in another group; an item of ``copper`` is given twice, is not one track, arc
            or via with a UUID, or its UUID is already on the board.
    """
    if not block:
        raise BlockCopperError("a block needs a name")
    if not references:
        raise BlockCopperError(f"the block {shown_name(block)} has no parts")
    _refuse_twice("part", references)
    groups = board_groups(text)
    name = BLOCK_PREFIX + block
    if any(group.name == name for group in groups):
        raise BlockCopperError(
            f"the block {shown_name(block)} already has a group; route-blocks {remove_options([block])} takes it away"
        )
    footprints = _footprint_ids(text, references, groups)
    copper_ids = [_copper_id(written) for written in copper]
    _refuse_twice("track, arc or via", copper_ids)
    taken = {item_id(item) for item in board_span(text).items if item.is_list} & set(copper_ids)
    if taken:
        raise BlockCopperError(f"the board already has an item with the UUID {', '.join(sorted(taken))}")
    members = (*footprints, *copper_ids)
    group = BoardGroup(name=name, uuid=str(uuid.uuid5(_GROUPS, "\n".join((name, *members)))), members=members)
    added = insert_items(text, [f"\t{written}\n" for written in copper])
    return insert_items(lock_copper(added, copper_ids), [render_group(group)])


def copper_of_others(text: str, blocks: Collection[str]) -> Mapping[str, tuple[str, ...]]:
    """The tracks, arcs and vias that a block in ``blocks`` and a block not among them both hold: those others, by UUID.

    KiCad writes no such board; an edit of the file outside it does.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    names = {BLOCK_PREFIX + block for block in blocks}
    groups = [group for group in board_groups(text) if group.name.startswith(BLOCK_PREFIX)]
    held = {member for group in groups if group.name in names for member in group.members}
    copper = held & {item.uuid for item in copper_items(text) if item.uuid}
    others: dict[str, tuple[str, ...]] = {}
    for group in groups:
        if group.name not in names:
            for member in copper.intersection(group.members):
                others[member] = (*others.get(member, ()), group.name.removeprefix(BLOCK_PREFIX))
    return others


def without_blocks(text: str, blocks: Collection[str]) -> str:
    """The board ``text`` without the group of each block in ``blocks`` and the tracks, arcs and vias it holds.

    Every group named ``block:<name>`` of a named block goes (two of them, when the board has two); its footprints
    stay where they are, and a member that names no track, arc or via is left alone. Copper that the group of a block
    not named lists too stays, as that block's (:func:`copper_of_others`).

    Raises:
        BoardFileError: the text is not a whole board.
        BlockCopperError: a named block has no group.
    """
    names = {BLOCK_PREFIX + block for block in blocks}
    groups = [group for group in board_groups(text) if group.name in names]
    missing = sorted(names - {group.name for group in groups})
    if missing:
        raise BlockCopperError(f"the board has no group {', '.join(map(shown_name, missing))}")
    held = {member for group in groups for member in group.members} - copper_of_others(text, blocks).keys()
    gone = delete_copper(text, [item.uuid for item in copper_items(text) if item.uuid and item.uuid in held])
    # by name, not by id: a group may have none, and an old one is named by (id ...), which item_id does not read
    written = [item for item in board_span(gone).items if item.is_list and item.head == "group"]
    named = zip(written, board_groups(gone), strict=True)
    return splice(gone, [item_cut(gone, item) for item, group in named if group.name in names])


def without_stray(text: str, grounds: Collection[str]) -> str:
    """The board ``text`` without the tracks, arcs and vias :func:`stray_copper` lists, locked ones included.

    An item that has no UUID goes too, and each goes out of the groups that listed it.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    stray = set(stray_copper(text, grounds))
    return without_items(text, {index for index, item in enumerate(copper_items(text)) if item in stray})


def copper_outside_blocks(text: str, nets: Collection[str]) -> tuple[tuple[int, CopperItem], ...]:
    """The tracks, arcs and vias of ``nets`` that no block group of the board ``text`` holds, each with its index among
    all of them.

    ``nets`` are named as KiCad shows them; a locked item is among them.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    grouped = block_group_members(text)
    return tuple(
        (index, item)
        for index, item in enumerate(copper_items(text))
        if unescape_string(item.net) in nets and item.uuid not in grouped
    )


def without_loose(text: str, nets: Collection[str], *, spared: Collection[int] = ()) -> str:
    """The board ``text`` without the unlocked copper of ``nets`` outside every block, and out of the groups listing it.

    What stands at the indexes ``spared`` among all tracks, arcs and vias stays.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return without_items(
        text, {index for index, item in copper_outside_blocks(text, nets) if not item.locked} - {*spared}
    )


def without_vias(text: str, vias: Collection[LooseVia]) -> str:
    """The board ``text`` without ``vias``, which were found on this very text, and out of the groups that listed them.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return without_items(text, {via.index for via in vias})


def without_items(text: str, indexes: Collection[int]) -> str:
    """The board ``text`` without the tracks, arcs and vias at ``indexes`` among all of them.

    A group that listed one of them keeps its name, its UUID and every other member, also when none is left (KiCad
    drops an empty group when it next saves the board).
    """
    items = [item for item in board_span(text).items if item.is_list]
    copper = [item for item in items if item.head in _COPPER]
    kept = {item_id(item) for index, item in enumerate(copper) if index not in indexes}
    gone = {item_id(copper[index]) for index in indexes} - kept - {""}
    edits = [item_cut(text, copper[index]) for index in sorted(indexes)]
    for group in (item for item in items if item.head == "group"):
        edits.extend(cut_members(text, group, gone))
    return splice(text, edits)
