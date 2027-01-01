"""KiCad groups on a board, and the routed blocks among them: one group ``block:<name>`` per routed block.

A routed block is kept as a KiCad group named ``block:`` plus its roles block (the schematic block its parts belong
to), holding the block's footprints and the tracks, arcs and vias routed for it. A group with any other name
belongs to the user and is read but never judged here.

:func:`block_groups` reads every block group and reports, as typed :class:`GroupFinding` records, each way one is
broken (:class:`GroupFindingKind`): a member UUID that names nothing on the board, a footprint whose roles block is
another, a footprint of the block missing from the group, two groups for one block, a member another group lists
too, a group whose name is no block of the roles reading (once for the group; of the footprints it holds, only those of
a known block are named), a group inside the block group, a group named only ``block:``.
KiCad itself drops a member UUID that names nothing when it loads the board, and keeps a member two groups list only
in the group written later, both without a message (measured on KiCad 10.0.8), so a broken group must be caught
here, before a command writes copper on the strength of it. An item is named by its UUID, or by the ``tstamp`` of
boards older than KiCad 8 (:func:`~kicad_skill.domain.pcb.copper_lock.item_id`).

Three of the findings are about membership (:data:`MEMBERSHIP`): they compare a group with the parts of its block, so
they need to know each part's block. The board text alone shows the others. :func:`judged_groups` leaves the membership
findings out where the reading at hand may not know every part's block: a roles file that corrects one part would
otherwise make every whole block look broken. :func:`may_hold_block_groups` tells a board without a block group from
its text, without parsing it.

Example:
    >>> group = BoardGroup(name="block:mcu", uuid="g1", members=("f1", "s1"))
    >>> print(render_group(group), end="")
    \t(group "block:mcu"
    \t\t(uuid "g1")
    \t\t(members "f1" "s1")
    \t)
    >>> board_groups("(kicad_pcb\\n" + render_group(group) + ")\\n") == (group,)
    True

    Each kind of finding has one sentence, and the table of them cannot be changed:

    >>> set(_SAYS) == set(GroupFindingKind)
    True
    >>> _SAYS[GroupFindingKind.MEMBER_NAMES_NOTHING] = "changed"
    Traceback (most recent call last):
    TypeError: 'mappingproxy' object does not support item assignment
"""

from __future__ import annotations

import re
import shlex
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import quoted
from kicad_skill.domain.text_splice import TextEdit

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.sexpr import Span

__all__ = [
    "BLOCK_PREFIX",
    "MEMBERSHIP",
    "BlockGroups",
    "BlockReading",
    "BoardGroup",
    "GroupFinding",
    "GroupFindingKind",
    "GroupedItems",
    "JudgedGroups",
    "RoutedBlock",
    "block_groups",
    "board_groups",
    "cut_members",
    "groups_of",
    "judged_groups",
    "may_hold_block_groups",
    "remove_options",
    "render_group",
    "shell_word",
    "shown_name",
]

#: The name prefix of a routed block's group; the block's name follows it.
BLOCK_PREFIX = "block:"
_COPPER = frozenset({"segment", "arc", "via"})
#: A group whose name has a coded C escape where the prefix would be: KiCad reads "\\x62lock:a" as block:a.
_ESCAPED_NAME = re.compile(r'\(\s*group\s*"[^"\\]{0,5}\\[x0-7]')


@dataclass(frozen=True)
class BoardGroup:
    """One ``(group ...)`` of a board.

    Attributes:
        name: its name as KiCad shows it (``""`` for an unnamed group).
        uuid: its UUID.
        members: the UUIDs of the items it holds, as written.
    """

    name: str
    uuid: str
    members: tuple[str, ...]


@dataclass(frozen=True)
class GroupedItems:
    """The UUIDs of a board's grouped items.

    Attributes:
        blocks: those in the groups of routed blocks.
        others: those in every other group, a block's item too when both hold it.
    """

    blocks: frozenset[str]
    others: frozenset[str]

    @classmethod
    def of(cls, text: str) -> GroupedItems:
        """The items the groups of the board ``text`` hold.

        Raises:
            BoardFileError: the text is not a whole board.
        """
        held: dict[bool, set[str]] = {True: set(), False: set()}
        for group in board_groups(text):
            held[group.name.startswith(BLOCK_PREFIX)].update(member for member in group.members if member)
        return cls(frozenset(held[True]), frozenset(held[False]))


class GroupFindingKind(str, Enum):
    """How a block group is broken."""

    MEMBER_NAMES_NOTHING = "member_names_nothing"
    FOOTPRINT_OUTSIDE_BLOCK = "footprint_outside_block"
    BLOCK_FOOTPRINT_MISSING = "block_footprint_missing"
    TWO_GROUPS_FOR_BLOCK = "two_groups_for_block"
    MEMBER_IN_ANOTHER_GROUP = "member_in_another_group"
    GROUP_NAMES_NO_BLOCK = "group_names_no_block"
    GROUP_IN_GROUP = "group_in_group"
    GROUP_WITHOUT_NAME = "group_without_name"


#: The findings that compare a group with the parts of its block; the board text alone shows every other one.
MEMBERSHIP: Final = frozenset(
    {
        GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK,
        GroupFindingKind.BLOCK_FOOTPRINT_MISSING,
        GroupFindingKind.GROUP_NAMES_NO_BLOCK,
    }
)


_SAYS: Final[Mapping[GroupFindingKind, str]] = MappingProxyType(
    {
        GroupFindingKind.MEMBER_NAMES_NOTHING: "member {subject} names nothing on the board",
        GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK: "{subject} is in the group but its block is another",
        GroupFindingKind.BLOCK_FOOTPRINT_MISSING: "{subject} is in the block but not in its group",
        GroupFindingKind.TWO_GROUPS_FOR_BLOCK: "the block has more than one group; this one is {subject}",
        GroupFindingKind.MEMBER_IN_ANOTHER_GROUP: "member {subject} is also in {others}",
        GroupFindingKind.GROUP_NAMES_NO_BLOCK: "{subject} is not a block of the roles reading",
        GroupFindingKind.GROUP_IN_GROUP: "group {subject} is inside it",
        GroupFindingKind.GROUP_WITHOUT_NAME: "group {subject} is named only the prefix",
    }
)


def shown_name(name: str) -> str:
    """A name out of the board file as a message holds it: on one line, what does not print written as its escape.

    KiCad takes any text for the name of a group, a part or a pad. For a person only: a command line quotes the name
    itself.

    Example:
        >>> shown_name("block:a\\nb"), shown_name("block:Versorgung 5 V")
        ('block:a\\\\nb', 'block:Versorgung 5 V')
    """
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in name)


def _named(name: str, uuid: str) -> str:
    return f"group {shown_name(name)} ({uuid})"


@dataclass(frozen=True)
class GroupFinding:
    """One way a block group is broken.

    Attributes:
        kind: what is wrong.
        block: the block whose group it is.
        subject: what it is about: the member UUID (a group inside is one), the footprint's reference, the group's
            UUID, or (for :attr:`GroupFindingKind.GROUP_NAMES_NO_BLOCK`) the block's name.
        group_uuid: the UUID of the block group it is about.
        others: for :attr:`GroupFindingKind.MEMBER_IN_ANOTHER_GROUP`, every other group that lists the member, in
            file order; for :attr:`GroupFindingKind.GROUP_IN_GROUP` the group inside; empty for every other kind.
    """

    kind: GroupFindingKind
    block: str
    subject: str
    group_uuid: str
    others: tuple[BoardGroup, ...] = ()

    @property
    def message(self) -> str:
        """The finding as one sentence: ``group block:mcu (g1): R7 is in the block but not in its group``."""
        others = ", ".join(_named(group.name, group.uuid) for group in self.others)
        says = _SAYS[self.kind].format(subject=shown_name(self.subject), others=others)
        return f"{_named(BLOCK_PREFIX + self.block, self.group_uuid)}: {says}"


@dataclass(frozen=True)
class RoutedBlock:
    """A block group read against the board.

    Attributes:
        block: the block's name (the group's name without :data:`BLOCK_PREFIX`).
        group: the group itself.
        footprints: the references of the footprints it holds, in member order.
        copper: the UUIDs of the tracks, arcs and vias it holds, in member order.
    """

    block: str
    group: BoardGroup
    footprints: tuple[str, ...]
    copper: tuple[str, ...]

    @property
    def others(self) -> int:
        """How many of the group's members are neither: texts, drawings, zones."""
        return len(self.group.members) - len(self.footprints) - len(self.copper)


@dataclass(frozen=True)
class BlockGroups:
    """Every block group of a board, and what is broken in them.

    Attributes:
        blocks: one record per block group, in file order, a broken one included (a group whose name is no block
            of the roles reading too, so a command can still find it and its copper to remove them).
        findings: every broken thing, group by group in file order; empty when every group is intact.
    """

    blocks: tuple[RoutedBlock, ...]
    findings: tuple[GroupFinding, ...]


@dataclass(frozen=True)
class BlockReading:
    """Which block each part is in, as far as a command was told.

    Attributes:
        blocks: each part's roles block by reference (``Roles.blocks``); ``""`` for a part in no block.
        from_netlist: a netlist gave them, which knows every part; without one they may be partial.
    """

    blocks: Mapping[str, str]
    from_netlist: bool

    def tells_membership(self, routed: Sequence[RoutedBlock]) -> bool:
        """Whether it can tell what belongs in the groups ``routed``: a netlist gave it, or it names every part held.

        One that names no block at all cannot: read against it, a whole block looks broken.
        """
        if not any(self.blocks.values()):
            return False
        held = [reference for block in routed for reference in block.footprints]
        return self.from_netlist or (bool(held) and all(self.blocks.get(reference) for reference in held))


@dataclass(frozen=True)
class JudgedGroups:
    """Every block group of a board, and what is broken in them as far as it can be told.

    Attributes:
        blocks: as :attr:`BlockGroups.blocks`.
        findings: as :attr:`BlockGroups.findings`, without the :data:`MEMBERSHIP` ones where they were not checked.
        membership_checked: whether each group was compared with the parts of its block.
    """

    blocks: tuple[RoutedBlock, ...]
    findings: tuple[GroupFinding, ...]
    membership_checked: bool


def _atoms(span: Span | None) -> tuple[str, ...]:
    return tuple(item.text for item in span.items[1:] if not item.is_list) if span is not None else ()


def _child(item: Span, head: str) -> Span | None:
    return next((c for c in item.items if c.is_list and c.head == head), None)


def may_hold_block_groups(text: str) -> bool:
    """``False`` when the board ``text`` holds no block group, told without parsing it; ``True`` asks for a parse.

    KiCad 10.0.8 writes a group's name in quotes, and none of the prefix's characters escaped (measured), so a block
    group it saved has ``"block:`` in its text. It also reads a character written as its code, which only another
    program does; a name with such an escape in its first characters is therefore left to the parse.

    Example:
        >>> [may_hold_block_groups(f'(kicad_pcb (group "{name}"))') for name in ("block:a", "mine", r"\\x62lock:a")]
        [True, False, True]
    """
    return f'"{BLOCK_PREFIX}' in text or _ESCAPED_NAME.search(text) is not None


def board_groups(text: str) -> tuple[BoardGroup, ...]:
    """Every top-level ``(group ...)`` of the board ``text``, in file order.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return groups_of(board_span(text))


def groups_of(board: Span) -> tuple[BoardGroup, ...]:
    """:func:`board_groups` of a board already parsed (:func:`~kicad_skill.domain.routing.copper.board_span`)."""
    found: list[BoardGroup] = []
    for item in board.items:
        if item.is_list and item.head == "group":
            name = item.items[1].text if len(item.items) > 1 and item.items[1].quoted else ""
            uuid = item_id(item) or next(iter(_atoms(_child(item, "id"))), "")
            found.append(BoardGroup(name=name, uuid=uuid, members=_atoms(_child(item, "members"))))
    return tuple(found)


def render_group(group: BoardGroup) -> str:
    """``group`` as KiCad 10 writes it, one board item ending in a newline (for ``zones.insert_items``)."""
    members = " ".join(quoted(member) for member in group.members)
    return f"\t(group {quoted(group.name)}\n\t\t(uuid {quoted(group.uuid)})\n\t\t(members {members})\n\t)\n"


def shell_word(name: str) -> str:
    """A name of the board file as one word of a command a message prints: quoted, and on one line.

    A name with a character that does not print is written with the escapes of bash and zsh, so the command stays on
    one line and still names the same thing when it is pasted. A shell without those escapes reads one word, which is
    another name.

    Example:
        >>> print(shell_word("mcu"), shell_word("left hand"), shell_word("a\\nb"))
        mcu 'left hand' $'a\\x0ab'
    """
    if name.isprintable():
        return shlex.quote(name)
    # Two hex digits for each byte: \u depends on the shell's locale, and \x takes no third digit. A quote and a
    # backslash too: a shell that knows no $'...' ends the word at a quote, whatever stands before it, and runs on.
    written = (
        c if c.isprintable() and c not in "'\\" else "".join(f"\\x{b:02x}" for b in c.encode("utf-8", "surrogatepass"))
        for c in name
    )
    return f"$'{''.join(written)}'"


def remove_options(blocks: Iterable[str]) -> str:
    """The ``route-blocks`` options that take ``blocks`` away, each name quoted for a shell (:func:`shell_word`).

    Example:
        >>> remove_options(["right", "left hand"])
        "--remove 'left hand' --remove right"
    """
    return " ".join(f"--remove {shell_word(block)}" for block in sorted(set(blocks)))


def cut_members(text: str, group: Span, gone: Collection[str]) -> list[TextEdit]:
    """The edits that take the ids ``gone`` out of the member list of ``group``, each with the blanks before it."""
    listed = next((child for child in group.items if child.is_list and child.head == "members"), None)
    edits: list[TextEdit] = []
    for member in listed.items[1:] if listed is not None else ():
        if not member.is_list and member.text in gone:
            start = member.start
            while text[start - 1].isspace():
                start -= 1
            edits.append(TextEdit(start, member.end))
    return edits


@dataclass(frozen=True)
class _Board:
    """What a block group is judged against.

    Attributes:
        kinds: each item's keyword by UUID.
        references: each footprint's reference by UUID.
        blocks: each part's roles block by reference.
        named: every block some part belongs to (never ``""``, the block of a part in no block).
        listed_by: every group (of any name) that lists a UUID, by that UUID, in file order.
        groups: every group by its UUID.
    """

    kinds: Mapping[str, str]
    references: Mapping[str, str]
    blocks: Mapping[str, str]
    named: frozenset[str]
    listed_by: Mapping[str, tuple[BoardGroup, ...]]
    groups: Mapping[str, BoardGroup]


def _member_findings(block: RoutedBlock, board: _Board) -> Iterator[GroupFinding]:
    name, group = block.block, block.group
    for member in group.members:
        if member in board.groups:
            inner = (board.groups[member],)
            yield GroupFinding(GroupFindingKind.GROUP_IN_GROUP, name, member, group.uuid, inner)
        elif member not in board.kinds:
            yield GroupFinding(GroupFindingKind.MEMBER_NAMES_NOTHING, name, member, group.uuid)
    for member in dict.fromkeys(group.members):
        # by identity: a second group written exactly like this one is still another group
        others = tuple(other for other in board.listed_by.get(member, ()) if other is not group)
        if others:
            yield GroupFinding(GroupFindingKind.MEMBER_IN_ANOTHER_GROUP, name, member, group.uuid, others)


def _findings(block: RoutedBlock, board: _Board) -> Iterator[GroupFinding]:
    name, uuid = block.block, block.group.uuid
    names_a_block = name in board.named
    if not name:
        yield GroupFinding(GroupFindingKind.GROUP_WITHOUT_NAME, name, uuid, uuid)
    elif not names_a_block:
        yield GroupFinding(GroupFindingKind.GROUP_NAMES_NO_BLOCK, name, name, uuid)
    yield from _member_findings(block, board)
    for reference in block.footprints:
        owner = board.blocks.get(reference, "")
        # in a group that names no block, a part in no block would only restate that one cause
        if owner != name and (owner or names_a_block):
            yield GroupFinding(GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK, name, reference, uuid)
    held = set(block.footprints)
    for reference, owner in board.blocks.items():
        if name and owner == name and reference not in held:
            yield GroupFinding(GroupFindingKind.BLOCK_FOOTPRINT_MISSING, name, reference, uuid)


def _listed_by(groups: tuple[BoardGroup, ...]) -> dict[str, tuple[BoardGroup, ...]]:
    listed: dict[str, list[BoardGroup]] = {}
    for group in groups:
        for member in dict.fromkeys(group.members):
            listed.setdefault(member, []).append(group)
    return {member: tuple(holders) for member, holders in listed.items()}


def _routed(group: BoardGroup, board: _Board) -> RoutedBlock:
    return RoutedBlock(
        block=group.name.removeprefix(BLOCK_PREFIX),
        group=group,
        footprints=tuple(board.references[m] for m in group.members if m in board.references),
        copper=tuple(m for m in group.members if board.kinds.get(m) in _COPPER),
    )


def block_groups(text: str, blocks: Mapping[str, str]) -> BlockGroups:
    """Every block group of the board ``text``, read against ``blocks``, and what is broken in them.

    Args:
        text: the board.
        blocks: each part's roles block by reference (``Roles.blocks``); ``""`` for a part in no block.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in the board text is not one.
    """
    items = board_span(text)
    groups = groups_of(items)
    board = _Board(
        kinds={item_id(item): item.head for item in items.items if item.is_list and item_id(item)},
        references={fp.uuid: fp.reference for fp in read_board(text).footprints},
        blocks=blocks,
        named=frozenset(owner for owner in blocks.values() if owner),
        listed_by=_listed_by(groups),
        groups={group.uuid: group for group in groups if group.uuid},
    )
    routed = [_routed(g, board) for g in groups if g.name.startswith(BLOCK_PREFIX)]
    counts = Counter(block.block for block in routed)
    findings: list[GroupFinding] = []
    for block in routed:
        if block.block and counts[block.block] > 1:
            findings.append(
                GroupFinding(GroupFindingKind.TWO_GROUPS_FOR_BLOCK, block.block, block.group.uuid, block.group.uuid)
            )
        findings.extend(_findings(block, board))
    return BlockGroups(blocks=tuple(routed), findings=tuple(findings))


def judged_groups(text: str, reading: BlockReading | None) -> JudgedGroups:
    """Every block group of the board ``text``, judged as far as ``reading`` can tell each part's block.

    Args:
        text: the board.
        reading: the parts' blocks; ``None`` when the command was told none.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in the board text is not one.
    """
    found = block_groups(text, reading.blocks if reading is not None else {})
    checked = reading is not None and reading.tells_membership(found.blocks)
    findings = tuple(finding for finding in found.findings if checked or finding.kind not in MEMBERSHIP)
    return JudgedGroups(blocks=found.blocks, findings=findings, membership_checked=checked)
