"""Block groups read from board text: every group parsed, each block group judged against the roles blocks."""

from __future__ import annotations

import pytest

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.pcb.board_groups import (
    BlockReading,
    BoardGroup,
    GroupFinding,
    GroupFindingKind,
    RoutedBlock,
    block_groups,
    board_groups,
    judged_groups,
    may_hold_block_groups,
    render_group,
)
from kicad_skill.domain.pcb.zones import insert_items

#: Three parts (R1, R2 in block mcu; R3 in block power), one track and one via, and a group the user made.
BOARD = """(kicad_pcb
\t(footprint "R" (layer "F.Cu") (uuid "f1") (at 0 0) (property "Reference" "R1"))
\t(footprint "R" (layer "F.Cu") (uuid "f2") (at 5 0) (property "Reference" "R2"))
\t(footprint "R" (layer "F.Cu") (uuid "f3") (at 9 0) (property "Reference" "R3"))
\t(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "A") (uuid "s1"))
\t(via (at 5 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A") (uuid "v1"))
\t(group "mine" (uuid "u1") (members "f3"))
)
"""
BLOCKS = {"R1": "mcu", "R2": "mcu", "R3": "power"}
USER_GROUP = '\t(group "mine" (uuid "u1") (members "f3"))\n'
MCU = BoardGroup(name="block:mcu", uuid="g1", members=("f1", "s1", "f2", "v1"))


def _with(*groups: BoardGroup) -> str:
    return insert_items(BOARD, [render_group(group) for group in groups])


def test_every_group_is_read_with_its_name_uuid_and_members_in_file_order() -> None:
    assert board_groups(_with(MCU)) == (BoardGroup("mine", "u1", ("f3",)), MCU)


def test_a_rendered_group_reads_back_as_itself_with_quotes_and_backslashes_in_its_name() -> None:
    odd = BoardGroup(name='block:a "b" \\c', uuid="g9", members=("f1",))
    assert board_groups(_with(odd))[-1] == odd


def test_an_intact_block_group_gives_its_block_footprints_and_copper_and_no_finding() -> None:
    assert block_groups(_with(MCU), BLOCKS).findings == ()
    assert block_groups(_with(MCU), BLOCKS).blocks == (
        RoutedBlock(block="mcu", group=MCU, footprints=("R1", "R2"), copper=("s1", "v1")),
    )


def test_a_group_with_another_name_is_never_judged() -> None:
    assert block_groups(_with(BoardGroup("R1 and R3", "u2", ("f1", "f3", "gone"))), BLOCKS) == block_groups(BOARD, {})


def test_a_member_that_names_nothing_on_the_board_is_a_finding() -> None:
    stale = BoardGroup(name="block:mcu", uuid="g1", members=(*MCU.members, "gone"))
    assert block_groups(_with(stale), BLOCKS).findings == (
        GroupFinding(GroupFindingKind.MEMBER_NAMES_NOTHING, "mcu", "gone", "g1"),
    )


def test_a_footprint_whose_block_is_another_is_a_finding() -> None:
    foreign = BoardGroup(name="block:mcu", uuid="g1", members=(*MCU.members, "f3"))
    # without the user group, which holds f3 too and so would add a finding about that, not about R3's block
    board = _with(foreign).replace(USER_GROUP, "")
    assert block_groups(board, BLOCKS).findings == (
        GroupFinding(GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK, "mcu", "R3", "g1"),
    )


def test_a_footprint_of_no_block_in_a_block_group_is_outside_it() -> None:
    assert block_groups(_with(MCU), {"R1": "mcu", "R2": ""}).findings == (
        GroupFinding(GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK, "mcu", "R2", "g1"),
    )


def test_a_footprint_of_the_block_missing_from_its_group_is_a_finding() -> None:
    short = BoardGroup(name="block:mcu", uuid="g1", members=("f1", "s1"))
    assert block_groups(_with(short), BLOCKS).findings == (
        GroupFinding(GroupFindingKind.BLOCK_FOOTPRINT_MISSING, "mcu", "R2", "g1"),
    )


def test_two_groups_for_one_block_are_each_a_finding() -> None:
    twin = BoardGroup(name="block:mcu", uuid="g2", members=())
    assert block_groups(_with(MCU, twin), BLOCKS).findings == (
        GroupFinding(GroupFindingKind.TWO_GROUPS_FOR_BLOCK, "mcu", "g1", "g1"),
        GroupFinding(GroupFindingKind.TWO_GROUPS_FOR_BLOCK, "mcu", "g2", "g2"),
        GroupFinding(GroupFindingKind.BLOCK_FOOTPRINT_MISSING, "mcu", "R1", "g2"),
        GroupFinding(GroupFindingKind.BLOCK_FOOTPRINT_MISSING, "mcu", "R2", "g2"),
    )


def test_a_group_named_only_the_prefix_is_a_finding_of_its_own() -> None:
    bare = BoardGroup(name="block:", uuid="g3", members=("f1",))
    findings = block_groups(_with(bare), {"R1": "", "R2": ""}).findings
    assert findings == (GroupFinding(GroupFindingKind.GROUP_WITHOUT_NAME, "", "g3", "g3"),)
    assert findings[0].message == "group block: (g3): group g3 is named only the prefix"


def test_a_group_named_only_the_prefix_names_the_parts_of_a_known_block_it_holds() -> None:
    bare = BoardGroup(name="block:", uuid="g3", members=("f1",))
    assert block_groups(_with(bare), BLOCKS).findings == (
        GroupFinding(GroupFindingKind.GROUP_WITHOUT_NAME, "", "g3", "g3"),
        GroupFinding(GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK, "", "R1", "g3"),
    )


def test_two_groups_named_only_the_prefix_are_not_two_groups_for_one_block() -> None:
    bare = [BoardGroup(name="block:", uuid=uuid, members=()) for uuid in ("g3", "g4")]
    assert [f.kind for f in block_groups(_with(*bare), BLOCKS).findings] == [GroupFindingKind.GROUP_WITHOUT_NAME] * 2


@pytest.mark.parametrize("written", ["uuid", "id"])
def test_a_group_inside_a_block_group_is_a_finding_that_carries_the_inner_group(written: str) -> None:
    inner = BoardGroup(name="inner", uuid="g8", members=("s1",))
    outer = BoardGroup(name="block:mcu", uuid="g1", members=("f1", "f2", "v1", "g8"))
    board = _with(outer, inner).replace('(uuid "g8")', f'({written} "g8")')
    findings = block_groups(board, BLOCKS).findings
    assert findings == (GroupFinding(GroupFindingKind.GROUP_IN_GROUP, "mcu", "g8", "g1", others=(inner,)),)
    assert findings[0].message == "group block:mcu (g1): group g8 is inside it"


def test_every_group_inside_a_block_group_is_found_the_unnamed_one_too() -> None:
    inner, unnamed = BoardGroup("inner", "g8", ("s1",)), BoardGroup("", "g9", ("v1",))
    outer = BoardGroup("block:mcu", "g1", ("f1", "f2", "g8", "g9"))
    found = block_groups(_with(outer, inner, unnamed), BLOCKS).findings
    assert [(finding.kind, finding.others) for finding in found] == [
        (GroupFindingKind.GROUP_IN_GROUP, (inner,)),
        (GroupFindingKind.GROUP_IN_GROUP, (unnamed,)),
    ]


def test_a_block_group_inside_a_users_group_and_a_group_with_no_id_are_not_nested_in_a_block() -> None:
    block, outer = BoardGroup("block:mcu", "g1", ("f1", "f2", "")), BoardGroup("all", "g8", ("g1",))
    board = insert_items(_with(block, outer), ['\t(group "bare" (members "s1"))\n'])
    assert [finding.subject for finding in block_groups(board, BLOCKS).findings] == [""]
    assert block_groups(board, BLOCKS).findings[0].kind is GroupFindingKind.MEMBER_NAMES_NOTHING


def test_a_group_that_names_no_block_names_the_parts_of_a_known_block_it_holds() -> None:
    old = BoardGroup(name="block:old", uuid="g5", members=("f1", "f2", "s1"))
    findings = block_groups(_with(old), {"R1": "mcu", "R2": ""}).findings
    assert findings == (
        GroupFinding(GroupFindingKind.GROUP_NAMES_NO_BLOCK, "old", "old", "g5"),
        GroupFinding(GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK, "old", "R1", "g5"),
    )


def test_a_copper_only_group_of_a_block_the_roles_reading_lacks_names_no_block() -> None:
    # a block deleted from the schematic: Update PCB removed its parts, its locked track stays listed in the group
    ghost = BoardGroup(name="block:ghost", uuid="g5", members=("s1",))
    findings = block_groups(_with(ghost), BLOCKS).findings
    assert findings == (GroupFinding(GroupFindingKind.GROUP_NAMES_NO_BLOCK, "ghost", "ghost", "g5"),)
    assert findings[0].message == "group block:ghost (g5): ghost is not a block of the roles reading"


def test_a_group_whose_block_no_part_has_is_one_finding_not_one_per_footprint() -> None:
    # what a roles reading without the netlist gives: every part in no block
    assert block_groups(_with(MCU), dict.fromkeys(BLOCKS, "")).findings == (
        GroupFinding(GroupFindingKind.GROUP_NAMES_NO_BLOCK, "mcu", "mcu", "g1"),
    )


def test_a_group_naming_no_block_still_gets_every_other_finding() -> None:
    stale = BoardGroup(name="block:ghost", uuid="g5", members=("s1", "gone"))
    twin = BoardGroup(name="block:ghost", uuid="g6", members=("s1",))
    assert block_groups(_with(stale, twin), BLOCKS).findings == (
        GroupFinding(GroupFindingKind.TWO_GROUPS_FOR_BLOCK, "ghost", "g5", "g5"),
        GroupFinding(GroupFindingKind.GROUP_NAMES_NO_BLOCK, "ghost", "ghost", "g5"),
        GroupFinding(GroupFindingKind.MEMBER_NAMES_NOTHING, "ghost", "gone", "g5"),
        GroupFinding(GroupFindingKind.MEMBER_IN_ANOTHER_GROUP, "ghost", "s1", "g5", others=(twin,)),
        GroupFinding(GroupFindingKind.TWO_GROUPS_FOR_BLOCK, "ghost", "g6", "g6"),
        GroupFinding(GroupFindingKind.GROUP_NAMES_NO_BLOCK, "ghost", "ghost", "g6"),
        GroupFinding(GroupFindingKind.MEMBER_IN_ANOTHER_GROUP, "ghost", "s1", "g6", others=(stale,)),
    )


def test_a_group_naming_no_block_is_still_returned_with_its_copper() -> None:
    ghost = BoardGroup(name="block:ghost", uuid="g5", members=("s1",))
    assert block_groups(_with(ghost), BLOCKS).blocks == (
        RoutedBlock(block="ghost", group=ghost, footprints=(), copper=("s1",)),
    )


def test_a_finding_reads_as_one_sentence_naming_its_group_by_name_and_uuid_and_its_subject() -> None:
    finding = GroupFinding(GroupFindingKind.BLOCK_FOOTPRINT_MISSING, "mcu", "R7", "g1")
    assert finding.message == "group block:mcu (g1): R7 is in the block but not in its group"


def test_a_finding_on_the_group_named_only_the_prefix_names_it_whole() -> None:
    finding = GroupFinding(GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK, "", "R1", "g3")
    assert finding.message == "group block: (g3): R1 is in the group but its block is another"


@pytest.mark.parametrize("kind", list(GroupFindingKind))
def test_every_finding_kind_has_a_sentence_naming_its_group_and_subject(kind: GroupFindingKind) -> None:
    assert GroupFinding(kind, "mcu", "X9", "g7").message.startswith("group block:mcu (g7): ")
    assert "X9" in GroupFinding(kind, "mcu", "X9", "g7").message


def test_text_that_is_not_a_board_is_refused() -> None:
    with pytest.raises(BoardFileError):
        board_groups('(kicad_sch (group "block:mcu" (uuid "g1") (members "f1")))')


def test_a_group_written_with_an_id_instead_of_a_uuid_is_read_with_it() -> None:
    older = BOARD.replace('(group "mine" (uuid "u1")', '(group "mine" (id "u1")')
    assert board_groups(older) == (BoardGroup("mine", "u1", ("f3",)),)


def test_a_footprint_written_with_a_tstamp_instead_of_a_uuid_is_read_as_its_member() -> None:
    older = _with(MCU).replace('(uuid "f1")', '(tstamp "f1")')
    assert block_groups(older, BLOCKS).findings == ()
    assert block_groups(older, BLOCKS).blocks[0].footprints == ("R1", "R2")


def test_a_member_another_group_also_lists_is_a_finding_naming_both_groups() -> None:
    power = BoardGroup(name="block:power", uuid="g4", members=("f3",))
    (finding,) = block_groups(_with(power), BLOCKS).findings
    assert finding == GroupFinding(
        GroupFindingKind.MEMBER_IN_ANOTHER_GROUP, "power", "f3", "g4", others=(BoardGroup("mine", "u1", ("f3",)),)
    )
    assert finding.message == "group block:power (g4): member f3 is also in group mine (u1)"


def test_a_member_two_block_groups_list_is_a_finding_in_each_naming_the_other() -> None:
    power = BoardGroup(name="block:power", uuid="g4", members=("f3", "s1"))
    found = [
        f
        for f in block_groups(_with(MCU, power), BLOCKS).findings
        if f.kind is GroupFindingKind.MEMBER_IN_ANOTHER_GROUP
    ]
    assert found == [
        GroupFinding(GroupFindingKind.MEMBER_IN_ANOTHER_GROUP, "mcu", "s1", "g1", others=(power,)),
        GroupFinding(
            GroupFindingKind.MEMBER_IN_ANOTHER_GROUP, "power", "f3", "g4", others=(BoardGroup("mine", "u1", ("f3",)),)
        ),
        GroupFinding(GroupFindingKind.MEMBER_IN_ANOTHER_GROUP, "power", "s1", "g4", others=(MCU,)),
    ]


# --- which findings a reading can tell --------------------------------------------------------

_STRUCTURE = {
    GroupFindingKind.MEMBER_NAMES_NOTHING,
    GroupFindingKind.MEMBER_IN_ANOTHER_GROUP,
    GroupFindingKind.TWO_GROUPS_FOR_BLOCK,
    GroupFindingKind.GROUP_IN_GROUP,
    GroupFindingKind.GROUP_WITHOUT_NAME,
}
_SHORT = BoardGroup(name="block:mcu", uuid="g1", members=("f1", "s1", "f3", "gone"))


@pytest.mark.parametrize(
    ("reading", "checked"),
    [
        (None, False),
        (BlockReading({"R1": "mcu"}, from_netlist=False), False),
        (BlockReading({"R1": "mcu", "R2": "mcu", "R3": ""}, from_netlist=False), False),
        (BlockReading({"R1": "mcu", "R3": "power"}, from_netlist=False), True),
        (BlockReading({"R1": "mcu", "R3": ""}, from_netlist=True), True),
        (BlockReading({"R1": "", "R3": ""}, from_netlist=True), False),
    ],
    ids=["none", "one part named", "a held part in no block", "every held part named", "netlist", "netlist, no block"],
)
def test_membership_is_judged_only_where_the_reading_can_tell_it(reading: BlockReading | None, checked: bool) -> None:
    judged = judged_groups(_with(_SHORT), reading)
    kinds = {finding.kind for finding in judged.findings}
    assert judged.membership_checked is checked
    assert kinds & _STRUCTURE == {GroupFindingKind.MEMBER_NAMES_NOTHING, GroupFindingKind.MEMBER_IN_ANOTHER_GROUP}
    assert bool(kinds - _STRUCTURE) is checked
    assert [block.block for block in judged.blocks] == ["mcu"]


def test_groups_that_hold_no_part_are_not_judged_by_a_reading_that_may_be_partial() -> None:
    copper = BoardGroup(name="block:power", uuid="g1", members=("s1",))
    partial = judged_groups(_with(copper), BlockReading({"R1": "mcu"}, from_netlist=False))
    whole = judged_groups(_with(copper), BlockReading(BLOCKS, from_netlist=True))
    assert (partial.findings, partial.membership_checked) == ((), False)
    assert [finding.subject for finding in whole.findings] == ["R3"]


@pytest.mark.parametrize("name", ['"block:mcu"', '"block:"', r'"\x62lock:mcu"', r'"b\154ock:mcu"'])
def test_a_text_with_a_block_group_in_any_spelling_kicad_reads_may_hold_one(name: str) -> None:
    text = _with(MCU).replace('"block:mcu"', name)
    assert any(group.name.startswith("block:") for group in board_groups(text))
    assert may_hold_block_groups(text)


@pytest.mark.parametrize("name", ["mine", "", "unblock: x", 'my "own" group'])
def test_a_text_with_other_groups_only_holds_no_block_group(name: str) -> None:
    assert not may_hold_block_groups(_with(BoardGroup(name, "g1", ("f1",))))
