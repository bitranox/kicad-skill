"""Rounded bends and who owns the copper: groups and locks go over to the new tracks, no arc joins two owners."""

from __future__ import annotations

import math
from itertools import pairwise

import pytest
from role_fixtures import board, via

from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import TrackGaps
from kicad_skill.domain.pcb.kept_blocks import kept_blocks
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.round_bends import RoundedBends, round_bends

GAPS = TrackGaps(copper=0.2, hole=0.25, edge=0.5)
XY = tuple[float, float]


def seg(ident: str, a: XY, b: XY, *, locked: bool = False, net: str = "A", width: float = 0.4) -> str:
    lock, named = " (locked yes)" if locked else "", f' (uuid "{ident}")' if ident else ""
    return (
        f'\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}){lock} (layer "F.Cu")'
        f' (net "{net}"){named})'
    )


def line(*points: XY, locked: bool = False) -> list[str]:
    """Tracks ``t0``, ``t1`` ... from point to point."""
    return [seg(f"t{i}", a, b, locked=locked) for i, (a, b) in enumerate(pairwise(points))]


def grouped(*items: str, **groups: tuple[str, ...]) -> str:
    """A board with ``items`` and a group ``block:NAME`` for each keyword, but ``mine`` for the user's own."""
    shown = (
        render_group(BoardGroup("mine" if name == "mine" else f"block:{name}", f"g-{name}", members))
        for name, members in groups.items()
    )
    return board(*items, *shown)


def done_on(text: str) -> RoundedBends:
    return round_bends(text, gaps=GAPS)


def locks(text: str) -> dict[tuple[str, XY, XY], bool]:
    """Each track's lock, by its kind and its ends in order."""
    tracks = [item for item in copper_items(text) if item.kind.value != "via"]
    views = read_board(text).tracks
    ends = (sorted(((v.start.x, v.start.y), (v.end.x, v.end.y))) for v in views)
    return {(t.kind.value, a, b): t.locked for t, (a, b) in zip(tracks, ends, strict=True)}


CORNER = (seg("t0", (10, 10), (20, 10)), seg("t1", (20, 10), (20, 20)))


class TestWhereTheOwnerChanges:
    @pytest.mark.parametrize(
        ("groups", "said"),
        [
            ({"mcu": ("t0",)}, "the two tracks are not in the same group (block:mcu, no group)"),
            ({"mcu": ("t1",)}, "the two tracks are not in the same group (no group, block:mcu)"),
            ({"mcu": ("t0",), "adc": ("t1",)}, "the two tracks are not in the same group (block:mcu, block:adc)"),
            ({"mcu": ("t0",), "mine": ("t1",)}, "the two tracks are not in the same group (block:mcu, mine)"),
            (
                {"mcu": ("t0",), "mine": ("t0", "t1")},
                "the two tracks are not in the same group (block:mcu and mine, mine)",
            ),
        ],
        ids=["block and none", "none and block", "two blocks", "block and mine", "two groups and one of them"],
    )
    def test_a_corner_stays_and_is_named(self, groups: dict[str, tuple[str, ...]], said: str) -> None:
        text = grouped(*CORNER, **groups)
        done = done_on(text)
        assert done.text == text
        assert [(bend.at, bend.turn, bend.reason) for bend in done.left] == [(Point(20, 10), 90.0, said)]
        assert (done.rounded, done.replaced) == (0, ())

    def test_a_corner_of_two_owners_and_two_widths_names_both(self) -> None:
        text = grouped(CORNER[0], seg("t1", (20, 10), (20, 20), width=0.8), mcu=("t0",))
        (left,) = done_on(text).left
        said = "the two tracks differ in width; the two tracks are not in the same group (block:mcu, no group)"
        assert left.reason == said

    def test_a_straight_ends_there_and_only_the_owner_of_the_corner_is_redrawn(self) -> None:
        kept = seg("t0", (10, 10), (15, 10), locked=True)
        text = grouped(kept, seg("t1", (15, 10), (20, 10)), seg("t2", (20, 10), (20, 20)), mcu=("t0",))
        done = done_on(text)
        assert (done.rounded, done.left) == (1, ())
        assert kept in done.text
        assert board_groups(done.text)[0].members == ("t0",)
        assert ("segment", (15.0, 10.0), (18.8, 10.0)) in locks(done.text)
        assert kept_blocks(text, done.text, done.replaced) == ()

    def test_a_jog_at_the_change_leaves_the_other_owners_track_and_its_end(self) -> None:
        kept = seg("t0", (10, 20), (14.9, 15.1), locked=True)
        jog, down, away = ((14.9, 15.1), (15, 15.1)), ((15, 15.1), (15, 10)), ((15, 10), (25, 10))
        text = grouped(kept, seg("t1", *jog), seg("t2", *down), seg("t3", *away), mcu=("t0",))
        done = done_on(text)
        assert kept in done.text
        assert [bend.at for bend in done.left] == [Point(14.9, 15.1)]
        assert done.rounded == 1
        ends = {end for _, a, b in locks(done.text) for end in (a, b)}
        assert (14.9, 15.1) in ends and (15.0, 15.1) not in ends, "the jog went, joined to the block's end"
        assert kept_blocks(text, done.text, done.replaced) == ()

    def test_blocks_side_by_side_each_get_their_own_arcs(self) -> None:
        first = [seg("a0", (5, 5), (10, 5), locked=True), seg("a1", (10, 5), (10, 15), locked=True)]
        second = [seg("b0", (10, 15), (10, 25), locked=True), seg("b1", (10, 25), (20, 25), locked=True)]
        text = grouped(*first, *second, mcu=("a0", "a1"), adc=("b0", "b1"))
        done = done_on(text)
        assert (done.rounded, done.left) == (2, ())
        assert [len(group.members) for group in board_groups(done.text)] == [3, 3]
        assert all(locks(done.text).values())
        assert kept_blocks(text, done.text, done.replaced) == ()


#: Lines whose rounding straightens, takes a jog out, joins two corners, or uses a straight up.
SHAPES: dict[str, tuple[XY, ...]] = {
    "corner": ((10, 10), (20, 10), (20, 20)),
    "in line": ((10, 10), (15, 10), (20, 10), (20, 15), (20, 20)),
    "chamfer": ((10, 10), (19, 10), (20, 11), (20, 20)),
    "jog": ((10, 20), (14.9, 15.1), (15, 15.1), (15, 10)),
    "jog first": ((14.9, 15), (15, 15), (15, 10), (25, 10)),
    "jog last": ((25, 10), (15, 10), (15, 15), (14.9, 15)),
    "used up": ((10, 10), (11.2, 10), (11.2, 12)),
}


class TestWhatGoesOver:
    @pytest.mark.parametrize("name", ["mcu", "mine"])
    @pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES)
    def test_every_old_track_leaves_the_board_and_its_group_for_the_new_ones(
        self, shape: tuple[XY, ...], name: str
    ) -> None:
        old = tuple(f"t{i}" for i in range(len(shape) - 1))
        text = grouped(*line(*shape, locked=True), seg("other", (30, 30), (40, 30)), **{name: old})
        done = done_on(text)
        after = {item.uuid: item.locked for item in copper_items(done.text)}
        assert done.rounded >= 1
        assert not after.keys() & set(old)
        (before,), (group,) = board_groups(text), board_groups(done.text)
        assert (group.name, group.uuid) == (before.name, before.uuid)
        assert set(group.members) == after.keys() - {"other"}
        assert all(after[member] for member in group.members)
        assert not after["other"]
        assert {gone for item in done.replaced for gone in item.old} == set(old)
        assert kept_blocks(text, done.text, done.replaced) == ()

    def test_a_users_own_lock_outside_every_group_goes_over(self) -> None:
        done = done_on(board(*line(*SHAPES["corner"], locked=True)))
        assert (len(locks(done.text)), all(locks(done.text).values())) == (3, True)

    @pytest.mark.parametrize("first", [True, False])
    def test_the_arc_of_a_locked_and_an_unlocked_track_is_locked_each_straight_as_its_own_track(
        self, first: bool
    ) -> None:
        a, b, c = SHAPES["corner"]
        text = grouped(seg("t0", a, b, locked=first), seg("t1", b, c, locked=not first), mcu=("t0", "t1"))
        done = done_on(text)
        assert done.left == ()
        assert locks(done.text) == {
            ("segment", (10.0, 10.0), (18.8, 10.0)): first,
            ("arc", (18.8, 10.0), (20.0, 11.2)): True,
            ("segment", (20.0, 11.2), (20.0, 20.0)): not first,
        }
        assert kept_blocks(text, done.text, done.replaced) == ()

    def test_two_tracks_in_line_become_one_locked_track_when_one_was(self) -> None:
        pieces = [seg("t0", (10, 10), (13, 10), locked=True), seg("t1", (13, 10), (20, 10)), CORNER[1]]
        found = locks(done_on(board(*(p.replace('"t1"', f'"x{i}"') for i, p in enumerate(pieces)))).text)
        assert found["segment", (10.0, 10.0), (18.8, 10.0)]
        assert not found["segment", (20.0, 11.2), (20.0, 20.0)]

    @pytest.mark.parametrize(("which", "kinds"), [(0, ["arc", "segment"]), (1, ["arc"]), (2, ["arc", "segment"])])
    def test_one_arc_for_two_corners_takes_the_lock_of_each_of_the_three_tracks(
        self, which: int, kinds: list[str]
    ) -> None:
        ends = pairwise(SHAPES["chamfer"])
        done = done_on(board(*(seg(f"t{i}", a, b, locked=i == which) for i, (a, b) in enumerate(ends))))
        assert done.merged == 1
        assert sorted(kind for (kind, _, _), locked in locks(done.text).items() if locked) == kinds

    def test_the_lock_of_a_jog_goes_to_the_straight_on_either_side(self) -> None:
        a, b, c, d = SHAPES["jog"]
        done = done_on(board(seg("t0", a, b), seg("t1", b, c, locked=True), seg("t2", c, d)))
        assert (len(locks(done.text)), all(locks(done.text).values())) == (3, True)

    def test_a_via_before_the_tracks_does_not_shift_which_ones_go(self) -> None:
        text = grouped(via(5, 5, "A"), *line(*SHAPES["corner"]), via(6, 6, "A"), mcu=("t0", "t1"))
        done = done_on(text)
        kinds = [item.kind.value for item in copper_items(done.text)]
        assert sorted(kinds) == ["arc", "segment", "segment", "via", "via"]
        assert not {"t0", "t1"} & {item.uuid for item in copper_items(done.text)}

    def test_a_track_without_a_uuid_is_in_no_group_and_still_goes(self) -> None:
        a, b, c = SHAPES["corner"]
        done = done_on(grouped(seg("", a, b, locked=True), seg("", b, c, locked=True), mcu=("x",)))
        assert (done.rounded, len(locks(done.text)), all(locks(done.text).values())) == (1, 3, True)
        assert board_groups(done.text)[0].members == ("x",)


class TestTheNetName:
    def test_new_copper_is_on_the_name_the_file_holds_and_a_corner_shows_kicads(self) -> None:
        raw = "PWR{slash}GND"
        tight = [seg("u0", (30, 10), (40, 10), net=raw), seg("u1", (40, 10), (40, 20), net=raw, width=0.8)]
        done = done_on(board(*(t.replace('"A"', f'"{raw}"') for t in line(*SHAPES["corner"])), *tight))
        assert done.rounded == 1
        assert {item.net for item in copper_items(done.text)} == {raw}
        assert [bend.net for bend in done.left] == ["PWR/GND"]

    def test_two_spellings_kicad_shows_alike_are_two_nets_and_stay_apart(self) -> None:
        a, b, c = SHAPES["corner"]
        text = board(seg("t0", a, b, net="P{slash}G"), seg("t1", b, c, net="P/G"))
        assert (done_on(text).rounded, done_on(text).text) == (0, text)

    def test_a_kicad_9_track_gets_the_name_its_number_stands_for(self) -> None:
        a, b, c = SHAPES["corner"]
        numbered = [seg("t0", a, b).replace('(net "A")', "(net 3)"), seg("t1", b, c).replace('(net "A")', "(net 3)")]
        done = done_on(board('\t(net 3 "P{slash}G")', *numbered))
        assert {item.net for item in copper_items(done.text)} == {"P{slash}G"}


def test_a_board_without_groups_locks_or_escaped_names_is_written_byte_for_byte_as_before() -> None:
    # the text round_bends wrote before it knew of groups and locks (b08ea05)
    text = board(via(5, 5, "A"), *line(*SHAPES["chamfer"]), seg("s", (30, 10), (35, 10), net="B"))
    old = "\n".join(line(*SHAPES["chamfer"])) + "\n"
    made = (
        '\t(segment (start 10 10) (end 18.2929 10) (width 0.4) (layer "F.Cu") (net "A"))\n'
        '\t(arc (start 18.2929 10) (mid 19.5 10.5) (end 20 11.7071) (width 0.4) (layer "F.Cu") (net "A"))\n'
        '\t(segment (start 20 11.7071) (end 20 20) (width 0.4) (layer "F.Cu") (net "A"))\n'
    )
    assert done_on(text).text == text.replace(old, "\t\n\t\n\t\n").removesuffix(")\n") + made + ")\n"


def test_the_new_tracks_still_join_the_ends_of_the_old_ones() -> None:
    text = grouped(*line(*SHAPES["jog"]), mcu=("t0", "t1", "t2"))
    ends = [end for _, a, b in locks(done_on(text).text) for end in (a, b)]
    assert {end for end in ends if ends.count(end) == 1} == {(10.0, 20.0), (15.0, 10.0)}
    assert all(math.isfinite(x) for end in ends for x in end)


class TestOnlySomeTracks:
    def test_every_other_track_stays_as_it_is(self) -> None:
        others = [seg("k0", (10, 30), (20, 30)), seg("k1", (20, 30), (20, 40)), seg("", (30, 30), (40, 30))]
        done = round_bends(board(*CORNER, *others), gaps=GAPS, only={"t0", "t1"})
        assert done.rounded == 1
        assert all(one in done.text for one in others)

    def test_a_corner_with_a_track_that_stays_is_not_touched(self) -> None:
        text = board(*CORNER)
        done = round_bends(text, gaps=GAPS, only={"t0"})
        assert (done.text, done.rounded) == (text, 0)

    def test_none_at_all_leaves_the_board_alone(self) -> None:
        text = board(*CORNER)
        assert round_bends(text, gaps=GAPS, only=()).text == text
