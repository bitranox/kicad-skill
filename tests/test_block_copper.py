"""A routed block's copper on the full board: found, copied back, locked and grouped, and taken away again."""

from __future__ import annotations

import shlex

import pytest

from kicad_skill.domain.pcb.block_copper import (
    BlockCopperError,
    HeldNet,
    held_nets,
    loose_ground_vias,
    new_copper,
    stray_copper,
    touching_vias,
    with_locked_blocks,
    with_routed_block,
    without_blocks,
    without_vias,
)
from kicad_skill.domain.pcb.board_groups import BoardGroup, block_groups, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items


def _fp(ref: str, ident: str) -> str:
    return f'\t(footprint "R" (layer "F.Cu") (uuid "{ident}") (at 0 0) (property "Reference" "{ref}" (at 0 0)))\n'


def _seg(ident: str, net: str = "A") -> str:
    return f'(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "{net}") (uuid "{ident}"))'


def _via(ident: str, net: str = "A") -> str:
    return f'(via (at 5 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}") (uuid "{ident}"))'


def _board(*items: str) -> str:
    return "(kicad_pcb\n" + "".join(items) + ")\n"


_PARTS = (_fp("R1", "f1"), _fp("R2", "f2"), _fp("R3", "f3"))
_BLOCKS = {"R1": "mcu", "R2": "mcu", "R3": "power"}


def test_copper_no_block_group_holds_is_stray_ground_copper_never() -> None:
    grouped = render_group(BoardGroup("block:mcu", "g1", ("f1", "s1")))
    mine = render_group(BoardGroup("mine", "g2", ("s4",)))
    text = _board(*_PARTS, f"\t{_seg('s1')}\n", f"\t{_seg('s2')}\n", f"\t{_seg('s3', 'GND')}\n", f"\t{_seg('s4')}\n")
    text = text[:-2] + grouped + mine + ")\n"
    assert [item.uuid for item in stray_copper(text, {"GND"})] == ["s2", "s4"]


def test_new_copper_is_what_the_after_board_adds_as_it_writes_it() -> None:
    before = _board(f"\t{_seg('s1')}\n")
    after = _board(f"\t{_seg('s1')}\n", f"\t{_seg('s2')}\n", f"\t{_via('v1')}\n")
    assert new_copper(before, after) == (_seg("s2"), _via("v1"))


def test_new_copper_without_a_uuid_is_refused() -> None:
    bare = '\t(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "A"))\n'
    with pytest.raises(BlockCopperError, match="no UUID"):
        new_copper(_board(), _board(bare))


def test_items_without_a_uuid_the_board_had_before_are_not_the_routers_and_one_more_is_refused() -> None:
    """The thermal vias of a cooling area have none; the router keeps them and may add a track of the same kind."""
    bare = '\t(via (at 0 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A"))\n'
    before = _board(bare, bare)
    assert new_copper(before, _board(bare, f"\t{_seg('s2')}\n", bare)) == (_seg("s2"),)
    with pytest.raises(BlockCopperError, match="no UUID"):
        new_copper(before, _board(bare, bare, bare))


def test_a_routed_block_adds_its_copper_locked_and_one_group_of_its_parts_then_its_copper() -> None:
    text = with_routed_block(_board(*_PARTS), block="mcu", references=["R2", "R1"], copper=[_seg("s1"), _via("v1")])
    (group,) = board_groups(text)
    assert (group.name, group.members) == ("block:mcu", ("f2", "f1", "s1", "v1"))
    assert [(item.uuid, item.locked) for item in copper_items(text)] == [("s1", True), ("v1", True)]
    assert block_groups(text, {**_BLOCKS, "R3": ""}).findings == ()


def test_the_same_block_and_copper_write_the_same_text() -> None:
    first = with_routed_block(_board(*_PARTS), block="mcu", references=["R1", "R2"], copper=[_seg("s1")])
    second = with_routed_block(_board(*_PARTS), block="mcu", references=["R1", "R2"], copper=[_seg("s1")])
    other = with_routed_block(_board(*_PARTS), block="mcu", references=["R1", "R2"], copper=[_seg("s9")])
    assert first == second
    assert board_groups(first)[0].uuid != board_groups(other)[0].uuid


def test_a_block_that_already_has_a_group_is_refused_naming_the_way_out() -> None:
    text = with_routed_block(_board(*_PARTS), block="mcu", references=["R1"], copper=[_seg("s1")])
    with pytest.raises(BlockCopperError, match="route-blocks --remove mcu"):
        with_routed_block(text, block="mcu", references=["R2"], copper=[_seg("s2")])


def test_the_way_out_of_a_block_that_has_a_group_gives_its_name_back_as_one_argument() -> None:
    name = "left hand's"
    text = with_routed_block(_board(*_PARTS), block=name, references=["R1"], copper=[_seg("s1")])
    with pytest.raises(BlockCopperError) as refused:
        with_routed_block(text, block=name, references=["R2"], copper=[_seg("s2")])
    printed = str(refused.value).partition("route-blocks ")[2].removesuffix(" takes it away")
    assert shlex.split(printed) == ["--remove", name]


def test_a_part_the_board_lacks_is_refused_by_name() -> None:
    with pytest.raises(BlockCopperError, match="no part R9"):
        with_routed_block(_board(*_PARTS), block="mcu", references=["R1", "R9"], copper=[])


def test_a_part_another_group_holds_is_refused_naming_that_group() -> None:
    mine = render_group(BoardGroup("mine", "g2", ("f1",)))
    text = _board(*_PARTS)[:-2] + mine + ")\n"
    with pytest.raises(BlockCopperError, match=r"R1 is in group mine \(g2\)"):
        with_routed_block(text, block="mcu", references=["R1"], copper=[])


def test_copper_that_is_not_one_track_arc_or_via_with_a_uuid_is_refused() -> None:
    written_wrong = ('(gr_line (start 0 0) (uuid "g9"))', '(segment (start 0 0) (net "A"))', "(segment")
    for written in written_wrong:
        # ValueError, so a refusal from deeper down (copper_lock's, for a UUID that names no copper) fails the match
        with pytest.raises(ValueError, match="not one track, arc or via") as refused:
            with_routed_block(_board(*_PARTS), block="mcu", references=["R1"], copper=[written])
        assert refused.type is BlockCopperError


def test_copper_whose_uuid_the_board_already_has_is_refused() -> None:
    with pytest.raises(BlockCopperError, match="already has an item with the UUID f1"):
        with_routed_block(_board(*_PARTS), block="mcu", references=["R1"], copper=[_seg("f1")])


def test_removing_a_block_takes_its_group_and_its_copper_and_leaves_the_rest() -> None:
    text = with_routed_block(
        _board(*_PARTS, f"\t{_seg('s9', 'GND')}\n"), block="mcu", references=["R1"], copper=[_seg("s1")]
    )
    text = with_routed_block(text, block="power", references=["R3"], copper=[_via("v3")])
    gone = without_blocks(text, ["mcu"])
    assert [group.name for group in board_groups(gone)] == ["block:power"]
    assert [item.uuid for item in copper_items(gone)] == ["s9", "v3"]
    assert '(uuid "f1")' in gone


def test_removing_a_block_with_two_groups_takes_both_and_ignores_a_member_naming_nothing() -> None:
    first = render_group(BoardGroup("block:mcu", "g1", ("f1", "s1", "stale")))
    second = render_group(BoardGroup("block:mcu", "g2", ("f2", "s2")))
    text = _board(*_PARTS, f"\t{_seg('s1')}\n", f"\t{_seg('s2')}\n", f"\t{_seg('s3')}\n")[:-2] + first + second + ")\n"
    gone = without_blocks(text, ["mcu"])
    assert board_groups(gone) == ()
    assert [item.uuid for item in copper_items(gone)] == ["s3"]


def test_removing_a_block_the_board_has_no_group_for_is_refused_by_name() -> None:
    with pytest.raises(BlockCopperError, match="no group block:mcu"):
        without_blocks(_board(*_PARTS), ["mcu"])


def test_removing_a_block_takes_a_group_named_by_an_old_id() -> None:
    group = '\t(group "block:mcu" (id "g1") (members "f1" "s1"))\n'
    gone = without_blocks(_board(*_PARTS, f"\t{_seg('s1')}\n", group), ["mcu"])
    assert gone == _board(*_PARTS)


def test_removing_a_block_whose_group_has_no_id_leaves_a_users_group_without_one() -> None:
    group = '\t(group "block:mcu" (members "f1" "s1"))\n'
    mine = '\t(group "mine" (members "f2"))\n'
    gone = without_blocks(_board(*_PARTS, f"\t{_seg('s1')}\n", group, mine), ["mcu"])
    assert gone == _board(*_PARTS, mine)


@pytest.mark.parametrize(
    ("block", "references", "copper", "says"),
    [
        ("", ["R1"], [], "a block needs a name"),
        ("mcu", [], [], "the block mcu has no parts"),
        ("mcu", ["R1", "R2", "R1"], [], "given twice: R1$"),
        ("mcu", ["R1"], [_seg("s1"), _via("v1"), _seg("s1")], "given twice: s1$"),
        ("mcu", ["R1", "R8", "R7"], [], "no UUID to be grouped by: R8, R7$"),
    ],
    ids=["no name", "no parts", "one part twice", "one track twice", "parts without a uuid"],
)
def test_a_block_that_would_write_a_broken_group_is_refused_naming_the_culprit(
    block: str, references: list[str], copper: list[str], says: str
) -> None:
    bare = tuple(_fp(ref, "gone").replace(' (uuid "gone")', "") for ref in ("R7", "R8"))
    with pytest.raises(BlockCopperError, match=says):
        with_routed_block(_board(*_PARTS, *bare), block=block, references=references, copper=copper)


def test_a_part_named_by_an_old_tstamp_is_grouped_by_it() -> None:
    old = _fp("R1", "t1").replace("(uuid", "(tstamp")
    (group,) = board_groups(with_routed_block(_board(old), block="mcu", references=["R1"], copper=[]))
    assert group.members == ("t1",)


def test_ground_copper_is_known_by_the_name_kicad_shows_not_the_one_the_file_escapes() -> None:
    text = _board(f"\t{_seg('s1', '/a{slash}GND')}\n", f"\t{_seg('s2', '/a{slash}SIG')}\n")
    assert [item.uuid for item in stray_copper(text, {"/a/GND"})] == ["s2"]


def _at(x: float, y: float, ident: str = "", *, net: str = "GND", layers: str = '"F.Cu" "B.Cu"') -> str:
    named = f' (uuid "{ident}")' if ident else ""
    return f'\t(via (at {x} {y}) (size 0.6) (drill 0.3) (layers {layers}) (net "{net}"){named})\n'


def _group(name: str, *members: str) -> str:
    return render_group(BoardGroup(name, f"id {name}", members))


def test_only_an_unlocked_ground_via_outside_the_block_groups_is_loose() -> None:
    locked = _at(1, 0, "locked").replace("(net", "(locked yes) (net")
    text = _board(
        locked,
        f"\t{_seg('track', 'GND')}\n",
        _at(2, 0, "other", net="A"),
        _at(3, 0, "held"),
        _at(4, 0, "mine"),
        _at(5, 0),
        _at(6, 0, "sheet", net="/S{slash}1/VSSA"),
        _group("block:mcu", "held"),
        _group("mine", "mine"),
    )
    assert [(via.uuid, via.view.position.x) for via in loose_ground_vias(text)] == [
        ("mine", 4),
        ("", 5),
        ("sheet", 6),
    ]


@pytest.mark.parametrize(
    ("copper", "touched"),
    [
        ('(segment (start 0 0) (end 9 0) (width 0.2) (layer "F.Cu") (net "A") (uuid "n"))', ["on", "graze", "blind"]),
        ('(segment (start 0 0) (end 9 0) (width 0.2) (layer "B.Cu") (net "A") (uuid "n"))', ["on", "graze"]),
        ('(segment (start 0 0) (end 9 0) (width 0.2) (layer "In1.Cu") (net "A") (uuid "n"))', ["on", "graze", "blind"]),
        ('(segment (start 0 0) (end 9 0) (width 0.2) (layer "In2.Cu") (net "A") (uuid "n"))', ["on", "graze"]),
        ('(segment (start 4 0) (end 4 -1) (width 0.2) (layer "F.Cu") (net "A") (uuid "n"))', []),
        ('(arc (start 1 1) (mid 2 2) (end 3 1) (width 0.2) (layer "F.Cu") (net "A") (uuid "n"))', ["bend"]),
        (_at(2.6, 0, "n", net="A").strip(), ["on"]),
        (_at(2.6, 0, "n", net="A", layers='"In2.Cu" "B.Cu"').strip(), ["on"]),
        (_at(7.5, 0, "n", net="A", layers='"In2.Cu" "B.Cu"').strip(), []),
        (_at(7.5, 0, "n", net="A", layers='"In1.Cu" "B.Cu"').strip(), ["blind"]),
        (_at(12.5, 0, "n", net="A", layers='"F.Cu" "In1.Cu"').strip(), []),
        (_at(12.5, 0, "n", net="A", layers='"F.Cu" "In2.Cu"').strip(), ["buried"]),
    ],
)
def test_a_via_is_touched_where_its_copper_meets_the_new_copper_on_a_layer_both_are_on(
    copper: str, touched: list[str]
) -> None:
    text = _board(
        _at(2, 0, "on"),
        _at(5, 0.4, "graze"),
        _at(5, -0.41, "clear"),
        _at(2, 2, "bend"),
        _at(7, 0, "blind", layers='"F.Cu" "In1.Cu"'),
        _at(12, 0, "buried", layers='"In2.Cu" "B.Cu"'),
        _at(3, 0, "locked").replace("(net", "(locked yes) (net"),
    )
    assert [via.uuid for via in touching_vias(text, [copper])] == touched


def test_vias_are_taken_out_with_their_place_in_a_group_and_nothing_else_changes() -> None:
    twin = _at(3, 0)
    kept = (_at(1, 0, "v1"), f"\t{_seg('s1', 'GND')}\n", twin)
    text = _board(kept[0], _at(2, 0, "v2"), *kept[1:], _at(4, 0), _group("mine", "v1", "v2", "s1"))
    gone = [via for via in loose_ground_vias(text) if via.view.position.x in (2, 4)]
    assert without_vias(text, gone) == _board(*kept, _group("mine", "v1", "s1"))
    assert without_vias(text, []) == text


def test_a_group_keeps_a_member_whose_uuid_an_item_that_stays_has_too() -> None:
    stays, group = _at(3, 0, "twice"), _group("mine", "twice")
    text = _board(_at(1, 0, "twice"), stays, group)
    assert without_vias(text, loose_ground_vias(text)[:1]) == _board(stays, group)


# --- the nets the blocks hold ----------------------------------------------------------------


def _held(*groups: BoardGroup, copper: tuple[str, ...]) -> str:
    return _board(*_PARTS, *(f"\t{item}\n" for item in copper), *(render_group(group) for group in groups))


def test_each_net_a_block_holds_copper_of_is_named_as_the_file_and_as_kicad_shows_it() -> None:
    copper = (
        _seg("s1"),
        _via("v1", "/x{slash}y"),
        _seg("s2", "/x/y"),
        _seg("s3"),
        _via("v2", "GND"),
        _seg("s4", "L"),
        _seg("s5", "M"),
        '(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (uuid "s6"))',
    )
    text = _held(
        BoardGroup("block:power", "g1", ("f3", "s1", "v1", "s6")),
        BoardGroup("block:mcu", "g2", ("f1", "f2", "s3", "s2", "v2")),
        BoardGroup("mine", "g3", ("s5",)),
        copper=copper,
    )
    assert held_nets(text) == {
        "A": HeldNet(shown="A", blocks=("power", "mcu")),
        "/x{slash}y": HeldNet(shown="/x/y", blocks=("power",)),
        "/x/y": HeldNet(shown="/x/y", blocks=("mcu",)),
        "GND": HeldNet(shown="GND", blocks=("mcu",)),
    }


def test_a_text_without_a_block_group_holds_no_net_and_is_not_parsed() -> None:
    assert held_nets("no board at all") == {}


def test_the_nets_of_an_older_board_are_held_by_name_though_its_tracks_number_them() -> None:
    track = '\t(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net 3) (tstamp "s1"))\n'
    text = _board('\t(net 3 "A")\n', track, render_group(BoardGroup("block:mcu", "g1", ("s1",))))
    assert held_nets(text) == {"A": HeldNet(shown="A", blocks=("mcu",))}


def test_only_the_copper_a_block_group_holds_is_locked() -> None:
    mine = _group("mine", "s2")
    text = _held(BoardGroup("block:mcu", "g1", ("f1", "s1", "v1")), copper=(_seg("s1"), _seg("s2"), _via("v1"), mine))
    locked = {item.uuid for item in copper_items(with_locked_blocks(text)) if item.locked}
    assert locked == {"s1", "v1"}


def test_a_board_with_nothing_to_lock_comes_back_as_it_is() -> None:
    whole = with_locked_blocks(_held(BoardGroup("block:mcu", "g1", ("f1", "s1")), copper=(_seg("s1"), _seg("s2"))))
    assert with_locked_blocks(whole) is whole
    assert with_locked_blocks("(kicad_pcb (cut off") == "(kicad_pcb (cut off", "no block group: not parsed"
