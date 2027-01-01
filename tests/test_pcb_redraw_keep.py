"""What stays of a board's copper when its tracks are drawn anew: small boards written by hand."""

from __future__ import annotations

import json
import re

import pytest
from test_pcb_redraw_problem import A, board, corners, pour, smd, tht, track, via

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import ViaView
from kicad_skill.domain.pcb.ground_vias import StayReason
from kicad_skill.domain.pcb.redraw_error import RedrawError, RedrawReason
from kicad_skill.domain.pcb.redraw_keep import KeepReason, KeptCopper, kept_copper

XY = tuple[float, float]
B = (smd("B", 2, 8), smd("B", 18, 8))
BOTH = (pour("GND"), pour("GND", layer="B.Cu"))
GROUND = (smd("GND", 5, 2), smd("GND", 15, 2))


def named(item: str, uuid: str, *, locked: bool = False) -> str:
    """The track or via ``item`` with a UUID, and locked."""
    lock = " (locked yes)" if locked else ""
    return f'{item[:-1]}{lock} (uuid "{uuid}"))'


def group(name: str, *members: str) -> str:
    listed = " ".join(f'"{member}"' for member in members)
    return f'\t(group "{name}" (uuid "g-{name}") (members {listed}))'


def teardrop(net: str, *points: XY, uuid: str = "t", extra: str = "") -> str:
    pts = " ".join(f"(xy {x} {y})" for x, y in points)
    return (
        f'\t(zone (net "{net}") (layer "F.Cu") (uuid "{uuid}"){extra} (attr (teardrop (type padvia)))'
        f" (polygon (pts {pts})))"
    )


def told(kept: KeptCopper) -> dict[str, str]:
    """The reason of each item that stays, by its UUID."""
    return {one.item.uuid: one.reason.value for one in kept.kept}


def taken(kept: KeptCopper) -> list[str]:
    return [one.item.uuid for one in kept.taken]


def on_board(kept: KeptCopper) -> list[str]:
    return [item.uuid for item in copper_items(kept.text)]


# --- the marks of the user and of the blocks


def test_free_copper_of_a_drawn_net_goes_and_what_is_locked_or_grouped_stays_with_its_reason() -> None:
    text = board(
        *A,
        named(track("A", (2, 5), (4, 5)), "free"),
        named(track("A", (4, 5), (6, 5)), "locked", locked=True),
        named(track("A", (6, 5), (8, 5)), "mine"),
        named(track("A", (8, 5), (9, 5)), "routed", locked=True),
        named(via("A", 9, 5), "free via"),
        named(via("A", 12, 5), "locked via", locked=True),
        group("mine", "mine"),
        group("block:mcu", "routed"),
    )
    kept = kept_copper(text)
    assert told(kept) == {"locked": "locked", "mine": "group", "routed": "block", "locked via": "locked"}
    assert taken(kept) == ["free", "free via"]
    assert on_board(kept) == ["locked", "mine", "routed", "locked via"]
    assert (kept.drawn, kept.relaid, kept.one_sided) == (("A",), (), ())


def test_each_item_is_told_with_its_place_and_its_view() -> None:
    locked = named(track("A", (2, 5), (4, 5)), "s", locked=True)
    kept = kept_copper(board(*A, via("A", 5, 5), locked, via("GND", 9, 9)))
    assert [(one.place, one.view.net, isinstance(one.view, ViaView)) for one in kept.taken] == [(0, "A", True)]
    assert [(one.place, one.view.net, isinstance(one.view, ViaView)) for one in kept.kept] == [
        (1, "A", False),
        (2, "GND", True),
    ]


def test_items_without_a_uuid_are_told_apart() -> None:
    locked = track("A", (4, 5), (6, 5)).replace("(width", "(locked yes) (width")
    kept = kept_copper(board(*A, track("A", (2, 5), (4, 5)), locked, track("A", (6, 5), (8, 5)), group("mine", "")))
    assert ([one.place for one in kept.kept], [one.place for one in kept.taken]) == ([1], [0, 2])
    assert kept.text.count("(segment") == 1 and "(locked yes)" in kept.text


def test_a_hand_made_group_of_a_track_and_a_part_stays_as_it_is() -> None:
    part = smd("A", 10, 5).replace('(layer "F.Cu")', '(layer "F.Cu") (uuid "p")', 1)
    held = group("mine", "s", "p")
    text = board(*A, part, named(track("A", (8, 5), (10, 5)), "s"), named(track("A", (2, 5), (8, 5)), "gone"), held)
    kept = kept_copper(text)
    assert told(kept) == {"s": "group"}
    assert held in kept.text and part in kept.text


def test_nothing_else_of_the_board_changes() -> None:
    track_, via_ = named(track("A", (2, 5), (4, 5)), "x"), named(via("A", 4, 5), "y")
    words = '\t(gr_text "words" (at 5 5) (layer "F.SilkS"))'
    rest = (*GROUND, *BOTH, group("other", "z"))
    assert kept_copper(board(*A, track_, words, via_, *rest)).text == board(*A, words, *rest)


def test_a_board_with_nothing_to_take_away_comes_back_as_it_is() -> None:
    text = board(*A, named(track("A", (2, 5), (18, 5)), "s", locked=True))
    kept = kept_copper(text)
    assert (kept.text, told(kept)) == (text, {"s": "locked"})


# --- which nets


def test_with_nets_named_all_other_copper_stays_the_grounds_vias_too() -> None:
    text = board(
        *A, *B, *GROUND, *BOTH, smd("C", 9, 1), smd("C", 12, 1),
        named(track("A", (2, 5), (18, 5)), "a"), named(track("B", (2, 8), (18, 8)), "b"),
        named(track("C", (9, 1), (12, 1)), "c"), named(via("GND", 10, 3), "v"),
        named(track("GND", (5, 2), (7, 2)), "g"),
    )  # fmt: skip
    kept = kept_copper(text, ["B"])
    assert told(kept) == {"a": "other-net", "c": "other-net", "v": "other-net", "g": "other-net"}
    assert (taken(kept), kept.drawn, kept.relaid) == (["b"], ("B",), ())
    assert taken(kept_copper(text)) == ["a", "b", "c", "v", "g"]


def test_a_ground_that_is_named_loses_its_tracks_and_its_free_vias_and_is_told() -> None:
    text = board(*A, *GROUND, *BOTH, named(via("GND", 10, 3), "v"), named(track("A", (2, 5), (18, 5)), "a"))
    kept = kept_copper(text, ["GND"])
    assert (told(kept), taken(kept)) == ({"a": "other-net"}, ["v"])
    assert (kept.drawn, kept.relaid) == ((), ("GND",))


def test_a_net_is_named_as_kicad_shows_it() -> None:
    raw = "PB0{slash}MOSI"
    kept = kept_copper(board(smd(raw, 2, 5), smd(raw, 9, 5), track(raw, (2, 5), (9, 5))), ["PB0/MOSI"])
    assert (kept.drawn, len(kept.taken)) == (("PB0/MOSI",), 1)


def test_a_net_the_board_does_not_have_is_refused_by_name() -> None:
    with pytest.raises(RedrawError, match="NOPE") as error:
        kept_copper(board(*A), ["A", "NOPE"])
    assert error.value.reason is RedrawReason.UNKNOWN_NET


def test_a_net_that_has_only_a_track_can_be_named() -> None:
    assert told(kept_copper(board(*A, named(track("X", (2, 2), (5, 2)), "x")), ["X"])) == {"x": "not-drawn"}


def test_copper_that_nothing_would_draw_again_stays() -> None:
    stub, loose = named(track("ONE", (5, 2), (9, 2)), "stub"), named(track("NONE", (5, 8), (9, 8)), "loose")
    kept = kept_copper(board(*A, smd("ONE", 5, 2), stub, loose, named(via("", 12, 8), "no net")))
    assert told(kept) == {"stub": "not-drawn", "loose": "not-drawn", "no net": "not-drawn"}


def test_all_copper_of_a_net_with_a_pour_that_is_no_ground_stays_however_small_the_pour() -> None:
    small = f'\t(zone (net "VCC") (layer "F.Cu") {corners(1, 1, 2, 2)})'
    supply = (smd("VCC", 5, 8), smd("VCC", 15, 8), small)
    kept = kept_copper(board(*A, *supply, named(track("VCC", (5, 8), (15, 8)), "s"), named(via("VCC", 9, 8), "v")))
    assert (told(kept), kept.drawn) == ({"s": "pour", "v": "pour"}, ("A",))


# --- the grounds


def test_of_a_ground_poured_on_both_sides_the_free_tracks_and_vias_go() -> None:
    text = board(
        *A, *BOTH, smd("GND", 5, 2), tht("GND", 15, 2),
        named(track("GND", (5, 2), (9, 2)), "track"), named(via("GND", 9, 2), "at its end"),
        named(via("GND", 12, 5), "free"), named(via("GND", 5, 2.2), "in a pad"),
        named(via("GND", 12, 8), "locked", locked=True), named(via("GND", 14, 8), "mine"),
        named(track("GND", (16, 8), (18, 8)), "kept track", locked=True), named(via("GND", 18, 8), "kept end"),
        named(via("GND", 2.5, 8.5), "cools"), named(via("GND", 5, 1.8), "mine in a pad"),
        f'\t(zone (net "GND") (layer "F.Cu") (name "kicad_skill:cooling U1") {corners(2, 8, 3, 9)})',
        group("mine", "mine", "mine in a pad"),
    )  # fmt: skip
    kept = kept_copper(text)
    assert taken(kept) == ["track", "at its end", "free"]
    assert told(kept) == {
        "in a pad": "pad",
        "locked": "locked",
        "mine": "group",
        "kept track": "locked",
        "kept end": "track-end",
        "cools": "heat-zone",
        "mine in a pad": "group",
    }
    assert on_board(kept) == ["in a pad", "locked", "mine", "kept track", "kept end", "cools", "mine in a pad"]
    assert (kept.relaid, kept.one_sided) == (("GND",), ())


def test_a_ground_via_in_a_hole_goes_and_how_near_one_may_be_is_the_projects_to_say() -> None:
    plate = tht("GND", 12, 5, size=(6, 6), drill="3")
    near = board(*A, *BOTH, *GROUND, plate, named(via("GND", 12, 5), "in the hole"), named(via("GND", 13.9, 5), "near"))
    assert taken(kept_copper(near)) == ["in the hole"]
    rules = json.dumps({"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.5}}}})
    assert taken(kept_copper(near, project=rules)) == ["in the hole", "near"]


def test_a_ground_via_at_the_end_of_a_track_without_a_uuid_goes_with_it() -> None:
    kept = kept_copper(board(*A, *BOTH, *GROUND, track("GND", (5, 2), (9, 2)), via("GND", 9, 2)))
    assert (len(kept.taken), kept.kept) == (2, ())


@pytest.mark.parametrize(
    "pours",
    [
        (pour("GND"),),
        (pour("GND", layer="B.Cu"),),
        (pour("GND"), pour("GND", layer="B.Cu", extra=" (attr (teardrop (type padvia)))")),
    ],
    ids=["front", "back", "a teardrop on the other side"],
)
def test_of_a_ground_poured_on_one_side_the_tracks_and_vias_stay_and_it_is_told(pours: tuple[str, ...]) -> None:
    copper = (named(track("GND", (5, 2), (9, 2)), "s"), named(via("GND", 9, 2), "v"))
    kept = kept_copper(board(*A, *GROUND, *pours, *copper))
    assert told(kept) == {"s": "one-side", "v": "one-side"}
    assert (kept.relaid, kept.one_sided, kept.drawn) == ((), ("GND",), ("A",))


def test_a_ground_not_asked_for_is_not_told_as_poured_on_one_side() -> None:
    kept = kept_copper(board(*A, *GROUND, pour("GND"), named(via("GND", 9, 2), "v")), ["A"])
    assert (told(kept), kept.one_sided) == ({"v": "other-net"}, ())


def test_a_ground_without_a_pour_is_drawn_like_any_other_net() -> None:
    kept = kept_copper(board(*GROUND, named(via("GND", 9, 2), "v")))
    assert (kept.drawn, kept.relaid, taken(kept)) == (("GND",), (), ["v"])


def test_every_reason_a_ground_via_stays_for_is_one_here() -> None:
    assert {reason.value for reason in StayReason} <= {reason.value for reason in KeepReason}


# --- teardrops

#: Round the end of a track of A that comes from the right, at the pad (2, 5).
FROM_THE_RIGHT: tuple[XY, ...] = ((4, 4.9), (4, 5.1), (2.5, 5.5), (2, 5), (2.5, 4.5))
#: The same for one that comes from below.
FROM_BELOW: tuple[XY, ...] = ((1.9, 7), (2.1, 7), (2.5, 5.5), (2, 5), (1.5, 5.5))


def drops(kept: KeptCopper) -> list[str]:
    return re.findall(r'\(uuid "([^"]*)"\)[^\n]*\(teardrop', kept.text)


def test_a_teardrop_goes_with_its_own_track_and_not_with_another_that_ends_at_the_same_pad() -> None:
    text = board(
        *A,
        teardrop("A", *FROM_THE_RIGHT, uuid="right"),
        teardrop("A", *FROM_BELOW, uuid="below"),
        track("A", (2, 5), (18, 5)),
        named(track("A", (2, 9), (2, 5)), "s2", locked=True),
    )
    kept = kept_copper(text)
    assert drops(kept) == ["below"]
    assert [(lost.view.net, lost.stays) for lost in kept.teardrops] == [("A", None)]


def test_a_teardrop_at_a_via_that_goes_goes_though_its_track_stays() -> None:
    drop = teardrop("A", (12, 4.9), (12, 5.1), (13.8, 5.3), (14, 5), (13.8, 4.7))
    locked = named(track("A", (8, 5), (14, 5)), "s", locked=True)
    assert drops(kept_copper(board(*A, locked, via("A", 14, 5), drop))) == []
    assert drops(kept_copper(board(*A, locked, named(via("A", 14, 5), "v", locked=True), drop))) == ["t"]
    assert drops(kept_copper(board(*A, locked, via("A", 14, 5), smd("A", 14, 5), drop))) == ["t"]


@pytest.mark.parametrize(
    ("extra", "held", "why"),
    [(" (locked yes)", (), KeepReason.LOCKED), ("", (group("mine", "t"),), KeepReason.GROUP)],
    ids=["locked", "in a group"],
)
def test_a_locked_or_grouped_teardrop_stays_and_is_told(extra: str, held: tuple[str, ...], why: KeepReason) -> None:
    text = board(*A, track("A", (2, 5), (18, 5)), teardrop("A", *FROM_THE_RIGHT, extra=extra), *held)
    kept = kept_copper(text)
    assert drops(kept) == ["t"]
    assert [lost.stays for lost in kept.teardrops] == [why]


def test_a_teardrop_is_not_told_by_a_track_of_another_layer_or_another_net() -> None:
    others = (
        named(track("A", (2, 5), (4, 5), layer="B.Cu"), "s1", locked=True),
        named(track("GND", (2, 5), (4, 5)), "s2", locked=True),
    )
    kept = kept_copper(board(*A, *others, track("A", (3, 5), (18, 5)), teardrop("A", *FROM_THE_RIGHT)))
    assert (told(kept), drops(kept)) == ({"s1": "locked", "s2": "locked"}, [])


def test_a_teardrop_without_any_track_goes_from_a_drawn_net_and_stays_on_another() -> None:
    text = board(*A, *B, track("B", (2, 8), (18, 8)), teardrop("A", *FROM_THE_RIGHT))
    assert drops(kept_copper(text, ["B"])) == ["t"]
    assert drops(kept_copper(text)) == []
    elsewhere = named(track("A", (10, 5), (18, 5)), "s", locked=True)
    assert drops(kept_copper(board(*A, elsewhere, teardrop("A", *FROM_THE_RIGHT)))) == []


def test_a_teardrop_of_a_ground_track_that_goes_goes_and_the_pours_beside_it_stay() -> None:
    text = board(smd("GND", 2, 5), *BOTH, track("GND", (2, 5), (9, 5)), teardrop("GND", *FROM_THE_RIGHT))
    kept = kept_copper(text)
    assert (drops(kept), kept.text.count("(zone")) == ([], 2)


# --- the board the answer goes on


def test_a_board_holds_the_copper_that_stays_in_any_order_and_no_other() -> None:
    copper = [named(track("A", (2, 5), (4, 5)), "s1", locked=True), named(via("A", 4, 5), "s2", locked=True)]
    text = board(*A, *copper, track("A", (4, 5), (18, 5)))
    kept = kept_copper(text)
    assert kept.is_on(kept.text) and kept.is_on(board(*A, *reversed(copper)))
    assert not kept.is_on(text) and not kept.is_on(board(*A, copper[0]))


def test_a_text_that_is_no_board_is_refused() -> None:
    with pytest.raises(BoardFileError):
        kept_copper("(kicad_sch)")
